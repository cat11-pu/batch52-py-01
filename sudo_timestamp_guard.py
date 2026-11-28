"""Privilege ticket guard: policy versions, tty or parent binding, failure cooldown, snapshots."""

from __future__ import annotations

import threading
from dataclasses import dataclass

SNAPSHOT_VERSION = 1
KEY_PREFIXES = ("tty", "ppid")
STATUSES = ("VALID", "NO_TICKET", "EXPIRED", "HOST_MISMATCH", "COOLDOWN",
            "POLICY_CHANGED")


class SudoTimestampError(ValueError):
    """Raised when a ticket request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Ticket:
    user: str
    key: str
    host: str
    policy_version: int
    issued_at: int
    expires_at: int


@dataclass(frozen=True)
class TicketVerdict:
    status: str
    ticket: Ticket | None
    remaining: int


@dataclass(frozen=True)
class FailureState:
    user: str
    key: str
    count: int
    locked_until: int | None


class SudoTimestampGuard:
    """Own privilege tickets, policy versions, failure cooldown and snapshots."""

    def __init__(self, *, ttl: int = 300, max_failures: int = 3,
                 cooldown: int = 60, clock=None) -> None:
        self.ttl = ttl
        self.max_failures = max_failures
        self.cooldown = cooldown
        self._clock = clock
        self._lock = threading.RLock()
        self._tickets: dict[str, dict[str, Ticket]] = {}
        self._failures: dict[str, dict[str, FailureState]] = {}
        self._policy_version = 1
        self._counters = {
            "issued": 0,
            "checked": 0,
            "expired": 0,
            "failures": 0,
            "restores": 0,
        }

    def issue_ticket(self, user: str, *, key: str, host: str,
                     ttl: int | None = None, now: int | None = None) -> Ticket:
        raise NotImplementedError

    def check_ticket(self, user: str, key: str, *, host: str,
                     now: int | None = None) -> TicketVerdict:
        raise NotImplementedError

    def clear_key(self, user: str, key: str) -> bool:
        raise NotImplementedError

    def clear_user(self, user: str) -> int:
        raise NotImplementedError

    def bump_policy_version(self) -> int:
        raise NotImplementedError

    def policy_version(self) -> int:
        raise NotImplementedError

    def record_failure(self, user: str, key: str, *, host: str,
                       now: int | None = None) -> FailureState:
        raise NotImplementedError

    def failure_state(self, user: str, key: str) -> FailureState:
        raise NotImplementedError

    def reset_failures(self, user: str, key: str) -> FailureState:
        raise NotImplementedError

    def tickets(self, user: str) -> tuple[Ticket, ...]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
