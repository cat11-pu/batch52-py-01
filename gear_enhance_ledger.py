"""Gear enhancement ledger: banded rates, failure downgrade, charm protection, request idempotency."""

from __future__ import annotations

from dataclasses import dataclass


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
        self.luck_max = luck_max
        self.pity_threshold = pity_threshold
        self.rates = tuple(rates) if rates is not None else self.RATE_BANDS
        self._equipment = {}
        self._records = {}

    def register_equipment(self, equipment_id: str, *, level: int = 0) -> None:
        raise NotImplementedError

    def set_luck(self, equipment_id: str, luck: int) -> int:
        raise NotImplementedError

    def luck_of(self, equipment_id: str) -> int:
        raise NotImplementedError

    def grant_materials(self, equipment_id: str, *, gold: int = 0,
                        shards: int = 0) -> dict:
        raise NotImplementedError

    def grant_charm(self, equipment_id: str, n: int = 1) -> int:
        raise NotImplementedError

    def enhance(self, equipment_id: str, request_id: str, *,
                use_charm: bool = False, roll: int | None = None) -> EnhanceResult:
        raise NotImplementedError

    def preview(self, equipment_id: str, *, use_charm: bool = False,
                luck: int | None = None) -> EnhancePreview:
        raise NotImplementedError

    def record_for(self, request_id: str):
        raise NotImplementedError

    def history(self, equipment_id: str) -> tuple:
        raise NotImplementedError

    def level_of(self, equipment_id: str) -> int:
        raise NotImplementedError

    def pity_count(self, equipment_id: str) -> int:
        raise NotImplementedError

    def inventory(self, equipment_id: str) -> dict:
        raise NotImplementedError

    def charm_count(self, equipment_id: str) -> int:
        raise NotImplementedError

    def is_broken(self, equipment_id: str) -> bool:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
