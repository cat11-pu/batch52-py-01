"""Async base defense: pinned snapshots, replay validation, shields and loot."""

from __future__ import annotations

import copy
import math
import threading
from collections.abc import Mapping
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


_STATE_VERSION = 1
_STATE_KEYS = frozenset(
    {"version", "bases", "snapshots", "shields", "looted", "stats"}
)
_STATS_KEYS = (
    "bases",
    "snapshots",
    "attacks",
    "invalid_replays",
    "shields_granted",
    "shields_broken",
    "restores",
)
_STATS_KEY_SET = frozenset(_STATS_KEYS)


class BaseDefenseSnapshot:
    """Keep versioned base snapshots and settle asynchronous attacks against them."""

    def __init__(self, *, loot_ratio: float = 0.2, shield_seconds: float = 28800.0,
                 attack_cooldown_seconds: float = 43200.0,
                 max_snapshots_per_base: int = 20, clock=None) -> None:
        if not _is_int(max_snapshots_per_base) or max_snapshots_per_base < 1:
            raise ValueError("max_snapshots_per_base must be a positive integer")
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
        self._cooldowns: dict = {}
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
        with self._lock:
            if not _valid_player_id(player_id) or player_id in self._bases:
                raise DefenseError("DEFENSE_INVALID_BASE", "invalid player_id")
            normalized_buildings = _parse_buildings(
                buildings, "DEFENSE_INVALID_BASE"
            )
            normalized_storage = _parse_storage(
                storage, "DEFENSE_INVALID_BASE"
            )
            snapshot = _make_snapshot(
                player_id, normalized_buildings, normalized_storage, 1, now
            )
            self._bases[player_id] = {
                "buildings": normalized_buildings,
                "storage": normalized_storage,
                "version": 1,
            }
            self._snapshots[player_id] = {1: snapshot}
            self._looted[player_id] = {}
            self._shields.pop(player_id, None)
            self._cooldowns.pop(player_id, None)
            self._refresh_size_stats()
            return copy.deepcopy(snapshot)

    def update_buildings(self, *, player_id: str, buildings,
                         now: float) -> BaseSnapshot:
        with self._lock:
            base = self._require_base(player_id)
            normalized_buildings = _parse_buildings(
                buildings, "DEFENSE_INVALID_BASE"
            )
            version = base["version"] + 1
            snapshot = _make_snapshot(
                player_id,
                normalized_buildings,
                base["storage"],
                version,
                now,
            )
            base["buildings"] = normalized_buildings
            base["version"] = version
            self._remember_snapshot(player_id, snapshot)
            self._refresh_size_stats()
            return copy.deepcopy(snapshot)

    def latest_snapshot(self, player_id: str) -> BaseSnapshot:
        with self._lock:
            base = self._require_base(player_id)
            snapshot = self._snapshots.get(player_id, {}).get(base["version"])
            if snapshot is None:
                raise DefenseError("DEFENSE_SNAPSHOT_MISSING", player_id)
            return copy.deepcopy(snapshot)

    def get_snapshot(self, player_id: str, version: int) -> BaseSnapshot:
        with self._lock:
            return copy.deepcopy(self._require_snapshot(player_id, version))

    def start_attack(self, *, attacker_id: str, defender_id: str,
                     snapshot_version: int, now: float) -> BaseSnapshot:
        with self._lock:
            self._prune_cooldowns(now)
            if attacker_id == defender_id:
                raise DefenseError("DEFENSE_SELF_ATTACK", attacker_id)
            snapshot = self._require_snapshot(defender_id, snapshot_version)
            if self._active_shield(defender_id, now):
                raise DefenseError("DEFENSE_SHIELDED", defender_id)

            if not self._break_own_shield(attacker_id, now):
                last_attack = self._cooldowns.get(attacker_id)
                if (
                    last_attack is not None
                    and now < last_attack + self.attack_cooldown_seconds
                ):
                    raise DefenseError(
                        "DEFENSE_ATTACK_COOLDOWN", attacker_id
                    )
            self._cooldowns[attacker_id] = now
            return copy.deepcopy(snapshot)

    def resolve_attack(self, *, attacker_id: str, defender_id: str,
                       snapshot_version: int, replay, damage: dict,
                       now: float) -> AttackResult:
        with self._lock:
            self._prune_cooldowns(now)
            if attacker_id == defender_id:
                raise DefenseError("DEFENSE_SELF_ATTACK", attacker_id)
            snapshot = self._require_snapshot(defender_id, snapshot_version)
            if self._active_shield(defender_id, now):
                raise DefenseError("DEFENSE_SHIELDED", defender_id)

            if not _replay_matches(snapshot, replay):
                self._stats["invalid_replays"] += 1
                return AttackResult(
                    snapshot_version=snapshot.version,
                    attacker_id=attacker_id,
                    defender_id=defender_id,
                    destroyed=0,
                    loot=0,
                    valid=False,
                    reason="REPLAY_MISMATCH",
                    shield_granted=False,
                    storage_left=self._storage_left(defender_id),
                )

            normalized_damage = _parse_damage(damage, len(snapshot.buildings))
            destroyed = sum(
                1
                for index, building in enumerate(snapshot.buildings)
                if index in normalized_damage
                and normalized_damage[index] >= building.hp
            )

            self._break_own_shield(attacker_id, now)
            self._cooldowns[attacker_id] = now

            base = self._bases[defender_id]
            snapshot_total = sum(value for _, value in snapshot.storage)
            already_looted = (
                self._looted.get(defender_id, {}).get(snapshot.version, 0)
            )
            pinned_available = max(0, snapshot_total - already_looted)
            available = min(
                pinned_available, _storage_total(base["storage"])
            )
            loot = max(0, int(available * self.loot_ratio))
            loot = min(loot, available)
            if loot:
                self._subtract_storage(base["storage"], loot)
                self._looted.setdefault(defender_id, {})[
                    snapshot.version
                ] = already_looted + loot

            shield_granted = False
            if destroyed == len(snapshot.buildings):
                self._shields[defender_id] = float(now) + float(
                    self.shield_seconds
                )
                self._stats["shields_granted"] += 1
                shield_granted = True

            self._stats["attacks"] += 1
            return AttackResult(
                snapshot_version=snapshot.version,
                attacker_id=attacker_id,
                defender_id=defender_id,
                destroyed=destroyed,
                loot=loot,
                valid=True,
                reason="",
                shield_granted=shield_granted,
                storage_left=self._storage_left(defender_id),
            )

    def shield_remaining(self, player_id: str, *, now: float) -> int:
        with self._lock:
            self._require_base(player_id)
            if not self._active_shield(player_id, now):
                return 0
            return max(0, int(self._shields[player_id] - now))

    def grant_shield(self, *, player_id: str, seconds: float, now: float) -> int:
        with self._lock:
            self._require_base(player_id)
            if not _is_number(seconds) or seconds < 0:
                raise DefenseError("DEFENSE_INVALID_SHIELD", seconds)
            starts_at = max(float(now), float(self._shields.get(player_id, now)))
            self._shields[player_id] = starts_at + float(seconds)
            self._stats["shields_granted"] += 1
            return max(0, int(self._shields[player_id] - now))

    def storage_of(self, player_id: str) -> int:
        with self._lock:
            base = self._require_base(player_id)
            return _storage_total(base["storage"])

    def snapshot(self) -> dict:
        with self._lock:
            bases_state = {}
            for player_id, base in self._bases.items():
                bases_state[player_id] = {
                    "buildings": [
                        _building_to_state(building)
                        for building in base["buildings"]
                    ],
                    "storage": dict(base["storage"]),
                    "version": base["version"],
                }

            snapshots_state = {}
            for player_id, versions in self._snapshots.items():
                snapshots_state[player_id] = {
                    str(version): _snapshot_to_state(snapshot)
                    for version, snapshot in versions.items()
                }

            looted_state = {
                player_id: {
                    str(version): amount
                    for version, amount in versions.items()
                }
                for player_id, versions in self._looted.items()
            }
            return {
                "version": _STATE_VERSION,
                "bases": bases_state,
                "snapshots": snapshots_state,
                "shields": dict(self._shields),
                "looted": looted_state,
                "stats": dict(self._stats),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                detached = copy.deepcopy(state)
                parsed = self._parse_state(detached)
            except DefenseError:
                raise DefenseError(
                    "DEFENSE_SNAPSHOT_INVALID", "invalid state"
                ) from None
            except Exception:
                raise DefenseError(
                    "DEFENSE_SNAPSHOT_INVALID", "invalid state"
                ) from None

            bases, snapshots, shields, looted, stats = parsed
            self._bases = bases
            self._snapshots = snapshots
            self._shields = shields
            self._looted = looted
            self._stats = stats
            self._cooldowns = {}

    def stats(self) -> dict:
        with self._lock:
            return {key: int(self._stats[key]) for key in _STATS_KEYS}

    def _require_base(self, player_id: str) -> dict:
        base = self._bases.get(player_id)
        if base is None:
            raise DefenseError("DEFENSE_UNKNOWN_BASE", player_id)
        return base

    def _require_snapshot(self, player_id: str, version: int) -> BaseSnapshot:
        base = self._require_base(player_id)
        if not _is_int(version) or version < 1:
            raise DefenseError("DEFENSE_SNAPSHOT_MISSING", version)
        current = base["version"]
        if version < current:
            raise DefenseError("DEFENSE_SNAPSHOT_STALE", version)
        if version > current:
            raise DefenseError("DEFENSE_SNAPSHOT_MISSING", version)
        snapshot = self._snapshots.get(player_id, {}).get(version)
        if snapshot is None:
            raise DefenseError("DEFENSE_SNAPSHOT_MISSING", version)
        return snapshot

    def _remember_snapshot(
        self, player_id: str, snapshot: BaseSnapshot
    ) -> None:
        versions = self._snapshots.setdefault(player_id, {})
        versions[snapshot.version] = snapshot
        while len(versions) > self.max_snapshots_per_base:
            oldest = min(versions)
            del versions[oldest]
            looted = self._looted.get(player_id)
            if looted is not None:
                looted.pop(oldest, None)

    def _refresh_size_stats(self) -> None:
        self._stats["bases"] = len(self._bases)
        self._stats["snapshots"] = sum(
            len(versions) for versions in self._snapshots.values()
        )

    def _active_shield(self, player_id: str, now: float) -> bool:
        expiry = self._shields.get(player_id)
        if expiry is None:
            return False
        if expiry <= now:
            self._shields.pop(player_id, None)
            return False
        return True

    def _break_own_shield(self, player_id: str, now: float) -> bool:
        if not self._active_shield(player_id, now):
            return False
        del self._shields[player_id]
        self._stats["shields_broken"] += 1
        return True

    def _prune_cooldowns(self, now: float) -> None:
        if not _is_number(now) or not _is_number(self.attack_cooldown_seconds):
            return
        cutoff = float(now) - max(0.0, float(self.attack_cooldown_seconds))
        for player_id, last_attack in list(self._cooldowns.items()):
            if last_attack <= cutoff:
                del self._cooldowns[player_id]

    def _storage_left(self, player_id: str) -> int:
        base = self._bases.get(player_id)
        if base is None:
            return 0
        return max(0, _storage_total(base["storage"]))

    @staticmethod
    def _subtract_storage(storage: dict, amount: int) -> None:
        remaining = amount
        for key in list(storage):
            if remaining <= 0:
                break
            taken = min(storage[key], remaining)
            storage[key] -= taken
            remaining -= taken

    def _parse_state(self, state: dict):
        if not isinstance(state, Mapping) or set(state) != _STATE_KEYS:
            raise ValueError("state keys")
        if not _is_int(state["version"]) or state["version"] != _STATE_VERSION:
            raise ValueError("state version")

        raw_bases = state["bases"]
        if not isinstance(raw_bases, Mapping):
            raise ValueError("bases")
        parsed_bases = {}
        for player_id, record in raw_bases.items():
            if not _valid_player_id(player_id) or not isinstance(record, Mapping):
                raise ValueError("base record")
            buildings = _parse_buildings(
                record.get("buildings"), "DEFENSE_SNAPSHOT_INVALID"
            )
            storage = _parse_storage(
                record.get("storage"), "DEFENSE_SNAPSHOT_INVALID"
            )
            version = record.get("version")
            if not _is_int(version) or version < 1:
                raise ValueError("base version")
            parsed_bases[player_id] = {
                "buildings": buildings,
                "storage": storage,
                "version": version,
            }

        raw_snapshots = state["snapshots"]
        if not isinstance(raw_snapshots, Mapping):
            raise ValueError("snapshots")
        parsed_snapshots = {}
        for player_id, versions in raw_snapshots.items():
            if player_id not in parsed_bases or not isinstance(versions, Mapping):
                raise ValueError("snapshot owner")
            parsed_versions = {}
            for raw_version, record in versions.items():
                version = _parse_version_key(raw_version)
                if version in parsed_versions:
                    raise ValueError("duplicate snapshot version")
                parsed_versions[version] = _parse_snapshot_record(
                    player_id, version, record
                )
            if not parsed_versions:
                raise ValueError("empty snapshots")
            base = parsed_bases[player_id]
            if any(version > base["version"] for version in parsed_versions):
                raise ValueError("future snapshot")
            current = parsed_versions.get(base["version"])
            if current is None:
                raise ValueError("missing current snapshot")
            if (
                current.owner_id != player_id
                or current.buildings != base["buildings"]
            ):
                raise ValueError("base snapshot mismatch")
            parsed_snapshots[player_id] = parsed_versions
        if set(parsed_snapshots) != set(parsed_bases):
            raise ValueError("snapshot table")

        raw_looted = state["looted"]
        if not isinstance(raw_looted, Mapping):
            raise ValueError("looted")
        parsed_looted = {player_id: {} for player_id in parsed_bases}
        for player_id, versions in raw_looted.items():
            if player_id not in parsed_bases or not isinstance(versions, Mapping):
                raise ValueError("looted owner")
            known_snapshots = parsed_snapshots[player_id]
            for raw_version, amount in versions.items():
                version = _parse_version_key(raw_version)
                if version not in known_snapshots:
                    raise ValueError("looted snapshot")
                if not _is_int(amount) or amount < 0:
                    raise ValueError("looted amount")
                total = sum(
                    value for _, value in known_snapshots[version].storage
                )
                if amount > total:
                    raise ValueError("looted exceeds storage")
                parsed_looted[player_id][version] = amount

        for player_id, base in parsed_bases.items():
            current = parsed_snapshots[player_id][base["version"]]
            already_looted = parsed_looted[player_id].get(base["version"], 0)
            current_left = (
                sum(value for _, value in current.storage) - already_looted
            )
            if current_left != _storage_total(base["storage"]):
                raise ValueError("storage ledger mismatch")

        raw_shields = state["shields"]
        if not isinstance(raw_shields, Mapping):
            raise ValueError("shields")
        parsed_shields = {}
        for player_id, expiry in raw_shields.items():
            if player_id not in parsed_bases:
                raise ValueError("shield owner")
            if not _is_number(expiry) or expiry < 0:
                raise ValueError("shield expiry")
            parsed_shields[player_id] = float(expiry)

        raw_stats = state["stats"]
        if (
            not isinstance(raw_stats, Mapping)
            or set(raw_stats) != _STATS_KEY_SET
        ):
            raise ValueError("stats keys")
        parsed_stats = {}
        for key in _STATS_KEYS:
            value = raw_stats[key]
            if not _is_int(value) or value < 0:
                raise ValueError("stats value")
            parsed_stats[key] = value
        if parsed_stats["bases"] != len(parsed_bases):
            raise ValueError("base stat")
        if parsed_stats["snapshots"] != sum(
            len(versions) for versions in parsed_snapshots.values()
        ):
            raise ValueError("snapshot stat")

        for player_id, versions in parsed_snapshots.items():
            while len(versions) > self.max_snapshots_per_base:
                oldest = min(versions)
                del versions[oldest]
                parsed_looted[player_id].pop(oldest, None)
        parsed_stats["snapshots"] = sum(
            len(versions) for versions in parsed_snapshots.values()
        )
        return (
            parsed_bases,
            parsed_snapshots,
            parsed_shields,
            parsed_looted,
            parsed_stats,
        )


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _valid_player_id(player_id) -> bool:
    return isinstance(player_id, str) and bool(player_id.strip())


def _parse_buildings(buildings, error_code: str) -> tuple:
    if buildings is None or isinstance(buildings, (str, bytes, Mapping)):
        raise DefenseError(error_code, "buildings")
    try:
        items = tuple(buildings)
    except TypeError:
        raise DefenseError(error_code, "buildings") from None
    if not items:
        raise DefenseError(error_code, "buildings")

    parsed = []
    for building in items:
        if isinstance(building, BuildingState):
            kind = building.kind
            level = building.level
            hp = building.hp
            max_hp = building.max_hp
        elif isinstance(building, Mapping):
            kind = building.get("kind")
            level = building.get("level")
            hp = building.get("hp")
            max_hp = building.get("max_hp")
        else:
            raise DefenseError(error_code, "building")
        if (
            not isinstance(kind, str)
            or not kind
            or not _is_int(level)
            or level < 0
            or not _is_int(hp)
            or hp < 0
            or not _is_int(max_hp)
            or max_hp < 0
            or hp > max_hp
        ):
            raise DefenseError(error_code, "building")
        parsed.append(BuildingState(kind, level, hp, max_hp))
    return tuple(parsed)


def _parse_storage(storage, error_code: str) -> dict:
    if not isinstance(storage, Mapping):
        raise DefenseError(error_code, "storage")
    parsed = {}
    for key, value in storage.items():
        if not isinstance(key, str) or not key or not _is_int(value) or value < 0:
            raise DefenseError(error_code, "storage")
        parsed[key] = value
    return parsed


def _parse_storage_entries(storage) -> tuple:
    if isinstance(storage, Mapping):
        items = list(storage.items())
    elif isinstance(storage, (list, tuple)):
        items = []
        for entry in storage:
            if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                raise DefenseError("DEFENSE_SNAPSHOT_INVALID", "storage")
            items.append((entry[0], entry[1]))
    else:
        raise DefenseError("DEFENSE_SNAPSHOT_INVALID", "storage")

    parsed = []
    seen = set()
    for key, value in items:
        if (
            not isinstance(key, str)
            or not key
            or key in seen
            or not _is_int(value)
            or value < 0
        ):
            raise DefenseError("DEFENSE_SNAPSHOT_INVALID", "storage")
        seen.add(key)
        parsed.append((key, value))
    return tuple(parsed)


def _storage_total(storage: dict) -> int:
    return sum(storage.values())


def _make_snapshot(
    player_id: str, buildings: tuple, storage: dict, version: int, now: float
) -> BaseSnapshot:
    return BaseSnapshot(
        version=version,
        owner_id=player_id,
        buildings=tuple(buildings),
        storage=tuple(storage.items()),
        created_at=float(now),
    )


def _replay_matches(snapshot: BaseSnapshot, replay) -> bool:
    if replay is None or isinstance(replay, (str, bytes, Mapping)):
        return False
    try:
        items = tuple(replay)
    except TypeError:
        return False
    if len(items) != len(snapshot.buildings):
        return False

    replay_hp = 0
    for item in items:
        if isinstance(item, BuildingState):
            hp = item.hp
        elif isinstance(item, Mapping):
            hp = item.get("hp")
        else:
            hp = getattr(item, "hp", None)
        if not _is_int(hp) or hp < 0:
            return False
        replay_hp += hp
    return replay_hp == sum(building.hp for building in snapshot.buildings)


def _parse_damage(damage, building_count: int) -> dict:
    if damage is None:
        return {}
    if not isinstance(damage, Mapping):
        raise DefenseError("DEFENSE_INVALID_DAMAGE", damage)
    parsed = {}
    for index, amount in damage.items():
        if not _is_int(index) or index < 0 or index >= building_count:
            raise DefenseError("DEFENSE_INVALID_DAMAGE", index)
        if not _is_number(amount) or amount < 0:
            raise DefenseError("DEFENSE_INVALID_DAMAGE", amount)
        parsed[index] = amount
    return parsed


def _parse_version_key(raw_version) -> int:
    if _is_int(raw_version):
        version = raw_version
    elif isinstance(raw_version, str) and raw_version.isdigit():
        version = int(raw_version)
    else:
        raise ValueError("snapshot version key")
    if version < 1:
        raise ValueError("snapshot version key")
    return version


def _building_to_state(building: BuildingState) -> dict:
    return {
        "kind": building.kind,
        "level": building.level,
        "hp": building.hp,
        "max_hp": building.max_hp,
    }


def _snapshot_to_state(snapshot: BaseSnapshot) -> dict:
    return {
        "version": snapshot.version,
        "owner_id": snapshot.owner_id,
        "buildings": [
            _building_to_state(building) for building in snapshot.buildings
        ],
        "storage": [[key, value] for key, value in snapshot.storage],
        "created_at": snapshot.created_at,
    }


def _parse_snapshot_record(
    player_id: str, version: int, record
) -> BaseSnapshot:
    if not isinstance(record, Mapping):
        raise ValueError("snapshot record")
    if record.get("version") != version:
        raise ValueError("snapshot version")
    owner_id = record.get("owner_id")
    if owner_id != player_id or not _valid_player_id(owner_id):
        raise ValueError("snapshot owner")
    buildings = _parse_buildings(
        record.get("buildings"), "DEFENSE_SNAPSHOT_INVALID"
    )
    storage = _parse_storage_entries(record.get("storage"))
    created_at = record.get("created_at")
    if not _is_number(created_at):
        raise ValueError("snapshot created_at")
    return BaseSnapshot(
        version=version,
        owner_id=owner_id,
        buildings=buildings,
        storage=storage,
        created_at=float(created_at),
    )
