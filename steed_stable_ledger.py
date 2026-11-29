"""Steed stable ledger: stamina spend per ride tick, feeding cooldown and daily training budget.

Stamina is spent per riding second, feeding restores a fixed amount per fodder
grade behind a server-time cooldown, and training grants a decreasing amount of
experience against a per-day cap. Released steeds return part of what was
actually invested and free a stable slot.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Mapping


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


@dataclass
class _Steed:
    steed_id: str
    quality: int
    stamina: int
    max_stamina: int
    exp_total: int = 0
    feed_ready_at: int = 0
    train_day: int | None = None
    trains_today: int = 0
    feed_invested: int = 0


_SNAPSHOT_VERSION = 1
_STAT_KEYS = (
    "acquired",
    "mounted",
    "dismounted",
    "ridden_seconds",
    "feed",
    "train",
    "released",
    "restores",
)
_STEED_STATE_KEYS = {
    "steed_id",
    "quality",
    "stamina",
    "max_stamina",
    "exp_total",
    "feed_ready_at",
    "feed_invested",
}
_TRAINING_STATE_KEYS = {"day", "count"}
_FODDER_RESTORE = {1: 10, 2: 20, 3: 30}
_REFERENCE_FODDER_RESTORE = 20


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_nonnegative_int(value: object) -> bool:
    return _is_int(value) and value >= 0


def _valid_id(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _utc_day(now: int) -> int:
    return now // 86_400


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
        self._steeds: dict[str, _Steed] = {}
        self._mounted: set[str] = set()
        self._stats: dict[str, int] = {key: 0 for key in _STAT_KEYS}

    @staticmethod
    def _validate_now(now: int) -> None:
        if not _is_nonnegative_int(now):
            raise SteedError("STEED_INVALID_REQUEST", "now")

    @staticmethod
    def _require_steed(steeds: Mapping[str, _Steed], steed_id: str) -> _Steed:
        if not _valid_id(steed_id):
            raise SteedError("STEED_UNKNOWN", steed_id)
        steed = steeds.get(steed_id)
        if steed is None:
            raise SteedError("STEED_UNKNOWN", steed_id)
        return steed

    def _view(self, steed: _Steed) -> SteedView:
        return SteedView(
            steed_id=steed.steed_id,
            quality=steed.quality,
            stamina=steed.stamina,
            max_stamina=steed.max_stamina,
            exp_total=steed.exp_total,
            mounted=steed.steed_id in self._mounted,
            feed_ready_at=steed.feed_ready_at,
            trains_today=steed.trains_today,
        )

    def _force_dismount(self, steed: _Steed) -> None:
        if steed.steed_id in self._mounted:
            self._mounted.remove(steed.steed_id)
            self._stats["dismounted"] += 1

    def acquire(self, steed_id: str, *, quality: int = 1,
                stamina: int | None = None, now: int) -> SteedView:
        with self._lock:
            if not _valid_id(steed_id):
                raise SteedError("STEED_INVALID_REQUEST", "steed_id")
            if not _is_int(quality) or not 1 <= quality <= 5:
                raise SteedError("STEED_INVALID_REQUEST", "quality")
            if stamina is None:
                stamina = self.max_stamina
            if not _is_int(stamina) or not 0 <= stamina <= self.max_stamina:
                raise SteedError("STEED_INVALID_REQUEST", "stamina")
            self._validate_now(now)

            if steed_id in self._steeds:
                raise SteedError("STEED_ALREADY_EXISTS", steed_id)
            if len(self._steeds) >= self.max_steeds:
                raise SteedError("STEED_STABLE_FULL", steed_id)

            feed_invested = (
                stamina + _REFERENCE_FODDER_RESTORE - 1
            ) // _REFERENCE_FODDER_RESTORE
            steed = _Steed(
                steed_id=steed_id,
                quality=quality,
                stamina=stamina,
                max_stamina=self.max_stamina,
                feed_invested=feed_invested,
            )
            self._steeds[steed_id] = steed
            self._stats["acquired"] += 1
            return self._view(steed)

    def mount(self, steed_id: str, *, now: int) -> bool:
        with self._lock:
            steed = self._require_steed(self._steeds, steed_id)
            self._validate_now(now)
            if steed.steed_id in self._mounted:
                raise SteedError("STEED_ALREADY_MOUNTED", steed_id)
            if steed.stamina <= 0:
                raise SteedError("STEED_EXHAUSTED", steed_id)
            self._mounted.add(steed.steed_id)
            self._stats["mounted"] += 1
            return True

    def dismount(self, steed_id: str) -> bool:
        with self._lock:
            steed = self._require_steed(self._steeds, steed_id)
            if steed.steed_id not in self._mounted:
                return False
            self._mounted.remove(steed.steed_id)
            self._stats["dismounted"] += 1
            return True

    def ride_tick(self, steed_id: str, seconds: int, *, now: int) -> RideResult:
        with self._lock:
            steed = self._require_steed(self._steeds, steed_id)
            if steed.steed_id not in self._mounted:
                raise SteedError("STEED_NOT_MOUNTED", steed_id)
            if not _is_int(seconds) or seconds <= 0:
                raise SteedError("STEED_INVALID_REQUEST", "seconds")
            self._validate_now(now)

            ridden_seconds = min(seconds, steed.stamina)
            distance = ridden_seconds * steed.quality * 5
            steed.stamina -= ridden_seconds
            self._stats["ridden_seconds"] += ridden_seconds
            if steed.stamina == 0:
                self._force_dismount(steed)

            return RideResult(
                steed_id=steed.steed_id,
                distance=distance,
                stamina_left=steed.stamina,
                mounted=steed.steed_id in self._mounted,
            )

    def feed(self, steed_id: str, fodder_quality: int, *, now: int) -> SteedView:
        with self._lock:
            steed = self._require_steed(self._steeds, steed_id)
            if not _is_int(fodder_quality) or fodder_quality not in _FODDER_RESTORE:
                raise SteedError("STEED_INVALID_REQUEST", "fodder_quality")
            self._validate_now(now)
            if now < steed.feed_ready_at:
                raise SteedError("STEED_FEED_COOLDOWN", steed.feed_ready_at)

            steed.stamina = min(
                steed.max_stamina,
                steed.stamina + _FODDER_RESTORE[fodder_quality],
            )
            steed.feed_ready_at = now + self.feed_cooldown_seconds
            steed.feed_invested += 1
            self._stats["feed"] += 1
            return self._view(steed)

    def train(self, steed_id: str, *, now: int) -> TrainResult:
        with self._lock:
            steed = self._require_steed(self._steeds, steed_id)
            self._validate_now(now)
            day = _utc_day(now)
            if steed.train_day != day:
                steed.train_day = day
                steed.trains_today = 0
            if steed.trains_today >= self.daily_train_cap:
                raise SteedError("STEED_TRAIN_CAP", steed.trains_today)

            exp_gained = max(0, 24 - 4 * (steed.trains_today + 1))
            steed.trains_today += 1
            steed.exp_total += exp_gained
            self._stats["train"] += 1
            return TrainResult(
                steed_id=steed.steed_id,
                exp_gained=exp_gained,
                exp_total=steed.exp_total,
                trains_today=steed.trains_today,
            )

    def release(self, steed_id: str) -> dict:
        with self._lock:
            steed = self._require_steed(self._steeds, steed_id)
            if steed.steed_id in self._mounted:
                raise SteedError("STEED_MOUNTED", steed_id)

            feed_refund = max(0, int(steed.feed_invested * self.release_refund_ratio))
            exp_refund = max(0, int(steed.exp_total * self.release_refund_ratio))
            refund = {
                "feed": min(feed_refund, steed.feed_invested),
                "exp": min(exp_refund, steed.exp_total),
            }
            del self._steeds[steed_id]
            self._stats["released"] += 1
            return refund

    def steed_view(self, steed_id: str) -> SteedView:
        with self._lock:
            return self._view(self._require_steed(self._steeds, steed_id))

    def stable(self) -> list[SteedView]:
        with self._lock:
            return [self._view(self._steeds[key]) for key in sorted(self._steeds)]

    def snapshot(self) -> dict:
        with self._lock:
            steeds = {
                key: {
                    "steed_id": steed.steed_id,
                    "quality": steed.quality,
                    "stamina": steed.stamina,
                    "max_stamina": steed.max_stamina,
                    "exp_total": steed.exp_total,
                    "feed_ready_at": steed.feed_ready_at,
                    "feed_invested": steed.feed_invested,
                }
                for key, steed in self._steeds.items()
            }
            training = {
                key: {
                    "day": steed.train_day,
                    "count": steed.trains_today,
                }
                for key, steed in self._steeds.items()
            }
            return {
                "version": _SNAPSHOT_VERSION,
                "steeds": steeds,
                "mounted": sorted(self._mounted),
                "training": training,
                "stats": dict(self._stats),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            parsed = self._parse_snapshot(state)
            self._steeds, self._mounted, restored_stats = parsed
            self._stats = restored_stats
            self._stats["restores"] += 1

    def _parse_snapshot(
        self, state: object
    ) -> tuple[dict[str, _Steed], set[str], dict[str, int]]:
        try:
            if not isinstance(state, Mapping):
                raise ValueError
            if set(state) != {"version", "steeds", "mounted", "training", "stats"}:
                raise ValueError
            if not _is_int(state["version"]) or state["version"] != _SNAPSHOT_VERSION:
                raise ValueError
            if not isinstance(state["steeds"], Mapping):
                raise ValueError
            if not isinstance(state["mounted"], (list, tuple)):
                raise ValueError
            if not isinstance(state["training"], Mapping):
                raise ValueError
            if not isinstance(state["stats"], Mapping):
                raise ValueError
            if len(state["steeds"]) > self.max_steeds:
                raise ValueError

            steeds: dict[str, _Steed] = {}
            for key, raw in state["steeds"].items():
                if not _valid_id(key) or not isinstance(raw, Mapping):
                    raise ValueError
                if set(raw) != _STEED_STATE_KEYS:
                    raise ValueError
                if raw["steed_id"] != key:
                    raise ValueError
                quality = raw["quality"]
                stamina = raw["stamina"]
                max_stamina = raw["max_stamina"]
                exp_total = raw["exp_total"]
                feed_ready_at = raw["feed_ready_at"]
                feed_invested = raw["feed_invested"]
                if not _is_int(quality) or not 1 <= quality <= 5:
                    raise ValueError
                if not _is_nonnegative_int(max_stamina):
                    raise ValueError
                if not _is_int(stamina) or not 0 <= stamina <= max_stamina:
                    raise ValueError
                if not _is_nonnegative_int(exp_total):
                    raise ValueError
                if not _is_nonnegative_int(feed_ready_at):
                    raise ValueError
                if not _is_nonnegative_int(feed_invested):
                    raise ValueError
                steeds[key] = _Steed(
                    steed_id=key,
                    quality=quality,
                    stamina=stamina,
                    max_stamina=max_stamina,
                    exp_total=exp_total,
                    feed_ready_at=feed_ready_at,
                    feed_invested=feed_invested,
                )

            mounted: set[str] = set()
            for steed_id in state["mounted"]:
                if not _valid_id(steed_id) or steed_id not in steeds or steed_id in mounted:
                    raise ValueError
                if steeds[steed_id].stamina <= 0:
                    raise ValueError
                mounted.add(steed_id)

            if set(state["training"]) != set(steeds):
                raise ValueError
            for key, raw in state["training"].items():
                if not isinstance(raw, Mapping) or set(raw) != _TRAINING_STATE_KEYS:
                    raise ValueError
                day = raw["day"]
                count = raw["count"]
                if day is not None and not _is_nonnegative_int(day):
                    raise ValueError
                if not _is_nonnegative_int(count) or count > self.daily_train_cap:
                    raise ValueError
                if day is None and count != 0:
                    raise ValueError
                steeds[key].train_day = day
                steeds[key].trains_today = count

            raw_stats = state["stats"]
            if set(raw_stats) != set(_STAT_KEYS):
                raise ValueError
            stats: dict[str, int] = {}
            for key in _STAT_KEYS:
                value = raw_stats[key]
                if not _is_nonnegative_int(value):
                    raise ValueError
                stats[key] = value

            return steeds, mounted, stats
        except (KeyError, TypeError, ValueError):
            raise SteedError("STEED_SNAPSHOT_INVALID") from None

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
