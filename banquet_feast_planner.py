"""Guild banquet planner: dish slots, shared buffs, expiry settlement and refunds."""

from __future__ import annotations

import copy
import threading
from dataclasses import dataclass


class BanquetError(ValueError):
    """Raised when a banquet operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class DishSlot:
    slot_index: int
    dish_name: str
    quality: int
    contributor: str


@dataclass(frozen=True)
class BuffGrant:
    player_id: str
    banquet_id: str
    power: int
    starts_at: float
    ends_at: float


@dataclass(frozen=True)
class BanquetState:
    banquet_id: str
    guild_id: str
    host_id: str
    status: str
    started_at: float
    ends_at: float
    cost: int
    slot_count: int


@dataclass(frozen=True)
class Settlement:
    banquet_id: str
    guild_id: str
    status: str
    unique_dishes: int
    gift_total: int


class BanquetFeastPlanner:
    """Track guild banquets from opening through settlement."""

    _SNAPSHOT_VERSION = 1
    _STAT_KEYS = ("opened", "dishes_added", "joined", "cancelled", "settled",
                  "restores")
    _RECORD_KEYS = ("banquet_id", "guild_id", "host_id", "status", "started_at",
                    "ends_at", "cost", "slot_count", "slots", "joins", "gifts",
                    "settlement")
    _STATUSES = ("open", "cancelled", "settled")

    def __init__(self, *, slot_count: int = 6, duration_seconds: float = 1800.0,
                 base_cost: int = 1200, refund_per_minute: int = 20,
                 gift_per_dish: int = 30, clock=None) -> None:
        self.slot_count = slot_count
        self.duration_seconds = duration_seconds
        self.base_cost = base_cost
        self.refund_per_minute = refund_per_minute
        self.gift_per_dish = gift_per_dish
        self._clock = clock
        self._lock = threading.RLock()
        self._funds: dict = {}
        self._banquets: dict = {}
        self._sequence = 0
        self._stats = {key: 0 for key in self._STAT_KEYS}

    def set_guild_funds(self, guild_id: str, amount: int) -> int:
        with self._lock:
            self._funds[guild_id] = amount
            return amount

    def guild_funds(self, guild_id: str) -> int:
        with self._lock:
            return self._funds.get(guild_id, 0)

    def open_banquet(self, *, guild_id: str, host_id: str, now: float) -> BanquetState:
        with self._lock:
            existing = self._banquets.get(guild_id)
            if existing is not None and existing["status"] == "open":
                raise BanquetError("BANQUET_ALREADY_OPEN",
                                   {"guild_id": guild_id})
            funds = self._funds.get(guild_id, 0)
            if funds < self.base_cost:
                raise BanquetError("BANQUET_INSUFFICIENT_FUNDS",
                                   {"guild_id": guild_id, "funds": funds,
                                    "cost": self.base_cost})
            self._funds[guild_id] = funds - self.base_cost
            self._sequence += 1
            record = {
                "banquet_id": f"banquet-{self._sequence}",
                "guild_id": guild_id,
                "host_id": host_id,
                "status": "open",
                "started_at": now,
                "ends_at": now + self.duration_seconds,
                "cost": self.base_cost,
                "slot_count": self.slot_count,
                "slots": [None] * self.slot_count,
                "joins": {},
                "gifts": dict(existing["gifts"]) if existing is not None else {},
                "settlement": None,
            }
            self._banquets[guild_id] = record
            self._stats["opened"] += 1
            return self._state_of(record)

    def banquet(self, guild_id: str):
        with self._lock:
            record = self._banquets.get(guild_id)
            return self._state_of(record) if record is not None else None

    def add_dish(self, *, guild_id: str, slot_index: int, dish_name: str,
                 quality: int, contributor: str, now: float) -> DishSlot:
        with self._lock:
            record = self._banquets.get(guild_id)
            if record is None or record["status"] != "open" \
                    or now >= record["ends_at"]:
                raise BanquetError("BANQUET_CLOSED", {"guild_id": guild_id})
            valid_slot = isinstance(slot_index, int) \
                and not isinstance(slot_index, bool) \
                and 0 <= slot_index < record["slot_count"]
            valid_quality = isinstance(quality, int) \
                and not isinstance(quality, bool) and 1 <= quality <= 5
            valid_name = isinstance(dish_name, str) and bool(dish_name.strip())
            valid_contributor = isinstance(contributor, str) \
                and bool(contributor.strip())
            if not (valid_slot and valid_quality and valid_name
                    and valid_contributor):
                raise BanquetError("BANQUET_INVALID_DISH",
                                   {"slot_index": slot_index,
                                    "dish_name": dish_name,
                                    "quality": quality,
                                    "contributor": contributor})
            if record["slots"][slot_index] is not None:
                raise BanquetError("BANQUET_SLOT_TAKEN",
                                   {"guild_id": guild_id,
                                    "slot_index": slot_index})
            slot = {
                "slot_index": slot_index,
                "dish_name": dish_name,
                "quality": quality,
                "contributor": contributor,
            }
            record["slots"][slot_index] = slot
            self._stats["dishes_added"] += 1
            return DishSlot(**slot)

    def slot_view(self, guild_id: str) -> tuple:
        with self._lock:
            record = self._banquets.get(guild_id)
            if record is None:
                return tuple()
            return tuple(DishSlot(**slot) if slot is not None else None
                         for slot in record["slots"])

    def buff_table(self, guild_id: str) -> dict:
        with self._lock:
            record = self._banquets.get(guild_id)
            if record is None:
                return {}
            table: dict = {}
            for slot in record["slots"]:
                if slot is None:
                    continue
                name = slot["dish_name"]
                if slot["quality"] > table.get(name, 0):
                    table[name] = slot["quality"]
            return table

    def join(self, *, guild_id: str, player_id: str, buff_seconds: float,
             now: float) -> BuffGrant:
        with self._lock:
            record = self._banquets.get(guild_id)
            if record is None or record["status"] != "open" \
                    or now >= record["ends_at"]:
                raise BanquetError("BANQUET_CLOSED", {"guild_id": guild_id})
            if player_id in record["joins"]:
                raise BanquetError("BANQUET_ALREADY_JOINED",
                                   {"guild_id": guild_id,
                                    "player_id": player_id})
            power = sum(self.buff_table(guild_id).values())
            grant = {
                "player_id": player_id,
                "banquet_id": record["banquet_id"],
                "power": power,
                "starts_at": now,
                "ends_at": min(now + buff_seconds, record["ends_at"]),
            }
            record["joins"][player_id] = grant
            self._stats["joined"] += 1
            return BuffGrant(**grant)

    def buff_grant(self, guild_id: str, player_id: str):
        with self._lock:
            record = self._banquets.get(guild_id)
            if record is None:
                return None
            grant = record["joins"].get(player_id)
            return BuffGrant(**grant) if grant is not None else None

    def buff_remaining(self, guild_id: str, player_id: str, *, now: float) -> int:
        with self._lock:
            record = self._banquets.get(guild_id)
            if record is None or record["status"] != "open":
                return 0
            grant = record["joins"].get(player_id)
            if grant is None:
                return 0
            return int(max(0.0, grant["ends_at"] - now))

    def cancel(self, *, guild_id: str, now: float) -> int:
        with self._lock:
            record = self._banquets.get(guild_id)
            if record is None:
                raise BanquetError("BANQUET_UNKNOWN", {"guild_id": guild_id})
            if record["status"] == "cancelled":
                return 0
            if record["status"] != "open":
                raise BanquetError("BANQUET_CLOSED", {"guild_id": guild_id})
            remaining = max(0.0, record["ends_at"] - now)
            minutes = int(remaining // 60)
            refund = max(0, min(record["cost"],
                                minutes * self.refund_per_minute))
            self._funds[guild_id] = self._funds.get(guild_id, 0) + refund
            record["status"] = "cancelled"
            self._stats["cancelled"] += 1
            return refund

    def settle(self, *, guild_id: str, now: float) -> Settlement:
        with self._lock:
            record = self._banquets.get(guild_id)
            if record is None:
                raise BanquetError("BANQUET_UNKNOWN", {"guild_id": guild_id})
            if record["status"] == "settled":
                return Settlement(**record["settlement"])
            if record["status"] == "cancelled":
                raise BanquetError("BANQUET_CLOSED", {"guild_id": guild_id})
            if now < record["ends_at"]:
                raise BanquetError("BANQUET_NOT_DUE",
                                   {"guild_id": guild_id,
                                    "ends_at": record["ends_at"]})
            unique_names = set()
            contributor_names: dict = {}
            for slot in record["slots"]:
                if slot is None:
                    continue
                unique_names.add(slot["dish_name"])
                contributor_names.setdefault(slot["contributor"], set()) \
                    .add(slot["dish_name"])
            for contributor, names in contributor_names.items():
                record["gifts"][contributor] = \
                    record["gifts"].get(contributor, 0) + len(names)
            settlement = {
                "banquet_id": record["banquet_id"],
                "guild_id": guild_id,
                "status": "settled",
                "unique_dishes": len(unique_names),
                "gift_total": len(unique_names) * self.gift_per_dish,
            }
            record["settlement"] = settlement
            record["status"] = "settled"
            self._stats["settled"] += 1
            return Settlement(**settlement)

    def contributor_gifts(self, guild_id: str, contributor: str) -> int:
        with self._lock:
            record = self._banquets.get(guild_id)
            if record is None:
                return 0
            return record["gifts"].get(contributor, 0)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": self._SNAPSHOT_VERSION,
                "banquets": copy.deepcopy(self._banquets),
                "funds": copy.deepcopy(self._funds),
                "sequence": self._sequence,
                "stats": dict(self._stats),
            }

    def restore(self, state: dict) -> None:
        self._validate_snapshot(state)
        with self._lock:
            self._banquets = copy.deepcopy(state["banquets"])
            self._funds = copy.deepcopy(state["funds"])
            self._sequence = state["sequence"]
            self._stats = dict(state["stats"])

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    @staticmethod
    def _state_of(record: dict) -> BanquetState:
        return BanquetState(
            banquet_id=record["banquet_id"],
            guild_id=record["guild_id"],
            host_id=record["host_id"],
            status=record["status"],
            started_at=record["started_at"],
            ends_at=record["ends_at"],
            cost=record["cost"],
            slot_count=record["slot_count"],
        )

    @classmethod
    def _validate_snapshot(cls, state) -> None:
        def invalid(detail=None):
            raise BanquetError("BANQUET_SNAPSHOT_INVALID", detail)

        if not isinstance(state, dict):
            invalid(state)
        if set(state) != {"version", "banquets", "funds", "sequence", "stats"}:
            invalid(sorted(state))
        if state["version"] != cls._SNAPSHOT_VERSION:
            invalid(state["version"])
        banquets, funds = state["banquets"], state["funds"]
        sequence, stats = state["sequence"], state["stats"]
        if not isinstance(banquets, dict):
            invalid("banquets")
        if not isinstance(funds, dict) or any(
                not isinstance(v, int) or isinstance(v, bool)
                for v in funds.values()):
            invalid("funds")
        if not isinstance(sequence, int) or isinstance(sequence, bool) \
                or sequence < 0:
            invalid("sequence")
        if not isinstance(stats, dict) or set(stats) != set(cls._STAT_KEYS) \
                or any(not isinstance(v, int) or isinstance(v, bool)
                       for v in stats.values()):
            invalid("stats")
        for guild_id, record in banquets.items():
            if not isinstance(record, dict) \
                    or set(record) != set(cls._RECORD_KEYS):
                invalid(guild_id)
            if record["status"] not in cls._STATUSES:
                invalid(guild_id)
            if not isinstance(record["slots"], list) \
                    or len(record["slots"]) != record["slot_count"]:
                invalid(guild_id)
            for slot in record["slots"]:
                if slot is not None and (
                        not isinstance(slot, dict)
                        or set(slot) != {"slot_index", "dish_name", "quality",
                                         "contributor"}):
                    invalid(guild_id)
            if not isinstance(record["joins"], dict) \
                    or not isinstance(record["gifts"], dict):
                invalid(guild_id)
            for grant in record["joins"].values():
                if not isinstance(grant, dict) or set(grant) != {
                        "player_id", "banquet_id", "power", "starts_at",
                        "ends_at"}:
                    invalid(guild_id)
            if record["settlement"] is not None and (
                    not isinstance(record["settlement"], dict)
                    or set(record["settlement"]) != {
                        "banquet_id", "guild_id", "status", "unique_dishes",
                        "gift_total"}):
                invalid(guild_id)
