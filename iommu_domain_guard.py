"""IOMMU group and DMA domain allocation: whole-group binding, reservation windows, hotplug."""

from __future__ import annotations

import threading
from dataclasses import dataclass

PAGE_SIZE = 4096
MAX_IOVA = 1 << 40
PROTECTIONS = ("r", "w", "rw", "rwx")
SNAPSHOT_VERSION = 1

_COUNTER_KEYS = (
    "allocations",
    "releases",
    "mappings",
    "hotplug_removals",
    "hotplug_adds",
)


class IommuError(ValueError):
    """Raised when a group or mapping request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class DeviceSpec:
    device_id: str
    reserved: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class GroupState:
    group_id: int
    devices: tuple[str, ...]
    domain_id: int | None
    reserved: tuple[tuple[str, int, int], ...]


@dataclass(frozen=True)
class DomainState:
    domain_id: int
    group_id: int
    devices: tuple[str, ...]
    mapping_count: int


@dataclass(frozen=True)
class Mapping:
    domain_id: int
    device_id: str
    iova: int
    length: int
    prot: str


@dataclass
class _GroupRecord:
    group_id: int
    reserved: dict[str, tuple[tuple[int, int], ...]]
    present: set[str]
    domain_id: int | None


@dataclass
class _DomainRecord:
    domain_id: int
    group_id: int
    devices: set[str]
    mappings: dict[tuple[str, int, int], Mapping]


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _valid_device_id(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def _ranges_overlap(first_start: int, first_length: int,
                    second_start: int, second_length: int) -> bool:
    return (first_start < second_start + second_length
            and second_start < first_start + first_length)


def _normalize_reserved(raw) -> tuple[tuple[int, int], ...]:
    try:
        items = list(raw)
    except TypeError as exc:
        raise IommuError("IOMMU_INVALID_ARGUMENT", "reserved") from exc

    normalized: list[tuple[int, int]] = []
    for item in items:
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            raise IommuError("IOMMU_INVALID_ARGUMENT", "reserved")
        start, length = item
        if not _is_int(start) or not _is_int(length):
            raise IommuError("IOMMU_INVALID_ARGUMENT", "reserved")
        if start < 0 or length <= 0:
            raise IommuError("IOMMU_INVALID_ARGUMENT", "reserved")
        if start % PAGE_SIZE or length % PAGE_SIZE:
            raise IommuError("IOMMU_INVALID_ARGUMENT", "reserved")
        normalized.append((start, length))
    return tuple(sorted(normalized, key=lambda item: (item[0], item[1])))


def _group_state(record: _GroupRecord) -> GroupState:
    reserved = tuple(
        (device_id, start, length)
        for device_id in sorted(record.reserved)
        for start, length in record.reserved[device_id]
    )
    return GroupState(
        group_id=record.group_id,
        devices=tuple(sorted(record.present)),
        domain_id=record.domain_id,
        reserved=reserved,
    )


def _domain_state(record: _DomainRecord) -> DomainState:
    return DomainState(
        domain_id=record.domain_id,
        group_id=record.group_id,
        devices=tuple(sorted(record.devices)),
        mapping_count=len(record.mappings),
    )


class IommuDomainGuard:
    """Bind IOMMU groups to DMA domains and track per-device IOVA mappings."""

    def __init__(self, *, max_domains: int = 64,
                 max_mappings_per_domain: int = 256) -> None:
        if not _is_int(max_domains) or max_domains < 0:
            raise IommuError("IOMMU_INVALID_ARGUMENT", "max_domains")
        if not _is_int(max_mappings_per_domain) or max_mappings_per_domain < 0:
            raise IommuError("IOMMU_INVALID_ARGUMENT", "max_mappings_per_domain")
        self.max_domains = max_domains
        self.max_mappings_per_domain = max_mappings_per_domain
        self._lock = threading.RLock()
        self._groups: dict[int, _GroupRecord] = {}
        self._domains: dict[int, _DomainRecord] = {}
        self._device_groups: dict[str, int] = {}
        self._counters = {key: 0 for key in _COUNTER_KEYS}

    def register_group(self, group_id: int, devices) -> GroupState:
        with self._lock:
            if not _is_int(group_id) or group_id < 0:
                raise IommuError("IOMMU_INVALID_ARGUMENT", "group_id")
            if group_id in self._groups:
                raise IommuError("IOMMU_GROUP_EXISTS", group_id)

            try:
                specs = list(devices)
            except TypeError as exc:
                raise IommuError("IOMMU_INVALID_ARGUMENT", "devices") from exc
            if not specs:
                raise IommuError("IOMMU_GROUP_EMPTY", group_id)

            reserved: dict[str, tuple[tuple[int, int], ...]] = {}
            for spec in specs:
                if not isinstance(spec, DeviceSpec) or not _valid_device_id(spec.device_id):
                    raise IommuError("IOMMU_INVALID_ARGUMENT", "device")
                if spec.device_id in reserved:
                    raise IommuError("IOMMU_DEVICE_CONFLICT", spec.device_id)
                reserved[spec.device_id] = _normalize_reserved(spec.reserved)

            for device_id in reserved:
                if device_id in self._device_groups:
                    raise IommuError("IOMMU_DEVICE_CONFLICT", device_id)

            record = _GroupRecord(
                group_id=group_id,
                reserved=reserved,
                present=set(reserved),
                domain_id=None,
            )
            self._groups[group_id] = record
            for device_id in reserved:
                self._device_groups[device_id] = group_id
            return _group_state(record)

    def unregister_group(self, group_id: int) -> GroupState:
        with self._lock:
            if not _is_int(group_id) or group_id < 0:
                raise IommuError("IOMMU_UNKNOWN_GROUP", group_id)
            record = self._groups.get(group_id)
            if record is None:
                raise IommuError("IOMMU_UNKNOWN_GROUP", group_id)

            if record.domain_id is not None:
                if record.domain_id in self._domains:
                    self._release_domain_locked(record.domain_id)
                record.domain_id = None

            state = _group_state(record)
            for device_id in record.reserved:
                self._device_groups.pop(device_id, None)
            del self._groups[group_id]
            return state

    def group_state(self, group_id: int) -> GroupState:
        with self._lock:
            if not _is_int(group_id) or group_id < 0:
                raise IommuError("IOMMU_UNKNOWN_GROUP", group_id)
            record = self._groups.get(group_id)
            if record is None:
                raise IommuError("IOMMU_UNKNOWN_GROUP", group_id)
            return _group_state(record)

    def groups(self) -> tuple[GroupState, ...]:
        with self._lock:
            return tuple(_group_state(self._groups[group_id])
                         for group_id in sorted(self._groups))

    def assign_domain(self, group_id: int, *, devices=None) -> DomainState:
        with self._lock:
            if not _is_int(group_id) or group_id < 0:
                raise IommuError("IOMMU_UNKNOWN_GROUP", group_id)
            record = self._groups.get(group_id)
            if record is None:
                raise IommuError("IOMMU_UNKNOWN_GROUP", group_id)
            if record.domain_id is not None:
                raise IommuError("IOMMU_GROUP_BUSY", group_id)

            present = tuple(sorted(record.present))
            if not present:
                raise IommuError("IOMMU_GROUP_EMPTY", group_id)

            if devices is not None:
                if isinstance(devices, str):
                    requested = (devices,)
                else:
                    try:
                        requested = tuple(devices)
                    except TypeError as exc:
                        raise IommuError("IOMMU_INVALID_ARGUMENT", "devices") from exc
                for device_id in requested:
                    if not _valid_device_id(device_id) or device_id not in record.reserved:
                        raise IommuError("IOMMU_DEVICE_NOT_IN_GROUP", device_id)

            domain_id = self._next_domain_id()
            if domain_id is None:
                raise IommuError("IOMMU_DOMAIN_QUOTA_EXHAUSTED", group_id)

            domain = _DomainRecord(
                domain_id=domain_id,
                group_id=group_id,
                devices=set(present),
                mappings={},
            )
            self._domains[domain_id] = domain
            record.domain_id = domain_id
            self._counters["allocations"] += 1
            return _domain_state(domain)

    def release_domain(self, domain_id: int) -> int:
        with self._lock:
            if not _is_int(domain_id) or domain_id < 1:
                raise IommuError("IOMMU_UNKNOWN_DOMAIN", domain_id)
            if domain_id not in self._domains:
                raise IommuError("IOMMU_UNKNOWN_DOMAIN", domain_id)
            return self._release_domain_locked(domain_id)

    def domain(self, domain_id: int) -> DomainState:
        with self._lock:
            if not _is_int(domain_id) or domain_id < 1:
                raise IommuError("IOMMU_UNKNOWN_DOMAIN", domain_id)
            record = self._domains.get(domain_id)
            if record is None:
                raise IommuError("IOMMU_UNKNOWN_DOMAIN", domain_id)
            return _domain_state(record)

    def domains(self) -> tuple[DomainState, ...]:
        with self._lock:
            return tuple(_domain_state(self._domains[domain_id])
                         for domain_id in sorted(self._domains))

    def map_range(self, domain_id: int, device_id: str, iova: int, length: int, *,
                  prot: str = "rw") -> Mapping:
        with self._lock:
            if not _is_int(domain_id) or domain_id < 1:
                raise IommuError("IOMMU_UNKNOWN_DOMAIN", domain_id)
            domain = self._domains.get(domain_id)
            if domain is None:
                raise IommuError("IOMMU_UNKNOWN_DOMAIN", domain_id)
            if not _valid_device_id(device_id) or device_id not in domain.devices:
                raise IommuError("IOMMU_DEVICE_NOT_IN_DOMAIN", device_id)
            if prot not in PROTECTIONS:
                raise IommuError("IOMMU_INVALID_ARGUMENT", "prot")
            if not _is_int(iova) or not _is_int(length):
                raise IommuError("IOMMU_INVALID_ARGUMENT", "range")
            if iova < 0 or length <= 0:
                raise IommuError("IOMMU_INVALID_ARGUMENT", "range")

            end = iova + length
            group = self._groups[domain.group_id]
            for start, reserved_length in group.reserved.get(device_id, ()):
                if _ranges_overlap(iova, length, start, reserved_length):
                    raise IommuError(
                        "IOMMU_RESERVED_OVERLAP",
                        (device_id, start, reserved_length),
                    )

            for mapping in domain.mappings.values():
                if mapping.device_id != device_id:
                    continue
                if _ranges_overlap(iova, length, mapping.iova, mapping.length):
                    raise IommuError("IOMMU_MAPPING_CONFLICT", mapping)

            if iova % PAGE_SIZE or length % PAGE_SIZE:
                raise IommuError("IOMMU_ALIGNMENT_ERROR", (iova, length))
            if end > MAX_IOVA:
                raise IommuError("IOMMU_RANGE_EXCEEDED", (iova, length))

            if len(domain.mappings) >= self.max_mappings_per_domain:
                raise IommuError("IOMMU_MAPPING_QUOTA_EXHAUSTED", domain_id)

            mapping = Mapping(
                domain_id=domain_id,
                device_id=device_id,
                iova=iova,
                length=length,
                prot=prot,
            )
            domain.mappings[(device_id, iova, length)] = mapping
            self._counters["mappings"] += 1
            return mapping

    def unmap_range(self, domain_id: int, device_id: str, iova: int,
                    length: int) -> Mapping:
        with self._lock:
            if not _is_int(domain_id) or domain_id < 1:
                raise IommuError("IOMMU_UNKNOWN_DOMAIN", domain_id)
            domain = self._domains.get(domain_id)
            if domain is None:
                raise IommuError("IOMMU_UNKNOWN_DOMAIN", domain_id)
            if not _valid_device_id(device_id) or device_id not in domain.devices:
                raise IommuError("IOMMU_DEVICE_NOT_IN_DOMAIN", device_id)
            try:
                mapping = domain.mappings.pop((device_id, iova, length), None)
            except TypeError:
                mapping = None
            if mapping is None:
                raise IommuError(
                    "IOMMU_MAPPING_NOT_FOUND",
                    (domain_id, device_id, iova, length),
                )
            return mapping

    def mappings(self, domain_id: int, *,
                 device_id: str | None = None) -> tuple[Mapping, ...]:
        with self._lock:
            if not _is_int(domain_id) or domain_id < 1:
                raise IommuError("IOMMU_UNKNOWN_DOMAIN", domain_id)
            domain = self._domains.get(domain_id)
            if domain is None:
                raise IommuError("IOMMU_UNKNOWN_DOMAIN", domain_id)
            items = domain.mappings.values()
            if device_id is not None:
                items = (mapping for mapping in items
                         if mapping.device_id == device_id)
            return tuple(sorted(items, key=lambda mapping: (
                mapping.device_id, mapping.iova, mapping.length, mapping.prot)))

    def hotplug_add(self, device_id: str) -> GroupState:
        with self._lock:
            try:
                group_id = self._device_groups.get(device_id)
            except TypeError:
                group_id = None
            if group_id is None:
                raise IommuError("IOMMU_UNKNOWN_DEVICE", device_id)

            record = self._groups[group_id]
            if device_id in record.present:
                raise IommuError("IOMMU_DEVICE_PRESENT", device_id)

            record.present.add(device_id)
            if record.domain_id is not None:
                domain = self._domains.get(record.domain_id)
                if domain is None:
                    record.domain_id = None
                else:
                    domain.devices.add(device_id)
            self._counters["hotplug_adds"] += 1
            return _group_state(record)

    def hotplug_remove(self, device_id: str) -> GroupState:
        with self._lock:
            try:
                group_id = self._device_groups.get(device_id)
            except TypeError:
                group_id = None
            if group_id is None:
                raise IommuError("IOMMU_UNKNOWN_DEVICE", device_id)

            record = self._groups[group_id]
            if device_id not in record.present:
                raise IommuError("IOMMU_DEVICE_ABSENT", device_id)

            domain = None
            if record.domain_id is not None:
                domain = self._domains.get(record.domain_id)
                if domain is None:
                    record.domain_id = None
                else:
                    for key, mapping in list(domain.mappings.items()):
                        if mapping.device_id == device_id:
                            del domain.mappings[key]
                    domain.devices.discard(device_id)

            record.present.remove(device_id)
            self._counters["hotplug_removals"] += 1

            if not record.present and record.domain_id is not None:
                if record.domain_id in self._domains:
                    self._release_domain_locked(record.domain_id)
                else:
                    record.domain_id = None
            return _group_state(record)

    def snapshot(self) -> dict:
        with self._lock:
            groups = {}
            for group_id in sorted(self._groups):
                record = self._groups[group_id]
                groups[str(group_id)] = {
                    "devices": [
                        {
                            "device_id": device_id,
                            "reserved": [
                                [start, length]
                                for start, length in record.reserved[device_id]
                            ],
                        }
                        for device_id in sorted(record.reserved)
                    ],
                    "present": sorted(record.present),
                    "domain_id": record.domain_id,
                }

            domains = {}
            for domain_id in sorted(self._domains):
                record = self._domains[domain_id]
                domains[str(domain_id)] = {
                    "group_id": record.group_id,
                    "devices": sorted(record.devices),
                    "mappings": [
                        {
                            "domain_id": mapping.domain_id,
                            "device_id": mapping.device_id,
                            "iova": mapping.iova,
                            "length": mapping.length,
                            "prot": mapping.prot,
                        }
                        for mapping in sorted(
                            record.mappings.values(),
                            key=lambda item: (
                                item.device_id, item.iova,
                                item.length, item.prot,
                            ),
                        )
                    ],
                }

            return {
                "version": SNAPSHOT_VERSION,
                "groups": groups,
                "domains": domains,
                "stats": dict(self._counters),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                groups, domains, device_groups, counters = self._decode_snapshot(state)
            except IommuError as exc:
                if exc.code == "IOMMU_SNAPSHOT_INVALID":
                    raise
                raise IommuError("IOMMU_SNAPSHOT_INVALID", exc.code) from exc
            except Exception as exc:
                raise IommuError("IOMMU_SNAPSHOT_INVALID", str(exc)) from exc

            self._groups = groups
            self._domains = domains
            self._device_groups = device_groups
            self._counters = counters

    def stats(self) -> dict:
        with self._lock:
            return dict(self._counters)

    def _release_domain_locked(self, domain_id: int) -> int:
        domain = self._domains.pop(domain_id)
        count = len(domain.mappings)
        group = self._groups.get(domain.group_id)
        if group is not None and group.domain_id == domain_id:
            group.domain_id = None
        self._counters["releases"] += 1
        return count

    def _next_domain_id(self) -> int | None:
        for domain_id in range(1, self.max_domains + 1):
            if domain_id not in self._domains:
                return domain_id
        return None

    @staticmethod
    def _snapshot_bad(detail: object = None):
        raise IommuError("IOMMU_SNAPSHOT_INVALID", detail)

    @classmethod
    def _coerce_int_key(cls, value: object) -> int | None:
        if _is_int(value):
            return value
        if isinstance(value, str) and value and value.strip() == value:
            try:
                return int(value, 10)
            except ValueError:
                return None
        return None

    @classmethod
    def _parse_string_collection(cls, raw: object) -> set[str]:
        if not isinstance(raw, (list, tuple, set, frozenset)):
            cls._snapshot_bad("device collection")
        result: set[str] = set()
        for item in raw:
            if not _valid_device_id(item) or item in result:
                cls._snapshot_bad("device collection")
            result.add(item)
        return result

    @classmethod
    def _parse_group_devices(
        cls, raw: object
    ) -> dict[str, tuple[tuple[int, int], ...]]:
        if isinstance(raw, dict):
            items = list(raw.items())
        elif isinstance(raw, (list, tuple)):
            items = list(raw)
        else:
            cls._snapshot_bad("group devices")

        result: dict[str, tuple[tuple[int, int], ...]] = {}
        for item in items:
            if isinstance(raw, dict):
                device_id, reserved_raw = item
            elif isinstance(item, DeviceSpec):
                device_id, reserved_raw = item.device_id, item.reserved
            elif isinstance(item, str):
                device_id, reserved_raw = item, ()
            elif isinstance(item, dict):
                if "device_id" in item:
                    device_id = item["device_id"]
                elif "id" in item:
                    device_id = item["id"]
                else:
                    cls._snapshot_bad("device")
                reserved_raw = item.get("reserved", ())
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                device_id, reserved_raw = item
            else:
                cls._snapshot_bad("device")

            if not _valid_device_id(device_id) or device_id in result:
                cls._snapshot_bad("device")
            if isinstance(reserved_raw, dict):
                reserved_raw = reserved_raw.get("reserved", ())
            try:
                result[device_id] = _normalize_reserved(reserved_raw)
            except IommuError as exc:
                cls._snapshot_bad(exc.code)
        return result

    @classmethod
    def _parse_domain_devices(cls, raw: object) -> set[str]:
        return cls._parse_string_collection(raw)

    @classmethod
    def _parse_mapping_item(
        cls, raw: object, domain_id: int,
        group: _GroupRecord, domain_devices: set[str],
    ) -> Mapping:
        if isinstance(raw, Mapping):
            if raw.domain_id != domain_id:
                cls._snapshot_bad("mapping domain")
            mapping = raw
        elif isinstance(raw, dict):
            try:
                item_domain = raw.get("domain_id", domain_id)
                device_id = raw["device_id"]
                iova = raw["iova"]
                length = raw["length"]
                prot = raw["prot"]
            except (KeyError, TypeError) as exc:
                raise IommuError("IOMMU_SNAPSHOT_INVALID", "mapping") from exc
            if item_domain != domain_id:
                cls._snapshot_bad("mapping domain")
            mapping = Mapping(domain_id, device_id, iova, length, prot)
        elif isinstance(raw, (list, tuple)) and len(raw) == 5:
            mapping = Mapping(*raw)
            if mapping.domain_id != domain_id:
                cls._snapshot_bad("mapping domain")
        else:
            cls._snapshot_bad("mapping")

        if not _is_int(mapping.domain_id) or mapping.domain_id != domain_id:
            cls._snapshot_bad("mapping domain")
        if not _valid_device_id(mapping.device_id):
            cls._snapshot_bad("mapping device")
        if mapping.device_id not in domain_devices:
            cls._snapshot_bad("mapping device")
        if mapping.device_id not in group.reserved:
            cls._snapshot_bad("mapping device")
        if mapping.prot not in PROTECTIONS:
            cls._snapshot_bad("mapping prot")
        if not _is_int(mapping.iova) or not _is_int(mapping.length):
            cls._snapshot_bad("mapping range")
        if mapping.iova < 0 or mapping.length <= 0:
            cls._snapshot_bad("mapping range")
        if mapping.iova % PAGE_SIZE or mapping.length % PAGE_SIZE:
            cls._snapshot_bad("mapping alignment")
        if mapping.iova + mapping.length > MAX_IOVA:
            cls._snapshot_bad("mapping range")

        for start, length in group.reserved[mapping.device_id]:
            if _ranges_overlap(mapping.iova, mapping.length, start, length):
                cls._snapshot_bad("mapping reserved")
        return mapping

    def _decode_snapshot(self, state: object):
        if not isinstance(state, dict):
            self._snapshot_bad("state")
        for key in ("version", "groups", "domains", "stats"):
            if key not in state:
                self._snapshot_bad(key)
        version = state["version"]
        if not _is_int(version) or version != SNAPSHOT_VERSION:
            self._snapshot_bad("version")

        raw_groups = state["groups"]
        raw_domains = state["domains"]
        raw_stats = state["stats"]
        if not isinstance(raw_groups, dict):
            self._snapshot_bad("groups")
        if not isinstance(raw_domains, dict):
            self._snapshot_bad("domains")
        if not isinstance(raw_stats, dict):
            self._snapshot_bad("stats")
        for key in _COUNTER_KEYS:
            if key not in raw_stats:
                self._snapshot_bad(f"stats.{key}")
            value = raw_stats[key]
            if not _is_int(value) or value < 0:
                self._snapshot_bad(f"stats.{key}")
        counters = {key: raw_stats[key] for key in _COUNTER_KEYS}

        groups: dict[int, _GroupRecord] = {}
        device_groups: dict[str, int] = {}
        for raw_group_id, entry in raw_groups.items():
            group_id = self._coerce_int_key(raw_group_id)
            if group_id is None or group_id < 0 or group_id in groups:
                self._snapshot_bad("group id")
            if not isinstance(entry, dict):
                self._snapshot_bad("group")
            for key in ("devices", "present", "domain_id"):
                if key not in entry:
                    self._snapshot_bad(f"group.{key}")

            reserved = self._parse_group_devices(entry["devices"])
            if not reserved:
                self._snapshot_bad("group devices")
            present = self._parse_string_collection(entry["present"])
            if not present.issubset(reserved):
                self._snapshot_bad("group present")

            domain_id = entry["domain_id"]
            if domain_id is not None:
                if not _is_int(domain_id) or domain_id < 1:
                    self._snapshot_bad("group domain")
            for device_id in reserved:
                if device_id in device_groups:
                    self._snapshot_bad("device conflict")
                device_groups[device_id] = group_id

            groups[group_id] = _GroupRecord(
                group_id=group_id,
                reserved=reserved,
                present=set(present),
                domain_id=domain_id,
            )

        domains: dict[int, _DomainRecord] = {}
        domain_groups: dict[int, int] = {}
        for raw_domain_id, entry in raw_domains.items():
            domain_id = self._coerce_int_key(raw_domain_id)
            if (domain_id is None or domain_id < 1
                    or domain_id > self.max_domains or domain_id in domains):
                self._snapshot_bad("domain id")
            if not isinstance(entry, dict):
                self._snapshot_bad("domain")
            for key in ("group_id", "devices", "mappings"):
                if key not in entry:
                    self._snapshot_bad(f"domain.{key}")

            group_id = entry["group_id"]
            if not _is_int(group_id) or group_id not in groups:
                self._snapshot_bad("domain group")
            if group_id in domain_groups:
                self._snapshot_bad("domain group")

            group = groups[group_id]
            domain_devices = self._parse_domain_devices(entry["devices"])
            if not domain_devices:
                self._snapshot_bad("domain devices")
            if domain_devices != group.present:
                self._snapshot_bad("domain devices")

            raw_mappings = entry["mappings"]
            if not isinstance(raw_mappings, (list, tuple)):
                self._snapshot_bad("domain mappings")
            mappings: dict[tuple[str, int, int], Mapping] = {}
            for raw_mapping in raw_mappings:
                mapping = self._parse_mapping_item(
                    raw_mapping, domain_id, group, domain_devices)
                key = (mapping.device_id, mapping.iova, mapping.length)
                if key in mappings:
                    self._snapshot_bad("mapping duplicate")
                for existing in mappings.values():
                    if (existing.device_id == mapping.device_id
                            and _ranges_overlap(
                                mapping.iova, mapping.length,
                                existing.iova, existing.length)):
                        self._snapshot_bad("mapping conflict")
                mappings[key] = mapping
            if len(mappings) > self.max_mappings_per_domain:
                self._snapshot_bad("mapping quota")

            domains[domain_id] = _DomainRecord(
                domain_id=domain_id,
                group_id=group_id,
                devices=set(domain_devices),
                mappings=mappings,
            )
            domain_groups[group_id] = domain_id

        for group_id, group in groups.items():
            if group.domain_id is None:
                continue
            domain = domains.get(group.domain_id)
            if domain is None or domain.group_id != group_id:
                self._snapshot_bad("group domain")
        for domain_id, domain in domains.items():
            if groups[domain.group_id].domain_id != domain_id:
                self._snapshot_bad("domain group")

        return groups, domains, device_groups, counters
