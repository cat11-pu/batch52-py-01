"""Gear enhancement ledger: banded rates, failure downgrade, charm protection, request idempotency."""

from __future__ import annotations

import random
import threading
from dataclasses import dataclass, field
from typing import Any


class EnhanceError(ValueError):
    """Raised when an enhancement request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class EnhanceResult:
    request_id: str
    equipment_id: str
    level_before: int
    level_after: int
    success: bool
    roll: int
    rate: int
    forced: bool
    charm_consumed: bool
    broken: bool
    pity_after: int


@dataclass(frozen=True)
class EnhancePreview:
    equipment_id: str
    level: int
    base_rate: int
    effective_rate: int
    downgrade_steps: int
    break_possible: bool
    gold_cost: int
    shard_cost: int
    pity_count: int


@dataclass
class _Equipment:
    level: int
    luck: int = 0
    gold: int = 0
    shards: int = 0
    charms: int = 0
    pity: int = 0
    broken: bool = False
    history: list[EnhanceResult] = field(default_factory=list)
    lock: Any = field(default_factory=threading.RLock, repr=False)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class GearEnhanceLedger:
    """Per-equipment enhancement ledger with material, charm and pity bookkeeping."""

    MAX_LEVEL = 15
    RATE_BANDS = (
        (0, 2, 95),
        (3, 5, 80),
        (6, 8, 60),
        (9, 11, 40),
        (12, 14, 20),
    )

    def __init__(self, *, luck_max: int = 20, pity_threshold: int = 4,
                 rates=None) -> None:
        if not _is_int(luck_max) or luck_max < 0:
            raise ValueError("luck_max must be a non-negative integer")
        if not _is_int(pity_threshold) or pity_threshold < 0:
            raise ValueError("pity_threshold must be a non-negative integer")

        self.luck_max = luck_max
        self.pity_threshold = pity_threshold
        self.rates = self._normalize_rates(self.RATE_BANDS if rates is None else rates)
        self._equipment: dict[str, _Equipment] = {}
        self._records: dict[str, EnhanceResult] = {}
        self._pending: dict[str, threading.Event] = {}
        self._registry_lock = threading.RLock()
        self._request_lock = threading.RLock()

    @staticmethod
    def _normalize_rates(rates) -> tuple[tuple[int, int, int], ...]:
        if isinstance(rates, dict):
            per_level = {}
            for level, rate in rates.items():
                if not _is_int(level) or not 0 <= level <= GearEnhanceLedger.MAX_LEVEL:
                    raise ValueError("rate table levels must be between 0 and 15")
                if not _is_int(rate) or not 0 <= rate <= 100:
                    raise ValueError("rate must be between 0 and 100")
                per_level[level] = rate
            if not per_level:
                raise ValueError("at least one rate band is required")

            def default_rate(level: int) -> int:
                lookup_level = min(level, GearEnhanceLedger.MAX_LEVEL - 1)
                for low, high, rate in GearEnhanceLedger.RATE_BANDS:
                    if low <= lookup_level <= high:
                        return rate
                raise ValueError("invalid default rate table")

            entries = [
                (level, level, per_level.get(level, default_rate(level)))
                for level in range(GearEnhanceLedger.MAX_LEVEL + 1)
            ]
        else:
            try:
                entries = list(rates)
            except (TypeError, ValueError) as exc:
                raise ValueError("rates must be an iterable of (low, high, rate)") from exc

        normalized = []
        for entry in entries:
            if not isinstance(entry, (tuple, list)) or len(entry) != 3:
                raise ValueError("each rate band must contain low, high and rate")
            low, high, rate = entry
            if not all(_is_int(value) for value in (low, high, rate)):
                raise ValueError("rate band values must be integers")
            if low < 0 or high < low or low > GearEnhanceLedger.MAX_LEVEL:
                raise ValueError("invalid rate band")
            if rate < 0 or rate > 100:
                raise ValueError("rate must be between 0 and 100")
            normalized.append((low, high, rate))
        if not normalized:
            raise ValueError("at least one rate band is required")
        return tuple(normalized)

    def _require_equipment(self, equipment_id: str) -> _Equipment:
        with self._registry_lock:
            equipment = self._equipment.get(equipment_id)
        if equipment is None:
            raise EnhanceError("UNKNOWN_EQUIPMENT", equipment_id)
        return equipment

    def _base_rate(self, level: int) -> int:
        for lookup_level in (level, self.MAX_LEVEL - 1):
            for low, high, rate in self.rates:
                if low <= lookup_level <= high:
                    return rate
            if level < self.MAX_LEVEL:
                break
        raise EnhanceError("INVALID_RATES", level)

    @staticmethod
    def _costs(level: int) -> tuple[int, int]:
        return 100 + 40 * level, 1 + level // 5

    @staticmethod
    def _failure_effects(level: int) -> tuple[int, bool]:
        if level <= 5:
            return 0, False
        if level <= 9:
            return 1, False
        if level <= 11:
            return 2, False
        return 0, True

    def _clamp_luck(self, luck: int) -> int:
        return max(0, min(luck, self.luck_max))

    def _claim_request(self, request_id: str):
        while True:
            with self._request_lock:
                record = self._records.get(request_id)
                if record is not None:
                    return record, None
                event = self._pending.get(request_id)
                if event is None:
                    event = threading.Event()
                    self._pending[request_id] = event
                    return None, event
            event.wait()

    def _finish_request(self, request_id: str, event: threading.Event,
                        record: EnhanceResult | None = None) -> None:
        with self._request_lock:
            if record is not None:
                self._records[request_id] = record
            if self._pending.get(request_id) is event:
                del self._pending[request_id]
            event.set()

    def register_equipment(self, equipment_id: str, *, level: int = 0) -> None:
        if not _is_int(level) or not 0 <= level <= self.MAX_LEVEL:
            raise EnhanceError("INVALID_LEVEL", level)
        with self._registry_lock:
            if equipment_id not in self._equipment:
                self._equipment[equipment_id] = _Equipment(level=level)

    def set_luck(self, equipment_id: str, luck: int) -> int:
        equipment = self._require_equipment(equipment_id)
        if not _is_int(luck):
            raise EnhanceError("INVALID_LUCK", luck)
        with equipment.lock:
            equipment.luck = self._clamp_luck(luck)
            return equipment.luck

    def luck_of(self, equipment_id: str) -> int:
        equipment = self._require_equipment(equipment_id)
        with equipment.lock:
            return equipment.luck

    def grant_materials(self, equipment_id: str, *, gold: int = 0,
                        shards: int = 0) -> dict:
        equipment = self._require_equipment(equipment_id)
        if not _is_int(gold) or not _is_int(shards):
            raise EnhanceError("INVALID_MATERIAL_AMOUNT")
        with equipment.lock:
            equipment.gold += gold
            equipment.shards += shards
            return {"gold": equipment.gold, "shards": equipment.shards}

    def grant_charm(self, equipment_id: str, n: int = 1) -> int:
        equipment = self._require_equipment(equipment_id)
        if not _is_int(n):
            raise EnhanceError("INVALID_CHARM_AMOUNT", n)
        with equipment.lock:
            equipment.charms += n
            return equipment.charms

    def enhance(self, equipment_id: str, request_id: str, *,
                use_charm: bool = False, roll: int | None = None) -> EnhanceResult:
        existing, event = self._claim_request(request_id)
        if existing is not None:
            return existing

        committed = False
        try:
            equipment = self._require_equipment(equipment_id)
            with equipment.lock:
                with self._request_lock:
                    existing = self._records.get(request_id)
                if existing is not None:
                    return existing

                if equipment.level >= self.MAX_LEVEL:
                    raise EnhanceError("LEVEL_MAX", equipment_id)
                if roll is not None and (not _is_int(roll) or not 0 <= roll < 100):
                    raise EnhanceError("INVALID_ROLL", roll)
                if use_charm and equipment.charms <= 0:
                    raise EnhanceError("NO_CHARM", equipment_id)

                gold_cost, shard_cost = self._costs(equipment.level)
                if equipment.gold < gold_cost or equipment.shards < shard_cost:
                    raise EnhanceError(
                        "INSUFFICIENT_MATERIALS",
                        {"gold": equipment.gold, "shards": equipment.shards},
                    )

                if roll is None:
                    roll = random.randrange(100)

                level_before = equipment.level
                base_rate = self._base_rate(level_before)
                effective_rate = min(100, base_rate + equipment.luck)
                forced = equipment.pity >= self.pity_threshold
                success = forced or roll < effective_rate

                if success:
                    level_after = min(self.MAX_LEVEL, level_before + 1)
                    pity_after = 0
                    charm_consumed = False
                    broken = equipment.broken
                else:
                    pity_after = equipment.pity + 1
                    if use_charm:
                        level_after = level_before
                        charm_consumed = True
                        broken = equipment.broken
                    else:
                        charm_consumed = False
                        if level_before <= 5:
                            level_after = level_before
                            broken = equipment.broken
                        elif level_before <= 9:
                            level_after = level_before - 1
                            broken = equipment.broken
                        elif level_before <= 11:
                            level_after = level_before - 2
                            broken = equipment.broken
                        else:
                            level_after = 0
                            broken = True

                result = EnhanceResult(
                    request_id=request_id,
                    equipment_id=equipment_id,
                    level_before=level_before,
                    level_after=level_after,
                    success=success,
                    roll=roll,
                    rate=effective_rate,
                    forced=forced,
                    charm_consumed=charm_consumed,
                    broken=broken,
                    pity_after=pity_after,
                )

                equipment.gold -= gold_cost
                equipment.shards -= shard_cost
                if charm_consumed:
                    equipment.charms -= 1
                equipment.level = level_after
                equipment.pity = pity_after
                equipment.broken = broken
                equipment.history.append(result)

                self._finish_request(request_id, event, result)
                committed = True
                return result
        finally:
            if not committed:
                self._finish_request(request_id, event)

    def preview(self, equipment_id: str, *, use_charm: bool = False,
                luck: int | None = None) -> EnhancePreview:
        equipment = self._require_equipment(equipment_id)
        if luck is not None and not _is_int(luck):
            raise EnhanceError("INVALID_LUCK", luck)
        with equipment.lock:
            level = equipment.level
            base_rate = self._base_rate(level)
            effective_luck = equipment.luck if luck is None else self._clamp_luck(luck)
            effective_rate = min(100, base_rate + effective_luck)
            downgrade_steps, break_possible = self._failure_effects(level)
            if use_charm:
                downgrade_steps = 0
                break_possible = False
            gold_cost, shard_cost = self._costs(level)
            return EnhancePreview(
                equipment_id=equipment_id,
                level=level,
                base_rate=base_rate,
                effective_rate=effective_rate,
                downgrade_steps=downgrade_steps,
                break_possible=break_possible,
                gold_cost=gold_cost,
                shard_cost=shard_cost,
                pity_count=equipment.pity,
            )

    def record_for(self, request_id: str):
        with self._request_lock:
            return self._records.get(request_id)

    def history(self, equipment_id: str) -> tuple:
        equipment = self._require_equipment(equipment_id)
        with equipment.lock:
            return tuple(equipment.history)

    def level_of(self, equipment_id: str) -> int:
        equipment = self._require_equipment(equipment_id)
        with equipment.lock:
            return equipment.level

    def pity_count(self, equipment_id: str) -> int:
        equipment = self._require_equipment(equipment_id)
        with equipment.lock:
            return equipment.pity

    def inventory(self, equipment_id: str) -> dict:
        equipment = self._require_equipment(equipment_id)
        with equipment.lock:
            return {"gold": equipment.gold, "shards": equipment.shards}

    def charm_count(self, equipment_id: str) -> int:
        equipment = self._require_equipment(equipment_id)
        with equipment.lock:
            return equipment.charms

    def is_broken(self, equipment_id: str) -> bool:
        equipment = self._require_equipment(equipment_id)
        with equipment.lock:
            return equipment.broken

    @staticmethod
    def _result_to_state(result: EnhanceResult) -> dict:
        return {
            "request_id": result.request_id,
            "equipment_id": result.equipment_id,
            "level_before": result.level_before,
            "level_after": result.level_after,
            "success": result.success,
            "roll": result.roll,
            "rate": result.rate,
            "forced": result.forced,
            "charm_consumed": result.charm_consumed,
            "broken": result.broken,
            "pity_after": result.pity_after,
        }

    def _equipment_to_state(self, equipment: _Equipment) -> dict:
        return {
            "level": equipment.level,
            "luck": equipment.luck,
            "gold": equipment.gold,
            "shards": equipment.shards,
            "charms": equipment.charms,
            "pity": equipment.pity,
            "broken": equipment.broken,
            "history": [self._result_to_state(result) for result in equipment.history],
        }

    @staticmethod
    def _parse_result(raw: object) -> EnhanceResult:
        if not isinstance(raw, dict):
            raise EnhanceError("SNAPSHOT_INVALID")

        request_id = raw.get("request_id")
        equipment_id = raw.get("equipment_id")
        level_before = raw.get("level_before")
        level_after = raw.get("level_after")
        success = raw.get("success")
        roll = raw.get("roll")
        rate = raw.get("rate")
        forced = raw.get("forced")
        charm_consumed = raw.get("charm_consumed")
        broken = raw.get("broken")
        pity_after = raw.get("pity_after")

        if not isinstance(request_id, str) or not isinstance(equipment_id, str):
            raise EnhanceError("SNAPSHOT_INVALID")
        if not all(_is_int(value) for value in
                   (level_before, level_after, roll, rate, pity_after)):
            raise EnhanceError("SNAPSHOT_INVALID")
        if not all(isinstance(value, bool) for value in
                   (success, forced, charm_consumed, broken)):
            raise EnhanceError("SNAPSHOT_INVALID")
        if not 0 <= level_before <= GearEnhanceLedger.MAX_LEVEL:
            raise EnhanceError("SNAPSHOT_INVALID")
        if not 0 <= level_after <= GearEnhanceLedger.MAX_LEVEL:
            raise EnhanceError("SNAPSHOT_INVALID")
        if not 0 <= roll < 100 or not 0 <= rate <= 100 or pity_after < 0:
            raise EnhanceError("SNAPSHOT_INVALID")

        return EnhanceResult(
            request_id=request_id,
            equipment_id=equipment_id,
            level_before=level_before,
            level_after=level_after,
            success=success,
            roll=roll,
            rate=rate,
            forced=forced,
            charm_consumed=charm_consumed,
            broken=broken,
            pity_after=pity_after,
        )

    def snapshot(self) -> dict:
        with self._registry_lock:
            items = sorted(self._equipment.items(),
                           key=lambda item: str(item[0]))
            locks = [equipment.lock for _, equipment in items]
            for lock in locks:
                lock.acquire()
            try:
                with self._request_lock:
                    equipment_state = {
                        equipment_id: self._equipment_to_state(equipment)
                        for equipment_id, equipment in items
                    }
                    records_state = {
                        request_id: self._result_to_state(result)
                        for request_id, result in self._records.items()
                    }
                    return {
                        "version": 1,
                        "config": {
                            "luck_max": self.luck_max,
                            "pity_threshold": self.pity_threshold,
                            "rates": [list(band) for band in self.rates],
                        },
                        "equipment": equipment_state,
                        "records": records_state,
                    }
            finally:
                for lock in reversed(locks):
                    lock.release()

    def _parse_snapshot(self, state: object) -> tuple[
            int, int, tuple[tuple[int, int, int], ...],
            dict[str, _Equipment], dict[str, EnhanceResult]]:
        if not isinstance(state, dict):
            raise EnhanceError("SNAPSHOT_INVALID")
        version = state.get("version", 1)
        if not _is_int(version) or version != 1:
            raise EnhanceError("SNAPSHOT_INVALID")

        config = state.get("config", {})
        if not isinstance(config, dict):
            raise EnhanceError("SNAPSHOT_INVALID")
        luck_max = config.get("luck_max", self.luck_max)
        pity_threshold = config.get("pity_threshold", self.pity_threshold)
        if not _is_int(luck_max) or luck_max < 0:
            raise EnhanceError("SNAPSHOT_INVALID")
        if not _is_int(pity_threshold) or pity_threshold < 0:
            raise EnhanceError("SNAPSHOT_INVALID")
        try:
            rates = self._normalize_rates(config.get("rates", self.rates))
        except (TypeError, ValueError) as exc:
            raise EnhanceError("SNAPSHOT_INVALID") from exc

        raw_equipment = state.get("equipment")
        raw_records = state.get("records")
        if not isinstance(raw_equipment, dict) or not isinstance(raw_records, dict):
            raise EnhanceError("SNAPSHOT_INVALID")

        equipment_dict: dict[str, _Equipment] = {}
        history_records: dict[str, EnhanceResult] = {}
        for equipment_id, raw in raw_equipment.items():
            if not isinstance(equipment_id, str) or not isinstance(raw, dict):
                raise EnhanceError("SNAPSHOT_INVALID")
            level = raw.get("level")
            luck = raw.get("luck")
            gold = raw.get("gold")
            shards = raw.get("shards")
            charms = raw.get("charms")
            pity = raw.get("pity")
            broken = raw.get("broken")
            raw_history = raw.get("history")
            if not all(_is_int(value) for value in
                       (level, luck, gold, shards, charms, pity)):
                raise EnhanceError("SNAPSHOT_INVALID")
            if not isinstance(broken, bool) or not isinstance(raw_history, list):
                raise EnhanceError("SNAPSHOT_INVALID")
            if not 0 <= level <= self.MAX_LEVEL:
                raise EnhanceError("SNAPSHOT_INVALID")
            if not 0 <= luck <= luck_max:
                raise EnhanceError("SNAPSHOT_INVALID")
            if gold < 0 or shards < 0 or charms < 0 or pity < 0:
                raise EnhanceError("SNAPSHOT_INVALID")

            history = []
            for raw_result in raw_history:
                result = self._parse_result(raw_result)
                if result.equipment_id != equipment_id:
                    raise EnhanceError("SNAPSHOT_INVALID")
                if result.request_id in history_records:
                    raise EnhanceError("SNAPSHOT_INVALID")
                history_records[result.request_id] = result
                history.append(result)
            equipment_dict[equipment_id] = _Equipment(
                level=level,
                luck=luck,
                gold=gold,
                shards=shards,
                charms=charms,
                pity=pity,
                broken=broken,
                history=history,
            )

        records: dict[str, EnhanceResult] = {}
        for request_id, raw_result in raw_records.items():
            if not isinstance(request_id, str):
                raise EnhanceError("SNAPSHOT_INVALID")
            result = self._parse_result(raw_result)
            if result.request_id != request_id:
                raise EnhanceError("SNAPSHOT_INVALID")
            records[request_id] = result

        if records != history_records:
            raise EnhanceError("SNAPSHOT_INVALID")

        return luck_max, pity_threshold, rates, equipment_dict, records

    def restore(self, state: dict) -> None:
        luck_max, pity_threshold, rates, equipment, records = \
            self._parse_snapshot(state)

        with self._registry_lock:
            existing_items = sorted(self._equipment.items(),
                                    key=lambda item: str(item[0]))
            locks = [equipment_item.lock for _, equipment_item in existing_items]
            for lock in locks:
                lock.acquire()
            try:
                with self._request_lock:
                    self.luck_max = luck_max
                    self.pity_threshold = pity_threshold
                    self.rates = rates
                    self._equipment = equipment
                    self._records = records
            finally:
                for lock in reversed(locks):
                    lock.release()
