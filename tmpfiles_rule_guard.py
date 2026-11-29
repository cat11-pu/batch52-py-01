"""Temporary file rule guard: rule parsing, path normalization, age cleanup and reports."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, replace

SNAPSHOT_VERSION = 1
RULE_TYPES = ("d", "D", "f", "e", "x", "X", "r", "R", "z")
AGE_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}

_AGE_RE = re.compile(r"^[0-9]+([smhdw])?$")
_MODE_RE = re.compile(r"^[0-7]{3,4}$")
_UNSIGNED_RE = re.compile(r"^[0-9]+$")


class TmpfilesError(ValueError):
    """Raised when a rule or a tree operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Rule:
    type: str
    path: str
    mode: int | None
    owner: int | None
    group: int | None
    age_seconds: int | None


@dataclass(frozen=True)
class TreeNode:
    path: str
    kind: str
    owner: int
    mode: int
    age_seconds: int
    mount_id: int
    size: int


@dataclass(frozen=True)
class Change:
    path: str
    action: str


def _parent_path(path: str) -> str | None:
    if path == "/":
        return None
    parent = path.rsplit("/", 1)[0]
    return parent or "/"


def _is_at_or_below(path: str, ancestor: str) -> bool:
    if ancestor == "/":
        return path.startswith("/")
    return path == ancestor or path.startswith(ancestor + "/")


