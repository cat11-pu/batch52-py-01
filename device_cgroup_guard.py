"""Device cgroup rule evaluation with wildcard majors, deny precedence and monotonic groups."""

from __future__ import annotations

import threading
from dataclasses import dataclass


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
        self.max_rules = max_rules
        self.max_groups = max_groups
        self._lock = threading.RLock()

    def create_group(self, name: str, parent: str | None = None) -> None:
        raise NotImplementedError

    def drop_group(self, name: str) -> int:
        raise NotImplementedError

    def add_rule(self, group: str, action: str, major, minor) -> DeviceRule:
        raise NotImplementedError

    def remove_rule(self, group: str, action: str, major, minor) -> int:
        raise NotImplementedError

    def set_rules(self, group: str, rules) -> tuple[tuple[int, int], ...]:
        raise NotImplementedError

    def rules_for(self, group: str) -> tuple[DeviceRule, ...]:
        raise NotImplementedError

    def evaluate(self, group: str, major: int, minor: int,
                 devnode: str | None = None) -> DeviceAccess:
        raise NotImplementedError

    def audit_chain(self, group: str, major: int, minor: int) -> tuple[tuple[str, str], ...]:
        raise NotImplementedError

    def groups(self) -> tuple[str, ...]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
