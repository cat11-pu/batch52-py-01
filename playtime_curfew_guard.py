"""Minor playtime guard: daily budget, cross-midnight curfew and instance grace."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class PlaytimeError(ValueError):
    """Raised when a playtime operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Admission:
    allowed: bool
    reason: str
    remaining_seconds: int
    curfew_active: bool


@dataclass(frozen=True)
class Session:
    session_id: str
    account_id: str
    character_id: str
    started_at: str
    budget_at_start: int


@dataclass(frozen=True)
class AccountStatus:
    account_id: str
    day_key: str
    played_seconds: int
    remaining_seconds: int


class PlaytimeCurfewGuard:
    """Track per-account playtime budgets, curfew windows and instance sessions."""

    def __init__(self, *, daily_budget_seconds: int = 3600,
                 curfew_start: str = "22:00", curfew_end: str = "08:00",
                 tz_offset_minutes: int = 480, grace_seconds: int = 600,
                 max_accounts: int = 10000) -> None:
        self.daily_budget_seconds = daily_budget_seconds
        self.curfew_start = curfew_start
        self.curfew_end = curfew_end
        self.tz_offset_minutes = tz_offset_minutes
        self.grace_seconds = grace_seconds
        self.max_accounts = max_accounts
        self._lock = threading.RLock()

    def day_key(self, now: str) -> str:
        raise NotImplementedError

    def heartbeat(self, *, account_id: str, character_id: str, seconds: int,
                  event_id: str, now: str) -> int:
        raise NotImplementedError

    def daily_remaining(self, account_id: str, now: str) -> int:
        raise NotImplementedError

    def in_curfew(self, now: str) -> bool:
        raise NotImplementedError

    def admit(self, *, account_id: str, now: str) -> Admission:
        raise NotImplementedError

    def begin_session(self, *, account_id: str, character_id: str,
                      instance_id: str, now: str) -> Session:
        raise NotImplementedError

    def end_session(self, *, session_id: str, now: str) -> int:
        raise NotImplementedError

    def session_allowed(self, session_id: str, now: str) -> bool:
        raise NotImplementedError

    def account_status(self, account_id: str, now: str) -> AccountStatus:
        raise NotImplementedError

    def register_maintenance(self, *, start: str, end: str) -> int:
        raise NotImplementedError

    def maintenance_windows(self) -> tuple[tuple[str, str], ...]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
