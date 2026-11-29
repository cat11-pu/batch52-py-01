"""Post-match commendations: per-match limits, mutual bonus, weekly honor decay."""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import replace
from dataclasses import dataclass
from datetime import date, datetime, timezone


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

KINDS = ("team", "opponent", "mvp")

SNAPSHOT_VERSION = 1

STATS_KEYS = (
    "commendations",
    "mutual_bonuses",
    "duplicates_rejected",
    "limit_rejected",
    "weeks_rolled",
    "penalties",
    "restores",
)


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _week_index(now) -> tuple:
    """Return (week_key, absolute_week_index) for a UTC natural (ISO) week."""
    if isinstance(now, str):
        text = now.strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            moment = datetime.fromisoformat(text)
        except ValueError as exc:
            raise CommendationError("COMMEND_INVALID", {"now": now}) from exc
    elif isinstance(now, datetime):
        moment = now
    elif _is_number(now):
        moment = datetime.fromtimestamp(now, tz=timezone.utc)
    else:
        raise CommendationError("COMMEND_INVALID", {"now": now})
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    moment = moment.astimezone(timezone.utc)
    iso_year, iso_week, _ = moment.isocalendar()
    key = f"{iso_year:04d}-W{iso_week:02d}"
    index = date.fromisocalendar(iso_year, iso_week, 1).toordinal() // 7
    return key, index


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
        self._match_counts: dict = {}
        self._pair_streak: dict = {}
        self._week: str | None = None
        self._week_index: int | None = None
        self._stats = {key: 0 for key in STATS_KEYS}

    def _bonus_factor(self, streak: int) -> float:
        """Decay the mutual bonus as a pair's mutual streak grows."""
        if streak <= 2:
            return 1.0
        if self.pair_threshold <= 2 or streak >= self.pair_threshold:
            return 0.0
        return (self.pair_threshold - streak) / (self.pair_threshold - 2)

    def commend(self, *, match_id: str, source_id: str, target_id: str,
                kind: str = "team", now: float = 0.0) -> CommendRecord:
        with self._lock:
            if (not isinstance(match_id, str) or not match_id.strip()
                    or not isinstance(source_id, str) or not source_id.strip()
                    or not isinstance(target_id, str) or not target_id.strip()
                    or kind not in KINDS):
                raise CommendationError(
                    "COMMEND_INVALID",
                    {"match_id": match_id, "source_id": source_id,
                     "target_id": target_id, "kind": kind})
            if source_id == target_id:
                raise CommendationError(
                    "COMMEND_SELF", {"player_id": source_id})
            key = (match_id, source_id, target_id)
            if key in self._seen:
                self._stats["duplicates_rejected"] += 1
                raise CommendationError("COMMEND_DUPLICATE", {"key": key})
            count_key = (match_id, source_id)
            if self._match_counts.get(count_key, 0) >= self.per_match_limit:
                self._stats["limit_rejected"] += 1
                raise CommendationError(
                    "COMMEND_LIMIT",
                    {"match_id": match_id, "source_id": source_id,
                     "limit": self.per_match_limit})

            if now is None and self._clock is not None:
                now = self._clock()

            mutual = (match_id, target_id, source_id) in self._seen
            bonus = 0.0
            if mutual:
                pair = tuple(sorted((source_id, target_id)))
                streak = self._pair_streak.get(pair, 0) + 1
                self._pair_streak[pair] = streak
                bonus = round(self.mutual_bonus * self._bonus_factor(streak), 2)
                points = round(self.base_points + bonus, 2)
            else:
                points = round(self.base_points, 2)

            record = CommendRecord(match_id=match_id, source_id=source_id,
                                   target_id=target_id, kind=kind,
                                   points=points, mutual=mutual, at=now)

            self._seen.add(key)
            self._match_counts[count_key] = self._match_counts.get(count_key, 0) + 1
            self._points[target_id] = round(
                self._points.get(target_id, 0.0) + points, 2)
            self._history.setdefault(
                target_id, deque(maxlen=self.history_limit)).append(record)
            self._stats["commendations"] += 1

            if mutual:
                self._points[source_id] = round(
                    self._points.get(source_id, 0.0) + bonus, 2)
                inbox = self._history.get(source_id)
                if inbox:
                    for index, prior in enumerate(inbox):
                        if (prior.match_id == match_id
                                and prior.source_id == target_id
                                and prior.target_id == source_id):
                            inbox[index] = replace(
                                prior, mutual=True,
                                points=round(prior.points + bonus, 2))
                            break
                self._stats["mutual_bonuses"] += 1

            return record

    def honor_points(self, player_id: str) -> float:
        with self._lock:
            return self._points.get(player_id, 0.0)

    def honor_level(self, player_id: str) -> str:
        points = self.honor_points(player_id)
        for name, threshold in LEVELS:
            if points >= threshold:
                return name
        return LEVELS[-1][0]

    def pair_streak(self, source_id: str, target_id: str) -> int:
        with self._lock:
            pair = tuple(sorted((source_id, target_id)))
            return self._pair_streak.get(pair, 0)

    def history(self, player_id: str) -> tuple:
        with self._lock:
            inbox = self._history.get(player_id)
            if not inbox:
                return ()
            return tuple(sorted(inbox, key=lambda record: record.at))

    def roll_week(self, *, now: str) -> int:
        key, index = _week_index(now)
        with self._lock:
            if self._week is None:
                self._week = key
                self._week_index = index
                return 0
            if index <= self._week_index:
                return 0
            for player_id in list(self._points):
                self._points[player_id] = round(
                    self._points[player_id] * self.weekly_factor, 2)
            self._week = key
            self._week_index = index
            self._stats["weeks_rolled"] += 1
            return 1

    def apply_penalty(self, *, player_id: str, points: float) -> float:
        with self._lock:
            if not _is_number(points) or points <= 0:
                raise CommendationError(
                    "COMMEND_INVALID", {"player_id": player_id,
                                        "points": points})
            remaining = round(
                max(0.0, self._points.get(player_id, 0.0) - points), 2)
            self._points[player_id] = remaining
            self._stats["penalties"] += 1
            return remaining

    @staticmethod
    def _record_to_dict(record: CommendRecord) -> dict:
        return {
            "match_id": record.match_id,
            "source_id": record.source_id,
            "target_id": record.target_id,
            "kind": record.kind,
            "points": record.points,
            "mutual": record.mutual,
            "at": record.at,
        }

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": SNAPSHOT_VERSION,
                "points": dict(self._points),
                "history": {
                    player_id: [self._record_to_dict(record) for record in inbox]
                    for player_id, inbox in self._history.items()
                },
                "seen": [list(key) for key in sorted(self._seen)],
                "pair_streak": [[a, b, streak] for (a, b), streak
                                in sorted(self._pair_streak.items())],
                "week": self._week,
                "stats": dict(self._stats),
            }

    @staticmethod
    def _parse_snapshot(state) -> dict:
        def invalid(detail):
            raise CommendationError("COMMEND_SNAPSHOT_INVALID", detail)

        if not isinstance(state, dict):
            invalid({"reason": "state must be a dict"})
        required = {"version", "points", "history", "seen",
                    "pair_streak", "week", "stats"}
        if not required.issubset(state):
            invalid({"reason": "missing keys",
                     "missing": sorted(required - set(state))})
        if state["version"] != SNAPSHOT_VERSION:
            invalid({"reason": "unsupported version",
                     "version": state["version"]})

        points = state["points"]
        if not isinstance(points, dict):
            invalid({"reason": "points must be a dict"})
        for player_id, value in points.items():
            if not isinstance(player_id, str) or not _is_number(value):
                invalid({"reason": "bad points entry", "player": player_id})

        history = state["history"]
        if not isinstance(history, dict):
            invalid({"reason": "history must be a dict"})
        record_fields = {"match_id": str, "source_id": str, "target_id": str,
                         "kind": str}
        for player_id, rows in history.items():
            if not isinstance(player_id, str) or not isinstance(rows, list):
                invalid({"reason": "bad history entry", "player": player_id})
            for row in rows:
                if not isinstance(row, dict):
                    invalid({"reason": "history rows must be dicts"})
                for field, ftype in record_fields.items():
                    if not isinstance(row.get(field), ftype):
                        invalid({"reason": "bad record field",
                                 "field": field})
                if not _is_number(row.get("points")) \
                        or not _is_number(row.get("at")) \
                        or not isinstance(row.get("mutual"), bool):
                    invalid({"reason": "bad record payload"})

        seen = state["seen"]
        if not isinstance(seen, list):
            invalid({"reason": "seen must be a list"})
        for entry in seen:
            if (not isinstance(entry, (list, tuple)) or len(entry) != 3
                    or not all(isinstance(part, str) for part in entry)):
                invalid({"reason": "bad seen entry", "entry": entry})

        pair_streak = state["pair_streak"]
        if not isinstance(pair_streak, list):
            invalid({"reason": "pair_streak must be a list"})
        for entry in pair_streak:
            if (not isinstance(entry, (list, tuple)) or len(entry) != 3
                    or not isinstance(entry[0], str)
                    or not isinstance(entry[1], str)
                    or not isinstance(entry[2], int)
                    or isinstance(entry[2], bool)):
                invalid({"reason": "bad pair_streak entry", "entry": entry})

        week = state["week"]
        if week is not None and not isinstance(week, str):
            invalid({"reason": "week must be a string or null"})

        stats = state["stats"]
        if not isinstance(stats, dict) \
                or any(key not in stats or not _is_number(stats[key])
                       for key in STATS_KEYS):
            invalid({"reason": "stats must contain all counters"})

        return {
            "points": {str(k): float(v) for k, v in points.items()},
            "history": history,
            "seen": seen,
            "pair_streak": pair_streak,
            "week": week,
            "stats": stats,
        }

    def restore(self, state: dict) -> None:
        parsed = self._parse_snapshot(state)
        with self._lock:
            self._points = dict(parsed["points"])
            self._history = {}
            for player_id, rows in parsed["history"].items():
                inbox = deque(maxlen=self.history_limit)
                for row in rows:
                    inbox.append(CommendRecord(
                        match_id=row["match_id"], source_id=row["source_id"],
                        target_id=row["target_id"], kind=row["kind"],
                        points=float(row["points"]), mutual=row["mutual"],
                        at=row["at"]))
                self._history[player_id] = inbox
            self._seen = {tuple(entry) for entry in parsed["seen"]}
            self._match_counts = {}
            for match_id, source_id, _ in self._seen:
                count_key = (match_id, source_id)
                self._match_counts[count_key] = \
                    self._match_counts.get(count_key, 0) + 1
            self._pair_streak = {}
            for first, second, streak in parsed["pair_streak"]:
                self._pair_streak[tuple(sorted((first, second)))] = streak
            self._week = parsed["week"]
            self._week_index = None
            if self._week is not None:
                self._week_index = \
                    self._week_to_date(self._week).toordinal() // 7
            self._stats = {key: int(parsed["stats"][key]) for key in STATS_KEYS}
            self._stats["restores"] += 1

    @staticmethod
    def _week_to_date(week: str) -> date:
        year_text, _, week_text = week.partition("-W")
        return date.fromisocalendar(int(year_text), int(week_text), 1)

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
