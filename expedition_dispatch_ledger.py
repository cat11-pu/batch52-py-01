"""Expedition dispatch ledger: seeded outcomes, party fatigue and recall payouts."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class ExpeditionError(ValueError):
    """Raised when an expedition operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Mission:
    mission_id: str
    party: tuple[str, ...]
    duration_seconds: int
    reward: int
    dispatched_at: str
    completes_at: str
    status: str
    success_chance: int
    roll: int


@dataclass(frozen=True)
class Settlement:
    mission_id: str
    status: str
    reward_paid: int
    chance: int
    roll: int
    duplicate: bool = False


@dataclass(frozen=True)
class RecallResult:
    mission_id: str
    status: str
    elapsed_seconds: int
    reward_paid: int
    tokens_left: int


class ExpeditionDispatchLedger:
    """Track expedition missions, hero fatigue, seeded rolls and recall payouts."""

    BASE_CHANCE = 80
    MIN_CHANCE = 5
    MAX_CHANCE = 95

    def __init__(self, *, seed: int = 4174, max_active: int = 3,
                 recall_tokens: int = 2, max_fatigue: int = 50) -> None:
        self.seed = seed
        self.max_active = max_active
        self.recall_tokens = recall_tokens
        self.max_fatigue = max_fatigue
        self.tokens_left = recall_tokens
        self._lock = threading.RLock()

    def mission_roll(self, mission_id: str) -> int:
        raise NotImplementedError

    def preview_chance(self, party) -> int:
        raise NotImplementedError

    def success_chance(self, mission_id: str) -> int:
        raise NotImplementedError

    def dispatch(self, *, mission_id: str, party, duration_seconds: int,
                 reward: int, now: str) -> Mission:
        raise NotImplementedError

    def mission(self, mission_id: str) -> Mission:
        raise NotImplementedError

    def active_missions(self) -> tuple[str, ...]:
        raise NotImplementedError

    def hero_busy(self, hero: str) -> bool:
        raise NotImplementedError

    def fatigue(self, hero: str) -> int:
        raise NotImplementedError

    def rest(self, hero: str, minutes: int) -> int:
        raise NotImplementedError

    def complete(self, mission_id: str, now: str) -> Settlement:
        raise NotImplementedError

    def recall(self, mission_id: str, now: str) -> RecallResult:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
