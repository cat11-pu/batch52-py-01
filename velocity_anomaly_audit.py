"""Movement speed anomaly audit: sliding windows, state exemption, tiered enforcement."""

from __future__ import annotations

import math
import threading
from collections import deque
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
VALID_STATES = ACTIVE_STATES + EXEMPT_STATES
TIERS = ("none", "warn", "kick", "ban")

SNAPSHOT_VERSION = 1
STAT_KEYS = ("samples", "exempt_samples", "client_rejected",
             "violations", "enforcements", "online_seconds")
CONFIG_KEYS = ("speed_limit", "vertical_limit", "window_size", "strikes",
               "points_per_violation", "decay_per_minute", "max_score")
MAX_STORED_VIOLATIONS = 128


def _is_finite_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(value)


class _PlayerState:
    __slots__ = ("window", "consecutive", "score", "violations",
                 "violation_total", "last_enforcement",
                 "online_seconds", "decayed_minutes")

    def __init__(self) -> None:
        self.window = deque()
        self.consecutive = 0
        self.score = 0.0
        self.violations = deque(maxlen=MAX_STORED_VIOLATIONS)
        self.violation_total = 0
        self.last_enforcement = None
        self.online_seconds = 0.0
        self.decayed_minutes = 0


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
        self._stats = {key: 0.0 if key == "online_seconds" else 0
                       for key in STAT_KEYS}

    def _player(self, player_id: str, create: bool = False):
        state = self._players.get(player_id)
        if state is None and create:
            state = _PlayerState()
            state.window = deque(maxlen=self.window_size)
            self._players[player_id] = state
        return state

    def compute_speed(self, previous: Sample, current: Sample) -> float:
        dt = current.t - previous.t
        if dt <= 0:
            raise AuditError("AUDIT_T_SEQUENCE",
                             {"previous": previous.t, "current": current.t})
        dx = current.x - previous.x
        dz = current.z - previous.z
        return math.hypot(dx, dz) / dt

    def compute_vertical_speed(self, previous: Sample, current: Sample) -> float:
        dt = current.t - previous.t
        if dt <= 0:
            raise AuditError("AUDIT_T_SEQUENCE",
                             {"previous": previous.t, "current": current.t})
        return abs(current.y - previous.y) / dt

    def ingest(self, *, player_id: str, t: float, x: float, y: float, z: float,
               state: str = "normal", client_report: bool = False) -> bool:
        if not isinstance(player_id, str) or not player_id:
            raise AuditError("AUDIT_INVALID_SAMPLE", {"player_id": player_id})
        for name, value in (("t", t), ("x", x), ("y", y), ("z", z)):
            if not _is_finite_number(value):
                raise AuditError("AUDIT_INVALID_SAMPLE", {name: value})
        if state not in VALID_STATES:
            raise AuditError("AUDIT_INVALID_SAMPLE", {"state": state})

        with self._lock:
            if client_report:
                self._stats["client_rejected"] += 1
                return False

            player = self._player(player_id, create=True)
            if player.window and t <= player.window[-1].t:
                raise AuditError("AUDIT_T_SEQUENCE",
                                 {"last": player.window[-1].t, "t": t})

            sample = Sample(player_id=player_id, t=float(t), x=float(x),
                            y=float(y), z=float(z), state=state,
                            client_report=False)
            previous = player.window[-1] if player.window else None
            player.window.append(sample)
            self._stats["samples"] += 1

            if state in EXEMPT_STATES:
                self._stats["exempt_samples"] += 1
                player.consecutive = 0
                return True

            if previous is None or previous.state not in ACTIVE_STATES:
                player.consecutive = 0
                return True

            speed = self.compute_speed(previous, sample)
            if speed > self.speed_limit:
                player.consecutive += 1
                if player.consecutive >= self.strikes:
                    player.consecutive = 0
                    player.violation_total += 1
                    player.violations.append(Violation(
                        player_id=player_id, at=sample.t, speed=speed,
                        limit=self.speed_limit,
                        points=self.points_per_violation))
                    player.score = min(self.max_score,
                                       player.score + self.points_per_violation)
                    self._stats["violations"] += 1
            else:
                player.consecutive = 0
            return True

    def window(self, player_id: str) -> tuple:
        with self._lock:
            player = self._player(player_id)
            return tuple(player.window) if player else ()

    def violations(self, player_id: str) -> tuple:
        with self._lock:
            player = self._player(player_id)
            return tuple(player.violations) if player else ()

    def violation_count(self, player_id: str) -> int:
        with self._lock:
            player = self._player(player_id)
            return player.violation_total if player else 0

    def score(self, player_id: str) -> float:
        with self._lock:
            player = self._player(player_id)
            return player.score if player else 0.0

    def tier(self, player_id: str) -> str:
        score = self.score(player_id)
        if score <= 0.0:
            return "none"
        if score < 40.0:
            return "warn"
        if score < 80.0:
            return "kick"
        return "ban"

    def add_online_time(self, player_id: str, seconds: float) -> float:
        if not _is_finite_number(seconds) or seconds < 0:
            raise AuditError("AUDIT_INVALID_SAMPLE", {"seconds": seconds})
        with self._lock:
            player = self._player(player_id, create=True)
            player.online_seconds += seconds
            self._stats["online_seconds"] += seconds
            minutes = int(player.online_seconds // 60)
            elapsed = minutes - player.decayed_minutes
            if elapsed > 0:
                player.score = max(
                    0.0, player.score - elapsed * self.decay_per_minute)
                player.decayed_minutes = minutes
            return player.score

    def apply_enforcement(self, player_id: str) -> str:
        with self._lock:
            tier = self.tier(player_id)
            player = self._player(player_id)
            if player is not None and tier != "none" \
                    and tier != player.last_enforcement:
                player.last_enforcement = tier
                self._stats["enforcements"] += 1
            return tier

    def snapshot(self) -> dict:
        with self._lock:
            players = {}
            for pid, player in self._players.items():
                players[pid] = {
                    "window": [
                        {"player_id": s.player_id, "t": s.t, "x": s.x,
                         "y": s.y, "z": s.z, "state": s.state,
                         "client_report": s.client_report}
                        for s in player.window
                    ],
                    "consecutive": player.consecutive,
                    "score": player.score,
                    "violations": [
                        {"player_id": v.player_id, "at": v.at,
                         "speed": v.speed, "limit": v.limit,
                         "points": v.points}
                        for v in player.violations
                    ],
                    "violation_total": player.violation_total,
                    "last_enforcement": player.last_enforcement,
                    "online_seconds": player.online_seconds,
                    "decayed_minutes": player.decayed_minutes,
                }
            return {
                "version": SNAPSHOT_VERSION,
                "players": players,
                "stats": dict(self._stats),
                "config": {key: getattr(self, key) for key in CONFIG_KEYS},
            }

    def restore(self, state: dict) -> None:
        players, stats, config = self._validate_snapshot(state)
        with self._lock:
            for key, value in config.items():
                setattr(self, key, value)
            self._players = players
            self._stats = stats

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def _validate_snapshot(self, state):
        def invalid(detail):
            raise AuditError("AUDIT_SNAPSHOT_INVALID", detail)

        if not isinstance(state, dict):
            invalid({"reason": "not a mapping"})
        if state.get("version") != SNAPSHOT_VERSION:
            invalid({"reason": "bad version"})
        raw_players = state.get("players")
        raw_stats = state.get("stats")
        raw_config = state.get("config")
        if not isinstance(raw_players, dict):
            invalid({"reason": "players"})
        if not isinstance(raw_stats, dict) \
                or any(key not in raw_stats for key in STAT_KEYS) \
                or any(not isinstance(raw_stats[key], (int, float))
                       or isinstance(raw_stats[key], bool)
                       for key in STAT_KEYS):
            invalid({"reason": "stats"})
        if not isinstance(raw_config, dict) \
                or any(key not in raw_config for key in CONFIG_KEYS) \
                or any(not isinstance(raw_config[key], (int, float))
                       or isinstance(raw_config[key], bool)
                       for key in CONFIG_KEYS):
            invalid({"reason": "config"})

        players = {}
        window_size = int(raw_config["window_size"])
        for pid, entry in raw_players.items():
            if not isinstance(pid, str) or not pid or not isinstance(entry, dict):
                invalid({"reason": "player", "player_id": pid})
            try:
                raw_window = entry["window"]
                consecutive = entry["consecutive"]
                score = entry["score"]
                raw_violations = entry["violations"]
                violation_total = entry["violation_total"]
                last_enforcement = entry["last_enforcement"]
                online_seconds = entry["online_seconds"]
                decayed_minutes = entry["decayed_minutes"]
            except (KeyError, TypeError):
                invalid({"reason": "player fields", "player_id": pid})
            if not isinstance(raw_window, list) \
                    or not isinstance(raw_violations, list) \
                    or not isinstance(consecutive, int) \
                    or not isinstance(violation_total, int) \
                    or not isinstance(decayed_minutes, int) \
                    or not _is_finite_number(score) \
                    or not _is_finite_number(online_seconds) \
                    or not (last_enforcement is None
                            or last_enforcement in TIERS):
                invalid({"reason": "player fields", "player_id": pid})

            player = _PlayerState()
            player.window = deque(maxlen=window_size)
            for raw in raw_window:
                if not isinstance(raw, dict):
                    invalid({"reason": "sample", "player_id": pid})
                try:
                    sample = Sample(
                        player_id=raw["player_id"], t=raw["t"], x=raw["x"],
                        y=raw["y"], z=raw["z"], state=raw["state"],
                        client_report=bool(raw.get("client_report", False)))
                except (KeyError, TypeError):
                    invalid({"reason": "sample", "player_id": pid})
                if sample.state not in VALID_STATES or not all(
                        _is_finite_number(v)
                        for v in (sample.t, sample.x, sample.y, sample.z)):
                    invalid({"reason": "sample", "player_id": pid})
                player.window.append(sample)
            for raw in raw_violations:
                if not isinstance(raw, dict):
                    invalid({"reason": "violation", "player_id": pid})
                try:
                    player.violations.append(Violation(
                        player_id=raw["player_id"], at=raw["at"],
                        speed=raw["speed"], limit=raw["limit"],
                        points=raw["points"]))
                except (KeyError, TypeError):
                    invalid({"reason": "violation", "player_id": pid})
            player.consecutive = consecutive
            player.score = score
            player.violation_total = violation_total
            player.last_enforcement = last_enforcement
            player.online_seconds = online_seconds
            player.decayed_minutes = decayed_minutes
            players[pid] = player

        stats = {key: raw_stats[key] for key in STAT_KEYS}
        config = {key: raw_config[key] for key in CONFIG_KEYS}
        return players, stats, config
