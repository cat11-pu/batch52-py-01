"""Device cgroup rule evaluation with wildcard majors, deny precedence and monotonic groups."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass


_ACTIONS = frozenset(("allow", "deny"))
_STATS_KEYS = frozenset(
    ("rules", "groups", "evaluations", "allowed", "denied", "hot_updates")
)
_SNAPSHOT_KEYS = frozenset(("version", "groups", "rules", "queried", "stats"))


class DeviceCgroupError(ValueError):
    """Raised when a group, rule or query is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class DeviceRule:
    group: str
    action: str
    major: object
    minor: object
    ordinal: int


@dataclass(frozen=True)
class DeviceAccess:
    allowed: bool
    reason: str
    matched_group: str | None
    matched_rule: DeviceRule | None


class DeviceCgroupGuard:
    """Evaluate device node access for one cgroup tree."""

    def __init__(self, *, max_rules: int = 256, max_groups: int = 64) -> None:
        self.max_rules = self._capacity(max_rules, "max_rules")
        self.max_groups = self._capacity(max_groups, "max_groups")
        self._lock = threading.RLock()
        self._parents: dict[str, str | None] = {}
        self._rules: dict[str, list[DeviceRule]] = {}
        self._queried: dict[str, set[tuple[int, int]]] = {}
        self._next_ordinal = 1
        self._evaluations = 0
        self._allowed = 0
        self._denied = 0
        self._hot_updates = 0

    @staticmethod
    def _capacity(value: object, name: str) -> int:
        if type(value) is not int or value < 0:
            raise DeviceCgroupError("DEVICE_CAPACITY_EXCEEDED", {name: value})
        return value

    @staticmethod
    def _rule_invalid(detail: object = None) -> DeviceCgroupError:
        return DeviceCgroupError("DEVICE_RULE_INVALID", detail)

    @staticmethod
    def _snapshot_invalid(detail: object = None) -> DeviceCgroupError:
        return DeviceCgroupError("DEVICE_SNAPSHOT_INVALID", detail)

    @classmethod
    def _require_group_name(cls, name: object) -> str:
        if not isinstance(name, str) or not name:
            raise cls._rule_invalid({"group": name})
        return name

    @classmethod
    def _validate_device_part(cls, value: object, field: str) -> object:
        if value == "*":
            return value
        if type(value) is not int or value < 0:
            raise cls._rule_invalid({field: value})
        return value

    @classmethod
    def _validate_rule_parts(
        cls, action: object, major: object, minor: object
    ) -> tuple[str, object, object]:
        if not isinstance(action, str) or action not in _ACTIONS:
            raise cls._rule_invalid({"action": action})
        major = cls._validate_device_part(major, "major")
        minor = cls._validate_device_part(minor, "minor")
        if major == "*" and minor != "*":
            raise cls._rule_invalid({"major": major, "minor": minor})
        return action, major, minor

    @classmethod
    def _validate_query_device(
        cls, major: object, minor: object
    ) -> tuple[int, int]:
        if type(major) is not int or major < 0:
            raise cls._rule_invalid({"major": major})
        if type(minor) is not int or minor < 0:
            raise cls._rule_invalid({"minor": minor})
        return major, minor

    @staticmethod
    def _key(
        action: str, major: object, minor: object
    ) -> tuple[str, object, object]:
        return action, major, minor

    def _rule_count(self) -> int:
        return sum(len(rules) for rules in self._rules.values())

    def _chain(self, group: str) -> tuple[str, ...]:
        chain: list[str] = []
        current: str | None = group
        while current is not None:
            chain.append(current)
            current = self._parents[current]
        chain.reverse()
        return tuple(chain)

    def _descendants_and_self(self, group: str) -> set[str]:
        selected = {group}
        changed = True
        while changed:
            changed = False
            for name, parent in self._parents.items():
                if parent in selected and name not in selected:
                    selected.add(name)
                    changed = True
        return selected

    def _local_best(
        self, group: str, major: int, minor: int
    ) -> DeviceRule | None:
        best: DeviceRule | None = None
        best_specificity = (-1, -1)
        for rule in self._rules.get(group, ()):
            if rule.major != "*" and rule.major != major:
                continue
            if rule.minor != "*" and rule.minor != minor:
                continue
            specificity = (rule.major != "*", rule.minor != "*")
            if specificity > best_specificity:
                best = rule
                best_specificity = specificity
                continue
            if specificity != best_specificity or best is None:
                continue
            if rule.action == "deny" and best.action != "deny":
                best = rule
            elif rule.action == best.action and rule.ordinal < best.ordinal:
                best = rule
        return best

    def _effective(self, group: str, major: int, minor: int) -> DeviceAccess:
        allowed = False
        reason = "no_allow"
        matched_group: str | None = None
        matched_rule: DeviceRule | None = None

        for index, name in enumerate(self._chain(group)):
            rule = self._local_best(name, major, minor)
            if rule is None:
                continue
            if rule.action == "deny":
                allowed = False
                reason = "deny"
                matched_group = name
                matched_rule = rule
                continue
            if index == 0 or allowed:
                allowed = True
                reason = "allow"
                matched_group = name
                matched_rule = rule

        return DeviceAccess(allowed, reason, matched_group, matched_rule)

    def _record_query(self, group: str, major: int, minor: int) -> None:
        self._queried.setdefault(group, set()).add((major, minor))

    def create_group(self, name: str, parent: str | None = None) -> None:
        with self._lock:
            name = self._require_group_name(name)
            if name in self._parents:
                raise DeviceCgroupError("DEVICE_GROUP_EXISTS", name)
            if parent is not None:
                if not isinstance(parent, str):
                    raise self._rule_invalid({"parent": parent})
                if parent not in self._parents:
                    raise DeviceCgroupError("DEVICE_GROUP_UNKNOWN", parent)
            if len(self._parents) >= self.max_groups:
                raise DeviceCgroupError(
                    "DEVICE_CAPACITY_EXCEEDED", {"max_groups": self.max_groups}
                )
            self._parents[name] = parent

    def drop_group(self, name: str) -> int:
        with self._lock:
            name = self._require_group_name(name)
            if name not in self._parents:
                raise DeviceCgroupError("DEVICE_GROUP_UNKNOWN", name)
            removed = self._descendants_and_self(name)
            for group in removed:
                self._parents.pop(group, None)
                self._rules.pop(group, None)
                self._queried.pop(group, None)
            return len(removed)

    def add_rule(self, group: str, action: str, major, minor) -> DeviceRule:
        with self._lock:
            group = self._require_group_name(group)
            if group not in self._parents:
                raise DeviceCgroupError("DEVICE_GROUP_UNKNOWN", group)
            action, major, minor = self._validate_rule_parts(action, major, minor)
            key = self._key(action, major, minor)
            for rule in self._rules.get(group, ()):
                if self._key(rule.action, rule.major, rule.minor) == key:
                    return rule
            if self._rule_count() >= self.max_rules:
                raise DeviceCgroupError(
                    "DEVICE_CAPACITY_EXCEEDED", {"max_rules": self.max_rules}
                )
            rule = DeviceRule(group, action, major, minor, self._next_ordinal)
            self._next_ordinal += 1
            self._rules.setdefault(group, []).append(rule)
            return rule

    def remove_rule(self, group: str, action: str, major, minor) -> int:
        with self._lock:
            group = self._require_group_name(group)
            if group not in self._parents:
                raise DeviceCgroupError("DEVICE_GROUP_UNKNOWN", group)
            action, major, minor = self._validate_rule_parts(action, major, minor)
            key = self._key(action, major, minor)
            rules = self._rules.get(group, ())
            for index, rule in enumerate(rules):
                if self._key(rule.action, rule.major, rule.minor) == key:
                    del rules[index]
                    if not rules:
                        self._rules.pop(group, None)
                    return 1
            return 0

    @classmethod
    def _replacement_parts(cls, item: object) -> tuple[str, object, object]:
        if isinstance(item, DeviceRule):
            return cls._validate_rule_parts(item.action, item.major, item.minor)
        if isinstance(item, Mapping):
            try:
                return cls._validate_rule_parts(
                    item["action"], item["major"], item["minor"]
                )
            except KeyError as exc:
                raise cls._rule_invalid({"rule": item}) from exc
        if isinstance(item, (tuple, list)) and len(item) == 3:
            return cls._validate_rule_parts(item[0], item[1], item[2])
        raise cls._rule_invalid({"rule": item})

    def set_rules(self, group: str, rules) -> tuple[tuple[int, int], ...]:
        with self._lock:
            group = self._require_group_name(group)
            if group not in self._parents:
                raise DeviceCgroupError("DEVICE_GROUP_UNKNOWN", group)
            if isinstance(rules, (str, bytes)):
                raise self._rule_invalid({"rules": rules})
            try:
                iterator = iter(rules)
            except TypeError as exc:
                raise self._rule_invalid({"rules": rules}) from exc

            replacements: list[tuple[str, object, object]] = []
            seen: set[tuple[str, object, object]] = set()
            for item in iterator:
                parts = self._replacement_parts(item)
                key = self._key(*parts)
                if key not in seen:
                    seen.add(key)
                    replacements.append(parts)

            old_rules = self._rules.get(group, ())
            resulting_count = (
                self._rule_count() - len(old_rules) + len(replacements)
            )
            if resulting_count > self.max_rules:
                raise DeviceCgroupError(
                    "DEVICE_CAPACITY_EXCEEDED", {"max_rules": self.max_rules}
                )

            queried_groups = self._descendants_and_self(group)
            before: dict[tuple[str, int, int], bool] = {}
            for name in queried_groups:
                for major, minor in self._queried.get(name, ()):
                    before[(name, major, minor)] = self._effective(
                        name, major, minor
                    ).allowed

            old_by_key = {
                self._key(rule.action, rule.major, rule.minor): rule
                for rule in old_rules
            }
            next_ordinal = self._next_ordinal
            new_rules: list[DeviceRule] = []
            for action, major, minor in replacements:
                key = self._key(action, major, minor)
                existing = old_by_key.get(key)
                if existing is not None:
                    new_rules.append(existing)
                else:
                    new_rules.append(
                        DeviceRule(group, action, major, minor, next_ordinal)
                    )
                    next_ordinal += 1
            new_rules.sort(key=lambda rule: rule.ordinal)

            if new_rules:
                self._rules[group] = new_rules
            else:
                self._rules.pop(group, None)
            self._next_ordinal = next_ordinal

            affected: set[tuple[int, int]] = set()
            for name in queried_groups:
                for major, minor in self._queried.get(name, ()):
                    key = (name, major, minor)
                    after = self._effective(name, major, minor).allowed
                    if before.get(key) != after:
                        affected.add((major, minor))

            self._hot_updates += 1
            return tuple(sorted(affected))

    def rules_for(self, group: str) -> tuple[DeviceRule, ...]:
        with self._lock:
            group = self._require_group_name(group)
            if group not in self._parents:
                raise DeviceCgroupError("DEVICE_GROUP_UNKNOWN", group)
            return tuple(
                sorted(self._rules.get(group, ()), key=lambda rule: rule.ordinal)
            )

    def evaluate(
        self, group: str, major: int, minor: int, devnode: str | None = None
    ) -> DeviceAccess:
        with self._lock:
            group = self._require_group_name(group)
            if group not in self._parents:
                raise DeviceCgroupError("DEVICE_GROUP_UNKNOWN", group)
            major, minor = self._validate_query_device(major, minor)
            access = self._effective(group, major, minor)
            self._evaluations += 1
            if access.allowed:
                self._allowed += 1
            else:
                self._denied += 1
            self._record_query(group, major, minor)
            return access

    def audit_chain(
        self, group: str, major: int, minor: int
    ) -> tuple[tuple[str, str], ...]:
        with self._lock:
            group = self._require_group_name(group)
            if group not in self._parents:
                raise DeviceCgroupError("DEVICE_GROUP_UNKNOWN", group)
            major, minor = self._validate_query_device(major, minor)

            audit: list[tuple[str, str]] = []
            allowed = False
            for index, name in enumerate(self._chain(group)):
                rule = self._local_best(name, major, minor)
                if rule is None:
                    conclusion = "deny" if index == 0 else "inherit"
                elif rule.action == "deny":
                    conclusion = "deny"
                    allowed = False
                elif index == 0 or allowed:
                    conclusion = "allow"
                    allowed = True
                else:
                    conclusion = "deny"
                    allowed = False
                audit.append((name, conclusion))
            return tuple(audit)

    def groups(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._parents))

    def snapshot(self) -> dict:
        with self._lock:
            groups = {
                name: self._parents[name] for name in sorted(self._parents)
            }
            rules = {
                name: [
                    {
                        "group": rule.group,
                        "action": rule.action,
                        "major": rule.major,
                        "minor": rule.minor,
                        "ordinal": rule.ordinal,
                    }
                    for rule in sorted(
                        self._rules.get(name, ()), key=lambda row: row.ordinal
                    )
                ]
                for name in sorted(self._parents)
                if self._rules.get(name)
            }
            queried = {
                name: [
                    [major, minor]
                    for major, minor in sorted(self._queried.get(name, ()))
                ]
                for name in sorted(self._parents)
                if self._queried.get(name)
            }
            return {
                "version": 1,
                "groups": groups,
                "rules": rules,
                "queried": queried,
                "stats": self._stats_locked(),
            }

    @classmethod
    def _restore_rule(
        cls, group: str, item: object
    ) -> tuple[DeviceRule, tuple[str, object, object]]:
        if isinstance(item, DeviceRule):
            if item.group != group:
                raise cls._snapshot_invalid({"group": item.group})
            action, major, minor, ordinal = (
                item.action,
                item.major,
                item.minor,
                item.ordinal,
            )
        elif isinstance(item, Mapping):
            if item.get("group", group) != group:
                raise cls._snapshot_invalid({"group": item.get("group")})
            try:
                action, major, minor, ordinal = (
                    item["action"],
                    item["major"],
                    item["minor"],
                    item["ordinal"],
                )
            except KeyError as exc:
                raise cls._snapshot_invalid({"rule": item}) from exc
        elif isinstance(item, (tuple, list)) and len(item) == 4:
            action, major, minor, ordinal = item
        else:
            raise cls._snapshot_invalid({"rule": item})

        try:
            action, major, minor = cls._validate_rule_parts(action, major, minor)
        except DeviceCgroupError as exc:
            raise cls._snapshot_invalid(exc.detail) from None
        if type(ordinal) is not int or ordinal < 1:
            raise cls._snapshot_invalid({"ordinal": ordinal})
        rule = DeviceRule(group, action, major, minor, ordinal)
        return rule, cls._key(action, major, minor)

    def restore(self, state: dict) -> None:
        with self._lock:
            if not isinstance(state, dict) or set(state) != _SNAPSHOT_KEYS:
                raise self._snapshot_invalid()
            if type(state["version"]) is not int or state["version"] != 1:
                raise self._snapshot_invalid({"version": state["version"]})

            group_state = state["groups"]
            if not isinstance(group_state, dict):
                raise self._snapshot_invalid({"groups": group_state})
            parents: dict[str, str | None] = {}
            for name, parent in group_state.items():
                if not isinstance(name, str) or not name:
                    raise self._snapshot_invalid({"group": name})
                if parent is not None:
                    if not isinstance(parent, str) or not parent:
                        raise self._snapshot_invalid({"parent": parent})
                parents[name] = parent
            for name in parents:
                if parents[name] is not None and parents[name] not in parents:
                    raise self._snapshot_invalid({"parent": parents[name]})
                seen: set[str] = set()
                current: str | None = name
                while current is not None:
                    if current in seen or current not in parents:
                        raise self._snapshot_invalid({"group": current})
                    seen.add(current)
                    current = parents[current]

            rule_state = state["rules"]
            if not isinstance(rule_state, dict):
                raise self._snapshot_invalid({"rules": rule_state})
            rules: dict[str, list[DeviceRule]] = {}
            rule_keys: set[tuple[str, str, object, object]] = set()
            ordinals: set[int] = set()
            for name, rows in rule_state.items():
                if name not in parents:
                    raise self._snapshot_invalid({"group": name})
                if not isinstance(rows, (list, tuple)):
                    raise self._snapshot_invalid({"rules": rows})
                parsed: list[DeviceRule] = []
                for item in rows:
                    rule, key = self._restore_rule(name, item)
                    global_key = (name, *key)
                    if global_key in rule_keys or rule.ordinal in ordinals:
                        raise self._snapshot_invalid({"rule": item})
                    rule_keys.add(global_key)
                    ordinals.add(rule.ordinal)
                    parsed.append(rule)
                if parsed:
                    rules[name] = sorted(parsed, key=lambda row: row.ordinal)

            queried_state = state["queried"]
            if not isinstance(queried_state, dict):
                raise self._snapshot_invalid({"queried": queried_state})
            queried: dict[str, set[tuple[int, int]]] = {}
            for name, rows in queried_state.items():
                if name not in parents:
                    raise self._snapshot_invalid({"group": name})
                if not isinstance(rows, (list, tuple)):
                    raise self._snapshot_invalid({"queried": rows})
                devices: set[tuple[int, int]] = set()
                for item in rows:
                    if not isinstance(item, (list, tuple)) or len(item) != 2:
                        raise self._snapshot_invalid({"device": item})
                    try:
                        major, minor = self._validate_query_device(item[0], item[1])
                    except DeviceCgroupError as exc:
                        raise self._snapshot_invalid(exc.detail) from None
                    devices.add((major, minor))
                if devices:
                    queried[name] = devices

            stats_state = state["stats"]
            if not isinstance(stats_state, dict) or set(stats_state) != _STATS_KEYS:
                raise self._snapshot_invalid({"stats": stats_state})
            stats: dict[str, int] = {}
            for key in _STATS_KEYS:
                value = stats_state[key]
                if type(value) is not int or value < 0:
                    raise self._snapshot_invalid({key: value})
                stats[key] = value
            if stats["rules"] != len(rule_keys):
                raise self._snapshot_invalid({"rules": stats["rules"]})
            if stats["groups"] != len(parents):
                raise self._snapshot_invalid({"groups": stats["groups"]})
            if stats["allowed"] + stats["denied"] != stats["evaluations"]:
                raise self._snapshot_invalid({"stats": stats_state})
            queried_count = sum(len(devices) for devices in queried.values())
            if queried_count > stats["evaluations"]:
                raise self._snapshot_invalid({"queried": queried_state})

            self._parents = parents
            self._rules = rules
            self._queried = queried
            self._next_ordinal = max(ordinals, default=0) + 1
            self._evaluations = stats["evaluations"]
            self._allowed = stats["allowed"]
            self._denied = stats["denied"]
            self._hot_updates = stats["hot_updates"]

    def _stats_locked(self) -> dict[str, int]:
        return {
            "rules": self._rule_count(),
            "groups": len(self._parents),
            "evaluations": self._evaluations,
            "allowed": self._allowed,
            "denied": self._denied,
            "hot_updates": self._hot_updates,
        }

    def stats(self) -> dict:
        with self._lock:
            return self._stats_locked()
