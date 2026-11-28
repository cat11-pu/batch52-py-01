"""注销账号标识的墓碑保留：变体归一、按类型分期限与司法保留优先。"""

from __future__ import annotations

import threading
from dataclasses import dataclass

DAY_SECONDS = 86400
DEFAULT_KIND_RETENTION = {"email": 180, "username": 90}


class TombstoneError(ValueError):
    """墓碑操作被拒绝时抛出，调用方按 code 分支处理。"""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Tombstone:
    tombstone_id: str
    identifier: str
    kind: str
    owner_account: str | None
    reason: str
    created_at: int
    closed_at: int
    expires_at: int
    released_at: int | None
    legal_hold: bool
    hold_case: str | None


@dataclass(frozen=True)
class ReservationVerdict:
    identifier: str
    kind: str
    status: str
    remaining_seconds: int
    tombstone: Tombstone | None


@dataclass(frozen=True)
class ReleaseRecord:
    tombstone_id: str
    identifier: str
    kind: str
    released_at: int
    reason: str


class IdentifierTombstoneRegistry:
    """登记注销标识的墓碑，并在注册入口判定占用。"""

    def __init__(
        self,
        *,
        kind_retention: dict | None = None,
        max_tombstones: int = 1000,
    ) -> None:
        self.kind_retention = dict(kind_retention or DEFAULT_KIND_RETENTION)
        self.max_tombstones = max_tombstones
        self._lock = threading.RLock()

    def reserve(
        self,
        identifier: str,
        *,
        kind: str,
        closed_at: int,
        owner_account: str | None = None,
        reason: str = "account_closed",
    ) -> Tombstone:
        raise NotImplementedError

    def is_reserved(self, identifier: str, *, kind: str, at: int) -> bool:
        raise NotImplementedError

    def check_registration(self, identifier: str, *, kind: str, at: int) -> ReservationVerdict:
        raise NotImplementedError

    def retention_for(self, kind: str) -> int:
        raise NotImplementedError

    def mark_legal_hold(self, identifier: str, *, kind: str, case_id: str, at: int) -> Tombstone:
        raise NotImplementedError

    def extend(
        self,
        identifier: str,
        *,
        kind: str,
        until: int,
        reason: str,
        authority: str,
        at: int,
    ) -> Tombstone:
        raise NotImplementedError

    def release_expired(self, at: int) -> tuple:
        raise NotImplementedError

    def release_records(self, *, identifier: str | None = None) -> tuple:
        raise NotImplementedError

    def mine(self, owner_account: str) -> tuple:
        raise NotImplementedError

    def tombstone_for(self, identifier: str, *, kind: str) -> Tombstone:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