def _is_plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class _Transaction:
    """A mutable working copy of the tree and counters for one rule set."""

    def __init__(
        self,
        nodes: dict[str, TreeNode],
        counters: dict[str, int],
        max_nodes: int,
        exclusions: tuple[str, ...],
    ) -> None:
        self.nodes = nodes
        self.counters = counters
        self.max_nodes = max_nodes
        self.exclusions = exclusions
        self.changes: list[Change] = []

    def record(self, path: str, action: str) -> None:
        self.changes.append(Change(path, action))
        if action.startswith("created_"):
            self.counters["created"] += 1
        elif action == "removed":
            self.counters["removed"] += 1
        elif action == "adjusted":
            self.counters["adjusted"] += 1
        elif action.startswith("skipped_"):
            self.counters["skipped"] += 1

    def children(self, path: str) -> list[str]:
        prefix = "/" if path == "/" else path + "/"
        result = []
        for candidate in self.nodes:
            if candidate == path or not candidate.startswith(prefix):
                continue
            remainder = candidate[len(prefix):]
            if remainder and "/" not in remainder:
                result.append(candidate)
        result.sort()
        return result

    def _excluded(self, path: str) -> bool:
        return any(_is_at_or_below(path, item) for item in self.exclusions)

    def _ensure_chain(
        self,
        path: str,
        *,
        kind: str,
        owner: int,
        mode: int,
        age_seconds: int,
        mount_id: int,
        size: int,
    ) -> TreeNode:
        missing: list[str] = []
        current = ""
        for segment in path.strip("/").split("/"):
            current += "/" + segment
            existing = self.nodes.get(current)
            if existing is None:
                missing.append(current)
            elif existing.kind != "dir":
                raise TmpfilesError(
                    "TMPFILES_TYPE_CONFLICT",
                    {"path": current, "expected": "dir", "actual": existing.kind},
                )

        if len(self.nodes) + len(missing) > self.max_nodes:
            raise TmpfilesError(
                "TMPFILES_CAPACITY_EXCEEDED",
                {"limit": self.max_nodes, "needed": len(self.nodes) + len(missing)},
            )

        for candidate in missing:
            is_target = candidate == path
            node = TreeNode(
                path=candidate,
                kind=kind if is_target else "dir",
                owner=owner if is_target else 0,
                mode=mode if is_target else 0o755,
                age_seconds=age_seconds if is_target else 0,
                mount_id=mount_id if is_target else 0,
                size=size if is_target else 0,
            )
            self.nodes[candidate] = node
            self.record(candidate, f"created_{node.kind}")

        return self.nodes[path]

    def _adjust(
        self,
        path: str,
        owner: int | None,
        mode: int | None,
        *,
        size: int | None = None,
    ) -> None:
        node = self.nodes[path]
        changed = False

        new_owner = node.owner
        if owner is not None and owner != new_owner:
            new_owner = owner
            changed = True

        new_mode = node.mode
        if mode is not None and mode != new_mode:
            new_mode = mode
            changed = True

        new_size = node.size
        if size is not None and size != new_size:
            new_size = size
            changed = True

        if changed:
            self.nodes[path] = replace(
                node, owner=new_owner, mode=new_mode, size=new_size
            )
            self.record(path, "adjusted")

    def _remove(self, path: str) -> None:
        if path in self.nodes:
            del self.nodes[path]
            self.record(path, "removed")

    def _remove_walk(self, start: str, *, include_self: bool) -> None:
        stack: list[tuple[str, bool]] = []
        if include_self:
            stack.append((start, False))
        else:
            for child in reversed(self.children(start)):
                stack.append((child, False))

        while stack:
            path, leaving = stack.pop()
            node = self.nodes.get(path)
            if node is None:
                continue

            if not leaving:
                if self._excluded(path):
                    self.record(path, "skipped_excluded")
                    continue
                stack.append((path, True))
                for child in reversed(self.children(path)):
                    stack.append((child, False))
                continue

            # A directory whose excluded child remains must stay in place.
            if node.kind == "dir" and self.children(path):
                continue
            self._remove(path)

    def _cleanup_direct(self, path: str, threshold: int, root_mount: int) -> None:
        for child_path in self.children(path):
            child = self.nodes.get(child_path)
            if child is None:
                continue
            if self._excluded(child_path):
                self.record(child_path, "skipped_excluded")
                continue
            if child.mount_id != root_mount:
                self.record(child_path, "skipped_mount")
                continue

            if child.kind == "file":
                if child.age_seconds > threshold:
                    self._remove(child_path)
            elif not self.children(child_path) and child.age_seconds > threshold:
                self._remove(child_path)

    def _cleanup_recursive(self, path: str, threshold: int, root_mount: int) -> None:
        stack: list[tuple[str, bool]] = [
            (child, False) for child in reversed(self.children(path))
        ]
        while stack:
            current, leaving = stack.pop()
            node = self.nodes.get(current)
            if node is None:
                continue

            if leaving:
                if node.kind == "file":
                    if node.age_seconds > threshold:
                        self._remove(current)
                elif not self.children(current) and node.age_seconds > threshold:
                    self._remove(current)
                continue

            if self._excluded(current):
                self.record(current, "skipped_excluded")
                continue
            if node.mount_id != root_mount:
                self.record(current, "skipped_mount")
                continue

            stack.append((current, True))
            for child in reversed(self.children(current)):
                stack.append((child, False))

    def _adjust_recursive(
        self, path: str, owner: int | None, mode: int | None
    ) -> None:
        self._adjust(path, owner, mode)
        stack = list(reversed(self.children(path)))
        while stack:
            current = stack.pop()
            if self._excluded(current):
                self.record(current, "skipped_excluded")
                continue
            self._adjust(current, owner, mode)
            stack.extend(reversed(self.children(current)))

    def run(self, rules: list[Rule]) -> tuple[Change, ...]:
        for rule in rules:
            self._apply_rule(rule)
        return tuple(self.changes)

    def _apply_rule(self, rule: Rule) -> None:
        rule_type = rule.type
        path = rule.path

        if rule_type in ("d", "D", "f"):
            if self._excluded(path):
                self.record(path, "skipped_excluded")
                return
        else:
            if path not in self.nodes:
                return
            if self._excluded(path):
                self.record(path, "skipped_excluded")
                return

        if rule_type == "d":
            self._apply_directory(rule, clear=False)
        elif rule_type == "D":
            self._apply_directory(rule, clear=True)
        elif rule_type == "f":
            self._apply_file(rule)
        elif rule_type == "e":
            self._adjust(path, rule.owner, rule.mode)
        elif rule_type == "x":
            self._apply_cleanup(rule, recursive=False)
        elif rule_type == "X":
            self._apply_cleanup(rule, recursive=True)
        elif rule_type == "r":
            node = self.nodes[path]
            if node.kind == "dir" and self.children(path):
                raise TmpfilesError("TMPFILES_NOT_EMPTY", {"path": path})
            self._remove(path)
        elif rule_type == "R":
            self._remove_walk(path, include_self=True)
        elif rule_type == "z":
            self._adjust_recursive(path, rule.owner, rule.mode)

    def _apply_directory(self, rule: Rule, *, clear: bool) -> None:
        path = rule.path
        node = self.nodes.get(path)
        if node is None:
            self._ensure_chain(
                path,
                kind="dir",
                owner=rule.owner if rule.owner is not None else 0,
                mode=rule.mode if rule.mode is not None else 0o755,
                age_seconds=0,
                mount_id=0,
                size=0,
            )
            return

        if node.kind != "dir":
            raise TmpfilesError(
                "TMPFILES_TYPE_CONFLICT",
                {"path": path, "expected": "dir", "actual": node.kind},
            )

        if clear:
            self._remove_walk(path, include_self=False)
        self._adjust(path, rule.owner, rule.mode)

    def _apply_file(self, rule: Rule) -> None:
        path = rule.path
        node = self.nodes.get(path)
        if node is None:
            self._ensure_chain(
                path,
                kind="file",
                owner=rule.owner if rule.owner is not None else 0,
                mode=rule.mode if rule.mode is not None else 0o644,
                age_seconds=0,
                mount_id=0,
                size=0,
            )
            return

        if node.kind != "file":
            raise TmpfilesError(
                "TMPFILES_TYPE_CONFLICT",
                {"path": path, "expected": "file", "actual": node.kind},
            )
        self._adjust(path, rule.owner, rule.mode, size=0)

    def _apply_cleanup(self, rule: Rule, *, recursive: bool) -> None:
        assert rule.age_seconds is not None
        node = self.nodes[rule.path]
        if node.kind != "dir":
            raise TmpfilesError(
                "TMPFILES_TYPE_CONFLICT",
                {"path": rule.path, "expected": "dir", "actual": node.kind},
            )

        if recursive:
            self._cleanup_recursive(rule.path, rule.age_seconds, node.mount_id)
        else:
            self._cleanup_direct(rule.path, rule.age_seconds, node.mount_id)


