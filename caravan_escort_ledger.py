"""Escort caravan ledger: seeded raid waves, cargo durability and escort payouts."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class CaravanError(ValueError):
    """Raised when an escort operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class RaidWave:
    segment_index: int
    raider_hp: int
    cargo_damage: int
    opened_at: str
    resolved: bool = False
    repelled: bool = False


@dataclass(frozen=True)
class CaravanState:
    caravan_id: str
    owner: str
    route: tuple[str, ...]
    durability: int
    max_durability: int
    position: int
    status: str
    deposit: int
    created_at: str


@dataclass(frozen=True)
class AdvanceResult:
    segment_index: int
    wave: RaidWave
    position: int
    durability: int


@dataclass(frozen=True)
class Settlement:
    caravan_id: str
    status: str
    reason: str
    payout: int
    penalty_percent: int
    deposit_returned: int
    deposit_forfeited: int
    shares: tuple[tuple[str, int], ...]
    owner_amount: int
    elapsed_seconds: int
    duplicate: bool = False


class CaravanEscortLedger:
    """Track escort caravans, seeded raid waves, guard damage and settlements."""

    def __init__(self, *, seed: int = 20260101, deposit: int = 100,
                 grace_seconds: int = 300, overtime_limit_seconds: int = 1800,
                 max_caravans: int = 64) -> None:
        self.seed = seed
        self.deposit = deposit
        self.grace_seconds = grace_seconds
        self.overtime_limit_seconds = overtime_limit_seconds
        self.max_caravans = max_caravans
        self._lock = threading.RLock()

    def wave_damage(self, segment_index: int) -> int:
        raise NotImplementedError

    def create_caravan(self, *, caravan_id: str, owner: str, route,
                       cargo_durability: int, now: str) -> CaravanState:
        raise NotImplementedError

    def add_member(self, caravan_id: str, member: str) -> None:
        raise NotImplementedError

    def mark_member_offline(self, *, caravan_id: str, member: str, now: str) -> None:
        raise NotImplementedError

    def mark_member_online(self, *, caravan_id: str, member: str, now: str) -> None:
        raise NotImplementedError

    def advance(self, caravan_id: str, now: str) -> AdvanceResult:
        raise NotImplementedError

    def record_damage(self, *, caravan_id: str, guard_id: str, amount: int,
                      now: str) -> int:
        raise NotImplementedError

    def resolve_wave(self, caravan_id: str, now: str) -> RaidWave:
        raise NotImplementedError

    def contributions(self, caravan_id: str) -> tuple[tuple[str, int], ...]:
        raise NotImplementedError

    def caravan(self, caravan_id: str) -> CaravanState:
        raise NotImplementedError

    def deliver(self, caravan_id: str, now: str) -> Settlement:
        raise NotImplementedError

    def record_pause(self, *, start: str, end: str) -> None:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
