"""Concurrent session cap: per role/tenant quota, oldest-idle eviction, atomic admit."""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, replace

DEFAULT_ROLE_CAPS = {"normal": 1, "vip": 5, "admin": 3}
EXEMPT_ROLES = ("admin",)
SNAPSHOT_VERSION = 1
_SESSION_FIELDS = (
    "session_id",
    "account",
    "tenant",
    "role",
    "device",
    "created_at",
    "last_seen",
)
_STAT_COUNTERS = ("admitted", "evicted", "released", "rejected")
_CLOSED_STATES = ("evicted", "released")
_SESSION_ID_PATTERN = re.compile(r"sess-(\d+)")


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
        self._lock = threading.RLock()
        self._sessions = {}
        self._by_account = {}
        self._closed = {}
        self._log = []
        self._stats = {name: 0 for name in _STAT_COUNTERS}
        self._seq = 0

    def set_role_cap(self, role: str, cap: int) -> None:
        self._validate_cap(cap)
        with self._lock:
            self._role_caps[role] = int(cap)

    def set_tenant_role_cap(self, tenant: str, role: str, cap: int) -> None:
        if not isinstance(tenant, str) or not tenant.strip():
            raise SessionError("invalid_request")
        self._validate_cap(cap)
        with self._lock:
            if role not in self._role_caps:
                raise SessionError("unknown_role")
            self._tenant_caps.setdefault(tenant, {})[role] = int(cap)

    def role_cap(self, role: str) -> int:
        with self._lock:
            if role not in self._role_caps:
                raise SessionError("unknown_role")
            return self._role_caps[role]

    def admit(self, account: str, tenant: str, role: str, device: str, now=None) -> AdmitResult:
        for value in (account, tenant, device):
            if not isinstance(value, str) or not value.strip():
                raise SessionError("invalid_request")
        moment = _epoch(self._clock) if now is None else int(now)
        with self._lock:
            if role not in self._role_caps:
                raise SessionError("unknown_role")
            cap_value = self._tenant_caps.get(tenant, {}).get(role, self._role_caps[role])
            active = [self._sessions[sid] for sid in self._by_account.get(account, ())]
            evicted_ids = ()
            if role in EXEMPT_ROLES:
                if len(active) >= cap_value:
                    self._stats["rejected"] += 1
                    return AdmitResult(False, None, (), "capacity_exhausted")
            else:
                overflow = 0
                if len(active) >= cap_value:
                    overflow = max(len(active) - cap_value, 1)
                if overflow > 0:
                    candidates = sorted(
                        (row for row in active if row.role not in EXEMPT_ROLES),
                        key=lambda row: (row.last_seen, row.created_at, row.session_id),
                    )
                    if len(candidates) < overflow:
                        self._stats["rejected"] += 1
                        return AdmitResult(False, None, (), "capacity_exhausted")
                    victims = candidates[:overflow]
                    for victim in victims:
                        self._close_session(victim, "evicted", "capacity", moment)
                    evicted_ids = tuple(victim.session_id for victim in victims)
            session = Session(
                session_id=self._next_session_id(),
                account=account,
                tenant=tenant,
                role=role,
                device=device,
                created_at=moment,
                last_seen=moment,
            )
            self._sessions[session.session_id] = session
            self._by_account.setdefault(account, []).append(session.session_id)
            self._stats["admitted"] += 1
            return AdmitResult(True, session, evicted_ids, "ok")

    def touch(self, session_id: str, now=None) -> bool:
        moment = _epoch(self._clock) if now is None else int(now)
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return False
            self._sessions[session_id] = replace(session, last_seen=moment)
            return True

    def release(self, session_id: str, reason: str = "logout") -> bool:
        moment = _epoch(self._clock)
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return False
            self._close_session(session, "released", reason, moment)
            self._stats["released"] += 1
            return True

    def session_state(self, session_id: str) -> str:
        with self._lock:
            if session_id in self._sessions:
                return "active"
            closed = self._closed.get(session_id)
            if closed is not None:
                return closed["state"]
            return "unknown"

    def sessions_for(self, account: str) -> list[Session]:
        with self._lock:
            rows = [self._sessions[sid] for sid in self._by_account.get(account, ())]
            rows.sort(key=lambda row: (row.last_seen, row.created_at, row.session_id))
            return rows

    def eviction_log(self, account: str | None = None) -> list[dict]:
        with self._lock:
            if account is None:
                return [dict(entry) for entry in self._log]
            return [dict(entry) for entry in self._log if entry["account"] == account]

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": SNAPSHOT_VERSION,
                "sessions": [
                    {field: getattr(session, field) for field in _SESSION_FIELDS}
                    for session in self._sessions.values()
                ],
                "closed": [dict(entry) for entry in self._closed.values()],
                "caps": dict(self._role_caps),
                "tenant_caps": {
                    tenant: dict(roles) for tenant, roles in self._tenant_caps.items()
                },
                "stats": dict(self._stats, active=len(self._sessions)),
            }

    def restore(self, state: dict) -> None:
        sessions, closed, caps, tenant_caps, stats = self._validate_snapshot(state)
        with self._lock:
            self._sessions = {}
            self._by_account = {}
            for row in sessions:
                session = Session(**{field: row[field] for field in _SESSION_FIELDS})
                self._sessions[session.session_id] = session
                self._by_account.setdefault(session.account, []).append(session.session_id)
            self._closed = {
                entry["session_id"]: dict(entry) for entry in closed
            }
            self._role_caps = dict(caps)
            self._tenant_caps = {tenant: dict(roles) for tenant, roles in tenant_caps.items()}
            self._stats = {name: stats[name] for name in _STAT_COUNTERS}
            self._log = []
            self._seq = 0
            for session_id in list(self._sessions) + list(self._closed):
                match = _SESSION_ID_PATTERN.fullmatch(session_id)
                if match:
                    self._seq = max(self._seq, int(match.group(1)))

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats, active=len(self._sessions))

    @staticmethod
    def _validate_cap(cap: int) -> None:
        if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
            raise SessionError("invalid_request")

    def _next_session_id(self) -> str:
        while True:
            self._seq += 1
            session_id = "sess-%06d" % self._seq
            if session_id not in self._sessions and session_id not in self._closed:
                return session_id

    def _close_session(self, session: Session, state: str, reason: str, moment: int) -> None:
        del self._sessions[session.session_id]
        ids = self._by_account.get(session.account)
        if ids is not None:
            ids.remove(session.session_id)
            if not ids:
                del self._by_account[session.account]
        self._closed[session.session_id] = {
            "session_id": session.session_id,
            "account": session.account,
            "state": state,
        }
        self._log.append(
            {
                "session_id": session.session_id,
                "account": session.account,
                "reason": reason,
                "at": moment,
            }
        )
        if state == "evicted":
            self._stats["evicted"] += 1

    @staticmethod
    def _validate_snapshot(state):
        def invalid():
            raise SessionError("snapshot_invalid")

        if not isinstance(state, dict):
            invalid()
        required = {"version", "sessions", "closed", "caps", "tenant_caps", "stats"}
        if not required.issubset(state):
            invalid()
        if state["version"] != SNAPSHOT_VERSION:
            invalid()
        sessions = state["sessions"]
        if not isinstance(sessions, list):
            invalid()
        for row in sessions:
            if not isinstance(row, dict) or any(field not in row for field in _SESSION_FIELDS):
                invalid()
        closed = state["closed"]
        if not isinstance(closed, list):
            invalid()
        for entry in closed:
            if not isinstance(entry, dict) or any(
                key not in entry for key in ("session_id", "account", "state")
            ):
                invalid()
            if entry["state"] not in _CLOSED_STATES:
                invalid()
        caps = state["caps"]
        if not isinstance(caps, dict):
            invalid()
        for role, cap in caps.items():
            if not isinstance(role, str) or isinstance(cap, bool) or not isinstance(cap, int):
                invalid()
        tenant_caps = state["tenant_caps"]
        if not isinstance(tenant_caps, dict):
            invalid()
        for tenant, roles in tenant_caps.items():
            if not isinstance(tenant, str) or not isinstance(roles, dict):
                invalid()
            for role, cap in roles.items():
                if not isinstance(role, str) or isinstance(cap, bool) or not isinstance(cap, int):
                    invalid()
        stats = state["stats"]
        if not isinstance(stats, dict):
            invalid()
        for name in _STAT_COUNTERS + ("active",):
            if name not in stats or isinstance(stats[name], bool) or not isinstance(
                stats[name], int
            ):
                invalid()
        return sessions, closed, caps, tenant_caps, stats


def _epoch(clock) -> int:
    if clock is None:
        return int(time.time())
    return int(clock())
