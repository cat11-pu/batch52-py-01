"""Per-service log rate limiting: burst windows, suppression, priority bypass."""

from __future__ import annotations

import threading
from dataclasses import dataclass

PRIO_EMERGENCY = 0
PRIO_ALERT = 1
PRIO_CRITICAL = 2
PRIO_ERR = 3
PRIO_WARNING = 4
PRIO_NOTICE = 5
PRIO_INFO = 6
PRIO_DEBUG = 7

PRIORITY_NAMES = ("emergency", "alert", "critical", "error",
                  "warning", "notice", "info", "debug")
BYPASS_PRIORITIES = (PRIO_EMERGENCY, PRIO_ALERT)
SNAPSHOT_VERSION = 1


class SyslogGuardError(ValueError):
    """Raised when a service name, a priority or a config value is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Admission:
    service: str
    priority: int
    admitted: bool
    reason: str
    window_start: int
    window_used: int


@dataclass(frozen=True)
class SuppressionSummary:
    service: str
    started_at: int
    ended_at: int
    dropped: int


class SyslogBurstGuard:
    """Keep a rate window per service unit and decide what reaches the forwarder."""

    def __init__(self, *, burst: int = 5, window_seconds: int = 10,
                 suppress_seconds: int = 30) -> None:
        self.burst = burst
        self.window_seconds = window_seconds
        self.suppress_seconds = suppress_seconds
        self._lock = threading.RLock()

    def priority_name(self, priority: int) -> str:
        raise NotImplementedError

    def services(self) -> tuple[str, ...]:
        raise NotImplementedError

    def configure(self, service: str, *, burst: int | None = None,
                  window_seconds: int | None = None) -> dict:
        raise NotImplementedError

    def reload_config(self, overrides: dict) -> dict:
        raise NotImplementedError

    def admit(self, service: str, priority: int, now: int) -> Admission:
        raise NotImplementedError

    def state(self, service: str) -> dict:
        raise NotImplementedError

    def suppression_summary(self, service: str) -> SuppressionSummary | None:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
