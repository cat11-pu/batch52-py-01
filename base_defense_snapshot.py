"""Async base defense: pinned snapshots, replay validation, shields and loot."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class DefenseError(ValueError):
    """Raised when a defense operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class BuildingState:
    kind: str
    level: int
    hp: int
    max_hp: int


@dataclass(frozen=True)
class BaseSnapshot:
    version: int
    owner_id: str
    buildings: tuple
    storage: tuple
    created_at: float


@dataclass(frozen=True)
class AttackResult:
    snapshot_version: int
    attacker_id: str
    defender_id: str
    destroyed: int
    loot: int
    valid: bool
    reason: str
    shield_granted: bool
    storage_left: int


class BaseDefenseSnapshot:
    """Keep versioned base snapshots and settle asynchronous attacks against them."""

    def __init__(self, *, loot_ratio: float = 0.2, shield_seconds: float = 28800.0,
                 attack_cooldown_seconds: float = 43200.0,
                 max_snapshots_per_base: int = 20, clock=None) -> None:
        self.loot_ratio = loot_ratio
        self.shield_seconds = shield_seconds
        self.attack_cooldown_seconds = attack_cooldown_seconds
        self.max_snapshots_per_base = max_snapshots_per_base
        self._clock = clock
        self._lock = threading.RLock()
        self._bases: dict = {}
        self._snapshots: dict = {}
        self._shields: dict = {}
        self._looted: dict = {}
        self._stats = {
            "bases": 0,
            "snapshots": 0,
            "attacks": 0,
            "invalid_replays": 0,
            "shields_granted": 0,
            "shields_broken": 0,
            "restores": 0,
        }

    def register_base(self, *, player_id: str, buildings, storage: dict,
                      now: float) -> BaseSnapshot:
        raise NotImplementedError

    def update_buildings(self, *, player_id: str, buildings,
                         now: float) -> BaseSnapshot:
        raise NotImplementedError

    def latest_snapshot(self, player_id: str) -> BaseSnapshot:
        raise NotImplementedError

    def get_snapshot(self, player_id: str, version: int) -> BaseSnapshot:
        raise NotImplementedError

    def start_attack(self, *, attacker_id: str, defender_id: str,
                     snapshot_version: int, now: float) -> BaseSnapshot:
        raise NotImplementedError

    def resolve_attack(self, *, attacker_id: str, defender_id: str,
                       snapshot_version: int, replay, damage: dict,
                       now: float) -> AttackResult:
        raise NotImplementedError

    def shield_remaining(self, player_id: str, *, now: float) -> int:
        raise NotImplementedError

    def grant_shield(self, *, player_id: str, seconds: float, now: float) -> int:
        raise NotImplementedError

    def storage_of(self, player_id: str) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
