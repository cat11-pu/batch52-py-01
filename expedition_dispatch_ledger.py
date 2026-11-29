"""Expedition dispatch ledger: seeded outcomes, party fatigue and recall payouts."""

from __future__ import annotations

import copy
import threading
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta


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
    _STATUSES = frozenset({"running", "succeeded", "failed", "cancelled"})
    _STAT_KEYS = (
        "dispatched",
        "succeeded",
        "failed",
        "recalled",
        "reward_paid",
        "recall_reward_paid",
        "rest_points",
    )
    _MISSION_KEYS = frozenset(Mission.__dataclass_fields__)
    _SNAPSHOT_KEYS = frozenset(
        {"version", "missions", "fatigue", "tokens_left", "stats"}
    )

    def __init__(self, *, seed: int = 4174, max_active: int = 3,
                 recall_tokens: int = 2, max_fatigue: int = 50) -> None:
        if type(seed) is not int:
            raise ExpeditionError("EXPEDITION_INVALID", "seed")
        for name, value in (
            ("max_active", max_active),
            ("recall_tokens", recall_tokens),
            ("max_fatigue", max_fatigue),
        ):
            if type(value) is not int or value < 0:
                raise ExpeditionError("EXPEDITION_INVALID", name)

        self.seed = seed
        self.max_active = max_active
        self.recall_tokens = recall_tokens
        self.max_fatigue = max_fatigue
        self.tokens_left = recall_tokens
        self._lock = threading.RLock()
        self._missions: dict[str, Mission] = {}
        self._fatigue: dict[str, int] = {}
        self._stats = {key: 0 for key in self._STAT_KEYS}

    @staticmethod
    def _invalid(detail: object) -> ExpeditionError:
        return ExpeditionError("EXPEDITION_INVALID", detail)

    @staticmethod
    def _snapshot_invalid(detail: object) -> ExpeditionError:
        return ExpeditionError("EXPEDITION_SNAPSHOT_INVALID", detail)

    @classmethod
    def _validate_mission_id(cls, mission_id: object) -> str:
        if not isinstance(mission_id, str) or not mission_id.strip():
            raise cls._invalid("mission_id")
        return mission_id

    @classmethod
    def _validate_hero(cls, hero: object) -> str:
        if not isinstance(hero, str) or not hero.strip():
            raise cls._invalid("hero")
        return hero

    @classmethod
    def _normalize_party(cls, party: object) -> tuple[str, ...]:
        if isinstance(party, (str, bytes)):
            raise cls._invalid("party")
        try:
            heroes = tuple(party)
        except (TypeError, ValueError) as exc:
            raise cls._invalid("party") from exc
        if not heroes:
            raise cls._invalid("party")
        for hero in heroes:
            cls._validate_hero(hero)
        if len(set(heroes)) != len(heroes):
            raise cls._invalid("party")
        return heroes

    @classmethod
    def _parse_timestamp(cls, value: object, detail: object) -> datetime:
        if not isinstance(value, str):
            raise cls._invalid(detail)
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise cls._invalid(detail) from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise cls._invalid(detail)
        return parsed

    @staticmethod
    def _validate_duration(value: object) -> int:
        if type(value) is not int or not 1 <= value <= 7200:
            raise ExpeditionDispatchLedger._invalid("duration_seconds")
        return value

    @staticmethod
    def _validate_reward(value: object) -> int:
        if type(value) is not int or value <= 0:
            raise ExpeditionDispatchLedger._invalid("reward")
        return value

    def _mission_locked(self, mission_id: str) -> Mission:
        try:
            return self._missions[mission_id]
        except (KeyError, TypeError) as exc:
            raise ExpeditionError("EXPEDITION_UNKNOWN", mission_id) from exc

    def _hero_busy_locked(self, hero: str) -> bool:
        return any(
            mission.status == "running" and hero in mission.party
            for mission in self._missions.values()
        )

    def _running_count_locked(self) -> int:
        return sum(
            mission.status == "running"
            for mission in self._missions.values()
        )

    def _chance_locked(self, heroes: tuple[str, ...]) -> int:
        highest_fatigue = max(self._fatigue.get(hero, 0) for hero in heroes)
        chance = self.BASE_CHANCE - highest_fatigue * 2
        return min(self.MAX_CHANCE, max(self.MIN_CHANCE, chance))

    def mission_roll(self, mission_id: str) -> int:
        self._validate_mission_id(mission_id)
        return (
            self.seed * 31
            + len(mission_id) * 17
            + sum(ord(character) for character in mission_id)
        ) % 100

    def preview_chance(self, party) -> int:
        heroes = self._normalize_party(party)
        with self._lock:
            return self._chance_locked(heroes)

    def success_chance(self, mission_id: str) -> int:
        with self._lock:
            return self._mission_locked(mission_id).success_chance

    def dispatch(self, *, mission_id: str, party, duration_seconds: int,
                 reward: int, now: str) -> Mission:
        self._validate_mission_id(mission_id)
        with self._lock:
            if mission_id in self._missions:
                raise ExpeditionError("EXPEDITION_DUPLICATE", mission_id)

            heroes = self._normalize_party(party)
            duration_seconds = self._validate_duration(duration_seconds)
            reward = self._validate_reward(reward)
            dispatched_at = self._parse_timestamp(now, "now")

            for hero in heroes:
                if self._hero_busy_locked(hero):
                    raise ExpeditionError("EXPEDITION_HERO_BUSY", hero)
            if self._running_count_locked() >= self.max_active:
                raise ExpeditionError("EXPEDITION_CAPACITY", mission_id)

            success_chance = self._chance_locked(heroes)
            roll = self.mission_roll(mission_id)
            completes_at = (
                dispatched_at + timedelta(seconds=duration_seconds)
            ).isoformat()
            mission = Mission(
                mission_id=mission_id,
                party=heroes,
                duration_seconds=duration_seconds,
                reward=reward,
                dispatched_at=now,
                completes_at=completes_at,
                status="running",
                success_chance=success_chance,
                roll=roll,
            )

            fatigue_gain = 3 + duration_seconds // 600
            for hero in heroes:
                current = self._fatigue.get(hero, 0)
                self._fatigue[hero] = min(
                    self.max_fatigue, current + fatigue_gain
                )
            self._missions[mission_id] = mission
            self._stats["dispatched"] += 1
            return mission

    def mission(self, mission_id: str) -> Mission:
        with self._lock:
            return self._mission_locked(mission_id)

    def active_missions(self) -> tuple[str, ...]:
        with self._lock:
            running = [
                mission
                for mission in self._missions.values()
                if mission.status == "running"
            ]
            running.sort(
                key=lambda mission: (
                    self._parse_timestamp(
                        mission.completes_at, "completes_at"
                    ),
                    mission.mission_id,
                )
            )
            return tuple(mission.mission_id for mission in running)

    def hero_busy(self, hero: str) -> bool:
        if not isinstance(hero, str) or not hero.strip():
            return False
        with self._lock:
            return self._hero_busy_locked(hero)

    def fatigue(self, hero: str) -> int:
        if not isinstance(hero, str) or not hero.strip():
            return 0
        with self._lock:
            return self._fatigue.get(hero, 0)

    def rest(self, hero: str, minutes: int) -> int:
        self._validate_hero(hero)
        if type(minutes) is not int or minutes <= 0:
            raise self._invalid("minutes")
        with self._lock:
            current = self._fatigue.get(hero, 0)
            if current < self.max_fatigue and self._hero_busy_locked(hero):
                raise ExpeditionError("EXPEDITION_HERO_BUSY", hero)
            recovered = max(0, current - minutes)
            self._fatigue[hero] = recovered
            self._stats["rest_points"] += minutes
            return recovered

    def complete(self, mission_id: str, now: str) -> Settlement:
        with self._lock:
            mission = self._mission_locked(mission_id)
            now_dt = self._parse_timestamp(now, "now")

            if mission.status != "running":
                if mission.status == "cancelled":
                    paid = 0
                else:
                    paid = (
                        mission.reward
                        if mission.status == "succeeded"
                        else 0
                    )
                return Settlement(
                    mission_id=mission.mission_id,
                    status=mission.status,
                    reward_paid=paid,
                    chance=mission.success_chance,
                    roll=mission.roll,
                    duplicate=True,
                )

            completes_at = self._parse_timestamp(
                mission.completes_at, "completes_at"
            )
            if now_dt < completes_at:
                raise ExpeditionError("EXPEDITION_NOT_DUE", mission_id)

            succeeded = mission.roll < mission.success_chance
            status = "succeeded" if succeeded else "failed"
            reward_paid = mission.reward if succeeded else 0
            self._missions[mission_id] = replace(mission, status=status)
            if succeeded:
                self._stats["succeeded"] += 1
                self._stats["reward_paid"] += reward_paid
            else:
                self._stats["failed"] += 1

            return Settlement(
                mission_id=mission_id,
                status=status,
                reward_paid=reward_paid,
                chance=mission.success_chance,
                roll=mission.roll,
            )

    def recall(self, mission_id: str, now: str) -> RecallResult:
        with self._lock:
            mission = self._mission_locked(mission_id)
            if mission.status != "running":
                raise ExpeditionError("EXPEDITION_NOT_ACTIVE", mission_id)

            now_dt = self._parse_timestamp(now, "now")
            dispatched_at = self._parse_timestamp(
                mission.dispatched_at, "dispatched_at"
            )
            completes_at = self._parse_timestamp(
                mission.completes_at, "completes_at"
            )
            if now_dt >= completes_at:
                raise ExpeditionError("EXPEDITION_NOT_ACTIVE", mission_id)
            if now_dt < dispatched_at:
                raise self._invalid("now")
            if self.tokens_left <= 0:
                raise ExpeditionError("EXPEDITION_NO_TOKEN", mission_id)

            elapsed_seconds = int((now_dt - dispatched_at).total_seconds())
            reward_paid = (
                mission.reward * elapsed_seconds // mission.duration_seconds
            )

            self.tokens_left -= 1
            self._missions[mission_id] = replace(
                mission, status="cancelled"
            )
            self._stats["recalled"] += 1
            self._stats["recall_reward_paid"] += reward_paid
            return RecallResult(
                mission_id=mission_id,
                status="cancelled",
                elapsed_seconds=elapsed_seconds,
                reward_paid=reward_paid,
                tokens_left=self.tokens_left,
            )

    def snapshot(self) -> dict:
        with self._lock:
            state = {
                "version": 1,
                "missions": {
                    mission_id: asdict(self._missions[mission_id])
                    for mission_id in sorted(self._missions)
                },
                "fatigue": dict(self._fatigue),
                "tokens_left": self.tokens_left,
                "stats": dict(self._stats),
            }
            return copy.deepcopy(state)

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                missions, fatigue, tokens_left, stats = (
                    self._decode_snapshot(state)
                )
            except ExpeditionError as exc:
                if exc.code == "EXPEDITION_SNAPSHOT_INVALID":
                    raise
                raise self._snapshot_invalid(str(exc)) from exc
            except Exception as exc:
                raise self._snapshot_invalid(str(exc)) from exc

            self._missions = missions
            self._fatigue = fatigue
            self.tokens_left = tokens_left
            self._stats = stats

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def _decode_snapshot(
        self, state: object
    ) -> tuple[dict[str, Mission], dict[str, int], int, dict[str, int]]:
        if not isinstance(state, dict):
            raise self._snapshot_invalid("state")
        if not self._SNAPSHOT_KEYS.issubset(state):
            raise self._snapshot_invalid("missing_fields")

        version = state["version"]
        if type(version) is not int or version != 1:
            raise self._snapshot_invalid("version")

        raw_missions = state["missions"]
        raw_fatigue = state["fatigue"]
        raw_tokens = state["tokens_left"]
        raw_stats = state["stats"]
        if not isinstance(raw_missions, dict):
            raise self._snapshot_invalid("missions")
        if not isinstance(raw_fatigue, dict):
            raise self._snapshot_invalid("fatigue")
        if type(raw_tokens) is not int:
            raise self._snapshot_invalid("tokens_left")
        if not 0 <= raw_tokens <= self.recall_tokens:
            raise self._snapshot_invalid("tokens_left")
        if not isinstance(raw_stats, dict):
            raise self._snapshot_invalid("stats")
        if set(raw_stats) != set(self._STAT_KEYS):
            raise self._snapshot_invalid("stats")

        stats: dict[str, int] = {}
        for key in self._STAT_KEYS:
            value = raw_stats[key]
            if type(value) is not int or value < 0:
                raise self._snapshot_invalid(key)
            stats[key] = value

        fatigue: dict[str, int] = {}
        for hero, value in raw_fatigue.items():
            if not isinstance(hero, str) or not hero.strip():
                raise self._snapshot_invalid("fatigue")
            if (
                type(value) is not int
                or value < 0
                or value > self.max_fatigue
            ):
                raise self._snapshot_invalid("fatigue")
            fatigue[hero] = value

        missions: dict[str, Mission] = {}
        running_heroes: set[str] = set()
        running_count = 0
        for mission_id, raw_mission in raw_missions.items():
            if not isinstance(mission_id, str) or not mission_id.strip():
                raise self._snapshot_invalid("mission_id")
            if not isinstance(raw_mission, dict):
                raise self._snapshot_invalid(mission_id)
            if not self._MISSION_KEYS.issubset(raw_mission):
                raise self._snapshot_invalid(mission_id)
            if raw_mission["mission_id"] != mission_id:
                raise self._snapshot_invalid(mission_id)

            party = self._normalize_party(raw_mission["party"])
            duration_seconds = self._validate_duration(
                raw_mission["duration_seconds"]
            )
            reward = self._validate_reward(raw_mission["reward"])
            status = raw_mission["status"]
            if status not in self._STATUSES:
                raise self._snapshot_invalid("status")
            chance = raw_mission["success_chance"]
            roll = raw_mission["roll"]
            if (
                type(chance) is not int
                or not self.MIN_CHANCE <= chance <= self.MAX_CHANCE
            ):
                raise self._snapshot_invalid("success_chance")
            if type(roll) is not int or not 0 <= roll < 100:
                raise self._snapshot_invalid("roll")

            dispatched_at = raw_mission["dispatched_at"]
            completes_at = raw_mission["completes_at"]
            dispatched_dt = self._parse_timestamp(
                dispatched_at, "dispatched_at"
            )
            completes_dt = self._parse_timestamp(
                completes_at, "completes_at"
            )
            if completes_dt != dispatched_dt + timedelta(
                seconds=duration_seconds
            ):
                raise self._snapshot_invalid("completes_at")

            mission = Mission(
                mission_id=mission_id,
                party=party,
                duration_seconds=duration_seconds,
                reward=reward,
                dispatched_at=dispatched_at,
                completes_at=completes_at,
                status=status,
                success_chance=chance,
                roll=roll,
            )
            if status == "running":
                running_count += 1
                for hero in party:
                    if hero in running_heroes:
                        raise self._snapshot_invalid("duplicate_hero")
                    running_heroes.add(hero)
            missions[mission_id] = mission

        if running_count > self.max_active:
            raise self._snapshot_invalid("max_active")
        return missions, fatigue, raw_tokens, stats
