"""Fibre Channel zoning guard: WWN membership, atomic zone set activation, default zone."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass

ROLE_INITIATOR = "initiator"
ROLE_TARGET = "target"
ROLE_BOTH = "both"

POLICY_DENY = "deny"
POLICY_ALLOW = "allow"

SNAPSHOT_VERSION = 1

_WWN_RE = re.compile(r"^[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){7}$")
_ROLES = frozenset((ROLE_INITIATOR, ROLE_TARGET, ROLE_BOTH))
_POLICIES = frozenset((POLICY_DENY, POLICY_ALLOW))
_STAT_KEYS = ("activations", "rejections", "rollbacks", "reboots")
_SNAPSHOT_KEYS = frozenset((
    "version", "ports", "zones", "zone_sets", "active",
    "history", "lun_masks", "default_zone", "stats",
))


class FcError(ValueError):
    """Raised when a zoning operation or an activation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class PortInfo:
    wwn: str
    role: str


@dataclass(frozen=True)
class Zone:
    name: str
    members: tuple[str, ...]


@dataclass(frozen=True)
class ZoneSet:
    name: str
    zones: tuple[str, ...]


@dataclass(frozen=True)
class _ActiveConfig:
    name: str
    zones: tuple[Zone, ...]


def _normalize_wwn(wwn: object) -> str:
    if not isinstance(wwn, str) or _WWN_RE.fullmatch(wwn) is None:
        raise ValueError(wwn)
    return wwn.lower()


def _valid_name(name: object) -> bool:
    return isinstance(name, str) and bool(name.strip())


