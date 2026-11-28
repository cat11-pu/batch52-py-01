"""Stat reforge guard: locked slots, escalating daily cost, one-shot preview tokens."""

from __future__ import annotations

from dataclasses import dataclass


class ReforgeError(ValueError):
    """Raised when a reforge operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ReforgePreview:
    token: str
    equipment_id: str
    locked_slots: tuple
    candidates: tuple
    cost_shards: int
    day: str


@dataclass(frozen=True)
class ReforgeRecord:
    equipment_id: str
    day: str
    before: tuple
    after: tuple
    locked_slots: tuple
    cost_shards: int
    sequence: int


class StatReforgeGuard:
    """Equipment stat reforge with locks, daily cost ladder and preview tokens."""

    def __init__(self, *, slot_count: int = 4, max_locked: int = 2,
                 pool=("crit", "haste", "mastery", "versatility", "stamina"),
                 base_cost: int = 100, step_cost: int = 50,
                 lock_cost: int = 30, tz_offset_minutes: int = 480) -> None:
        self.slot_count = slot_count
        self.max_locked = max_locked
        self.pool = tuple(pool)
        self.base_cost = base_cost
        self.step_cost = step_cost
        self.lock_cost = lock_cost
        self.tz_offset_minutes = tz_offset_minutes
        self._equipment = {}
        self._tokens = {}
        self._sequence = 0

    def create_equipment(self, equipment_id: str, stats=None) -> tuple:
        raise NotImplementedError

    def grant_shards(self, equipment_id: str, n: int) -> int:
        raise NotImplementedError

    def shards_of(self, equipment_id: str) -> int:
        raise NotImplementedError

    def lock(self, equipment_id: str, slot_index: int) -> tuple:
        raise NotImplementedError

    def unlock(self, equipment_id: str, slot_index: int) -> tuple:
        raise NotImplementedError

    def locked_slots(self, equipment_id: str) -> tuple:
        raise NotImplementedError

    def day_key(self, at) -> str:
        raise NotImplementedError

    def cost_for(self, equipment_id: str, at) -> int:
        raise NotImplementedError

    def reforge_count_today(self, equipment_id: str, at) -> int:
        raise NotImplementedError

    def preview(self, equipment_id: str, *, at, seed: int | None = None) -> ReforgePreview:
        raise NotImplementedError

    def confirm(self, equipment_id: str, token: str) -> ReforgeRecord:
        raise NotImplementedError

    def rollback(self, equipment_id: str) -> tuple:
        raise NotImplementedError

    def stats_of(self, equipment_id: str) -> tuple:
        raise NotImplementedError

    def history(self, equipment_id: str) -> tuple:
        raise NotImplementedError

    def purge_tokens(self, at) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
