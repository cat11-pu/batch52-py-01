"""System request key trigger guard.

Every trigger character is classified into one of five categories (sync,
remount, terminate, dump, reboot).  A single master switch arms the whole
mechanism, each category keeps its own enable bit, rate window and ticket
requirement, and every attempt is written to an audit ledger before anything
is executed.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

STATE_VERSION = 1

CATEGORY_SYNC = "sync"
CATEGORY_REMOUNT = "remount"
CATEGORY_TERMINATE = "terminate"
CATEGORY_DUMP = "dump"
CATEGORY_REBOOT = "reboot"

CATEGORIES = (
    CATEGORY_SYNC,
    CATEGORY_REMOUNT,
    CATEGORY_TERMINATE,
    CATEGORY_DUMP,
    CATEGORY_REBOOT,
)

URGENT_CATEGORIES = frozenset({CATEGORY_TERMINATE, CATEGORY_REBOOT})

CHAR_CATEGORY = {
    "s": CATEGORY_SYNC,
    "u": CATEGORY_REMOUNT,
    "e": CATEGORY_TERMINATE,
    "i": CATEGORY_TERMINATE,
    "c": CATEGORY_DUMP,
    "m": CATEGORY_DUMP,
    "t": CATEGORY_DUMP,
    "w": CATEGORY_DUMP,
    "l": CATEGORY_DUMP,
    "b": CATEGORY_REBOOT,
    "o": CATEGORY_REBOOT,
}

CODE_ACCEPTED = "SYSREQ_ACCEPTED"
CODE_EMERGENCY_OFF = "SYSREQ_EMERGENCY_OFF"
CODE_CATEGORY_DISABLED = "SYSREQ_CATEGORY_DISABLED"
CODE_TICKET_REQUIRED = "SYSREQ_TICKET_REQUIRED"
CODE_RATE_LIMITED = "SYSREQ_RATE_LIMITED"
CODE_AUDIT_UNAVAILABLE = "SYSREQ_AUDIT_UNAVAILABLE"
CODE_UNKNOWN_CHAR = "SYSREQ_UNKNOWN_CHAR"
CODE_INVALID_REQUEST = "SYSREQ_INVALID_REQUEST"
CODE_UNKNOWN_CATEGORY = "SYSREQ_UNKNOWN_CATEGORY"
CODE_SNAPSHOT_INVALID = "SYSREQ_SNAPSHOT_INVALID"


class SysrqError(ValueError):
    """Refused system request key operation."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class AuditRecord:
    seq: int
    subject: str
    char: str
    category: str | None
    accepted: bool
    code: str
    at: float


@dataclass(frozen=True)
class TriggerResult:
    accepted: bool
    executed: bool
    code: str
    char: str
    category: str | None
    audit_seq: int | None


class SysrqTriggerGuard:
    """Gate system request key triggers per character category."""

    def __init__(self, *, clock=None, audit_sink=None) -> None:
        self._clock = clock
        self._audit_sink = audit_sink
        self._lock = threading.RLock()

    def set_emergency_enabled(self, enabled: bool, *, subject: str,
                              now: float | None = None) -> bool:
        raise NotImplementedError

    def emergency_enabled(self) -> bool:
        raise NotImplementedError

    def configure_category(self, category: str, *, enabled: bool,
                           min_interval: float = 0.0,
                           require_ticket: bool | None = None,
                           subject: str, now: float | None = None) -> dict:
        raise NotImplementedError

    def category_of(self, char: str) -> str:
        raise NotImplementedError

    def trigger(self, char: str, *, subject: str, ticket: str | None = None,
                now: float | None = None) -> TriggerResult:
        raise NotImplementedError

    def rate_status(self, category: str, *,
                    now: float | None = None) -> dict:
        raise NotImplementedError

    def audit_records(self, *, limit: int | None = None) -> tuple:
        raise NotImplementedError

    def set_audit_sink(self, sink) -> object:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
