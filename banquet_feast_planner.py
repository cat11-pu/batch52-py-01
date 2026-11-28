"""Guild banquet planner: dish slots, shared buffs, expiry settlement and refunds."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class BanquetError(ValueError):
    """Raised when a banquet operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class DishSlot:
    slot_index: int
    dish_name: str
    quality: int
    contributor: str


@dataclass(frozen=True)
class BuffGrant:
    player_id: str
    banquet_id: str
    power: int
    starts_at: float
    ends_at: float


@dataclass(frozen=True)
class BanquetState:
    banquet_id: str
    guild_id: str
    host_id: str
    status: str
    started_at: float
    ends_at: float
    cost: int
    slot_count: int


@dataclass(frozen=True)
class Settlement:
    banquet_id: str
    guild_id: str
    status: str
    unique_dishes: int
    gift_total: int


class BanquetFeastPlanner:
    """Track guild banquets from opening through settlement."""

    def __init__(self, *, slot_count: int = 6, duration_seconds: float = 1800.0,
                 base_cost: int = 1200, refund_per_minute: int = 20,
                 gift_per_dish: int = 30, clock=None) -> None:
        self.slot_count = slot_count
        self.duration_seconds = duration_seconds
        self.base_cost = base_cost
        self.refund_per_minute = refund_per_minute
        self.gift_per_dish = gift_per_dish
        self._clock = clock
        self._lock = threading.RLock()
        self._funds: dict = {}
        self._banquets: dict = {}
        self._sequence = 0
        self._stats = {
            "opened": 0,
            "dishes_added": 0,
            "joined": 0,
            "cancelled": 0,
            "settled": 0,
            "restores": 0,
        }

    def set_guild_funds(self, guild_id: str, amount: int) -> int:
        raise NotImplementedError

    def guild_funds(self, guild_id: str) -> int:
        raise NotImplementedError

    def open_banquet(self, *, guild_id: str, host_id: str, now: float) -> BanquetState:
        raise NotImplementedError

    def banquet(self, guild_id: str):
        raise NotImplementedError

    def add_dish(self, *, guild_id: str, slot_index: int, dish_name: str,
                 quality: int, contributor: str, now: float) -> DishSlot:
        raise NotImplementedError

    def slot_view(self, guild_id: str) -> tuple:
        raise NotImplementedError

    def buff_table(self, guild_id: str) -> dict:
        raise NotImplementedError

    def join(self, *, guild_id: str, player_id: str, buff_seconds: float,
             now: float) -> BuffGrant:
        raise NotImplementedError

    def buff_grant(self, guild_id: str, player_id: str):
        raise NotImplementedError

    def buff_remaining(self, guild_id: str, player_id: str, *, now: float) -> int:
        raise NotImplementedError

    def cancel(self, *, guild_id: str, now: float) -> int:
        raise NotImplementedError

    def settle(self, *, guild_id: str, now: float) -> Settlement:
        raise NotImplementedError

    def contributor_gifts(self, guild_id: str, contributor: str) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
