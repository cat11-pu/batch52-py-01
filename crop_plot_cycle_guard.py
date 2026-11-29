"""Crop plot lifecycle accounting: growth, watering, stealing and withering.

Every plot moves through idle, growing, mature and withered. The mature
timestamp is booked once at planting time from server time; watering pulls it
earlier within a hard cap. Harvest, visitor steals and withering cleanup all
mutate the same remaining yield of a plot, so each plot is guarded by one
re-entrant lock and settled inside a single critical section.
"""

from __future__ import annotations

import copy
import threading
from dataclasses import dataclass

PLOT_IDLE = "idle"
PLOT_GROWING = "growing"
PLOT_MATURE = "mature"
PLOT_WITHERED = "withered"

_PLOT_STATES = frozenset({PLOT_IDLE, PLOT_GROWING, PLOT_MATURE, PLOT_WITHERED})
_SNAPSHOT_VERSION = 1
_STAT_KEYS = ("planted", "watered", "harvested", "stolen", "cleared")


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


@dataclass
class _Plot:
    plot_id: str
    owner: str
    crop: str
    state: str
    planted_at: int
    mature_at: int
    remaining_yield: int
    waterings: int


class CropPlotCycle:
    """Track plot states, remaining yield and per-visitor steal quotas."""

    def __init__(self, *, max_plots: int = 8, grow_seconds: int = 120,
                 water_boost_seconds: int = 30, max_waterings: int = 3,
                 min_grow_seconds: int = 10, wither_window_seconds: int = 180,
                 base_yield: int = 10, steal_amount: int = 3,
                 max_steals_per_day: int = 2, clock=None) -> None:
        self._require_int("max_plots", max_plots, minimum=1)
        self._require_int("grow_seconds", grow_seconds, minimum=0)
        self._require_int("water_boost_seconds", water_boost_seconds, minimum=0)
        self._require_int("max_waterings", max_waterings, minimum=0)
        self._require_int("min_grow_seconds", min_grow_seconds, minimum=0)
        self._require_int("wither_window_seconds", wither_window_seconds, minimum=0)
        self._require_int("base_yield", base_yield, minimum=1)
        self._require_int("steal_amount", steal_amount, minimum=1)
        self._require_int("max_steals_per_day", max_steals_per_day, minimum=0)
        if min_grow_seconds > grow_seconds:
            raise CropPlotError(
                "CROP_INVALID_REQUEST",
                {"field": "min_grow_seconds", "reason": "exceeds grow_seconds"},
            )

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
        self._plots: dict[str, _Plot] = {}
        self._plot_locks: dict[str, threading.RLock] = {}
        # Keyed by (visitor, plot_id, server-time day).
        self._steals: dict[tuple[str, str, int], int] = {}
        self._stats = {key: 0 for key in _STAT_KEYS}

    @staticmethod
    def _require_int(name: str, value: object, *, minimum: int | None = None) -> None:
        if isinstance(value, bool) or not isinstance(value, int):
            raise CropPlotError("CROP_INVALID_REQUEST", {"field": name})
        if minimum is not None and value < minimum:
            raise CropPlotError(
                "CROP_INVALID_REQUEST",
                {"field": name, "reason": "below_minimum", "minimum": minimum},
            )

    @staticmethod
    def _require_text(name: str, value: object) -> str:
        if not isinstance(value, str) or not value.strip():
            raise CropPlotError("CROP_INVALID_REQUEST", {"field": name})
        return value

    @classmethod
    def _require_time(cls, value: object) -> int:
        cls._require_int("now", value, minimum=0)
        return value

    def _require_plot(self, plot_id: str) -> _Plot:
        plot = self._plots.get(plot_id)
        if plot is None:
            raise CropPlotError("CROP_PLOT_NOT_FOUND", {"plot_id": plot_id})
        return plot

    def _plot_lock(self, plot_id: str) -> threading.RLock:
        lock = self._plot_locks.get(plot_id)
        if lock is None:
            lock = threading.RLock()
            self._plot_locks[plot_id] = lock
        return lock

    @staticmethod
    def _view(plot: _Plot) -> PlotView:
        return PlotView(
            plot_id=plot.plot_id,
            owner=plot.owner,
            crop=plot.crop,
            state=plot.state,
            planted_at=plot.planted_at,
            mature_at=plot.mature_at,
            remaining_yield=plot.remaining_yield,
            waterings=plot.waterings,
        )

    def _refresh(self, plot: _Plot, now: int) -> None:
        if plot.state == PLOT_GROWING and now >= plot.mature_at:
            plot.state = PLOT_MATURE
        if (plot.state == PLOT_MATURE
                and now > plot.mature_at + self.wither_window_seconds):
            plot.state = PLOT_WITHERED
            plot.remaining_yield = 0

    @staticmethod
    def _close_plot(plot: _Plot) -> None:
        plot.state = PLOT_IDLE
        plot.crop = ""
        plot.planted_at = 0
        plot.mature_at = 0
        plot.remaining_yield = 0
        plot.waterings = 0

    def _clear_steals_for_plot(self, plot_id: str) -> None:
        stale = [key for key in self._steals if key[1] == plot_id]
        for key in stale:
            del self._steals[key]

    def plant(self, plot_id: str, crop: str, *, owner: str, now: int) -> PlotView:
        plot_id = self._require_text("plot_id", plot_id)
        crop = self._require_text("crop", crop)
        owner = self._require_text("owner", owner)
        now = self._require_time(now)

        with self._lock:
            plot = self._plots.get(plot_id)
            if plot is not None:
                self._refresh(plot, now)
                if plot.state == PLOT_WITHERED:
                    raise CropPlotError("CROP_PLOT_WITHERED", {"plot_id": plot_id})
                if plot.state != PLOT_IDLE:
                    raise CropPlotError("CROP_PLOT_NOT_IDLE", {"plot_id": plot_id})
            elif len(self._plots) >= self.max_plots:
                raise CropPlotError(
                    "CROP_PLOT_LIMIT",
                    {"limit": self.max_plots, "plot_id": plot_id},
                )

            if plot is None:
                plot = _Plot(
                    plot_id=plot_id,
                    owner=owner,
                    crop=crop,
                    state=PLOT_GROWING,
                    planted_at=now,
                    mature_at=now + self.grow_seconds,
                    remaining_yield=self.base_yield,
                    waterings=0,
                )
                self._plots[plot_id] = plot
                self._plot_locks.setdefault(plot_id, threading.RLock())
            else:
                plot.owner = owner
                plot.crop = crop
                plot.state = PLOT_GROWING
                plot.planted_at = now
                plot.mature_at = now + self.grow_seconds
                plot.remaining_yield = self.base_yield
                plot.waterings = 0

            # Steal allowances are scoped to one planting, not the lifetime of
            # a reused plot slot.
            self._clear_steals_for_plot(plot_id)
            self._stats["planted"] += 1
            return self._view(plot)

    def water(self, plot_id: str, *, now: int) -> PlotView:
        plot_id = self._require_text("plot_id", plot_id)
        now = self._require_time(now)

        with self._lock:
            plot = self._require_plot(plot_id)
            with self._plot_lock(plot_id):
                self._refresh(plot, now)
                if plot.state != PLOT_GROWING:
                    raise CropPlotError(
                        "CROP_PLOT_NOT_GROWING",
                        {"plot_id": plot_id, "state": plot.state},
                    )
                if plot.waterings >= self.max_waterings:
                    raise CropPlotError(
                        "CROP_WATER_LIMIT",
                        {"plot_id": plot_id, "limit": self.max_waterings},
                    )

                plot.waterings += 1
                floor = plot.planted_at + self.min_grow_seconds
                accelerated = plot.mature_at - self.water_boost_seconds
                plot.mature_at = max(floor, accelerated)
                self._refresh(plot, now)
                self._stats["watered"] += 1
                return self._view(plot)

    def status(self, plot_id: str, *, now: int) -> PlotView:
        plot_id = self._require_text("plot_id", plot_id)
        now = self._require_time(now)

        with self._lock:
            plot = self._require_plot(plot_id)
            with self._plot_lock(plot_id):
                self._refresh(plot, now)
                return self._view(plot)

    def harvest(self, plot_id: str, *, now: int) -> HarvestResult:
        plot_id = self._require_text("plot_id", plot_id)
        now = self._require_time(now)

        with self._lock:
            plot = self._require_plot(plot_id)
            with self._plot_lock(plot_id):
                self._refresh(plot, now)
                if plot.state == PLOT_WITHERED:
                    raise CropPlotError("CROP_PLOT_WITHERED", {"plot_id": plot_id})
                if plot.state != PLOT_MATURE or plot.remaining_yield <= 0:
                    raise CropPlotError("CROP_PLOT_NOT_MATURE", {"plot_id": plot_id})

                crop = plot.crop
                amount = plot.remaining_yield
                self._stats["harvested"] += amount
                self._close_plot(plot)
                return HarvestResult(
                    plot_id=plot_id,
                    crop=crop,
                    amount=amount,
                    state=PLOT_IDLE,
                )

    def steal(self, plot_id: str, visitor: str, *, now: int) -> StealResult:
        plot_id = self._require_text("plot_id", plot_id)
        visitor = self._require_text("visitor", visitor)
        now = self._require_time(now)

        with self._lock:
            plot = self._require_plot(plot_id)
            with self._plot_lock(plot_id):
                self._refresh(plot, now)
                if plot.state == PLOT_WITHERED:
                    raise CropPlotError("CROP_PLOT_WITHERED", {"plot_id": plot_id})
                if plot.state != PLOT_MATURE or plot.remaining_yield <= 0:
                    raise CropPlotError("CROP_PLOT_NOT_MATURE", {"plot_id": plot_id})

                day = now // 86_400
                quota_key = (visitor, plot_id, day)
                used = self._steals.get(quota_key, 0)
                if used >= self.max_steals_per_day:
                    raise CropPlotError(
                        "CROP_STEAL_LIMIT",
                        {
                            "visitor": visitor,
                            "plot_id": plot_id,
                            "day": day,
                            "limit": self.max_steals_per_day,
                        },
                    )

                amount = min(self.steal_amount, plot.remaining_yield)
                plot.remaining_yield -= amount
                self._steals[quota_key] = used + 1
                self._stats["stolen"] += amount
                if plot.remaining_yield == 0:
                    self._close_plot(plot)
                return StealResult(
                    plot_id=plot_id,
                    visitor=visitor,
                    amount=amount,
                    remaining_yield=plot.remaining_yield,
                    state=plot.state,
                )

    def clear_withered(self, plot_id: str, *, now: int) -> bool:
        plot_id = self._require_text("plot_id", plot_id)
        now = self._require_time(now)

        with self._lock:
            plot = self._plots.get(plot_id)
            if plot is None:
                return False
            with self._plot_lock(plot_id):
                self._refresh(plot, now)
                if plot.state != PLOT_WITHERED:
                    return False
                self._close_plot(plot)
                self._stats["cleared"] += 1
                return True

    def offline_advance(self, account: str, *, now: int) -> dict:
        account = self._require_text("account", account)
        now = self._require_time(now)

        with self._lock:
            states = {}
            for plot_id, plot in self._plots.items():
                if plot.owner != account:
                    continue
                with self._plot_lock(plot_id):
                    self._refresh(plot, now)
                    states[plot_id] = plot.state
            return states

    def plots(self, owner: str | None = None) -> list[PlotView]:
        if owner is not None:
            owner = self._require_text("owner", owner)

        with self._lock:
            return [
                self._view(plot)
                for plot in self._plots.values()
                if owner is None or plot.owner == owner
            ]

    def snapshot(self) -> dict:
        with self._lock:
            plots = {
                plot_id: {
                    "plot_id": plot.plot_id,
                    "owner": plot.owner,
                    "crop": plot.crop,
                    "state": plot.state,
                    "planted_at": plot.planted_at,
                    "mature_at": plot.mature_at,
                    "remaining_yield": plot.remaining_yield,
                    "waterings": plot.waterings,
                }
                for plot_id, plot in self._plots.items()
            }
            steals = [
                {
                    "visitor": visitor,
                    "plot_id": plot_id,
                    "day": day,
                    "count": count,
                }
                for (visitor, plot_id, day), count in sorted(
                    self._steals.items(),
                    key=lambda item: (item[0][1], item[0][2], item[0][0]),
                )
            ]
            return copy.deepcopy({
                "version": _SNAPSHOT_VERSION,
                "plots": plots,
                "steals": steals,
                "stats": dict(self._stats),
            })

    def _snapshot_invalid(self, detail: object) -> None:
        raise CropPlotError("CROP_SNAPSHOT_INVALID", detail)

    @staticmethod
    def _snapshot_int(
        data: dict,
        field: str,
        *,
        minimum: int | None = None,
    ) -> int:
        value = data.get(field)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(field)
        if minimum is not None and value < minimum:
            raise ValueError(field)
        return value

    def _parse_snapshot(
        self,
        state: object,
    ) -> tuple[dict[str, _Plot], dict[tuple[str, str, int], int], dict[str, int]]:
        if not isinstance(state, dict):
            raise ValueError("snapshot")
        if set(state) != {"version", "plots", "steals", "stats"}:
            raise ValueError("keys")
        version = state.get("version")
        if isinstance(version, bool) or version != _SNAPSHOT_VERSION:
            raise ValueError("version")

        raw_plots = state.get("plots")
        if not isinstance(raw_plots, dict):
            raise ValueError("plots")
        plot_fields = {
            "plot_id",
            "owner",
            "crop",
            "state",
            "planted_at",
            "mature_at",
            "remaining_yield",
            "waterings",
        }
        parsed_plots: dict[str, _Plot] = {}
        for plot_id, raw in raw_plots.items():
            if not isinstance(plot_id, str) or not plot_id.strip():
                raise ValueError("plot_id")
            if not isinstance(raw, dict) or set(raw) != plot_fields:
                raise ValueError("plot")
            if raw.get("plot_id") != plot_id:
                raise ValueError("plot_id")
            owner = raw.get("owner")
            crop = raw.get("crop")
            plot_state = raw.get("state")
            if not isinstance(owner, str) or not owner.strip():
                raise ValueError("owner")
            if not isinstance(crop, str):
                raise ValueError("crop")
            if plot_state not in _PLOT_STATES:
                raise ValueError("state")

            planted_at = self._snapshot_int(raw, "planted_at", minimum=0)
            mature_at = self._snapshot_int(raw, "mature_at", minimum=0)
            remaining = self._snapshot_int(raw, "remaining_yield", minimum=0)
            waterings = self._snapshot_int(raw, "waterings", minimum=0)
            if waterings > self.max_waterings:
                raise ValueError("waterings")

            if plot_state == PLOT_IDLE:
                if (crop != "" or planted_at != 0 or mature_at != 0
                        or remaining != 0 or waterings != 0):
                    raise ValueError("idle")
            else:
                if not crop.strip() or planted_at <= 0:
                    raise ValueError("crop")
                if remaining > self.base_yield:
                    raise ValueError("remaining_yield")
                if mature_at < planted_at + self.min_grow_seconds:
                    raise ValueError("mature_at")
                if mature_at > planted_at + self.grow_seconds:
                    raise ValueError("mature_at")
                if plot_state == PLOT_WITHERED and remaining != 0:
                    raise ValueError("withered")
                if plot_state in {PLOT_GROWING, PLOT_MATURE} and remaining <= 0:
                    raise ValueError("remaining_yield")

            parsed_plots[plot_id] = _Plot(
                plot_id=plot_id,
                owner=owner,
                crop=crop,
                state=plot_state,
                planted_at=planted_at,
                mature_at=mature_at,
                remaining_yield=remaining,
                waterings=waterings,
            )

        raw_steals = state.get("steals")
        if not isinstance(raw_steals, list):
            raise ValueError("steals")
        parsed_steals: dict[tuple[str, str, int], int] = {}
        steal_fields = {"visitor", "plot_id", "day", "count"}
        for raw in raw_steals:
            if not isinstance(raw, dict) or set(raw) != steal_fields:
                raise ValueError("steal")
            visitor = raw.get("visitor")
            plot_id = raw.get("plot_id")
            if not isinstance(visitor, str) or not visitor.strip():
                raise ValueError("visitor")
            if not isinstance(plot_id, str) or plot_id not in parsed_plots:
                raise ValueError("steal_plot_id")
            day = self._snapshot_int(raw, "day", minimum=0)
            count = self._snapshot_int(raw, "count", minimum=1)
            if count > self.max_steals_per_day:
                raise ValueError("steal_count")
            key = (visitor, plot_id, day)
            if key in parsed_steals:
                raise ValueError("duplicate_steal")
            parsed_steals[key] = count

        raw_stats = state.get("stats")
        if not isinstance(raw_stats, dict) or set(raw_stats) != set(_STAT_KEYS):
            raise ValueError("stats")
        parsed_stats = {
            key: self._snapshot_int(raw_stats, key, minimum=0)
            for key in _STAT_KEYS
        }
        return parsed_plots, parsed_steals, parsed_stats

    def restore(self, state: dict) -> None:
        try:
            plots, steals, stats = self._parse_snapshot(state)
        except (TypeError, ValueError, KeyError) as exc:
            self._snapshot_invalid({"reason": str(exc)})

        with self._lock:
            self._plots = plots
            self._plot_locks = {
                plot_id: threading.RLock() for plot_id in plots
            }
            self._steals = steals
            self._stats = stats

    def stats(self) -> dict:
        with self._lock:
            return {key: self._stats[key] for key in _STAT_KEYS}
