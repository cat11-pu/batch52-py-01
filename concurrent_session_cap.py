"""Concurrent session cap: per role/tenant quota, oldest-idle eviction, atomic admit."""

from __future__ import annotations

import time
from dataclasses import dataclass

DEFAULT_ROLE_CAPS = {"normal": 1, "vip": 5, "admin": 3}
EXEMPT_ROLES = ("admin",)


class SessionError(ValueError):
    """Raised when a session admission request cannot be served."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Session:
    session_id: str
    account: str
    tenant: str
    role: str
    device: str
    created_at: int
    last_seen: int


@dataclass(frozen=True)
class AdmitResult:
    admitted: bool
    session: Session | None
    evicted: tuple[str, ...]
    code: str


class ConcurrentSessionCap:
    """Track live sessions per account and evict the oldest idle ones."""

    def __init__(self, *, role_caps=None, clock=None) -> None:
        self._role_caps = dict(DEFAULT_ROLE_CAPS if role_caps is None else role_caps)
        self._tenant_caps = {}
        self._clock = clock

    def set_role_cap(self, role: str, cap: int) -> None:
        raise NotImplementedError

    def set_tenant_role_cap(self, tenant: str, role: str, cap: int) -> None:
        raise NotImplementedError

    def role_cap(self, role: str) -> int:
        raise NotImplementedError

    def admit(self, account: str, tenant: str, role: str, device: str, now=None) -> AdmitResult:
        raise NotImplementedError

    def touch(self, session_id: str, now=None) -> bool:
        raise NotImplementedError

    def release(self, session_id: str, reason: str = "logout") -> bool:
        raise NotImplementedError

    def session_state(self, session_id: str) -> str:
        raise NotImplementedError

    def sessions_for(self, account: str) -> list[Session]:
        raise NotImplementedError

    def eviction_log(self, account: str | None = None) -> list[dict]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError


def _epoch(clock) -> int:
    if clock is None:
        return int(time.time())
    return int(clock())
