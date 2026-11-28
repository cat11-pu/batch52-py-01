"""Crop plot lifecycle accounting: growth, watering, stealing and withering.

Every plot moves through idle, growing, mature and withered. The mature
timestamp is booked once at planting time from server time; watering pulls it
earlier within a hard cap. Harvest, visitor steals and withering cleanup all
mutate the same remaining yield of a plot, so each plot is guarded by one
re-entrant lock and settled inside a single critical section.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

PLOT_IDLE = "idle"
PLOT_GROWING = "growing"
PLOT_MATURE = "mature"
PLOT_WITHERED = "withered"


class CropPlotError(ValueError):
    """Raised when a plot operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class PlotView:
    plot_id: str
    owner: str
    crop: str
    state: str
    planted_at: int
    mature_at: int
    remaining_yield: int
    waterings: int


@dataclass(frozen=True)
class HarvestResult:
    plot_id: str
    crop: str
    amount: int
    state: str


@dataclass(frozen=True)
class StealResult:
    plot_id: str
    visitor: str
    amount: int
    remaining_yield: int
    state: str


class CropPlotCycle:
    """Track plot states, remaining yield and per-visitor steal quotas."""

    def __init__(self, *, max_plots: int = 8, grow_seconds: int = 120,
                 water_boost_seconds: int = 30, max_waterings: int = 3,
                 min_grow_seconds: int = 10, wither_window_seconds: int = 180,
                 base_yield: int = 10, steal_amount: int = 3,
                 max_steals_per_day: int = 2, clock=None) -> None:
        self.max_plots = max_plots
        self.grow_seconds = grow_seconds
        self.water_boost_seconds = water_boost_seconds
        self.max_waterings = max_waterings
        self.min_grow_seconds = min_grow_seconds
        self.wither_window_seconds = wither_window_seconds
        self.base_yield = base_yield
        self.steal_amount = steal_amount
        self.max_steals_per_day = max_steals_per_day
        self._clock = clock
        self._lock = threading.RLock()

    def plant(self, plot_id: str, crop: str, *, owner: str, now: int) -> PlotView:
        raise NotImplementedError

    def water(self, plot_id: str, *, now: int) -> PlotView:
        raise NotImplementedError

    def status(self, plot_id: str, *, now: int) -> PlotView:
        raise NotImplementedError

    def harvest(self, plot_id: str, *, now: int) -> HarvestResult:
        raise NotImplementedError

    def steal(self, plot_id: str, visitor: str, *, now: int) -> StealResult:
        raise NotImplementedError

    def clear_withered(self, plot_id: str, *, now: int) -> bool:
        raise NotImplementedError

    def offline_advance(self, account: str, *, now: int) -> dict:
        raise NotImplementedError

    def plots(self, owner: str | None = None) -> list[PlotView]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
