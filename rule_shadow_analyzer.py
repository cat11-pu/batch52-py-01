"""Firewall rule shadowing analysis over an ordered rule set."""

from __future__ import annotations

import ipaddress
import threading
from collections import deque
from dataclasses import dataclass


class ShadowError(ValueError):
    """Raised when a rule-set operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Rule:
    """One ordered protection rule."""

    rule_id: str
    action: str
    cidr: str
    port_lo: int
    port_hi: int
    methods: tuple[str, ...]
    path_prefix: str = ""
    path_pattern: str = ""
    negate: bool = False


@dataclass(frozen=True)
class ShadowFinding:
    """A rule proven unreachable and the earlier rule that covers it."""

    rule_id: str
    shadowed_by: str


_ACTIONS = frozenset({"allow", "deny"})
_PORT_MIN = 1
_PORT_MAX = 65535
_SNAPSHOT_VERSION = 1
_SNAPSHOT_KEYS = frozenset({"version", "rules", "findings", "stats"})
_STATS_KEYS = ("rules", "runs", "comparisons", "incomplete_runs")
_GLOB_STATE_LIMIT = 20000


class RuleShadowAnalyzer:
    """Decide whether an earlier rule fully covers a later one."""

    def __init__(self, *, max_rules: int = 512,
                 max_comparisons: int = 20000) -> None:
        self.max_rules = max_rules
        self.max_comparisons = max_comparisons
        self._lock = threading.RLock()
        self._rules: list[Rule] = []
        self._findings: tuple[ShadowFinding, ...] = ()
        self._runs = 0
        self._comparisons = 0
        self._incomplete_runs = 0

    @staticmethod
    def _parse_network(cidr: object):
        if not isinstance(cidr, str):
            return None
        try:
            return ipaddress.ip_network(cidr, strict=False)
        except ValueError:
            return None

    @staticmethod
    def _invalid(field: str, value: object) -> ShadowError:
        return ShadowError("SHADOW_RULE_INVALID",
                           {"field": field, "value": value})

    @classmethod
    def _normalize_rule(cls, rule: Rule) -> Rule:
        if not isinstance(rule, Rule):
            raise cls._invalid("rule", rule)
        if not isinstance(rule.rule_id, str) or not rule.rule_id.strip():
            raise cls._invalid("rule_id", rule.rule_id)
        if not isinstance(rule.action, str) or rule.action not in _ACTIONS:
            raise cls._invalid("action", rule.action)
        if cls._parse_network(rule.cidr) is None:
            raise cls._invalid("cidr", rule.cidr)
        ports_ok = (
            isinstance(rule.port_lo, int)
            and isinstance(rule.port_hi, int)
            and not isinstance(rule.port_lo, bool)
            and not isinstance(rule.port_hi, bool)
            and _PORT_MIN <= rule.port_lo <= rule.port_hi <= _PORT_MAX
        )
        if not ports_ok:
            raise cls._invalid("ports", (rule.port_lo, rule.port_hi))

        methods = rule.methods
        if not isinstance(methods, (tuple, list, set, frozenset)) or not methods:
            raise cls._invalid("methods", methods)
        if any(not isinstance(method, str) or not method for method in methods):
            raise cls._invalid("methods", methods)
        if isinstance(methods, (set, frozenset)):
            normalized_methods = tuple(sorted(methods))
        else:
            normalized_methods = tuple(methods)

        if not isinstance(rule.path_prefix, str):
            raise cls._invalid("path_prefix", rule.path_prefix)
        if not isinstance(rule.path_pattern, str):
            raise cls._invalid("path_pattern", rule.path_pattern)
        if not isinstance(rule.negate, bool):
            raise cls._invalid("negate", rule.negate)

        return Rule(
            rule_id=rule.rule_id,
            action=rule.action,
            cidr=rule.cidr,
            port_lo=rule.port_lo,
            port_hi=rule.port_hi,
            methods=normalized_methods,
            path_prefix=rule.path_prefix,
            path_pattern=rule.path_pattern,
            negate=rule.negate,
        )

    def add_rule(self, rule: Rule) -> int:
        with self._lock:
            normalized = self._normalize_rule(rule)
            if len(self._rules) >= self.max_rules:
                raise ShadowError("SHADOW_CAPACITY_EXCEEDED",
                                  {"max_rules": self.max_rules})
            self._rules.append(normalized)
            self._findings = ()
            return len(self._rules) - 1

    def rules(self) -> tuple[Rule, ...]:
        with self._lock:
            return tuple(self._rules)

    def remove_rule(self, rule_id: str) -> bool:
        with self._lock:
            for index, rule in enumerate(self._rules):
                if rule.rule_id == rule_id:
                    del self._rules[index]
                    self._findings = ()
                    return True
            return False

    @staticmethod
    def _methods_cover(a: Rule, b: Rule) -> bool:
        a_methods = set(a.methods)
        b_methods = set(b.methods)
        if "*" in a_methods:
            return True
        if "*" in b_methods:
            return False
        return b_methods <= a_methods

    @staticmethod
    def _glob_tokens(pattern: str) -> tuple[tuple[str, str | None], ...]:
        tokens: list[tuple[str, str | None]] = []
        for char in pattern:
            if char == "*":
                if not tokens or tokens[-1][0] != "star":
                    tokens.append(("star", None))
            elif char == "?":
                tokens.append(("any", None))
            else:
                tokens.append(("literal", char))
        return tuple(tokens)

    @staticmethod
    def _glob_closure(tokens: tuple[tuple[str, str | None], ...],
                      states: set[int]) -> frozenset[int]:
        result = set(states)
        pending = list(states)
        while pending:
            state = pending.pop()
            if state < len(tokens) and tokens[state][0] == "star":
                following = state + 1
                if following not in result:
                    result.add(following)
                    pending.append(following)
        return frozenset(result)

    @classmethod
    def _glob_step(cls, tokens: tuple[tuple[str, str | None], ...],
                   states: frozenset[int],
                   symbol: str | None) -> frozenset[int]:
        following: set[int] = set()
        for state in states:
            if state >= len(tokens):
                continue
            kind, value = tokens[state]
            if kind == "star":
                following.add(state)
            elif kind == "any":
                following.add(state + 1)
            elif value == symbol:
                following.add(state + 1)
        return cls._glob_closure(tokens, following)

    @classmethod
    def _glob_covers(cls, outer: str, inner: str) -> bool:
        """Return whether the glob language of *inner* is inside *outer*."""
        outer_tokens = cls._glob_tokens(outer)
        inner_tokens = cls._glob_tokens(inner)
        literals = {
            value
            for tokens in (outer_tokens, inner_tokens)
            for kind, value in tokens
            if kind == "literal"
        }
        alphabet: list[str | None] = list(literals) + [None]

        start = (
            cls._glob_closure(outer_tokens, {0}),
            cls._glob_closure(inner_tokens, {0}),
        )
        pending = deque([start])
        seen = {start}
        while pending:
            outer_states, inner_states = pending.popleft()
            if (len(inner_tokens) in inner_states
                    and len(outer_tokens) not in outer_states):
                return False
            for symbol in alphabet:
                next_inner = cls._glob_step(inner_tokens, inner_states, symbol)
                if not next_inner:
                    continue
                next_outer = cls._glob_step(outer_tokens, outer_states, symbol)
                next_pair = (next_outer, next_inner)
                if next_pair not in seen:
                    if len(seen) >= _GLOB_STATE_LIMIT:
                        return False
                    seen.add(next_pair)
                    pending.append(next_pair)
        return True

    @classmethod
    def _path_covers(cls, a: Rule, b: Rule) -> bool:
        a_unrestricted = a.path_pattern in ("", "*")
        b_unrestricted = b.path_pattern in ("", "*")

        if not a.path_prefix and a_unrestricted:
            return True
        if a.path_prefix != b.path_prefix:
            return False
        if a_unrestricted:
            return True
        if b_unrestricted:
            return False
        return cls._glob_covers(a.path_pattern, b.path_pattern)

    @classmethod
    def _positive_covers(cls, a: Rule, b: Rule) -> bool:
        """True when every packet matched by b is also matched by a."""
        a_net = cls._parse_network(a.cidr)
        b_net = cls._parse_network(b.cidr)
        if a_net is None or b_net is None or a_net.version != b_net.version:
            return False
        if not b_net.subnet_of(a_net):
            return False
        if not (a.port_lo <= b.port_lo and b.port_hi <= a.port_hi):
            return False
        if not cls._methods_cover(a, b):
            return False
        return cls._path_covers(a, b)

    @classmethod
    def _positive_disjoint(cls, a: Rule, b: Rule) -> bool:
        """Prove that two positive conjunctions cannot match the same item."""
        a_net = cls._parse_network(a.cidr)
        b_net = cls._parse_network(b.cidr)
        if a_net is None or b_net is None:
            return False
        if a_net.version != b_net.version or not a_net.overlaps(b_net):
            return True
        if a.port_hi < b.port_lo or b.port_hi < a.port_lo:
            return True

        a_methods = set(a.methods)
        b_methods = set(b.methods)
        if "*" not in a_methods and "*" not in b_methods:
            if a_methods.isdisjoint(b_methods):
                return True
        return False

    def _subsumes_normalized(self, a: Rule, b: Rule) -> bool:
        if a.negate and b.negate:
            return self._positive_covers(b, a)
        if a.negate:
            return self._positive_disjoint(a, b)
        if b.negate:
            return False
        return self._positive_covers(a, b)

    def subsumes(self, a: Rule, b: Rule) -> bool:
        return self._subsumes_normalized(
            self._normalize_rule(a), self._normalize_rule(b))

    def analyze(self) -> dict:
        with self._lock:
            rules = list(self._rules)
            count = len(rules)
            total_pairs = count * (count - 1) // 2
            comparisons = 0
            findings: list[ShadowFinding] = []
            complete = True

            for later in range(count):
                shadow_source: str | None = None
                for earlier in range(later):
                    if comparisons >= self.max_comparisons:
                        complete = False
                        break
                    comparisons += 1
                    if self._subsumes_normalized(rules[earlier],
                                                  rules[later]):
                        shadow_source = rules[earlier].rule_id
                        break
                if not complete:
                    break
                if shadow_source is not None:
                    findings.append(ShadowFinding(
                        rules[later].rule_id, shadow_source))

            self._findings = tuple(findings)
            self._runs += 1
            self._comparisons += comparisons
            if not complete:
                self._incomplete_runs += 1
            return {
                "complete": complete,
                "comparisons": comparisons,
                "total_pairs": total_pairs,
                "findings": self._findings,
            }

    def shadowed(self) -> tuple[ShadowFinding, ...]:
        with self._lock:
            return self._findings

    def shadowed_by(self, rule_id: str) -> str | None:
        with self._lock:
            for finding in self._findings:
                if finding.rule_id == rule_id:
                    return finding.shadowed_by
            return None

    def stats(self) -> dict:
        with self._lock:
            return {
                "rules": len(self._rules),
                "runs": self._runs,
                "comparisons": self._comparisons,
                "incomplete_runs": self._incomplete_runs,
            }

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": _SNAPSHOT_VERSION,
                "rules": [
                    {
                        "rule_id": rule.rule_id,
                        "action": rule.action,
                        "cidr": rule.cidr,
                        "port_lo": rule.port_lo,
                        "port_hi": rule.port_hi,
                        "methods": list(rule.methods),
                        "path_prefix": rule.path_prefix,
                        "path_pattern": rule.path_pattern,
                        "negate": rule.negate,
                    }
                    for rule in self._rules
                ],
                "findings": [
                    {
                        "rule_id": finding.rule_id,
                        "shadowed_by": finding.shadowed_by,
                    }
                    for finding in self._findings
                ],
                "stats": {
                    "rules": len(self._rules),
                    "runs": self._runs,
                    "comparisons": self._comparisons,
                    "incomplete_runs": self._incomplete_runs,
                },
            }

    @staticmethod
    def _snapshot_invalid(section: str, entry: object = None) -> ShadowError:
        detail = {"section": section}
        if entry is not None:
            detail["entry"] = entry
        return ShadowError("SHADOW_SNAPSHOT_INVALID", detail)

    @classmethod
    def _decode_rule(cls, entry: object) -> Rule:
        if not isinstance(entry, dict):
            raise cls._snapshot_invalid("rules", entry)

        methods = entry.get("methods")
        if not isinstance(methods, (list, tuple)):
            raise cls._snapshot_invalid("rules", entry)
        negate = entry.get("negate", False)
        if not isinstance(negate, bool):
            raise cls._snapshot_invalid("rules", entry)
        try:
            candidate = Rule(
                rule_id=entry.get("rule_id"),
                action=entry.get("action"),
                cidr=entry.get("cidr"),
                port_lo=entry.get("port_lo"),
                port_hi=entry.get("port_hi"),
                methods=tuple(methods),
                path_prefix=entry.get("path_prefix", ""),
                path_pattern=entry.get("path_pattern", ""),
                negate=negate,
            )
            return cls._normalize_rule(candidate)
        except ShadowError as exc:
            raise cls._snapshot_invalid("rules", entry) from exc
        except (TypeError, AttributeError) as exc:
            raise cls._snapshot_invalid("rules", entry) from exc

    @classmethod
    def _decode_finding(cls, entry: object) -> ShadowFinding:
        if not isinstance(entry, dict):
            raise cls._snapshot_invalid("findings", entry)
        rule_id = entry.get("rule_id")
        shadowed_by = entry.get("shadowed_by")
        if (not isinstance(rule_id, str) or not rule_id
                or not isinstance(shadowed_by, str) or not shadowed_by):
            raise cls._snapshot_invalid("findings", entry)
        return ShadowFinding(rule_id, shadowed_by)

    @classmethod
    def _decode_stats(cls, raw: object, rule_count: int) -> tuple[int, int, int]:
        if not isinstance(raw, dict) or set(raw) != set(_STATS_KEYS):
            raise cls._snapshot_invalid("stats")
        values: list[int] = []
        for key in _STATS_KEYS:
            value = raw[key]
            if (not isinstance(value, int) or isinstance(value, bool)
                    or value < 0):
                raise cls._snapshot_invalid("stats")
            values.append(value)
        rules, runs, comparisons, incomplete_runs = values
        if rules != rule_count:
            raise cls._snapshot_invalid("stats")
        return runs, comparisons, incomplete_runs

    def restore(self, state: dict) -> None:
        with self._lock:
            if not isinstance(state, dict) or set(state) != _SNAPSHOT_KEYS:
                raise self._snapshot_invalid("keys")
            version = state["version"]
            if (not isinstance(version, int) or isinstance(version, bool)
                    or version != _SNAPSHOT_VERSION):
                raise self._snapshot_invalid("version", version)

            raw_rules = state["rules"]
            raw_findings = state["findings"]
            if not isinstance(raw_rules, (list, tuple)):
                raise self._snapshot_invalid("rules")
            if not isinstance(raw_findings, (list, tuple)):
                raise self._snapshot_invalid("findings")

            rules = [self._decode_rule(entry) for entry in raw_rules]
            if len(rules) > self.max_rules:
                raise ShadowError("SHADOW_CAPACITY_EXCEEDED",
                                  {"max_rules": self.max_rules})
            findings = tuple(self._decode_finding(entry)
                             for entry in raw_findings)
            runs, comparisons, incomplete_runs = self._decode_stats(
                state["stats"], len(rules))

            self._rules = rules
            self._findings = findings
            self._runs = runs
            self._comparisons = comparisons
            self._incomplete_runs = incomplete_runs
