"""Process API-call sequence detection with sliding n-gram rule matching."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class SequenceError(ValueError):
    """Raised when a sequence-detector operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Event:
    """One interface call reported by a process."""

    pid: int
    ts: int
    event_id: str
    op: str
    target: str = "*"


@dataclass(frozen=True)
class Rule:
    """An ordered n-gram of interface operations."""

    rule_id: str
    pattern: tuple[str, ...]


@dataclass(frozen=True)
class Hit:
    """One rule hit with the evidence events in pattern order."""

    pid: int
    rule_id: str
    evidence: tuple[str, ...]
    first_ts: int


class ApiSequenceDetector:
    """Keep per-process windows and match ordered rules over them."""

    def __init__(self, *, max_events_per_pid: int = 64, max_rule_len: int = 8,
                 max_stale_skew: int = 1000) -> None:
        self.max_events_per_pid = max_events_per_pid
        self.max_rule_len = max_rule_len
        self.max_stale_skew = max_stale_skew
        self._lock = threading.RLock()

    def add_rule(self, rule: Rule) -> int:
        raise NotImplementedError

    def rules(self) -> tuple[str, ...]:
        raise NotImplementedError

    def feed(self, event: Event) -> tuple[Hit, ...]:
        raise NotImplementedError

    def window(self, pid: int) -> tuple[Event, ...]:
        raise NotImplementedError

    def match(self, rule: Rule, events) -> bool:
        raise NotImplementedError

    def flush(self, pid: int) -> tuple[Hit, ...]:
        raise NotImplementedError

    def hits(self, pid: int | None = None) -> tuple[Hit, ...]:
        raise NotImplementedError

    def retire(self, pid: int) -> int:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
