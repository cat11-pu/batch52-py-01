"""Temporary file rule guard: rule parsing, path normalization, age cleanup and reports."""

from __future__ import annotations

import threading
from dataclasses import dataclass

SNAPSHOT_VERSION = 1
RULE_TYPES = ("d", "D", "f", "e", "x", "X", "r", "R", "z")
AGE_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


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


class TmpfilesRuleGuard:
    """Own the temporary file tree and the ordered execution of maintenance rules."""

    def __init__(self, *, max_nodes: int = 1000) -> None:
        self.max_nodes = max_nodes
        self._lock = threading.RLock()
        self._nodes: dict[str, TreeNode] = {}
        self._counters = {
            "runs": 0,
            "removed": 0,
            "created": 0,
            "adjusted": 0,
            "skipped": 0,
            "restores": 0,
        }

    def add_node(self, path: str, *, kind: str = "file", owner: int = 0,
                 mode: int | None = None, age_seconds: int = 0,
                 mount_id: int = 0, size: int = 0) -> TreeNode:
        raise NotImplementedError

    def node(self, path: str) -> TreeNode:
        raise NotImplementedError

    def paths(self) -> tuple[str, ...]:
        raise NotImplementedError

    def parse_rule(self, line: str) -> Rule:
        raise NotImplementedError

    def parse_age(self, token: str) -> int:
        raise NotImplementedError

    def normalize_path(self, path: str) -> str:
        raise NotImplementedError

    def is_excluded(self, path: str, exclusions) -> bool:
        raise NotImplementedError

    def plan(self, rules, *, exclusions=()) -> tuple[Change, ...]:
        raise NotImplementedError

    def apply(self, rules, *, exclusions=()) -> tuple[Change, ...]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