class FcZoneGuard:
    """Maintain Fibre Channel zones, zone sets and the currently enforced configuration."""

    def __init__(self, *, default_zone_policy: str = POLICY_DENY,
                 max_zones: int = 64, max_members_per_zone: int = 32) -> None:
        if (not isinstance(default_zone_policy, str)
                or default_zone_policy not in _POLICIES):
            raise FcError("FC_INVALID_REQUEST", default_zone_policy)
        if (not isinstance(max_zones, int) or isinstance(max_zones, bool)
                or max_zones < 0):
            raise FcError("FC_INVALID_REQUEST", max_zones)
        if (not isinstance(max_members_per_zone, int)
                or isinstance(max_members_per_zone, bool)
                or max_members_per_zone < 0):
            raise FcError("FC_INVALID_REQUEST", max_members_per_zone)

        self.default_zone_policy = default_zone_policy
        self.max_zones = max_zones
        self.max_members_per_zone = max_members_per_zone
        self._lock = threading.RLock()
        self._ports: dict[str, PortInfo] = {}
        self._zones: dict[str, Zone] = {}
        self._zone_sets: dict[str, ZoneSet] = {}
        self._active: str | None = None
        self._active_zones: tuple[Zone, ...] = ()
        self._history: list[_ActiveConfig] = []
        self._lun_masks: dict[tuple[str, str], tuple[int, ...]] = {}
        self._stats = {key: 0 for key in _STAT_KEYS}

    def _reject(self, code: str, detail: object = None):
        self._stats["rejections"] += 1
        raise FcError(code, detail)

    def _wwn(self, wwn: object) -> str:
        try:
            return _normalize_wwn(wwn)
        except ValueError:
            self._reject("FC_INVALID_WWN", wwn)

    def _zone_name(self, name: object) -> str:
        if not _valid_name(name):
            self._reject("FC_INVALID_REQUEST", name)
        return name

    def _zone_set_name(self, name: object) -> str:
        if not _valid_name(name):
            self._reject("FC_ZONE_SET_INVALID", name)
        return name

    def _values(self, values: object, code: str) -> list:
        try:
            return list(values)
        except TypeError:
            self._reject(code, values)

    def register_port(self, wwn: str, role: str) -> PortInfo:
        with self._lock:
            normalized = self._wwn(wwn)
            if not isinstance(role, str) or role not in _ROLES:
                self._reject("FC_INVALID_REQUEST", role)
            info = PortInfo(normalized, role)
            self._ports[normalized] = info
            return info

    def port_info(self, wwn: str) -> PortInfo | None:
        with self._lock:
            return self._ports.get(self._wwn(wwn))

    def add_zone(self, name: str, members=()) -> Zone:
        with self._lock:
            name = self._zone_name(name)
            if name in self._zones:
                self._reject("FC_ZONE_EXISTS", name)
            if len(self._zones) >= self.max_zones:
                self._reject("FC_ZONE_FULL", name)

            normalized = {self._wwn(member) for member in self._values(
                members, "FC_INVALID_REQUEST"
            )}
            if len(normalized) > self.max_members_per_zone:
                self._reject("FC_ZONE_FULL", name)

            zone = Zone(name, tuple(sorted(normalized)))
            self._zones[name] = zone
            return zone

    def remove_zone(self, name: str) -> bool:
        with self._lock:
            if not isinstance(name, str) or name not in self._zones:
                self._reject("FC_ZONE_NOT_FOUND", name)
            del self._zones[name]
            return True

    def add_member(self, zone: str, wwn: str) -> int:
        with self._lock:
            if not isinstance(zone, str) or zone not in self._zones:
                self._reject("FC_ZONE_NOT_FOUND", zone)
            normalized = self._wwn(wwn)
            current = self._zones[zone]
            if normalized in current.members:
                return len(current.members)
            if len(current.members) >= self.max_members_per_zone:
                self._reject("FC_ZONE_FULL", zone)
            members = tuple(sorted((*current.members, normalized)))
            self._zones[zone] = Zone(zone, members)
            return len(members)

    def remove_member(self, zone: str, wwn: str) -> bool:
        with self._lock:
            if not isinstance(zone, str) or zone not in self._zones:
                self._reject("FC_ZONE_NOT_FOUND", zone)
            normalized = self._wwn(wwn)
            current = self._zones[zone]
            if normalized not in current.members:
                return False
            members = tuple(member for member in current.members
                            if member != normalized)
            self._zones[zone] = Zone(zone, members)
            return True

    def zone(self, name: str) -> Zone:
        with self._lock:
            if not isinstance(name, str) or name not in self._zones:
                self._reject("FC_ZONE_NOT_FOUND", name)
            return self._zones[name]

    def zone_names(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._zones))

    def create_zone_set(self, name: str, zones) -> ZoneSet:
        with self._lock:
            name = self._zone_set_name(name)
            if name in self._zone_sets:
                self._reject("FC_ZONE_SET_INVALID", name)

            references = self._values(zones, "FC_ZONE_SET_INVALID")
            if not references:
                self._reject("FC_ZONE_SET_INVALID", name)

            unique: list[str] = []
            seen: set[str] = set()
            for reference in references:
                if not isinstance(reference, str) or reference not in self._zones:
                    self._reject("FC_ZONE_SET_INVALID", reference)
                if reference not in seen:
                    seen.add(reference)
                    unique.append(reference)

            zone_set = ZoneSet(name, tuple(unique))
            self._zone_sets[name] = zone_set
            return zone_set

    def zone_set(self, name: str) -> ZoneSet:
        with self._lock:
            if not isinstance(name, str) or name not in self._zone_sets:
                self._reject("FC_ZONE_SET_INVALID", name)
            return self._zone_sets[name]

    def activate_zone_set(self, name: str) -> str:
        with self._lock:
            if not isinstance(name, str) or name not in self._zone_sets:
                self._reject("FC_ZONE_SET_INVALID", name)

            candidate: list[Zone] = []
            members_seen: dict[str, str] = {}
            for zone_name in self._zone_sets[name].zones:
                zone = self._zones.get(zone_name)
                if zone is None:
                    self._reject("FC_ZONE_SET_INVALID", zone_name)
                for member in zone.members:
                    previous = members_seen.get(member)
                    if previous is not None:
                        self._reject(
                            "FC_ZONE_SET_INVALID",
                            {"wwn": member, "zones": (previous, zone_name)},
                        )
                    members_seen[member] = zone_name
                candidate.append(zone)

            candidate_tuple = tuple(candidate)
            if (self._active == name
                    and self._same_active_config(self._active_zones,
                                                 candidate_tuple)):
                return name

            if self._active is not None:
                self._history.append(
                    _ActiveConfig(self._active, self._active_zones)
                )
            self._active = name
            self._active_zones = candidate_tuple
            self._stats["activations"] += 1
            return name

    @staticmethod
    def _same_active_config(left: tuple[Zone, ...],
                            right: tuple[Zone, ...]) -> bool:
        left_config = {zone.name: zone.members for zone in left}
        right_config = {zone.name: zone.members for zone in right}
        return left_config == right_config

    def rollback(self) -> str | None:
        with self._lock:
            if not self._history:
                return None
            previous = self._history.pop()
            self._active = previous.name
            self._active_zones = previous.zones
            self._stats["rollbacks"] += 1
            return previous.name

    def active_zone_set(self) -> str | None:
        with self._lock:
            return self._active

    def set_default_zone(self, policy: str) -> None:
        with self._lock:
            if not isinstance(policy, str) or policy not in _POLICIES:
                self._reject("FC_INVALID_REQUEST", policy)
            self.default_zone_policy = policy

    def visible_targets(self, wwn: str) -> tuple[str, ...]:
        with self._lock:
            initiator = self._wwn(wwn)
            source = self._ports.get(initiator)
            if source is None or source.role not in (ROLE_INITIATOR, ROLE_BOTH):
                return ()

            zoned_members: set[str] = set()
            all_zoned: set[str] = set()
            for zone in self._active_zones:
                all_zoned.update(zone.members)
                if initiator in zone.members:
                    zoned_members.update(zone.members)

            if zoned_members:
                candidates = zoned_members
            elif self.default_zone_policy == POLICY_ALLOW:
                candidates = set(self._ports) - all_zoned
            else:
                return ()

            visible: list[str] = []
            for candidate in candidates:
                if candidate == initiator:
                    continue
                target = self._ports.get(candidate)
                if target is None or target.role not in (ROLE_TARGET, ROLE_BOTH):
                    continue
                key = (initiator, candidate)
                if key in self._lun_masks and not self._lun_masks[key]:
                    continue
                visible.append(candidate)
            return tuple(sorted(visible))

    def set_lun_mask(self, initiator: str, target: str, luns) -> tuple[int, ...]:
        with self._lock:
            initiator = self._wwn(initiator)
            target = self._wwn(target)
            values = self._values(luns, "FC_LUN_MASK_INVALID")
            mask: set[int] = set()
            for value in values:
                if (not isinstance(value, int) or isinstance(value, bool)
                        or value < 0 or value > 255):
                    self._reject("FC_LUN_MASK_INVALID", value)
                mask.add(value)
            result = tuple(sorted(mask))
            self._lun_masks[(initiator, target)] = result
            return result

    def lun_mask_for(self, initiator: str, target: str) -> tuple[int, ...]:
        with self._lock:
            initiator = self._wwn(initiator)
            target = self._wwn(target)
            return self._lun_masks.get((initiator, target), ())

    def reboot(self) -> None:
        with self._lock:
            self._stats["reboots"] += 1
            self._history.clear()
            if self._active is None:
                self._zones.clear()
                self._zone_sets.clear()
                self._active_zones = ()
                return

            self._zones = {
                zone.name: zone for zone in self._active_zones
            }
            self._zone_sets = {
                self._active: ZoneSet(
                    self._active,
                    tuple(zone.name for zone in self._active_zones),
                )
            }

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def snapshot(self) -> dict:
        with self._lock:
            history = [self._record_snapshot(record)
                       for record in self._history]
            if self._active is not None:
                history.append(self._record_snapshot(
                    _ActiveConfig(self._active, self._active_zones)
                ))
            return {
                "version": SNAPSHOT_VERSION,
                "ports": {
                    wwn: info.role for wwn, info in self._ports.items()
                },
                "zones": {
                    name: list(zone.members)
                    for name, zone in self._zones.items()
                },
                "zone_sets": {
                    name: list(zone_set.zones)
                    for name, zone_set in self._zone_sets.items()
                },
                "active": self._active,
                "history": history,
                "lun_masks": {
                    key: list(mask) for key, mask in self._lun_masks.items()
                },
                "default_zone": self.default_zone_policy,
                "stats": dict(self._stats),
            }

    @staticmethod
    def _record_snapshot(record: _ActiveConfig) -> dict:
        return {
            "name": record.name,
            "zones": {
                zone.name: list(zone.members) for zone in record.zones
            },
        }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                restored = self._parse_snapshot(state)
            except FcError:
                raise
            except Exception as exc:
                raise FcError("FC_SNAPSHOT_INVALID", exc) from exc
            (self._ports, self._zones, self._zone_sets, self._active,
             self._active_zones, self._history, self._lun_masks,
             self.default_zone_policy, self._stats) = restored

    def _parse_snapshot(self, state: object):
        def invalid(detail: object = None):
            raise FcError("FC_SNAPSHOT_INVALID", detail)

        if not isinstance(state, dict) or set(state) != _SNAPSHOT_KEYS:
            invalid("snapshot keys")
        if (not isinstance(state["version"], int)
                or isinstance(state["version"], bool)
                or state["version"] != SNAPSHOT_VERSION):
            invalid("version")

        ports: dict[str, PortInfo] = {}
        raw_ports = state["ports"]
        if not isinstance(raw_ports, dict):
            invalid("ports")
        for wwn, role in raw_ports.items():
            try:
                normalized = _normalize_wwn(wwn)
            except ValueError:
                invalid(wwn)
            if (not isinstance(role, str) or role not in _ROLES
                    or normalized in ports):
                invalid(role)
            ports[normalized] = PortInfo(normalized, role)

        zones: dict[str, Zone] = {}
        raw_zones = state["zones"]
        if not isinstance(raw_zones, dict):
            invalid("zones")
        if len(raw_zones) > self.max_zones:
            invalid("too many zones")
        for name, raw_members in raw_zones.items():
            if not _valid_name(name) or name in zones:
                invalid(name)
            if not isinstance(raw_members, (list, tuple)):
                invalid(raw_members)
            members: set[str] = set()
            for member in raw_members:
                try:
                    members.add(_normalize_wwn(member))
                except ValueError:
                    invalid(member)
            if len(members) > self.max_members_per_zone:
                invalid(name)
            zones[name] = Zone(name, tuple(sorted(members)))

        zone_sets: dict[str, ZoneSet] = {}
        raw_zone_sets = state["zone_sets"]
        if not isinstance(raw_zone_sets, dict):
            invalid("zone_sets")
        for name, raw_references in raw_zone_sets.items():
            if not _valid_name(name) or name in zone_sets:
                invalid(name)
            if not isinstance(raw_references, (list, tuple)):
                invalid(raw_references)
            references: list[str] = []
            seen: set[str] = set()
            for reference in raw_references:
                if not isinstance(reference, str):
                    invalid(reference)
                if reference not in seen:
                    seen.add(reference)
                    references.append(reference)
            if not references:
                invalid(name)
            zone_sets[name] = ZoneSet(name, tuple(references))

        active = state["active"]
        if active == "":
            active = None
        if active is not None and (
                not _valid_name(active) or active not in zone_sets):
            invalid(active)

        raw_history = state["history"]
        if not isinstance(raw_history, list):
            invalid("history")
        history_records = [
            self._parse_active_record(record, invalid)
            for record in raw_history
        ]
        if active is None:
            if history_records:
                invalid("history without active")
            active_zones: tuple[Zone, ...] = ()
            previous_records: list[_ActiveConfig] = []
        else:
            if history_records:
                current = history_records[-1]
                if current.name != active:
                    invalid("active history")
                active_zones = current.zones
                previous_records = history_records[:-1]
            else:
                active_zones = self._zones_from_zone_set(
                    zone_sets[active], zones, invalid
                )
                previous_records = []
            self._validate_active_conflicts(active_zones, invalid)

        lun_masks: dict[tuple[str, str], tuple[int, ...]] = {}
        raw_masks = state["lun_masks"]
        if not isinstance(raw_masks, dict):
            invalid("lun_masks")
        for raw_key, raw_mask in raw_masks.items():
            if not isinstance(raw_key, (list, tuple)) or len(raw_key) != 2:
                invalid(raw_key)
            try:
                initiator = _normalize_wwn(raw_key[0])
                target = _normalize_wwn(raw_key[1])
            except ValueError:
                invalid(raw_key)
            if not isinstance(raw_mask, (list, tuple)):
                invalid(raw_mask)
            mask: set[int] = set()
            for value in raw_mask:
                if (not isinstance(value, int) or isinstance(value, bool)
                        or value < 0 or value > 255):
                    invalid(value)
                mask.add(value)
            key = (initiator, target)
            if key in lun_masks:
                invalid(key)
            lun_masks[key] = tuple(sorted(mask))

        default_zone = state["default_zone"]
        if (not isinstance(default_zone, str)
                or default_zone not in _POLICIES):
            invalid("default_zone")

        raw_stats = state["stats"]
        if not isinstance(raw_stats, dict) or set(raw_stats) != set(_STAT_KEYS):
            invalid("stats")
        stats: dict[str, int] = {}
        for key in _STAT_KEYS:
            value = raw_stats[key]
            if (not isinstance(value, int) or isinstance(value, bool)
                    or value < 0):
                invalid(key)
            stats[key] = value

        return (
            ports, zones, zone_sets, active, active_zones, previous_records,
            lun_masks, default_zone, stats,
        )

    def _parse_active_record(self, record: object, invalid) -> _ActiveConfig:
        if not isinstance(record, dict) or set(record) != {"name", "zones"}:
            invalid("history record")
        name = record["name"]
        if not _valid_name(name):
            invalid(name)
        raw_zones = record["zones"]
        if not isinstance(raw_zones, dict):
            invalid("history zones")
        if not raw_zones or len(raw_zones) > self.max_zones:
            invalid("history zone count")
        zones: list[Zone] = []
        seen_names: set[str] = set()
        for zone_name, raw_members in raw_zones.items():
            if not _valid_name(zone_name) or zone_name in seen_names:
                invalid(zone_name)
            if not isinstance(raw_members, (list, tuple)):
                invalid(raw_members)
            members: set[str] = set()
            for member in raw_members:
                try:
                    members.add(_normalize_wwn(member))
                except ValueError:
                    invalid(member)
            if len(members) > self.max_members_per_zone:
                invalid(zone_name)
            seen_names.add(zone_name)
            zones.append(Zone(zone_name, tuple(sorted(members))))
        config = _ActiveConfig(name, tuple(zones))
        self._validate_active_conflicts(config.zones, invalid)
        return config

    @staticmethod
    def _zones_from_zone_set(zone_set: ZoneSet, zones: dict[str, Zone],
                             invalid) -> tuple[Zone, ...]:
        result: list[Zone] = []
        for name in zone_set.zones:
            zone = zones.get(name)
            if zone is None:
                invalid(name)
            result.append(zone)
        return tuple(result)

    @staticmethod
    def _validate_active_conflicts(zones: tuple[Zone, ...], invalid) -> None:
        seen: dict[str, str] = {}
        for zone in zones:
            for member in zone.members:
                if member in seen:
                    invalid({"wwn": member, "zones": (seen[member], zone.name)})
                seen[member] = zone.name
