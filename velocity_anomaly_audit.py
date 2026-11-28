"""Movement speed anomaly audit: sliding windows, state exemption, tiered enforcement."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class AuditError(ValueError):
    """Raised when an audit operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Sample:
    player_id: str
    t: float
    x: float
    y: float
    z: float
    state: str = "normal"
    client_report: bool = False


@dataclass(frozen=True)
class Violation:
    player_id: str
    at: float
    speed: float
    limit: float
    points: float


EXEMPT_STATES = ("mount", "teleport", "knockback", "vehicle")
ACTIVE_STATES = ("normal", "sprint")
TIERS = ("none", "warn", "kick", "ban")


class VelocityAnomalyAudit:
    """Accumulate position samples per player and derive violations and scores."""

    def __init__(self, *, speed_limit: float = 6.0, vertical_limit: float = 20.0,
                 window_size: int = 8, strikes: int = 3,
                 points_per_violation: float = 25.0,
                 decay_per_minute: float = 5.0, max_score: float = 100.0,
                 clock=None) -> None:
        self.speed_limit = speed_limit
        self.vertical_limit = vertical_limit
        self.window_size = window_size
        self.strikes = strikes
        self.points_per_violation = points_per_violation
        self.decay_per_minute = decay_per_minute
        self.max_score = max_score
        self._clock = clock
        self._lock = threading.RLock()
        self._players: dict = {}
        self._stats = {
            "samples": 0,
            "exempt_samples": 0,
            "client_rejected": 0,
            "violations": 0,
            "enforcements": 0,
            "online_seconds": 0.0,
        }

    def compute_speed(self, previous: Sample, current: Sample) -> float:
        raise NotImplementedError

    def compute_vertical_speed(self, previous: Sample, current: Sample) -> float:
        raise NotImplementedError

    def ingest(self, *, player_id: str, t: float, x: float, y: float, z: float,
               state: str = "normal", client_report: bool = False) -> bool:
        raise NotImplementedError

    def window(self, player_id: str) -> tuple:
        raise NotImplementedError

    def violations(self, player_id: str) -> tuple:
        raise NotImplementedError

    def violation_count(self, player_id: str) -> int:
        raise NotImplementedError

    def score(self, player_id: str) -> float:
        raise NotImplementedError

    def tier(self, player_id: str) -> str:
        raise NotImplementedError

    def add_online_time(self, player_id: str, seconds: float) -> float:
        raise NotImplementedError

    def apply_enforcement(self, player_id: str) -> str:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
