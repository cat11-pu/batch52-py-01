"""Steed stable ledger: stamina spend per ride tick, feeding cooldown and daily training budget.

Stamina is spent per riding second, feeding restores a fixed amount per fodder
grade behind a server-time cooldown, and training grants a decreasing amount of
experience against a per-day cap. Released steeds return part of what was
actually invested and free a stable slot.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass


class SteedError(ValueError):
    """Raised when a stable operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class SteedView:
    steed_id: str
    quality: int
    stamina: int
    max_stamina: int
    exp_total: int
    mounted: bool
    feed_ready_at: int
    trains_today: int


@dataclass(frozen=True)
class RideResult:
    steed_id: str
    distance: int
    stamina_left: int
    mounted: bool


@dataclass(frozen=True)
class TrainResult:
    steed_id: str
    exp_gained: int
    exp_total: int
    trains_today: int


class SteedStableLedger:
    """Book stamina, feed cooldowns and daily training for every steed."""

    def __init__(self, *, max_steeds: int = 6, max_stamina: int = 100,
                 feed_cooldown_seconds: int = 60, daily_train_cap: int = 5,
                 release_refund_ratio: float = 0.5, clock=None) -> None:
        self.max_steeds = max_steeds
        self.max_stamina = max_stamina
        self.feed_cooldown_seconds = feed_cooldown_seconds
        self.daily_train_cap = daily_train_cap
        self.release_refund_ratio = release_refund_ratio
        self._clock = clock
        self._lock = threading.RLock()

    def acquire(self, steed_id: str, *, quality: int = 1,
                stamina: int | None = None, now: int) -> SteedView:
        raise NotImplementedError

    def mount(self, steed_id: str, *, now: int) -> bool:
        raise NotImplementedError

    def dismount(self, steed_id: str) -> bool:
        raise NotImplementedError

    def ride_tick(self, steed_id: str, seconds: int, *, now: int) -> RideResult:
        raise NotImplementedError

    def feed(self, steed_id: str, fodder_quality: int, *, now: int) -> SteedView:
        raise NotImplementedError

    def train(self, steed_id: str, *, now: int) -> TrainResult:
        raise NotImplementedError

    def release(self, steed_id: str) -> dict:
        raise NotImplementedError

    def steed_view(self, steed_id: str) -> SteedView:
        raise NotImplementedError

    def stable(self) -> list[SteedView]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
