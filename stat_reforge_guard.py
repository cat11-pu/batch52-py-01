"""Stat reforge guard: locked slots, escalating daily cost, one-shot preview tokens."""

from __future__ import annotations

import random
import secrets
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone


class ReforgeError(ValueError):
    """Raised when a reforge operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ReforgePreview:
    token: str
    equipment_id: str
    locked_slots: tuple
    candidates: tuple
    cost_shards: int
    day: str


@dataclass(frozen=True)
class ReforgeRecord:
    equipment_id: str
    day: str
    before: tuple
    after: tuple
    locked_slots: tuple
    cost_shards: int
    sequence: int


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class StatReforgeGuard:
    """Equipment stat reforge with locks, daily cost ladder and preview tokens."""

    def __init__(self, *, slot_count: int = 4, max_locked: int = 2,
                 pool=("crit", "haste", "mastery", "versatility", "stamina"),
                 base_cost: int = 100, step_cost: int = 50,
                 lock_cost: int = 30, tz_offset_minutes: int = 480) -> None:
        if not _is_int(slot_count) or slot_count <= 0:
            raise ReforgeError("INVALID_CONFIG", "slot_count")
        if not _is_int(max_locked) or max_locked < 0 or max_locked > slot_count:
            raise ReforgeError("INVALID_CONFIG", "max_locked")
        if isinstance(pool, (str, bytes)):
            raise ReforgeError("INVALID_CONFIG", "pool")
        try:
            normalized_pool = tuple(pool)
        except TypeError as exc:
            raise ReforgeError("INVALID_CONFIG", "pool") from exc
        if not normalized_pool or any(not isinstance(item, str) or not item
                                      for item in normalized_pool):
            raise ReforgeError("INVALID_CONFIG", "pool")
        for name, value in (("base_cost", base_cost),
                            ("step_cost", step_cost),
                            ("lock_cost", lock_cost)):
            if not _is_int(value) or value < 0:
                raise ReforgeError("INVALID_CONFIG", name)
        if not _is_int(tz_offset_minutes) or not -1439 <= tz_offset_minutes <= 1439:
            raise ReforgeError("INVALID_CONFIG", "tz_offset_minutes")

        self.slot_count = slot_count
        self.max_locked = max_locked
        self.pool = normalized_pool
        self.base_cost = base_cost
        self.step_cost = step_cost
        self.lock_cost = lock_cost
        self.tz_offset_minutes = tz_offset_minutes
        self._tz = timezone(timedelta(minutes=tz_offset_minutes))
        self._equipment = {}
        self._tokens = {}
        self._sequence = 0
        self._lock = threading.RLock()

    def _get_equipment(self, equipment_id: str) -> dict:
        try:
            equipment = self._equipment.get(equipment_id)
        except TypeError as exc:
            raise ReforgeError("EQUIPMENT_UNKNOWN", equipment_id) from exc
        if equipment is None:
            raise ReforgeError("EQUIPMENT_UNKNOWN", equipment_id)
        return equipment

    def _checked_day(self, at) -> str:
        try:
            return self.day_key(at)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ReforgeError("INVALID_TIME", at) from exc

    def _touch_day(self, equipment: dict, day: str) -> None:
        previous = equipment["last_day"]
        if previous is None or day > previous:
            equipment["last_day"] = day

    def _cost_for_day(self, equipment: dict, day: str) -> int:
        count = equipment["counts"].get(day, 0)
        return (self.base_cost + self.step_cost * count
                + self.lock_cost * len(equipment["locked"]))

    def _invalidate_active_tokens(self, equipment_id: str) -> None:
        for token, token_data in list(self._tokens.items()):
            if (token_data["equipment_id"] == equipment_id
                    and token_data["status"] == "active"):
                del self._tokens[token]

    def _token_for(self) -> str:
        token = secrets.token_urlsafe(24)
        while token in self._tokens:
            token = secrets.token_urlsafe(24)
        return token

    def _make_candidates(self, equipment_id: str, equipment: dict,
                         locked_slots: tuple, seed: int | None) -> tuple:
        locked_types = {equipment["stats"][slot] for slot in locked_slots}
        available = tuple(item for item in self.pool if item not in locked_types)
        count = self.slot_count - len(locked_slots)
        if count == 0:
            return ()
        if not available:
            raise ReforgeError("POOL_EXHAUSTED", equipment_id)

        if seed is None:
            seed_value = equipment["nonce"]
            equipment["nonce"] += 1
            seed_material = f"{equipment_id}|{seed_value}|{locked_slots!r}"
        else:
            seed_material = f"{equipment_id}|seed|{seed!r}|{locked_slots!r}"

        rng = random.Random(seed_material)
        if count <= len(available):
            return tuple(rng.sample(available, count))
        return tuple(rng.choices(available, k=count))

    def create_equipment(self, equipment_id: str, stats=None) -> tuple:
        if not isinstance(equipment_id, str) or not equipment_id:
            raise ReforgeError("INVALID_EQUIPMENT", equipment_id)
        if stats is None:
            stats_tuple = tuple(self.pool[index % len(self.pool)]
                                for index in range(self.slot_count))
        else:
            if isinstance(stats, (str, bytes)):
                raise ReforgeError("INVALID_STATS", stats)
            try:
                stats_tuple = tuple(stats)
            except TypeError as exc:
                raise ReforgeError("INVALID_STATS", stats) from exc
            if len(stats_tuple) != self.slot_count:
                raise ReforgeError("INVALID_STATS", "length")
            if any(item not in self.pool for item in stats_tuple):
                raise ReforgeError("INVALID_STATS", "pool")

        with self._lock:
            if equipment_id in self._equipment:
                raise ReforgeError("EQUIPMENT_EXISTS", equipment_id)
            self._equipment[equipment_id] = {
                "stats": stats_tuple,
                "locked": (),
                "shards": 0,
                "counts": {},
                "history": [],
                "last_day": None,
                "nonce": secrets.randbits(64),
            }
        return stats_tuple

    def grant_shards(self, equipment_id: str, n: int) -> int:
        if not _is_int(n) or n < 0:
            raise ReforgeError("INVALID_SHARDS", n)
        with self._lock:
            equipment = self._get_equipment(equipment_id)
            equipment["shards"] += n
            return equipment["shards"]

    def shards_of(self, equipment_id: str) -> int:
        with self._lock:
            return self._get_equipment(equipment_id)["shards"]

    def _validate_slot(self, slot_index: int) -> None:
        if not _is_int(slot_index) or not 0 <= slot_index < self.slot_count:
            raise ReforgeError("INVALID_SLOT", slot_index)

    def lock(self, equipment_id: str, slot_index: int) -> tuple:
        with self._lock:
            equipment = self._get_equipment(equipment_id)
            self._validate_slot(slot_index)
            if slot_index in equipment["locked"]:
                raise ReforgeError("LOCK_DUPLICATE", slot_index)
            if len(equipment["locked"]) >= self.max_locked:
                raise ReforgeError("LOCK_LIMIT", slot_index)
            equipment["locked"] = tuple(sorted(equipment["locked"] + (slot_index,)))
            self._invalidate_active_tokens(equipment_id)
            return equipment["locked"]

    def unlock(self, equipment_id: str, slot_index: int) -> tuple:
        with self._lock:
            equipment = self._get_equipment(equipment_id)
            self._validate_slot(slot_index)
            if slot_index in equipment["locked"]:
                equipment["locked"] = tuple(
                    slot for slot in equipment["locked"] if slot != slot_index
                )
                self._invalidate_active_tokens(equipment_id)
            return equipment["locked"]

    def locked_slots(self, equipment_id: str) -> tuple:
        with self._lock:
            return tuple(self._get_equipment(equipment_id)["locked"])

    def day_key(self, at) -> str:
        if isinstance(at, datetime):
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
            local = at.astimezone(self._tz)
            return local.date().isoformat()
        if isinstance(at, date):
            return at.isoformat()
        if isinstance(at, (int, float)) and not isinstance(at, bool):
            local = datetime.fromtimestamp(at, tz=timezone.utc).astimezone(self._tz)
            return local.date().isoformat()
        raise ReforgeError("INVALID_TIME", at)

    def cost_for(self, equipment_id: str, at) -> int:
        day = self._checked_day(at)
        with self._lock:
            equipment = self._get_equipment(equipment_id)
            self._touch_day(equipment, day)
            return self._cost_for_day(equipment, day)

    def reforge_count_today(self, equipment_id: str, at) -> int:
        day = self._checked_day(at)
        with self._lock:
            equipment = self._get_equipment(equipment_id)
            self._touch_day(equipment, day)
            return equipment["counts"].get(day, 0)

    def preview(self, equipment_id: str, *, at, seed: int | None = None) -> ReforgePreview:
        if seed is not None and not _is_int(seed):
            raise ReforgeError("INVALID_SEED", seed)
        day = self._checked_day(at)
        with self._lock:
            equipment = self._get_equipment(equipment_id)
            self._touch_day(equipment, day)
            locked_slots = tuple(equipment["locked"])
            candidates = self._make_candidates(
                equipment_id, equipment, locked_slots, seed
            )
            cost = self._cost_for_day(equipment, day)
            token = self._token_for()
            token_seed = seed
            if token_seed is None:
                token_seed = equipment["nonce"] - 1
            self._tokens[token] = {
                "equipment_id": equipment_id,
                "locked_slots": locked_slots,
                "candidates": candidates,
                "cost_shards": cost,
                "day": day,
                "status": "active",
                "seed": token_seed,
            }
            return ReforgePreview(
                token=token,
                equipment_id=equipment_id,
                locked_slots=locked_slots,
                candidates=candidates,
                cost_shards=cost,
                day=day,
            )

    def confirm(self, equipment_id: str, token: str) -> ReforgeRecord:
        with self._lock:
            try:
                token_data = self._tokens.get(token)
            except TypeError as exc:
                raise ReforgeError("TOKEN_UNKNOWN", token) from exc
            if token_data is None or token_data["equipment_id"] != equipment_id:
                raise ReforgeError("TOKEN_UNKNOWN", token)
            if token_data["status"] == "consumed":
                raise ReforgeError("TOKEN_CONSUMED", token)
            if token_data["status"] != "active":
                raise ReforgeError("TOKEN_UNKNOWN", token)

            equipment = self._get_equipment(equipment_id)
            day = token_data["day"]
            if equipment["last_day"] is not None and equipment["last_day"] != day:
                raise ReforgeError("TOKEN_UNKNOWN", token)
            if token_data["locked_slots"] != equipment["locked"]:
                raise ReforgeError("TOKEN_UNKNOWN", token)

            cost = self._cost_for_day(equipment, day)
            if equipment["shards"] < cost:
                raise ReforgeError(
                    "INSUFFICIENT_SHARDS",
                    {"required": cost, "available": equipment["shards"]},
                )

            locked_set = set(equipment["locked"])
            unlocked_slots = tuple(
                slot for slot in range(self.slot_count) if slot not in locked_set
            )
            candidates = tuple(token_data["candidates"])
            if len(unlocked_slots) != len(candidates):
                raise ReforgeError("TOKEN_UNKNOWN", token)
            locked_types = {equipment["stats"][slot] for slot in equipment["locked"]}
            if any(candidate in locked_types for candidate in candidates):
                raise ReforgeError("TOKEN_UNKNOWN", token)

            before = tuple(equipment["stats"])
            after_list = list(before)
            for slot, candidate in zip(unlocked_slots, candidates):
                after_list[slot] = candidate
            after = tuple(after_list)

            token_data["status"] = "consumed"
            equipment["shards"] -= cost
            equipment["stats"] = after
            equipment["counts"][day] = equipment["counts"].get(day, 0) + 1
            self._sequence += 1
            record = ReforgeRecord(
                equipment_id=equipment_id,
                day=day,
                before=before,
                after=after,
                locked_slots=tuple(equipment["locked"]),
                cost_shards=cost,
                sequence=self._sequence,
            )
            equipment["history"].append(record)
            return record

    def rollback(self, equipment_id: str) -> tuple:
        with self._lock:
            equipment = self._get_equipment(equipment_id)
            if not equipment["history"]:
                raise ReforgeError("NOTHING_TO_ROLLBACK", equipment_id)
            record = equipment["history"].pop()
            equipment["stats"] = tuple(record.before)
            self._invalidate_active_tokens(equipment_id)
            return equipment["stats"]

    def stats_of(self, equipment_id: str) -> tuple:
        with self._lock:
            return tuple(self._get_equipment(equipment_id)["stats"])

    def history(self, equipment_id: str) -> tuple:
        with self._lock:
            return tuple(self._get_equipment(equipment_id)["history"])

    def purge_tokens(self, at) -> int:
        day = self._checked_day(at)
        with self._lock:
            removed = 0
            for token, token_data in list(self._tokens.items()):
                if token_data["day"] < day:
                    del self._tokens[token]
                    removed += 1
            for equipment in self._equipment.values():
                self._touch_day(equipment, day)
            return removed

    @staticmethod
    def _record_state(record: ReforgeRecord) -> dict:
        return {
            "equipment_id": record.equipment_id,
            "day": record.day,
            "before": list(record.before),
            "after": list(record.after),
            "locked_slots": list(record.locked_slots),
            "cost_shards": record.cost_shards,
            "sequence": record.sequence,
        }

    def snapshot(self) -> dict:
        with self._lock:
            equipment_state = {}
            for equipment_id, equipment in self._equipment.items():
                equipment_state[equipment_id] = {
                    "stats": list(equipment["stats"]),
                    "locked_slots": list(equipment["locked"]),
                    "shards": equipment["shards"],
                    "counts": dict(equipment["counts"]),
                    "history": [
                        self._record_state(record)
                        for record in equipment["history"]
                    ],
                    "last_day": equipment["last_day"],
                    "nonce": equipment["nonce"],
                }
            token_state = []
            for token, token_data in self._tokens.items():
                token_state.append({
                    "token": token,
                    "equipment_id": token_data["equipment_id"],
                    "locked_slots": list(token_data["locked_slots"]),
                    "candidates": list(token_data["candidates"]),
                    "cost_shards": token_data["cost_shards"],
                    "day": token_data["day"],
                    "status": token_data["status"],
                    "seed": token_data["seed"],
                })
            return {
                "version": 1,
                "sequence": self._sequence,
                "equipment": equipment_state,
                "tokens": token_state,
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                new_equipment, new_tokens, new_sequence = self._parse_snapshot(state)
            except ReforgeError as exc:
                if exc.code == "SNAPSHOT_INVALID":
                    raise
                raise ReforgeError("SNAPSHOT_INVALID", exc.detail) from exc
            except Exception as exc:
                raise ReforgeError("SNAPSHOT_INVALID", str(exc)) from exc
            self._equipment = new_equipment
            self._tokens = new_tokens
            self._sequence = new_sequence

    def _parse_snapshot(self, state: dict):
        def invalid(detail="state"):
            raise ReforgeError("SNAPSHOT_INVALID", detail)

        def parse_day(value):
            if not isinstance(value, str):
                invalid("day")
            try:
                parsed = date.fromisoformat(value)
            except (TypeError, ValueError) as exc:
                raise ReforgeError("SNAPSHOT_INVALID", "day") from exc
            if parsed.isoformat() != value:
                invalid("day")
            return value

        def parse_values(raw, length, detail):
            if not isinstance(raw, (list, tuple)):
                invalid(detail)
            values = tuple(raw)
            if len(values) != length:
                invalid(detail)
            if any(not isinstance(value, str) or value not in self.pool
                   for value in values):
                invalid(detail)
            return values

        def parse_locks(raw, detail):
            if not isinstance(raw, (list, tuple)):
                invalid(detail)
            if any(not _is_int(slot) for slot in raw):
                invalid(detail)
            locks = tuple(sorted(raw))
            if len(set(locks)) != len(locks):
                invalid(detail)
            if any(slot < 0 or slot >= self.slot_count for slot in locks):
                invalid(detail)
            if len(locks) > self.max_locked:
                invalid(detail)
            return locks

        if not isinstance(state, dict) or state.get("version") != 1:
            invalid("version")
        sequence = state.get("sequence")
        if not _is_int(sequence) or sequence < 0:
            invalid("sequence")
        raw_equipment = state.get("equipment")
        if not isinstance(raw_equipment, dict):
            invalid("equipment")

        new_equipment = {}
        max_history_sequence = -1
        for equipment_id, raw in raw_equipment.items():
            if not isinstance(equipment_id, str) or not equipment_id:
                invalid("equipment_id")
            if not isinstance(raw, dict):
                invalid("equipment")
            stats = parse_values(raw.get("stats"), self.slot_count, "stats")
            locked = parse_locks(raw.get("locked_slots"), "locked_slots")
            shards = raw.get("shards")
            if not _is_int(shards) or shards < 0:
                invalid("shards")
            raw_counts = raw.get("counts")
            if not isinstance(raw_counts, dict):
                invalid("counts")
            counts = {}
            for day, count in raw_counts.items():
                parse_day(day)
                if not _is_int(count) or count < 0:
                    invalid("counts")
                counts[day] = count
            last_day = raw.get("last_day")
            if last_day is not None:
                parse_day(last_day)
            nonce = raw.get("nonce")
            if not _is_int(nonce) or nonce < 0:
                invalid("nonce")
            raw_history = raw.get("history")
            if not isinstance(raw_history, (list, tuple)):
                invalid("history")

            history = []
            previous_sequence = -1
            for raw_record in raw_history:
                if not isinstance(raw_record, dict):
                    invalid("history")
                if raw_record.get("equipment_id") != equipment_id:
                    invalid("history")
                record_day = parse_day(raw_record.get("day"))
                before = parse_values(
                    raw_record.get("before"), self.slot_count, "history.before"
                )
                after = parse_values(
                    raw_record.get("after"), self.slot_count, "history.after"
                )
                record_locks = parse_locks(
                    raw_record.get("locked_slots"), "history.locked_slots"
                )
                record_cost = raw_record.get("cost_shards")
                record_sequence = raw_record.get("sequence")
                if not _is_int(record_cost) or record_cost < 0:
                    invalid("history.cost_shards")
                if (not _is_int(record_sequence) or record_sequence < 0
                        or record_sequence <= previous_sequence):
                    invalid("history.sequence")
                previous_sequence = record_sequence
                max_history_sequence = max(max_history_sequence, record_sequence)
                history.append(ReforgeRecord(
                    equipment_id=equipment_id,
                    day=record_day,
                    before=before,
                    after=after,
                    locked_slots=record_locks,
                    cost_shards=record_cost,
                    sequence=record_sequence,
                ))

            new_equipment[equipment_id] = {
                "stats": stats,
                "locked": locked,
                "shards": shards,
                "counts": counts,
                "history": history,
                "last_day": last_day,
                "nonce": nonce,
            }

        raw_tokens = state.get("tokens")
        if not isinstance(raw_tokens, (list, tuple)):
            invalid("tokens")
        new_tokens = {}
        for raw_token in raw_tokens:
            if not isinstance(raw_token, dict):
                invalid("tokens")
            token = raw_token.get("token")
            if not isinstance(token, str) or not token or token in new_tokens:
                invalid("tokens")
            equipment_id = raw_token.get("equipment_id")
            if equipment_id not in new_equipment:
                invalid("tokens.equipment_id")
            locked = parse_locks(
                raw_token.get("locked_slots"), "tokens.locked_slots"
            )
            candidates = parse_values(
                raw_token.get("candidates"),
                self.slot_count - len(locked),
                "tokens.candidates",
            )
            cost = raw_token.get("cost_shards")
            if not _is_int(cost) or cost < 0:
                invalid("tokens.cost_shards")
            token_day = parse_day(raw_token.get("day"))
            status = raw_token.get("status")
            if status not in ("active", "consumed"):
                invalid("tokens.status")
            if status == "active":
                if locked != new_equipment[equipment_id]["locked"]:
                    invalid("tokens.locked_slots")
                locked_types = {
                    new_equipment[equipment_id]["stats"][slot] for slot in locked
                }
                if any(candidate in locked_types for candidate in candidates):
                    invalid("tokens.candidates")
            seed = raw_token.get("seed")
            if seed is not None and not _is_int(seed):
                invalid("tokens.seed")
            new_tokens[token] = {
                "equipment_id": equipment_id,
                "locked_slots": locked,
                "candidates": candidates,
                "cost_shards": cost,
                "day": token_day,
                "status": status,
                "seed": seed,
            }

        if sequence < max_history_sequence:
            invalid("sequence")
        return new_equipment, new_tokens, sequence
