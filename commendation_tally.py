"""Post-match commendations: per-match limits, mutual bonus, weekly honor decay."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class CommendationError(ValueError):
    """Raised when a commendation operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class CommendRecord:
    match_id: str
    source_id: str
    target_id: str
    kind: str
    points: float
    mutual: bool
    at: float


LEVELS = (("platinum", 100.0), ("gold", 50.0), ("silver", 20.0), ("bronze", 0.0))


class CommendationTally:
    """Accumulate match commendations into per-player honor points."""

    def __init__(self, *, base_points: float = 10.0, mutual_bonus: float = 5.0,
                 per_match_limit: int = 3, pair_threshold: int = 5,
                 weekly_factor: float = 0.5, history_limit: int = 50,
                 clock=None) -> None:
        self.base_points = base_points
        self.mutual_bonus = mutual_bonus
        self.per_match_limit = per_match_limit
        self.pair_threshold = pair_threshold
        self.weekly_factor = weekly_factor
        self.history_limit = history_limit
        self._clock = clock
        self._lock = threading.RLock()
        self._points: dict = {}
        self._history: dict = {}
        self._seen: set = set()
        self._pair_streak: dict = {}
        self._pair_match: dict = {}
        self._week: str | None = None
        self._stats = {
            "commendations": 0,
            "mutual_bonuses": 0,
            "duplicates_rejected": 0,
            "limit_rejected": 0,
            "weeks_rolled": 0,
            "penalties": 0,
            "restores": 0,
        }

    def commend(self, *, match_id: str, source_id: str, target_id: str,
                kind: str = "team", now: float = 0.0) -> CommendRecord:
        raise NotImplementedError

    def honor_points(self, player_id: str) -> float:
        raise NotImplementedError

    def honor_level(self, player_id: str) -> str:
        raise NotImplementedError

    def pair_streak(self, source_id: str, target_id: str) -> int:
        raise NotImplementedError

    def history(self, player_id: str) -> tuple:
        raise NotImplementedError

    def roll_week(self, *, now: str) -> int:
        raise NotImplementedError

    def apply_penalty(self, *, player_id: str, points: float) -> float:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
