"""Idle-mode offline reward ledger: clamped duration, warehouse cap and mail fallback.

The ledger keeps one heartbeat per account, settles the offline span from
server time, and stores the pending balance per settlement session so that a
replayed claim can be answered without touching the warehouse twice. Anything
that does not fit into the warehouse is booked as a make-up mail instead of
being dropped.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass


class IdleError(ValueError):
    """Raised when an idle reward operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class OfflineSettlement:
    account: str
    session_id: str
    minutes: int
    gold: int
    material: int
    total_gold: int
    total_material: int


@dataclass(frozen=True)
class ClaimRecord:
    account: str
    session_id: str
    gold_stored: int
    material_stored: int
    gold_mailed: int
    material_mailed: int
    applied: bool


@dataclass(frozen=True)
class MailRecord:
    account: str
    mail_id: str
    gold: int
    material: int
    reason: str


class IdleOfflineLedger:
    """Settle offline income, store it under a hard warehouse cap, claim by session."""

    def __init__(self, *, gold_per_minute: int = 10, material_per_minute: int = 2,
                 max_offline_minutes: int = 720, warehouse_capacity: int = 5000,
                 clock=None) -> None:
        self.gold_per_minute = gold_per_minute
        self.material_per_minute = material_per_minute
        self.max_offline_minutes = max_offline_minutes
        self.warehouse_capacity = warehouse_capacity
        self._clock = clock
        self._lock = threading.RLock()

    def heartbeat(self, account: str, *, now: int) -> int:
        raise NotImplementedError

    def login(self, account: str, character: str, *, now: int,
              reported_minutes: int | None = None) -> OfflineSettlement:
        raise NotImplementedError

    def settle_offline(self, account: str, session_id: str, *, now: int,
                       reported_minutes: int | None = None) -> OfflineSettlement:
        raise NotImplementedError

    def claim(self, account: str, session_id: str) -> ClaimRecord:
        raise NotImplementedError

    def pending(self, account: str) -> dict:
        raise NotImplementedError

    def mailbox(self, account: str) -> list[MailRecord]:
        raise NotImplementedError

    def capacity_remaining(self, account: str) -> int:
        raise NotImplementedError

    def account_view(self, account: str) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
