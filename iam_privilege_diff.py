"""Compare two versions of a cloud IAM policy and measure privilege growth."""

from __future__ import annotations

import copy
import hashlib
import json
import threading
from collections import OrderedDict
from dataclasses import dataclass, replace


_SNAPSHOT_VERSION = 1
_MAX_UNIVERSE_ITEMS = 100_000
_MAX_EFFECTIVE_GRANTS = 1_000_000


class IamDiffError(ValueError):
    """Raised when a policy document or diff request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class PolicyVersion:
    version: str
    statements: tuple[dict, ...]
    digest: str


@dataclass(frozen=True)
class PrivilegeDiff:
    added: tuple[tuple[str, str], ...]
    removed: tuple[tuple[str, str], ...]
    verdict: str
    old_digest: str
    new_digest: str
    cached: bool


class _PrefixTrie:
    """A finite trie used for wildcard matching over a known universe."""

    _END = None

    def __init__(self, words: tuple[str, ...]) -> None:
        self.root: dict = {}
        for word in words:
            node = self.root
            for char in word:
                node = node.setdefault(char, {})
            node.setdefault(self._END, []).append(word)

    def match(self, pattern: str) -> tuple[str, ...]:
        found: set[str] = set()
        stack = [(self.root, 0)]
        seen: set[tuple[int, int]] = set()

        while stack:
            node, index = stack.pop()
            state = (id(node), index)
            if state in seen:
                continue
            seen.add(state)

            if index == len(pattern):
                found.update(node.get(self._END, ()))
                continue

            char = pattern[index]
            if char == "*":
                stack.append((node, index + 1))
                for child_char, child in node.items():
                    if child_char is not self._END:
                        stack.append((child, index))
            elif char == "?":
                for child_char, child in node.items():
                    if child_char is not self._END:
                        stack.append((child, index + 1))
            else:
                child = node.get(char)
                if child is not None:
                    stack.append((child, index + 1))

        return tuple(sorted(found))


def _invalid(detail: object = None) -> IamDiffError:
    return IamDiffError("IAM_POLICY_INVALID", detail)


def _snapshot_invalid(detail: object = None) -> IamDiffError:
    return IamDiffError("IAM_SNAPSHOT_INVALID", detail)


class IamPrivilegeDiff:
    """Expand wildcards in two policy versions and diff effective grants."""

    def __init__(self, *, action_universe=(), resource_universe=(),
                 max_statements: int = 32, cache_size: int = 64) -> None:
        self.action_universe = action_universe
        self.resource_universe = resource_universe
        self.max_statements = max(0, int(max_statements))
        self.cache_size = max(0, int(cache_size))
        self._action_words: tuple[str, ...] | None = None
        self._resource_words: tuple[str, ...] | None = None
        self._lock = threading.RLock()
        self._cache: OrderedDict[
            tuple[str, str], PrivilegeDiff
        ] = OrderedDict()
        self._expand_cache: OrderedDict[
            tuple[str, tuple[str, ...]], tuple[str, ...]
        ] = OrderedDict()
        self._trie_cache: OrderedDict[
            tuple[str, ...], _PrefixTrie
        ] = OrderedDict()
        self._stats = {"policies": 0, "diffs": 0, "cache_hits": 0}
        self._last_verdict = "unchanged"
        self._verdict_held_after_restore = False

    def _materialize_universe(self, universe) -> tuple[str, ...]:
        if isinstance(universe, (str, bytes, bytearray)):
            raise IamDiffError("IAM_UNIVERSE_INVALID", "universe must be iterable")

        try:
            iterator = iter(universe)
        except TypeError as exc:
            raise IamDiffError("IAM_UNIVERSE_INVALID", "universe must be iterable") from exc

        words: list[str] = []
        for word in iterator:
            if len(words) >= _MAX_UNIVERSE_ITEMS:
                raise IamDiffError(
                    "IAM_UNIVERSE_INVALID",
                    f"universe exceeds {_MAX_UNIVERSE_ITEMS} items",
                )
            if not isinstance(word, str):
                raise IamDiffError(
                    "IAM_UNIVERSE_INVALID", "universe items must be strings"
                )
            words.append(word)
        return tuple(sorted(set(words)))

    def _configured_universe(self, kind: str) -> tuple[str, ...]:
        with self._lock:
            if kind == "actions":
                if self._action_words is None:
                    self._action_words = self._materialize_universe(
                        self.action_universe
                    )
                return self._action_words
            if self._resource_words is None:
                self._resource_words = self._materialize_universe(
                    self.resource_universe
                )
            return self._resource_words

    def _trie_for(self, words: tuple[str, ...]) -> _PrefixTrie:
        with self._lock:
            trie = self._trie_cache.get(words)
            if trie is not None:
                self._trie_cache.move_to_end(words)
                return trie
            trie = _PrefixTrie(words)
            self._trie_cache[words] = trie
            self._trie_cache.move_to_end(words)
            capacity = max(16, self.cache_size * 2)
            while len(self._trie_cache) > capacity:
                self._trie_cache.popitem(last=False)
            return trie

    def _expand_words(
        self, pattern: str, words: tuple[str, ...]
    ) -> tuple[str, ...]:
        if not isinstance(pattern, str) or not pattern:
            raise IamDiffError("IAM_PATTERN_INVALID", pattern)

        key = (pattern, words)
        with self._lock:
            cached = self._expand_cache.get(key)
            if cached is not None:
                self._expand_cache.move_to_end(key)
                return cached

        result = self._trie_for(words).match(pattern)

        with self._lock:
            self._expand_cache[key] = result
            self._expand_cache.move_to_end(key)
            capacity = max(64, self.cache_size * 4)
            while len(self._expand_cache) > capacity:
                self._expand_cache.popitem(last=False)
        return result

    @staticmethod
    def _normalize_patterns(value: object, name: str) -> list[str]:
        if isinstance(value, str):
            values = [value]
        elif isinstance(value, list):
            values = value
        else:
            raise _invalid(f"{name} must be a string or a non-empty list")

        if not values:
            raise _invalid(f"{name} must not be empty")

        normalized: list[str] = []
        for pattern in values:
            if not isinstance(pattern, str) or not pattern:
                raise _invalid(f"{name} contains an invalid pattern")
            normalized.append(pattern)
        return sorted(set(normalized))

    @staticmethod
    def _canonical_json(value: object) -> str:
        try:
            return json.dumps(
                value,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            )
        except (TypeError, ValueError) as exc:
            raise _invalid("policy contains a non-JSON value") from exc

    @classmethod
    def _normalize_condition(cls, value: object) -> dict | None:
        if not isinstance(value, dict):
            raise _invalid("Condition must be an object")

        cleaned: dict[str, dict] = {}
        for operator, conditions in value.items():
            if not isinstance(operator, str) or not operator:
                raise _invalid("condition operators must be non-empty strings")
            if not isinstance(conditions, dict):
                raise _invalid("condition operator values must be objects")

            cleaned_conditions: dict[str, object] = {}
            for condition_key, condition_value in conditions.items():
                if not isinstance(condition_key, str) or not condition_key:
                    raise _invalid(
                        "condition keys must be non-empty strings"
                    )
                cleaned_conditions[condition_key] = copy.deepcopy(
                    condition_value
                )
            if cleaned_conditions:
                cls._canonical_json(cleaned_conditions)
                cleaned[operator] = cleaned_conditions

        if not cleaned:
            return None
        cls._canonical_json(cleaned)
        return cleaned

    def parse_policy(self, doc) -> PolicyVersion:
        if not isinstance(doc, dict):
            raise _invalid("policy document must be an object")

        version = doc.get("Version")
        if not isinstance(version, str) or not version.strip():
            raise _invalid("Version must be a non-empty string")

        statements = doc.get("Statement")
        if not isinstance(statements, list) or not statements:
            raise _invalid("Statement must be a non-empty list")
        if len(statements) > self.max_statements:
            raise IamDiffError(
                "IAM_POLICY_LIMIT",
                f"policy has {len(statements)} statements, "
                f"limit is {self.max_statements}",
            )

        normalized_statements: list[dict] = []
        for index, statement in enumerate(statements):
            if not isinstance(statement, dict):
                raise _invalid(f"Statement[{index}] must be an object")

            effect = statement.get("Effect")
            if effect not in ("Allow", "Deny"):
                raise _invalid(f"Statement[{index}] has an invalid Effect")

            has_action = "Action" in statement
            has_not_action = "NotAction" in statement
            if has_action == has_not_action:
                raise _invalid(
                    f"Statement[{index}] requires exactly one of "
                    "Action or NotAction"
                )

            has_resource = "Resource" in statement
            has_not_resource = "NotResource" in statement
            if has_resource == has_not_resource:
                raise _invalid(
                    f"Statement[{index}] requires exactly one of "
                    "Resource or NotResource"
                )

            normalized = copy.deepcopy(statement)
            normalized["Effect"] = effect

            if has_action:
                normalized["Action"] = self._normalize_patterns(
                    statement["Action"], "Action"
                )
                normalized.pop("NotAction", None)
            else:
                normalized["NotAction"] = self._normalize_patterns(
                    statement["NotAction"], "NotAction"
                )
                normalized.pop("Action", None)

            if has_resource:
                normalized["Resource"] = self._normalize_patterns(
                    statement["Resource"], "Resource"
                )
                normalized.pop("NotResource", None)
            else:
                normalized["NotResource"] = self._normalize_patterns(
                    statement["NotResource"], "NotResource"
                )
                normalized.pop("Resource", None)

            if "Condition" in normalized:
                condition = self._normalize_condition(
                    normalized["Condition"]
                )
                if condition is None:
                    normalized.pop("Condition", None)
                else:
                    normalized["Condition"] = condition

            self._canonical_json(normalized)
            normalized_statements.append(normalized)

        canonical_statements = sorted(
            normalized_statements, key=self._canonical_json
        )
        digest_doc = {
            "Version": version,
            "Statement": canonical_statements,
        }
        digest = hashlib.sha256(
            self._canonical_json(digest_doc).encode("utf-8")
        ).hexdigest()

        parsed = PolicyVersion(
            version=version,
            statements=tuple(normalized_statements),
            digest=digest,
        )
        with self._lock:
            self._stats["policies"] += 1
        return parsed

    def expand(self, pattern, universe) -> tuple[str, ...]:
        if not isinstance(pattern, str) or not pattern:
            raise IamDiffError("IAM_PATTERN_INVALID", pattern)
        words = self._materialize_universe(universe)
        return self._expand_words(pattern, words)

    def expand_actions(self, pattern) -> tuple[str, ...]:
        if not isinstance(pattern, str) or not pattern:
            raise IamDiffError("IAM_PATTERN_INVALID", pattern)
        return self._expand_words(
            pattern, self._configured_universe("actions")
        )

    def expand_resources(self, pattern) -> tuple[str, ...]:
        if not isinstance(pattern, str) or not pattern:
            raise IamDiffError("IAM_PATTERN_INVALID", pattern)
        return self._expand_words(
            pattern, self._configured_universe("resources")
        )

    def _expanded_statement_pairs(
        self, statement: dict
    ) -> tuple[tuple[str, str], ...]:
        action_universe = self._configured_universe("actions")
        resource_universe = self._configured_universe("resources")

        if "Action" in statement:
            actions: set[str] = set()
            for pattern in statement["Action"]:
                actions.update(self.expand_actions(pattern))
        else:
            excluded: set[str] = set()
            for pattern in statement["NotAction"]:
                excluded.update(self.expand_actions(pattern))
            actions = set(action_universe) - excluded

        if "Resource" in statement:
            resources: set[str] = set()
            for pattern in statement["Resource"]:
                resources.update(self.expand_resources(pattern))
        else:
            excluded_resources: set[str] = set()
            for pattern in statement["NotResource"]:
                excluded_resources.update(self.expand_resources(pattern))
            resources = set(resource_universe) - excluded_resources

        if not actions or not resources:
            return ()
        if len(actions) * len(resources) > _MAX_EFFECTIVE_GRANTS:
            raise IamDiffError(
                "IAM_POLICY_LIMIT",
                "expanded statement exceeds the effective grant limit",
            )

        return tuple(
            (action, resource)
            for action in sorted(actions)
            for resource in sorted(resources)
        )

    @classmethod
    def _condition_scope(
        cls, statement: dict
    ) -> tuple[tuple[str, str, str], ...] | None:
        condition = statement.get("Condition")
        if not condition:
            return None
        constraints: list[tuple[str, str, str]] = []
        for operator, conditions in condition.items():
            for key, value in conditions.items():
                constraints.append(
                    (operator, key, cls._canonical_json(value))
                )
        return tuple(sorted(set(constraints)))

    @staticmethod
    def _scope_covers(
        broader: tuple[tuple[str, str, str], ...] | None,
        narrower: tuple[tuple[str, str, str], ...] | None,
    ) -> bool:
        if broader is None:
            return True
        if narrower is None:
            return False
        return set(broader).issubset(narrower)

    def _effective_state(
        self, version: PolicyVersion
    ) -> dict[
        tuple[str, str],
        frozenset[tuple[tuple[str, str, str], ...]] | None,
    ]:
        allowed: dict[
            tuple[str, str],
            frozenset[tuple[tuple[str, str, str], ...]] | None,
        ] = {}
        denied: set[tuple[str, str]] = set()

        for statement in version.statements:
            pairs = self._expanded_statement_pairs(statement)
            if not pairs:
                continue

            if statement["Effect"] == "Deny":
                denied.update(pairs)
                continue

            condition = self._condition_scope(statement)
            for pair in pairs:
                if pair not in allowed:
                    allowed[pair] = (
                        None if condition is None else frozenset((condition,))
                    )
                elif allowed[pair] is None:
                    continue
                elif condition is None:
                    allowed[pair] = None
                else:
                    allowed[pair] = allowed[pair] | frozenset((condition,))

        for pair in denied:
            allowed.pop(pair, None)
        return allowed

    def effective(self, version: PolicyVersion) -> tuple[tuple[str, str], ...]:
        if not isinstance(version, PolicyVersion):
            raise _invalid("version must be a PolicyVersion")
        state = self._effective_state(version)
        return tuple(sorted(state))

    def diff(self, old: PolicyVersion, new: PolicyVersion) -> PrivilegeDiff:
        if not isinstance(old, PolicyVersion) or not isinstance(
            new, PolicyVersion
        ):
            raise _invalid("old and new must be PolicyVersion instances")

        key = (old.digest, new.digest)
        with self._lock:
            self._stats["diffs"] += 1
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                self._stats["cache_hits"] += 1
                hold_expanded = (
                    self._verdict_held_after_restore
                    and self._last_verdict == "expanded"
                    and cached.verdict == "mixed"
                )
                if not hold_expanded:
                    self._last_verdict = cached.verdict
                return replace(cached, cached=True)

            old_state = self._effective_state(old)
            new_state = self._effective_state(new)

            old_pairs = set(old_state)
            new_pairs = set(new_state)
            removed = old_pairs - new_pairs
            added = new_pairs - old_pairs

            for pair in old_pairs & new_pairs:
                old_condition = old_state[pair]
                new_condition = new_state[pair]
                if old_condition == new_condition:
                    continue
                if old_condition is None:
                    if new_condition is not None:
                        removed.add(pair)
                elif new_condition is None:
                    added.add(pair)
                else:
                    old_scopes = set(old_condition)
                    new_scopes = set(new_condition)
                    if not all(
                        any(
                            self._scope_covers(new_scope, old_scope)
                            for new_scope in new_scopes
                        )
                        for old_scope in old_scopes
                    ):
                        removed.add(pair)
                    if not all(
                        any(
                            self._scope_covers(old_scope, new_scope)
                            for old_scope in old_scopes
                        )
                        for new_scope in new_scopes
                    ):
                        added.add(pair)

            added_result = tuple(sorted(added))
            removed_result = tuple(sorted(removed))
            if added_result and removed_result:
                verdict = "mixed"
            elif added_result:
                verdict = "expanded"
            elif removed_result:
                verdict = "narrowed"
            else:
                verdict = "unchanged"

            result = PrivilegeDiff(
                added=added_result,
                removed=removed_result,
                verdict=verdict,
                old_digest=old.digest,
                new_digest=new.digest,
                cached=False,
            )
            if self.cache_size:
                self._cache[key] = result
                self._cache.move_to_end(key)
                while len(self._cache) > self.cache_size:
                    self._cache.popitem(last=False)
            self._last_verdict = verdict
            self._verdict_held_after_restore = False
            return result

    def verdict(self) -> str:
        with self._lock:
            return self._last_verdict

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def snapshot(self) -> dict:
        with self._lock:
            cache: dict[str, dict] = {}
            for result in self._cache.values():
                cache[
                    f"{result.old_digest}:{result.new_digest}"
                ] = {
                    "old_digest": result.old_digest,
                    "new_digest": result.new_digest,
                    "added": [list(pair) for pair in result.added],
                    "removed": [list(pair) for pair in result.removed],
                    "verdict": result.verdict,
                    "cached": False,
                }
            return copy.deepcopy(
                {
                    "version": _SNAPSHOT_VERSION,
                    "cache": cache,
                    "stats": dict(self._stats),
                }
            )

    @staticmethod
    def _snapshot_pairs(value: object) -> tuple[tuple[str, str], ...]:
        if not isinstance(value, (list, tuple)):
            raise _snapshot_invalid("cache pairs must be a list")
        pairs: list[tuple[str, str]] = []
        for pair in value:
            if (
                not isinstance(pair, (list, tuple))
                or len(pair) != 2
                or not all(isinstance(item, str) for item in pair)
            ):
                raise _snapshot_invalid("cache pair is malformed")
            pairs.append((pair[0], pair[1]))
        return tuple(sorted(set(pairs)))

    @staticmethod
    def _valid_digest(value: object) -> bool:
        return (
            isinstance(value, str)
            and len(value) == 64
            and all(char in "0123456789abcdef" for char in value)
        )

    def restore(self, state: dict) -> None:
        if not isinstance(state, dict):
            raise _snapshot_invalid("snapshot must be an object")
        if set(state) != {"version", "cache", "stats"}:
            raise _snapshot_invalid("snapshot has an invalid shape")
        if (
            type(state["version"]) is not int
            or state["version"] != _SNAPSHOT_VERSION
        ):
            raise _snapshot_invalid("unsupported snapshot version")
        if not isinstance(state["cache"], dict):
            raise _snapshot_invalid("cache must be an object")
        if not isinstance(state["stats"], dict):
            raise _snapshot_invalid("stats must be an object")

        required_stats = {"policies", "diffs", "cache_hits"}
        if set(state["stats"]) != required_stats:
            raise _snapshot_invalid("stats has an invalid shape")
        stats: dict[str, int] = {}
        for name in required_stats:
            value = state["stats"][name]
            if type(value) is not int or value < 0:
                raise _snapshot_invalid(f"invalid stats counter: {name}")
            stats[name] = value

        restored_cache: OrderedDict[
            tuple[str, str], PrivilegeDiff
        ] = OrderedDict()
        for cache_key, entry in state["cache"].items():
            if not isinstance(cache_key, str) or not isinstance(entry, dict):
                raise _snapshot_invalid("cache entry is malformed")
            if set(entry) != {
                "old_digest",
                "new_digest",
                "added",
                "removed",
                "verdict",
                "cached",
            }:
                raise _snapshot_invalid("cache entry has an invalid shape")
            old_digest = entry.get("old_digest")
            new_digest = entry.get("new_digest")
            if (
                not self._valid_digest(old_digest)
                or not self._valid_digest(new_digest)
                or cache_key != f"{old_digest}:{new_digest}"
            ):
                raise _snapshot_invalid("cache key does not match its entry")

            added = self._snapshot_pairs(entry.get("added"))
            removed = self._snapshot_pairs(entry.get("removed"))
            if added and removed:
                expected_verdict = "mixed"
            elif added:
                expected_verdict = "expanded"
            elif removed:
                expected_verdict = "narrowed"
            else:
                expected_verdict = "unchanged"
            verdict = entry.get("verdict")
            if verdict != expected_verdict:
                raise _snapshot_invalid("cache verdict is inconsistent")
            if type(entry["cached"]) is not bool:
                raise _snapshot_invalid("cache cached flag is invalid")

            result = PrivilegeDiff(
                added=added,
                removed=removed,
                verdict=verdict,
                old_digest=old_digest,
                new_digest=new_digest,
                cached=False,
            )
            restored_cache[(old_digest, new_digest)] = result

        if self.cache_size:
            while len(restored_cache) > self.cache_size:
                restored_cache.popitem(last=False)
        else:
            restored_cache.clear()

        with self._lock:
            self._cache = restored_cache
            self._stats = stats
            if restored_cache:
                if any(result.added for result in restored_cache.values()):
                    self._last_verdict = "expanded"
                else:
                    self._last_verdict = next(
                        reversed(restored_cache.values())
                    ).verdict
            else:
                self._last_verdict = "unchanged"
            self._verdict_held_after_restore = True

    def reset(self) -> None:
        with self._lock:
            self._cache.clear()
            self._expand_cache.clear()
            self._trie_cache.clear()
            self._stats = {"policies": 0, "diffs": 0, "cache_hits": 0}
            self._last_verdict = "unchanged"
            self._verdict_held_after_restore = False
