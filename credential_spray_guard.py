"""Credential spray guard: windowed failure counting, locking and false-positive rollback."""

from __future__ import annotations

import threading
from dataclasses import dataclass

LOCK_KINDS = ("source", "account")


class SprayGuardError(ValueError):
    """Raised when an input, a lock key or a snapshot is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class FailureOutcome:
    seq: int
    source: str
    account: str
    source_accounts: int
    account_sources: int
    source_lock_until: int | None
    account_lock_until: int | None


@dataclass(frozen=True)
class RollbackReport:
    account: str
    had_lock: bool
    removed_at: int | None


class CredentialSprayGuard:
    """Count failures per source and per account, then lock what looks like spraying."""

    def __init__(self, *, window_seconds: int = 600, source_threshold: int = 5,
                 account_threshold: int = 3, lock_seconds: int = 1800,
                 max_events: int = 5000) -> None:
        if window_seconds < 1:
            raise ValueError("window_seconds must be positive")
        if source_threshold < 1 or account_threshold < 1:
            raise ValueError("thresholds must be positive")
        if lock_seconds < 1:
            raise ValueError("lock_seconds must be positive")
        if max_events < 1:
            raise ValueError("max_events must be positive")
        self.window_seconds = window_seconds
        self.source_threshold = source_threshold
        self.account_threshold = account_threshold
        self.lock_seconds = lock_seconds
        self.max_events = max_events
        self._lock = threading.RLock()

    def record_failure(self, *, source: str, account: str,
                       at: int) -> FailureOutcome:
        raise NotImplementedError

    def record_success(self, *, source: str, account: str, at: int) -> int:
        raise NotImplementedError

    def normalize_account(self, account: str) -> str:
        raise NotImplementedError

    def is_locked(self, kind: str, key: str, at: int) -> bool:
        raise NotImplementedError

    def locked_accounts(self, at: int) -> tuple[str, ...]:
        raise NotImplementedError

    def locked_sources(self, at: int) -> tuple[str, ...]:
        raise NotImplementedError

    def unlock(self, kind: str, key: str) -> bool:
        raise NotImplementedError

    def rollback_lock(self, account: str, *, at: int,
                      reason: str) -> RollbackReport:
        raise NotImplementedError

    def account_summary(self, account: str, at: int) -> dict:
        raise NotImplementedError

    def source_summary(self, source: str, at: int) -> dict:
        raise NotImplementedError

    def failure_events(self, *, account: str | None = None,
                       source: str | None = None) -> list[dict]:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def _account_key(self, account: str) -> str:
        raise NotImplementedError