class TmpfilesRuleGuard:
    """Own the temporary file tree and the ordered execution of maintenance rules."""

    def __init__(self, *, max_nodes: int = 1000) -> None:
        self.max_nodes = max_nodes
        self._lock = threading.RLock()
        self._nodes: dict[str, TreeNode] = {
            "/": TreeNode("/", "dir", 0, 0o755, 0, 0, 0)
        }
        self._counters = {
            "runs": 0,
            "removed": 0,
            "created": 0,
            "adjusted": 0,
            "skipped": 0,
            "restores": 0,
        }

    def add_node(
        self,
        path: str,
        *,
        kind: str = "file",
        owner: int = 0,
        mode: int | None = None,
        age_seconds: int = 0,
        mount_id: int = 0,
        size: int = 0,
    ) -> TreeNode:
        with self._lock:
            path = self.normalize_path(path)
            if kind not in ("dir", "file"):
                raise TmpfilesError("TMPFILES_NODE_INVALID", {"kind": kind})
            if not _is_plain_int(owner) or owner < 0:
                raise TmpfilesError("TMPFILES_NODE_INVALID", {"owner": owner})
            if mode is None:
                mode = 0o755 if kind == "dir" else 0o644
            if not _is_plain_int(mode) or not 0 <= mode <= 0o7777:
                raise TmpfilesError("TMPFILES_NODE_INVALID", {"mode": mode})
            if not _is_plain_int(age_seconds) or age_seconds < 0:
                raise TmpfilesError(
                    "TMPFILES_NODE_INVALID", {"age_seconds": age_seconds}
                )
            if not _is_plain_int(mount_id) or mount_id < 0:
                raise TmpfilesError("TMPFILES_NODE_INVALID", {"mount_id": mount_id})
            if not _is_plain_int(size) or size < 0:
                raise TmpfilesError("TMPFILES_NODE_INVALID", {"size": size})
            if path in self._nodes:
                raise TmpfilesError("TMPFILES_NODE_EXISTS", {"path": path})

            missing: list[str] = []
            current = ""
            for segment in path.strip("/").split("/"):
                current += "/" + segment
                existing = self._nodes.get(current)
                if existing is None:
                    missing.append(current)
                elif existing.kind != "dir":
                    raise TmpfilesError(
                        "TMPFILES_TYPE_CONFLICT",
                        {
                            "path": current,
                            "expected": "dir",
                            "actual": existing.kind,
                        },
                    )

            if len(self._nodes) + len(missing) > self.max_nodes:
                raise TmpfilesError(
                    "TMPFILES_CAPACITY_EXCEEDED",
                    {"limit": self.max_nodes, "needed": len(self._nodes) + len(missing)},
                )

            for candidate in missing:
                is_target = candidate == path
                self._nodes[candidate] = TreeNode(
                    path=candidate,
                    kind=kind if is_target else "dir",
                    owner=owner if is_target else 0,
                    mode=mode if is_target else 0o755,
                    age_seconds=age_seconds if is_target else 0,
                    mount_id=mount_id if is_target else 0,
                    size=size if is_target else 0,
                )
            return self._nodes[path]

    def node(self, path: str) -> TreeNode:
        with self._lock:
            path = self.normalize_path(path)
            try:
                return self._nodes[path]
            except KeyError:
                raise TmpfilesError("TMPFILES_UNKNOWN_NODE", {"path": path}) from None

    def paths(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._nodes))

    def parse_rule(self, line: str) -> Rule:
        with self._lock:
            if not isinstance(line, str):
                raise TmpfilesError("TMPFILES_RULE_INVALID", {"line": line})
            fields = line.split()
            if len(fields) == 2 and fields[0] in ("r", "R"):
                fields.extend(["-", "-", "-", "-"])
            if len(fields) != 6:
                raise TmpfilesError(
                    "TMPFILES_RULE_INVALID",
                    {"reason": "field_count", "line": line},
                )

            rule_type, raw_path, raw_mode, raw_owner, raw_group, raw_age = fields
            if rule_type not in RULE_TYPES:
                raise TmpfilesError(
                    "TMPFILES_RULE_INVALID",
                    {"reason": "type", "value": rule_type},
                )

            path = self.normalize_path(raw_path)

            if raw_mode == "-":
                mode = None
            else:
                if not _MODE_RE.fullmatch(raw_mode):
                    raise TmpfilesError(
                        "TMPFILES_RULE_INVALID",
                        {"reason": "mode", "value": raw_mode},
                    )
                mode = int(raw_mode, 8)

            owner = self._parse_optional_unsigned(raw_owner, "owner")
            group = self._parse_optional_unsigned(raw_group, "group")

            if raw_age == "-":
                age_seconds = None
            else:
                try:
                    age_seconds = self.parse_age(raw_age)
                except TmpfilesError:
                    raise TmpfilesError(
                        "TMPFILES_RULE_INVALID",
                        {"reason": "age", "value": raw_age},
                    ) from None

            if rule_type in ("x", "X") and age_seconds is None:
                raise TmpfilesError(
                    "TMPFILES_RULE_INVALID",
                    {"reason": "missing_age", "type": rule_type},
                )

            return Rule(rule_type, path, mode, owner, group, age_seconds)

    def _parse_optional_unsigned(self, token: str, field: str) -> int | None:
        if token == "-":
            return None
        if not _UNSIGNED_RE.fullmatch(token):
            raise TmpfilesError(
                "TMPFILES_RULE_INVALID",
                {"reason": field, "value": token},
            )
        return int(token, 10)

    def parse_age(self, token: str) -> int:
        with self._lock:
            if not isinstance(token, str):
                raise TmpfilesError(
                    "TMPFILES_RULE_INVALID", {"reason": "age", "value": token}
                )
            match = _AGE_RE.fullmatch(token)
            if match is None:
                raise TmpfilesError(
                    "TMPFILES_RULE_INVALID", {"reason": "age", "value": token}
                )
            number_text = token[:-1] if token[-1:] in AGE_UNITS else token
            number = int(number_text, 10)
            unit = token[-1:] if token[-1:] in AGE_UNITS else "s"
            return number * AGE_UNITS[unit]

    def normalize_path(self, path: str) -> str:
        with self._lock:
            if not isinstance(path, str) or not path.startswith("/"):
                raise TmpfilesError("TMPFILES_PATH_INVALID", {"path": path})

            stack: list[str] = []
            for segment in path.split("/"):
                if segment in ("", "."):
                    continue
                if segment == "..":
                    if stack:
                        stack.pop()
                    continue
                stack.append(segment)
            return "/" + "/".join(stack)

    def _normalize_exclusion(self, exclusion: object) -> str:
        if not isinstance(exclusion, str):
            raise TmpfilesError("TMPFILES_PATH_INVALID", {"path": exclusion})
        normalized = self.normalize_path(exclusion)
        while normalized.endswith("/*"):
            normalized = normalized[:-2] or "/"
        return normalized

    def _normalize_exclusions(self, exclusions) -> tuple[str, ...]:
        return tuple(self._normalize_exclusion(item) for item in exclusions)

    def is_excluded(self, path: str, exclusions) -> bool:
        with self._lock:
            normalized_path = self.normalize_path(path)
            normalized_exclusions = self._normalize_exclusions(exclusions)
            return any(
                _is_at_or_below(normalized_path, item)
                for item in normalized_exclusions
            )

    def _prepare_rules(self, rules) -> list[Rule]:
        by_path: dict[str, Rule] = {}
        for raw_rule in rules:
            if isinstance(raw_rule, str):
                rule = self.parse_rule(raw_rule)
            elif isinstance(raw_rule, Rule):
                rule = raw_rule
            else:
                raise TmpfilesError(
                    "TMPFILES_RULE_INVALID", {"rule": raw_rule}
                )

            if rule.type not in RULE_TYPES:
                raise TmpfilesError(
                    "TMPFILES_RULE_INVALID",
                    {"reason": "type", "value": rule.type},
                )
            if rule.mode is not None and (
                not _is_plain_int(rule.mode) or not 0 <= rule.mode <= 0o7777
            ):
                raise TmpfilesError(
                    "TMPFILES_RULE_INVALID",
                    {"reason": "mode", "value": rule.mode},
                )
            for field_name, value in (
                ("owner", rule.owner),
                ("group", rule.group),
                ("age_seconds", rule.age_seconds),
            ):
                if value is not None and (
                    not _is_plain_int(value) or value < 0
                ):
                    raise TmpfilesError(
                        "TMPFILES_RULE_INVALID",
                        {"reason": field_name, "value": value},
                    )
            if rule.type in ("x", "X") and rule.age_seconds is None:
                raise TmpfilesError(
                    "TMPFILES_RULE_INVALID",
                    {"reason": "missing_age", "type": rule.type},
                )

            path = self.normalize_path(rule.path)
            by_path[path] = replace(rule, path=path)

        return [by_path[path] for path in sorted(by_path)]

    def _run_transaction(self, rules, exclusions, *, nodes, counters):
        prepared = self._prepare_rules(rules)
        normalized_exclusions = self._normalize_exclusions(exclusions)
        transaction = _Transaction(
            nodes, counters, self.max_nodes, normalized_exclusions
        )
        return transaction.run(prepared)

    def plan(self, rules, *, exclusions=()) -> tuple[Change, ...]:
        with self._lock:
            return self._run_transaction(
                rules,
                exclusions,
                nodes=dict(self._nodes),
                counters=dict(self._counters),
            )

    def apply(self, rules, *, exclusions=()) -> tuple[Change, ...]:
        with self._lock:
            nodes = dict(self._nodes)
            counters = dict(self._counters)
            result = self._run_transaction(
                rules, exclusions, nodes=nodes, counters=counters
            )
            counters["runs"] += 1
            self._nodes = nodes
            self._counters = counters
            return result

    def snapshot(self) -> dict:
        with self._lock:
            nodes = [
                {
                    "path": node.path,
                    "kind": node.kind,
                    "owner": node.owner,
                    "mode": node.mode,
                    "age_seconds": node.age_seconds,
                    "mount_id": node.mount_id,
                    "size": node.size,
                }
                for node in (self._nodes[path] for path in sorted(self._nodes))
            ]
            return {
                "version": SNAPSHOT_VERSION,
                "nodes": nodes,
                "stats": self.stats(),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            if not isinstance(state, dict):
                raise TmpfilesError("TMPFILES_SNAPSHOT_INVALID", {"state": state})
            if set(state) != {"version", "nodes", "stats"}:
                raise TmpfilesError(
                    "TMPFILES_SNAPSHOT_INVALID", {"reason": "shape"}
                )
            if (
                not _is_plain_int(state["version"])
                or state["version"] != SNAPSHOT_VERSION
            ):
                raise TmpfilesError(
                    "TMPFILES_SNAPSHOT_INVALID", {"reason": "version"}
                )

            raw_nodes = state["nodes"]
            if not isinstance(raw_nodes, list):
                raise TmpfilesError(
                    "TMPFILES_SNAPSHOT_INVALID", {"reason": "nodes"}
                )

            node_keys = {
                "path",
                "kind",
                "owner",
                "mode",
                "age_seconds",
                "mount_id",
                "size",
            }
            restored_nodes: dict[str, TreeNode] = {}
            for raw_node in raw_nodes:
                if not isinstance(raw_node, dict) or set(raw_node) != node_keys:
                    raise TmpfilesError(
                        "TMPFILES_SNAPSHOT_INVALID", {"reason": "node_shape"}
                    )

                path = raw_node["path"]
                try:
                    normalized = self.normalize_path(path)
                except TmpfilesError:
                    raise TmpfilesError(
                        "TMPFILES_SNAPSHOT_INVALID",
                        {"reason": "node_path", "path": path},
                    ) from None
                if normalized != path:
                    raise TmpfilesError(
                        "TMPFILES_SNAPSHOT_INVALID",
                        {"reason": "node_path", "path": path},
                    )
                if path in restored_nodes:
                    raise TmpfilesError(
                        "TMPFILES_SNAPSHOT_INVALID",
                        {"reason": "duplicate_path", "path": path},
                    )
                if raw_node["kind"] not in ("dir", "file"):
                    raise TmpfilesError(
                        "TMPFILES_SNAPSHOT_INVALID",
                        {"reason": "node_kind", "path": path},
                    )
                for field in ("owner", "mode", "age_seconds", "mount_id", "size"):
                    if not _is_plain_int(raw_node[field]):
                        raise TmpfilesError(
                            "TMPFILES_SNAPSHOT_INVALID",
                            {"reason": field, "path": path},
                        )
                if raw_node["owner"] < 0:
                    raise TmpfilesError(
                        "TMPFILES_SNAPSHOT_INVALID",
                        {"reason": "owner", "path": path},
                    )
                if not 0 <= raw_node["mode"] <= 0o7777:
                    raise TmpfilesError(
                        "TMPFILES_SNAPSHOT_INVALID",
                        {"reason": "mode", "path": path},
                    )
                if raw_node["age_seconds"] < 0 or raw_node["size"] < 0:
                    raise TmpfilesError(
                        "TMPFILES_SNAPSHOT_INVALID",
                        {"reason": "negative_value", "path": path},
                    )
                if raw_node["mount_id"] < 0:
                    raise TmpfilesError(
                        "TMPFILES_SNAPSHOT_INVALID",
                        {"reason": "mount_id", "path": path},
                    )

                restored_nodes[path] = TreeNode(
                    path=path,
                    kind=raw_node["kind"],
                    owner=raw_node["owner"],
                    mode=raw_node["mode"],
                    age_seconds=raw_node["age_seconds"],
                    mount_id=raw_node["mount_id"],
                    size=raw_node["size"],
                )

            root = restored_nodes.get("/")
            if root is None or root.kind != "dir":
                raise TmpfilesError(
                    "TMPFILES_SNAPSHOT_INVALID", {"reason": "root"}
                )
            for path in restored_nodes:
                if path == "/":
                    continue
                parent = _parent_path(path)
                parent_node = restored_nodes.get(parent)
                if parent_node is None or parent_node.kind != "dir":
                    raise TmpfilesError(
                        "TMPFILES_SNAPSHOT_INVALID",
                        {"reason": "orphan", "path": path},
                    )

            raw_stats = state["stats"]
            stat_keys = {
                "nodes",
                "runs",
                "removed",
                "created",
                "adjusted",
                "skipped",
                "restores",
            }
            if not isinstance(raw_stats, dict) or set(raw_stats) != stat_keys:
                raise TmpfilesError(
                    "TMPFILES_SNAPSHOT_INVALID", {"reason": "stats_shape"}
                )
            for key, value in raw_stats.items():
                if not _is_plain_int(value) or value < 0:
                    raise TmpfilesError(
                        "TMPFILES_SNAPSHOT_INVALID",
                        {"reason": "stats_value", "key": key},
                    )
            if raw_stats["nodes"] != len(restored_nodes):
                raise TmpfilesError(
                    "TMPFILES_SNAPSHOT_INVALID", {"reason": "stats_nodes"}
                )

            counters = {
                key: raw_stats[key]
                for key in (
                    "runs",
                    "removed",
                    "created",
                    "adjusted",
                    "skipped",
                    "restores",
                )
            }
            counters["restores"] += 1
            self._nodes = restored_nodes
            self._counters = counters

    def stats(self) -> dict:
        with self._lock:
            result = {"nodes": len(self._nodes)}
            result.update(self._counters)
            return result
