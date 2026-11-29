"""Escort caravan ledger: seeded raid waves, cargo durability and escort payouts."""

from __future__ import annotations

import copy
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime


class CaravanError(ValueError):
    """Raised when an escort operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class RaidWave:
    segment_index: int
    raider_hp: int
    cargo_damage: int
    opened_at: str
    resolved: bool = False
    repelled: bool = False


@dataclass(frozen=True)
class CaravanState:
    caravan_id: str
    owner: str
    route: tuple[str, ...]
    durability: int
    max_durability: int
    position: int
    status: str
    deposit: int
    created_at: str


@dataclass(frozen=True)
class AdvanceResult:
    segment_index: int
    wave: RaidWave
    position: int
    durability: int


@dataclass(frozen=True)
class Settlement:
    caravan_id: str
    status: str
    reason: str
    payout: int
    penalty_percent: int
    deposit_returned: int
    deposit_forfeited: int
    shares: tuple[tuple[str, int], ...]
    owner_amount: int
    elapsed_seconds: int
    duplicate: bool = False


@dataclass
class _Wave:
    segment_index: int
    raider_hp: int
    cargo_damage: int
    opened_at: str
    resolved: bool = False
    repelled: bool = False
    damage_dealt: int = 0

    def public(self) -> RaidWave:
        return RaidWave(
            segment_index=self.segment_index,
            raider_hp=self.raider_hp,
            cargo_damage=self.cargo_damage,
            opened_at=self.opened_at,
            resolved=self.resolved,
            repelled=self.repelled,
        )


@dataclass
class _Caravan:
    caravan_id: str
    owner: str
    route: tuple[str, ...]
    durability: int
    max_durability: int
    position: int
    status: str
    deposit: int
    created_at: str
    members: dict[str, str | None] = field(default_factory=dict)
    waves: list[_Wave] = field(default_factory=list)

    def public(self) -> CaravanState:
        return CaravanState(
            caravan_id=self.caravan_id,
            owner=self.owner,
            route=self.route,
            durability=self.durability,
            max_durability=self.max_durability,
            position=self.position,
            status=self.status,
            deposit=self.deposit,
            created_at=self.created_at,
        )


_SNAPSHOT_KEYS = frozenset(
    {"version", "caravans", "contributions", "waves", "pauses",
     "settlements", "stats"}
)
_STATS_KEYS = (
    "caravans_created",
    "waves",
    "repelled",
    "damage_applied",
    "deliveries",
    "failed",
    "duplicate_deliveries",
    "escrow_total",
)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _time_from_iso(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("time must be an ISO string")
    normalized = value
    if normalized.endswith(("Z", "z")):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid ISO time") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("time must include a timezone")
    return parsed


def _parse_time(value: object, field_name: str = "time") -> datetime:
    try:
        return _time_from_iso(value)
    except ValueError as exc:
        raise CaravanError("CARAVAN_INVALID", f"{field_name}: {exc}") from exc


def _snapshot_invalid(detail: object = None) -> CaravanError:
    return CaravanError("CARAVAN_SNAPSHOT_INVALID", detail)


class CaravanEscortLedger:
    """Track escort caravans, seeded raid waves, guard damage and settlements."""

    def __init__(self, *, seed: int = 20260101, deposit: int = 100,
                 grace_seconds: int = 300, overtime_limit_seconds: int = 1800,
                 max_caravans: int = 64) -> None:
        self.seed = seed
        self.deposit = deposit
        self.grace_seconds = grace_seconds
        self.overtime_limit_seconds = overtime_limit_seconds
        self.max_caravans = max_caravans
        self._lock = threading.RLock()
        self._caravans: dict[str, _Caravan] = {}
        self._contributions: dict[str, dict[str, int]] = {}
        self._pauses: list[tuple[str, str]] = []
        self._settlements: dict[str, Settlement] = {}
        self._stats: dict[str, int] = {key: 0 for key in _STATS_KEYS}

    def wave_damage(self, segment_index: int) -> int:
        if not _is_int(segment_index) or segment_index < 0:
            raise CaravanError("CARAVAN_INVALID", "segment_index must be >= 0")
        return ((self.seed * 17 + segment_index * 31) % 9 + 2) * 5

    def create_caravan(self, *, caravan_id: str, owner: str, route,
                       cargo_durability: int, now: str) -> CaravanState:
        with self._lock:
            if not isinstance(caravan_id, str) or not caravan_id:
                raise CaravanError("CARAVAN_INVALID", "caravan_id is required")
            if caravan_id in self._caravans:
                raise CaravanError("CARAVAN_DUPLICATE", caravan_id)

            _parse_time(now, "now")
            if not isinstance(owner, str) or not owner:
                raise CaravanError("CARAVAN_INVALID", "owner is required")
            if not isinstance(route, (list, tuple)):
                raise CaravanError("CARAVAN_INVALID", "route must be a sequence")
            route_tuple = tuple(route)
            if not route_tuple or any(
                not isinstance(segment, str) or not segment
                for segment in route_tuple
            ):
                raise CaravanError("CARAVAN_INVALID", "route must not be empty")
            if not _is_int(cargo_durability) or cargo_durability <= 0:
                raise CaravanError(
                    "CARAVAN_INVALID", "cargo_durability must be positive"
                )
            if len(self._caravans) >= self.max_caravans:
                raise CaravanError("CARAVAN_CAPACITY_EXCEEDED", self.max_caravans)

            caravan = _Caravan(
                caravan_id=caravan_id,
                owner=owner,
                route=route_tuple,
                durability=cargo_durability,
                max_durability=cargo_durability,
                position=0,
                status="escorting",
                deposit=self.deposit,
                created_at=now,
                members={owner: None},
            )
            self._caravans[caravan_id] = caravan
            self._contributions[caravan_id] = {}
            self._stats["caravans_created"] += 1
            self._stats["escrow_total"] += self.deposit
            return caravan.public()

    def add_member(self, caravan_id: str, member: str) -> None:
        with self._lock:
            caravan = self._require_caravan(caravan_id)
            if not isinstance(member, str) or not member:
                raise CaravanError("CARAVAN_INVALID", "member is required")
            caravan.members.setdefault(member, None)

    def mark_member_offline(self, *, caravan_id: str, member: str,
                            now: str) -> None:
        with self._lock:
            caravan = self._require_caravan(caravan_id)
            _parse_time(now, "now")
            if not isinstance(member, str) or not member:
                raise CaravanError("CARAVAN_INVALID", "member is required")
            if member not in caravan.members:
                raise CaravanError("CARAVAN_MEMBER_UNKNOWN", member)
            if caravan.members[member] is None:
                caravan.members[member] = now

    def mark_member_online(self, *, caravan_id: str, member: str,
                           now: str) -> None:
        with self._lock:
            caravan = self._require_caravan(caravan_id)
            _parse_time(now, "now")
            if not isinstance(member, str) or not member:
                raise CaravanError("CARAVAN_INVALID", "member is required")
            if member not in caravan.members:
                raise CaravanError("CARAVAN_MEMBER_UNKNOWN", member)
            caravan.members[member] = None

    def advance(self, caravan_id: str, now: str) -> AdvanceResult:
        with self._lock:
            caravan = self._require_caravan(caravan_id)
            _parse_time(now, "now")
            if caravan.status != "escorting":
                raise CaravanError("CARAVAN_COMPLETE", caravan.status)
            if caravan.waves and not caravan.waves[-1].resolved:
                raise CaravanError("CARAVAN_WAVE_OPEN", caravan_id)
            if caravan.position >= len(caravan.route):
                raise CaravanError("CARAVAN_COMPLETE", "route finished")

            self._ensure_members_available(caravan, now)

            segment_index = caravan.position
            cargo_damage = self.wave_damage(segment_index)
            wave = _Wave(
                segment_index=segment_index,
                raider_hp=cargo_damage * 3,
                cargo_damage=cargo_damage,
                opened_at=now,
            )
            caravan.waves.append(wave)
            caravan.position += 1
            self._stats["waves"] += 1
            return AdvanceResult(
                segment_index=segment_index,
                wave=wave.public(),
                position=caravan.position,
                durability=caravan.durability,
            )

    def record_damage(self, *, caravan_id: str, guard_id: str, amount: int,
                      now: str) -> int:
        with self._lock:
            caravan = self._require_caravan(caravan_id)
            _parse_time(now, "now")
            if not isinstance(guard_id, str) or not guard_id:
                raise CaravanError("CARAVAN_INVALID", "guard_id is required")
            if not _is_int(amount) or amount <= 0:
                raise CaravanError("CARAVAN_INVALID", "amount must be positive")
            if not caravan.waves or caravan.waves[-1].resolved:
                raise CaravanError("CARAVAN_NO_WAVE", caravan_id)

            wave = caravan.waves[-1]
            remaining = wave.raider_hp - wave.damage_dealt
            actual = min(amount, max(remaining, 0))
            if actual > 0:
                wave.damage_dealt += actual
                contributions = self._contributions.setdefault(caravan_id, {})
                contributions[guard_id] = (
                    contributions.get(guard_id, 0) + actual
                )
            return actual

    def resolve_wave(self, caravan_id: str, now: str) -> RaidWave:
        with self._lock:
            caravan = self._require_caravan(caravan_id)
            _parse_time(now, "now")
            if not caravan.waves or caravan.waves[-1].resolved:
                raise CaravanError("CARAVAN_NO_WAVE", caravan_id)

            wave = caravan.waves[-1]
            repelled = wave.damage_dealt >= wave.raider_hp
            if repelled:
                self._stats["repelled"] += 1
            else:
                applied = min(wave.cargo_damage, caravan.durability)
                caravan.durability -= applied
                self._stats["damage_applied"] += applied
            wave.repelled = repelled
            wave.resolved = True
            return wave.public()

    def contributions(self, caravan_id: str) -> tuple[tuple[str, int], ...]:
        with self._lock:
            self._require_caravan(caravan_id)
            values = self._contributions.get(caravan_id, {})
            ordered = sorted(
                ((guard, damage) for guard, damage in values.items()
                 if damage > 0),
                key=lambda item: (-item[1], item[0]),
            )
            return tuple(ordered)

    def caravan(self, caravan_id: str) -> CaravanState:
        with self._lock:
            return self._require_caravan(caravan_id).public()

    def deliver(self, caravan_id: str, now: str) -> Settlement:
        with self._lock:
            caravan = self._require_caravan(caravan_id)

            if caravan_id in self._settlements:
                self._stats["duplicate_deliveries"] += 1
                return replace(self._settlements[caravan_id], duplicate=True)

            _parse_time(now, "now")
            if caravan.status != "escorting":
                raise CaravanError("CARAVAN_COMPLETE", caravan.status)
            if caravan.position < len(caravan.route):
                raise CaravanError("CARAVAN_INCOMPLETE", caravan.position)
            if caravan.waves and not caravan.waves[-1].resolved:
                raise CaravanError("CARAVAN_WAVE_OPEN", caravan_id)

            elapsed = self._elapsed_seconds(caravan.created_at, now)
            penalty_percent = self._penalty_percent(elapsed)

            if caravan.durability <= 0:
                settlement = Settlement(
                    caravan_id=caravan_id,
                    status="failed",
                    reason="cargo_destroyed",
                    payout=0,
                    penalty_percent=penalty_percent,
                    deposit_returned=0,
                    deposit_forfeited=caravan.deposit,
                    shares=(),
                    owner_amount=0,
                    elapsed_seconds=elapsed,
                )
                self._stats["failed"] += 1
            else:
                gross = (
                    len(caravan.route) * 100 * caravan.durability
                ) // caravan.max_durability
                payout = gross * (100 - penalty_percent) // 100
                shares, owner_amount = self._split_payout(caravan_id, payout)
                settlement = Settlement(
                    caravan_id=caravan_id,
                    status="delivered",
                    reason="delivered",
                    payout=payout,
                    penalty_percent=penalty_percent,
                    deposit_returned=caravan.deposit,
                    deposit_forfeited=0,
                    shares=shares,
                    owner_amount=owner_amount,
                    elapsed_seconds=elapsed,
                )
                self._stats["deliveries"] += 1

            caravan.status = settlement.status
            self._stats["escrow_total"] -= caravan.deposit
            self._settlements[caravan_id] = settlement
            return settlement

    def record_pause(self, *, start: str, end: str) -> None:
        with self._lock:
            start_dt = _parse_time(start, "start")
            end_dt = _parse_time(end, "end")
            if end_dt < start_dt:
                raise CaravanError("CARAVAN_INVALID", "end precedes start")
            self._pauses.append((start, end))

    def snapshot(self) -> dict:
        with self._lock:
            data = {
                "version": 1,
                "caravans": {
                    caravan_id: {
                        "caravan_id": caravan.caravan_id,
                        "owner": caravan.owner,
                        "route": list(caravan.route),
                        "durability": caravan.durability,
                        "max_durability": caravan.max_durability,
                        "position": caravan.position,
                        "status": caravan.status,
                        "deposit": caravan.deposit,
                        "created_at": caravan.created_at,
                        "members": dict(caravan.members),
                    }
                    for caravan_id, caravan in self._caravans.items()
                },
                "contributions": {
                    caravan_id: dict(values)
                    for caravan_id, values in self._contributions.items()
                },
                "waves": {
                    caravan_id: [
                        self._wave_to_dict(wave) for wave in caravan.waves
                    ]
                    for caravan_id, caravan in self._caravans.items()
                },
                "pauses": [
                    {"start": start, "end": end}
                    for start, end in self._pauses
                ],
                "settlements": {
                    caravan_id: self._settlement_to_dict(settlement)
                    for caravan_id, settlement in self._settlements.items()
                },
                "stats": dict(self._stats),
            }
            return copy.deepcopy(data)

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                rebuilt = self._rebuild_snapshot(state)
            except CaravanError as exc:
                if exc.code == "CARAVAN_SNAPSHOT_INVALID":
                    raise
                raise _snapshot_invalid(exc.detail) from exc
            except Exception as exc:
                raise _snapshot_invalid(str(exc)) from exc

            (self._caravans, self._contributions, self._pauses,
             self._settlements, self._stats) = rebuilt

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def _require_caravan(self, caravan_id: str) -> _Caravan:
        caravan = (
            self._caravans.get(caravan_id)
            if isinstance(caravan_id, str)
            else None
        )
        if caravan is None:
            raise CaravanError("CARAVAN_UNKNOWN", caravan_id)
        return caravan

    def _ensure_members_available(self, caravan: _Caravan, now: str) -> None:
        if not caravan.members:
            return
        if any(offline_since is None
               for offline_since in caravan.members.values()):
            return

        now_dt = _time_from_iso(now)
        all_offline_since = max(
            _time_from_iso(offline_since)
            for offline_since in caravan.members.values()
        )
        if (now_dt - all_offline_since).total_seconds() > self.grace_seconds:
            raise CaravanError(
                "CARAVAN_MEMBERS_OFFLINE",
                {"caravan_id": caravan.caravan_id,
                 "offline_since": all_offline_since.isoformat()},
            )

    def _penalty_percent(self, elapsed_seconds: int) -> int:
        if elapsed_seconds <= self.overtime_limit_seconds:
            return 0
        overtime = elapsed_seconds - self.overtime_limit_seconds
        return min(50, (overtime // 60) * 2)

    def _split_payout(self, caravan_id: str,
                      payout: int) -> tuple[tuple[tuple[str, int], ...], int]:
        values = self._contributions.get(caravan_id, {})
        ordered = sorted(
            ((guard, damage) for guard, damage in values.items()
             if damage > 0),
            key=lambda item: (-item[1], item[0]),
        )
        total_damage = sum(damage for _, damage in ordered)
        if total_damage <= 0:
            return (), payout

        shares = tuple(
            (guard, payout * damage // total_damage)
            for guard, damage in ordered
        )
        return shares, payout - sum(amount for _, amount in shares)

    def _elapsed_seconds(self, created_at: str, now: str) -> int:
        start = _time_from_iso(created_at)
        end = _time_from_iso(now)
        total = max(0, int((end - start).total_seconds()))
        if total == 0:
            return 0

        intervals: list[tuple[datetime, datetime]] = []
        for pause_start, pause_end in self._pauses:
            overlap_start = max(start, _time_from_iso(pause_start))
            overlap_end = min(end, _time_from_iso(pause_end))
            if overlap_end > overlap_start:
                intervals.append((overlap_start, overlap_end))

        paused = 0
        if intervals:
            intervals.sort(key=lambda item: item[0])
            merged_start, merged_end = intervals[0]
            for interval_start, interval_end in intervals[1:]:
                if interval_start <= merged_end:
                    merged_end = max(merged_end, interval_end)
                else:
                    paused += int((merged_end - merged_start).total_seconds())
                    merged_start, merged_end = interval_start, interval_end
            paused += int((merged_end - merged_start).total_seconds())
        return max(0, total - paused)

    @staticmethod
    def _wave_to_dict(wave: _Wave) -> dict:
        return {
            "segment_index": wave.segment_index,
            "raider_hp": wave.raider_hp,
            "cargo_damage": wave.cargo_damage,
            "opened_at": wave.opened_at,
            "resolved": wave.resolved,
            "repelled": wave.repelled,
            "damage_dealt": wave.damage_dealt,
        }

    @staticmethod
    def _settlement_to_dict(settlement: Settlement) -> dict:
        return {
            "caravan_id": settlement.caravan_id,
            "status": settlement.status,
            "reason": settlement.reason,
            "payout": settlement.payout,
            "penalty_percent": settlement.penalty_percent,
            "deposit_returned": settlement.deposit_returned,
            "deposit_forfeited": settlement.deposit_forfeited,
            "shares": [[guard, amount]
                       for guard, amount in settlement.shares],
            "owner_amount": settlement.owner_amount,
            "elapsed_seconds": settlement.elapsed_seconds,
            "duplicate": settlement.duplicate,
        }

    def _rebuild_snapshot(self, state: dict):
        if not isinstance(state, dict):
            raise _snapshot_invalid("snapshot must be a mapping")
        if set(state.keys()) != _SNAPSHOT_KEYS:
            raise _snapshot_invalid("snapshot keys are invalid")
        if not _is_int(state["version"]) or state["version"] != 1:
            raise _snapshot_invalid("unsupported snapshot version")

        raw_caravans = state["caravans"]
        if not isinstance(raw_caravans, dict):
            raise _snapshot_invalid("caravans must be a mapping")

        caravans: dict[str, _Caravan] = {}
        for caravan_id, raw in raw_caravans.items():
            if not isinstance(caravan_id, str) or not caravan_id:
                raise _snapshot_invalid("invalid caravan id")
            if not isinstance(raw, dict):
                raise _snapshot_invalid("invalid caravan record")

            required = {
                "caravan_id", "owner", "route", "durability",
                "max_durability", "position", "status", "deposit",
                "created_at", "members",
            }
            if set(raw.keys()) != required:
                raise _snapshot_invalid("invalid caravan fields")

            if raw["caravan_id"] != caravan_id:
                raise _snapshot_invalid("caravan id mismatch")
            if not isinstance(raw["owner"], str) or not raw["owner"]:
                raise _snapshot_invalid("invalid caravan owner")
            if not isinstance(raw["route"], (list, tuple)):
                raise _snapshot_invalid("invalid caravan route")
            route = tuple(raw["route"])
            if not route or any(
                not isinstance(segment, str) or not segment
                for segment in route
            ):
                raise _snapshot_invalid("invalid caravan route")
            if not _is_int(raw["durability"]) or raw["durability"] < 0:
                raise _snapshot_invalid("invalid durability")
            if (not _is_int(raw["max_durability"])
                    or raw["max_durability"] <= 0):
                raise _snapshot_invalid("invalid max durability")
            if (not _is_int(raw["position"]) or raw["position"] < 0
                    or raw["position"] > len(route)):
                raise _snapshot_invalid("invalid position")
            if raw["status"] not in {"escorting", "delivered", "failed"}:
                raise _snapshot_invalid("invalid status")
            if not _is_int(raw["deposit"]) or raw["deposit"] < 0:
                raise _snapshot_invalid("invalid deposit")
            try:
                _time_from_iso(raw["created_at"])
            except ValueError as exc:
                raise _snapshot_invalid("invalid created_at") from exc

            raw_members = raw["members"]
            if not isinstance(raw_members, dict):
                raise _snapshot_invalid("members must be a mapping")
            members: dict[str, str | None] = {}
            for member, offline_since in raw_members.items():
                if not isinstance(member, str) or not member:
                    raise _snapshot_invalid("invalid member")
                if offline_since is not None:
                    if not isinstance(offline_since, str):
                        raise _snapshot_invalid("invalid offline time")
                    try:
                        _time_from_iso(offline_since)
                    except ValueError as exc:
                        raise _snapshot_invalid("invalid offline time") from exc
                members[member] = offline_since

            caravans[caravan_id] = _Caravan(
                caravan_id=caravan_id,
                owner=raw["owner"],
                route=route,
                durability=raw["durability"],
                max_durability=raw["max_durability"],
                position=raw["position"],
                status=raw["status"],
                deposit=raw["deposit"],
                created_at=raw["created_at"],
                members=members,
            )

        raw_contributions = state["contributions"]
        if not isinstance(raw_contributions, dict):
            raise _snapshot_invalid("contributions must be a mapping")
        contributions: dict[str, dict[str, int]] = {
            caravan_id: {} for caravan_id in caravans
        }
        for caravan_id, raw_values in raw_contributions.items():
            if caravan_id not in caravans:
                raise _snapshot_invalid("contribution for unknown caravan")
            if not isinstance(raw_values, dict):
                raise _snapshot_invalid("invalid contribution table")
            values: dict[str, int] = {}
            for guard_id, damage in raw_values.items():
                if not isinstance(guard_id, str) or not guard_id:
                    raise _snapshot_invalid("invalid guard id")
                if not _is_int(damage) or damage < 0:
                    raise _snapshot_invalid("invalid contribution")
                if damage > 0:
                    values[guard_id] = damage
            contributions[caravan_id] = values

        raw_waves = state["waves"]
        if not isinstance(raw_waves, dict):
            raise _snapshot_invalid("waves must be a mapping")
        waves_by_caravan: dict[str, list[_Wave]] = {}
        for caravan_id, raw_waves_list in raw_waves.items():
            if caravan_id not in caravans:
                raise _snapshot_invalid("wave for unknown caravan")
            if not isinstance(raw_waves_list, list):
                raise _snapshot_invalid("invalid wave list")
            waves: list[_Wave] = []
            for raw_wave in raw_waves_list:
                if not isinstance(raw_wave, dict):
                    raise _snapshot_invalid("invalid wave record")
                required = {
                    "segment_index", "raider_hp", "cargo_damage",
                    "opened_at", "resolved", "repelled", "damage_dealt",
                }
                if set(raw_wave.keys()) != required:
                    raise _snapshot_invalid("invalid wave fields")
                if (not _is_int(raw_wave["segment_index"])
                        or raw_wave["segment_index"] < 0):
                    raise _snapshot_invalid("invalid wave segment")
                if (not _is_int(raw_wave["raider_hp"])
                        or raw_wave["raider_hp"] <= 0):
                    raise _snapshot_invalid("invalid raider hp")
                if (not _is_int(raw_wave["cargo_damage"])
                        or raw_wave["cargo_damage"] < 0):
                    raise _snapshot_invalid("invalid cargo damage")
                try:
                    _time_from_iso(raw_wave["opened_at"])
                except ValueError as exc:
                    raise _snapshot_invalid("invalid wave time") from exc
                if not isinstance(raw_wave["resolved"], bool):
                    raise _snapshot_invalid("invalid resolved flag")
                if not isinstance(raw_wave["repelled"], bool):
                    raise _snapshot_invalid("invalid repelled flag")
                if (not _is_int(raw_wave["damage_dealt"])
                        or raw_wave["damage_dealt"] < 0
                        or raw_wave["damage_dealt"] > raw_wave["raider_hp"]):
                    raise _snapshot_invalid("invalid dealt damage")
                if raw_wave["repelled"] and not raw_wave["resolved"]:
                    raise _snapshot_invalid("repelled wave must be resolved")
                waves.append(_Wave(
                    segment_index=raw_wave["segment_index"],
                    raider_hp=raw_wave["raider_hp"],
                    cargo_damage=raw_wave["cargo_damage"],
                    opened_at=raw_wave["opened_at"],
                    resolved=raw_wave["resolved"],
                    repelled=raw_wave["repelled"],
                    damage_dealt=raw_wave["damage_dealt"],
                ))
            unresolved = [index for index, wave in enumerate(waves)
                          if not wave.resolved]
            if len(unresolved) > 1:
                raise _snapshot_invalid("multiple open waves")
            if unresolved and unresolved[0] != len(waves) - 1:
                raise _snapshot_invalid("open wave must be last")
            waves_by_caravan[caravan_id] = waves
        for caravan_id, caravan in caravans.items():
            caravan.waves = waves_by_caravan.get(caravan_id, [])

        raw_pauses = state["pauses"]
        if not isinstance(raw_pauses, list):
            raise _snapshot_invalid("pauses must be a list")
        pauses: list[tuple[str, str]] = []
        for raw_pause in raw_pauses:
            if isinstance(raw_pause, dict):
                if set(raw_pause.keys()) != {"start", "end"}:
                    raise _snapshot_invalid("invalid pause fields")
                start, end = raw_pause["start"], raw_pause["end"]
            elif isinstance(raw_pause, (list, tuple)) and len(raw_pause) == 2:
                start, end = raw_pause
            else:
                raise _snapshot_invalid("invalid pause record")
            if not isinstance(start, str) or not isinstance(end, str):
                raise _snapshot_invalid("invalid pause time")
            try:
                start_dt = _time_from_iso(start)
                end_dt = _time_from_iso(end)
            except ValueError as exc:
                raise _snapshot_invalid("invalid pause time") from exc
            if end_dt < start_dt:
                raise _snapshot_invalid("pause ends before it starts")
            pauses.append((start, end))

        raw_settlements = state["settlements"]
        if not isinstance(raw_settlements, dict):
            raise _snapshot_invalid("settlements must be a mapping")
        settlements: dict[str, Settlement] = {}
        for caravan_id, raw in raw_settlements.items():
            if caravan_id not in caravans:
                raise _snapshot_invalid("settlement for unknown caravan")
            if not isinstance(raw, dict):
                raise _snapshot_invalid("invalid settlement record")
            required = {
                "caravan_id", "status", "reason", "payout",
                "penalty_percent", "deposit_returned", "deposit_forfeited",
                "shares", "owner_amount", "elapsed_seconds", "duplicate",
            }
            if set(raw.keys()) != required:
                raise _snapshot_invalid("invalid settlement fields")
            if raw["caravan_id"] != caravan_id:
                raise _snapshot_invalid("settlement id mismatch")
            if raw["status"] not in {"delivered", "failed"}:
                raise _snapshot_invalid("invalid settlement status")
            if not isinstance(raw["reason"], str):
                raise _snapshot_invalid("invalid settlement reason")
            for key in ("payout", "deposit_returned", "deposit_forfeited",
                        "owner_amount", "elapsed_seconds"):
                if not _is_int(raw[key]) or raw[key] < 0:
                    raise _snapshot_invalid(f"invalid {key}")
            if (not _is_int(raw["penalty_percent"])
                    or not 0 <= raw["penalty_percent"] <= 50):
                raise _snapshot_invalid("invalid penalty percent")
            if not isinstance(raw["shares"], (list, tuple)):
                raise _snapshot_invalid("invalid shares")
            shares: list[tuple[str, int]] = []
            for share in raw["shares"]:
                if not isinstance(share, (list, tuple)) or len(share) != 2:
                    raise _snapshot_invalid("invalid share")
                guard_id, amount = share
                if not isinstance(guard_id, str) or not guard_id:
                    raise _snapshot_invalid("invalid share guard")
                if not _is_int(amount) or amount < 0:
                    raise _snapshot_invalid("invalid share amount")
                shares.append((guard_id, amount))
            if not isinstance(raw["duplicate"], bool):
                raise _snapshot_invalid("invalid duplicate flag")
            settlements[caravan_id] = Settlement(
                caravan_id=caravan_id,
                status=raw["status"],
                reason=raw["reason"],
                payout=raw["payout"],
                penalty_percent=raw["penalty_percent"],
                deposit_returned=raw["deposit_returned"],
                deposit_forfeited=raw["deposit_forfeited"],
                shares=tuple(shares),
                owner_amount=raw["owner_amount"],
                elapsed_seconds=raw["elapsed_seconds"],
                duplicate=raw["duplicate"],
            )

        raw_stats = state["stats"]
        if not isinstance(raw_stats, dict):
            raise _snapshot_invalid("stats must be a mapping")
        if set(raw_stats.keys()) != set(_STATS_KEYS):
            raise _snapshot_invalid("invalid stat keys")
        stats: dict[str, int] = {}
        for key in _STATS_KEYS:
            value = raw_stats[key]
            if not _is_int(value) or value < 0:
                raise _snapshot_invalid(f"invalid stat {key}")
            stats[key] = value

        return caravans, contributions, pauses, settlements, stats
