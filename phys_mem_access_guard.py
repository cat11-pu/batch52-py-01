"""Physical memory access guard.

Tracks the whitelisted physical ranges of each device, the system RAM windows
that must never be mapped, and the bytes every process has already mapped.
A mapping request has to be contained in one single whitelisted range, must
not touch system RAM, and both mapping and unmapping are audited.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass

STATE_VERSION = 1

DEFAULT_MAX_MAP_BYTES = 1 << 20
DEFAULT_MAX_TOTAL_BYTES_PER_PROCESS = 1 << 22
DEFAULT_PAGE_SIZE = 4096

CODE_OK = "PHYS_OK"
CODE_INVALID_REQUEST = "PHYS_INVALID_REQUEST"
CODE_INVALID_RANGE = "PHYS_INVALID_RANGE"
CODE_UNKNOWN_DEVICE = "PHYS_UNKNOWN_DEVICE"
CODE_OUT_OF_RANGE = "PHYS_OUT_OF_RANGE"
CODE_OVERLAPS_SYSTEM_RAM = "PHYS_OVERLAPS_SYSTEM_RAM"
CODE_MAP_TOO_LARGE = "PHYS_MAP_TOO_LARGE"
CODE_QUOTA_EXCEEDED = "PHYS_QUOTA_EXCEEDED"
CODE_ALREADY_MAPPED = "PHYS_ALREADY_MAPPED"
CODE_UNKNOWN_MAPPING = "PHYS_UNKNOWN_MAPPING"
CODE_SNAPSHOT_INVALID = "PHYS_SNAPSHOT_INVALID"


class PhysMemError(ValueError):
    """Refused physical memory operation."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class MapRecord:
    mapping_id: str
    device: str
    start: int
    end: int
    size: int
    pid: int
    mapped_at: float


@dataclass(frozen=True)
class RangeCheck:
    allowed: bool
    code: str
    overflow_bytes: int


@dataclass(frozen=True)
class AuditRecord:
    mapping_id: str
    pid: int
    device: str
    start: int
    end: int
    action: str
    at: float
    success: bool = True
    code: str = CODE_OK


class PhysMemAccessGuard:
    """Whitelist, quota and audit for direct physical memory mappings."""

    def __init__(self, *, max_map_bytes: int = DEFAULT_MAX_MAP_BYTES,
                 max_total_bytes_per_process: int =
                 DEFAULT_MAX_TOTAL_BYTES_PER_PROCESS,
                 page_size: int = DEFAULT_PAGE_SIZE,
                 clock=None) -> None:
        self.max_map_bytes = max_map_bytes
        self.max_total_bytes_per_process = max_total_bytes_per_process
        self.page_size = page_size
        self._clock = clock
        self._lock = threading.RLock()
        self._devices: dict[str, tuple[tuple[int, int], ...]] = {}
        self._system_ram: list[tuple[int, int]] = []
        self._mappings: dict[str, MapRecord] = {}
        self._used_bytes: dict[int, int] = {}
        self._audit: list[AuditRecord] = []
        self._next_mapping_id = 1
        self._stats = {
            "map_requests": 0,
            "map_rejections": 0,
            "unmap_requests": 0,
            "unmap_rejections": 0,
            "release_requests": 0,
            "mapped_bytes": 0,
            "unmapped_bytes": 0,
        }

    # -- validation helpers -------------------------------------------------

    @staticmethod
    def _is_int(value) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    @classmethod
    def _is_pid(cls, value) -> bool:
        return cls._is_int(value) and value > 0

    @classmethod
    def _is_number(cls, value) -> bool:
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
        )

    @classmethod
    def _request_range(cls, start, end) -> tuple[int, int]:
        if not cls._is_int(start) or not cls._is_int(end):
            raise PhysMemError(CODE_INVALID_REQUEST, "range must be integers")
        if start < 0 or end <= start:
            raise PhysMemError(CODE_INVALID_REQUEST, "invalid range")
        return start, end

    @classmethod
    def _range_pair(cls, start, end) -> tuple[int, int]:
        if not cls._is_int(start) or not cls._is_int(end):
            raise PhysMemError(CODE_INVALID_RANGE, "range must be integers")
        if start < 0 or end <= start:
            raise PhysMemError(CODE_INVALID_RANGE, "invalid range")
        return start, end

    @classmethod
    def _device_name(cls, device) -> str:
        if not isinstance(device, str) or not device.strip():
            raise PhysMemError(CODE_INVALID_REQUEST, "invalid device")
        return device

    @classmethod
    def _mapping_id_value(cls, mapping_id) -> str:
        if not isinstance(mapping_id, str) or not mapping_id:
            raise PhysMemError(CODE_UNKNOWN_MAPPING, mapping_id)
        return mapping_id

    @classmethod
    def _pid_value(cls, pid) -> int:
        if not cls._is_pid(pid):
            raise PhysMemError(CODE_INVALID_REQUEST, "invalid pid")
        return pid

    def _resolve_now(self, now):
        if now is not None:
            if not self._is_number(now):
                raise PhysMemError(CODE_INVALID_REQUEST, "invalid timestamp")
            return now
        if self._clock is not None:
            value = self._clock()
            if not self._is_number(value):
                raise PhysMemError(CODE_INVALID_REQUEST, "invalid clock value")
            return value
        return time.time()

    @staticmethod
    def _contains(ranges, start: int, end: int):
        for low, high in ranges:
            if low <= start and end <= high:
                return (low, high)
        return None

    @staticmethod
    def _overflow_bytes(ranges, start: int, end: int) -> int:
        """Bytes that must be removed to fit inside one single range."""
        size = end - start
        covered = 0
        for low, high in ranges:
            overlap = min(end, high) - max(start, low)
            if overlap > covered:
                covered = overlap
        return size - covered

    def _ram_overlap_bytes(self, start: int, end: int) -> int:
        overlap = 0
        for low, high in self._system_ram:
            overlap += max(0, min(end, high) - max(start, low))
        return overlap

    def _check_range_locked(self, device: str, start: int, end: int) -> RangeCheck:
        ranges = self._devices[device]
        overlap = self._ram_overlap_bytes(start, end)
        if overlap:
            return RangeCheck(False, CODE_OVERLAPS_SYSTEM_RAM, overlap)
        if self._contains(ranges, start, end) is not None:
            return RangeCheck(True, CODE_OK, 0)
        return RangeCheck(
            False, CODE_OUT_OF_RANGE, self._overflow_bytes(ranges, start, end)
        )

    def _audit_denied_mapping(self, device, start, end, pid, code, now) -> None:
        try:
            at = self._resolve_now(now)
        except PhysMemError:
            at = 0.0
        self._audit.append(
            AuditRecord(
                mapping_id="",
                pid=pid if self._is_pid(pid) else 0,
                device=device if isinstance(device, str) else "",
                start=start if self._is_int(start) else 0,
                end=end if self._is_int(end) else 0,
                action="map",
                at=at,
                success=False,
                code=code,
            )
        )

    def register_device(self, device: str, ranges) -> int:
        with self._lock:
            device = self._device_name(device)
            if device in self._devices:
                raise PhysMemError(CODE_INVALID_RANGE, "device already registered")

            try:
                raw_ranges = list(ranges)
            except (TypeError, ValueError) as exc:
                raise PhysMemError(CODE_INVALID_RANGE, repr(exc)) from None

            parsed = []
            for item in raw_ranges:
                if not isinstance(item, (tuple, list)) or len(item) != 2:
                    raise PhysMemError(CODE_INVALID_RANGE, "range pair expected")
                parsed.append(self._range_pair(item[0], item[1]))
            parsed.sort(key=lambda pair: pair[0])

            for previous, current in zip(parsed, parsed[1:]):
                if current[0] < previous[1]:
                    raise PhysMemError(CODE_INVALID_RANGE, "overlapping ranges")

            for other_ranges in self._devices.values():
                for low, high in parsed:
                    for other_low, other_high in other_ranges:
                        if low < other_high and other_low < high:
                            raise PhysMemError(
                                CODE_INVALID_RANGE,
                                "range overlaps another device",
                            )

            self._devices[device] = tuple(parsed)
            return len(parsed)

    def reserve_system_ram(self, start: int, end: int) -> int:
        with self._lock:
            start, end = self._request_range(start, end)
            for low, high in self._system_ram:
                if start < high and low < end:
                    raise PhysMemError(CODE_INVALID_RANGE, "overlapping system RAM")
            self._system_ram.append((start, end))
            self._system_ram.sort(key=lambda pair: pair[0])
            return len(self._system_ram)

    def map_region(self, device: str, start: int, end: int, pid: int | None = None,
                   now: float | None = None) -> MapRecord:
        with self._lock:
            self._stats["map_requests"] += 1
            try:
                device = self._device_name(device)
                pid = self._pid_value(pid)
                start, end = self._request_range(start, end)
                if device not in self._devices:
                    raise PhysMemError(CODE_UNKNOWN_DEVICE, device)

                size = end - start
                if size > self.max_map_bytes:
                    raise PhysMemError(CODE_MAP_TOO_LARGE, size)

                check = self._check_range_locked(device, start, end)
                if not check.allowed:
                    raise PhysMemError(check.code, check.overflow_bytes)

                for mapping in self._mappings.values():
                    if (
                        mapping.pid == pid
                        and start < mapping.end
                        and mapping.start < end
                    ):
                        raise PhysMemError(
                            CODE_ALREADY_MAPPED, mapping.mapping_id
                        )

                used = self._used_bytes.get(pid, 0)
                if used + size > self.max_total_bytes_per_process:
                    raise PhysMemError(
                        CODE_QUOTA_EXCEEDED,
                        {
                            "used_bytes": used,
                            "requested_bytes": size,
                            "limit_bytes": self.max_total_bytes_per_process,
                        },
                    )

                at = self._resolve_now(now)
                mapping_id = self._next_mapping_id_locked()
                record = MapRecord(
                    mapping_id=mapping_id,
                    device=device,
                    start=start,
                    end=end,
                    size=size,
                    pid=pid,
                    mapped_at=at,
                )
                self._mappings[mapping_id] = record
                self._used_bytes[pid] = used + size
                self._stats["mapped_bytes"] += size
                self._audit.append(
                    AuditRecord(
                        mapping_id=mapping_id,
                        pid=pid,
                        device=device,
                        start=start,
                        end=end,
                        action="map",
                        at=at,
                    )
                )
                return record
            except PhysMemError as exc:
                self._stats["map_rejections"] += 1
                self._audit_denied_mapping(
                    device, start, end, pid, exc.code, now
                )
                raise

    def _next_mapping_id_locked(self) -> str:
        in_use = set(self._mappings)
        in_use.update(row.mapping_id for row in self._audit)
        while True:
            mapping_id = f"m-{self._next_mapping_id}"
            self._next_mapping_id += 1
            if mapping_id not in in_use:
                return mapping_id

    def unmap_region(self, mapping_id: str,
                     now: float | None = None) -> int:
        with self._lock:
            self._stats["unmap_requests"] += 1
            mapping_id = self._mapping_id_value(mapping_id)
            record = self._mappings.get(mapping_id)
            if record is None:
                self._stats["unmap_rejections"] += 1
                raise PhysMemError(CODE_UNKNOWN_MAPPING, mapping_id)

            at = self._resolve_now(now)
            del self._mappings[mapping_id]
            used = self._used_bytes.get(record.pid, 0) - record.size
            if used:
                self._used_bytes[record.pid] = used
            else:
                self._used_bytes.pop(record.pid, None)
            self._stats["unmapped_bytes"] += record.size
            self._audit.append(
                AuditRecord(
                    mapping_id=record.mapping_id,
                    pid=record.pid,
                    device=record.device,
                    start=record.start,
                    end=record.end,
                    action="unmap",
                    at=at,
                )
            )
            return record.size

    def release_process(self, pid: int,
                        now: float | None = None) -> int:
        with self._lock:
            pid = self._pid_value(pid)
            self._stats["release_requests"] += 1
            records = [
                record for record in self._mappings.values()
                if record.pid == pid
            ]
            if not records:
                return 0

            at = self._resolve_now(now)
            released = 0
            for record in records:
                self._mappings.pop(record.mapping_id, None)
                released += record.size
                self._stats["unmap_requests"] += 1
                self._stats["unmapped_bytes"] += record.size
                self._audit.append(
                    AuditRecord(
                        mapping_id=record.mapping_id,
                        pid=record.pid,
                        device=record.device,
                        start=record.start,
                        end=record.end,
                        action="unmap",
                        at=at,
                    )
                )
            self._used_bytes.pop(pid, None)
            return released

    def quota_status(self, pid: int) -> dict:
        with self._lock:
            pid = self._pid_value(pid)
            used = self._used_bytes.get(pid, 0)
            count = sum(1 for record in self._mappings.values()
                        if record.pid == pid)
            limit = self.max_total_bytes_per_process
            return {
                "pid": pid,
                "used_bytes": used,
                "limit_bytes": limit,
                "remaining_bytes": max(0, limit - used),
                "mappings": count,
            }

    def list_mappings(self, pid: int | None = None) -> tuple:
        with self._lock:
            if pid is not None:
                pid = self._pid_value(pid)
                return tuple(
                    record for record in self._mappings.values()
                    if record.pid == pid
                )
            return tuple(self._mappings.values())

    def check_range(self, device: str, start: int, end: int) -> RangeCheck:
        with self._lock:
            device = self._device_name(device)
            start, end = self._request_range(start, end)
            if device not in self._devices:
                raise PhysMemError(CODE_UNKNOWN_DEVICE, device)
            return self._check_range_locked(device, start, end)

    def audit_records(self, limit: int | None = None) -> tuple:
        with self._lock:
            if limit is None:
                return tuple(self._audit)
            if not self._is_int(limit) or limit <= 0:
                raise PhysMemError(CODE_INVALID_REQUEST, "invalid limit")
            return tuple(self._audit[-limit:])

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": STATE_VERSION,
                "devices": {
                    name: [[low, high] for low, high in ranges]
                    for name, ranges in self._devices.items()
                },
                "system_ram": [
                    [low, high] for low, high in self._system_ram
                ],
                "mappings": [
                    {
                        "mapping_id": record.mapping_id,
                        "device": record.device,
                        "start": record.start,
                        "end": record.end,
                        "size": record.size,
                        "pid": record.pid,
                        "mapped_at": record.mapped_at,
                    }
                    for record in self._mappings.values()
                ],
                "counters": {"next_mapping_id": self._next_mapping_id},
                "stats": self.stats(),
                "audit": [
                    {
                        "mapping_id": row.mapping_id,
                        "pid": row.pid,
                        "device": row.device,
                        "start": row.start,
                        "end": row.end,
                        "action": row.action,
                        "at": row.at,
                        "success": row.success,
                        "code": row.code,
                    }
                    for row in self._audit
                ],
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                restored = self._parse_snapshot(state)
            except PhysMemError as exc:
                if exc.code == CODE_SNAPSHOT_INVALID:
                    raise
                raise PhysMemError(CODE_SNAPSHOT_INVALID, exc.detail) from None
            except Exception as exc:
                raise PhysMemError(CODE_SNAPSHOT_INVALID, repr(exc)) from None

            (
                devices,
                system_ram,
                mappings,
                used_bytes,
                audit,
                next_mapping_id,
                stats,
            ) = restored
            self._devices = devices
            self._system_ram = system_ram
            self._mappings = mappings
            self._used_bytes = used_bytes
            self._audit = audit
            self._next_mapping_id = next_mapping_id
            self._stats = stats

    def stats(self) -> dict:
        with self._lock:
            active_bytes = sum(record.size
                               for record in self._mappings.values())
            return {
                "devices": len(self._devices),
                "device_ranges": sum(len(ranges)
                                     for ranges in self._devices.values()),
                "system_ram_ranges": len(self._system_ram),
                "mappings": len(self._mappings),
                "mapped_bytes": self._stats["mapped_bytes"],
                "unmapped_bytes": self._stats["unmapped_bytes"],
                "active_bytes": active_bytes,
                "processes": len({record.pid
                                  for record in self._mappings.values()}),
                "audit_records": len(self._audit),
                "map_requests": self._stats["map_requests"],
                "map_rejections": self._stats["map_rejections"],
                "unmap_requests": self._stats["unmap_requests"],
                "unmap_rejections": self._stats["unmap_rejections"],
                "release_requests": self._stats["release_requests"],
            }

    # -- snapshot validation ------------------------------------------------

    @staticmethod
    def _parse_device_ranges(value) -> tuple[tuple[int, int], ...]:
        if not isinstance(value, (list, tuple)):
            raise ValueError("device ranges must be a sequence")
        parsed = []
        for item in value:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise ValueError("device range must be a pair")
            start, end = item
            if (
                not PhysMemAccessGuard._is_int(start)
                or not PhysMemAccessGuard._is_int(end)
                or start < 0
                or end <= start
            ):
                raise ValueError("invalid device range")
            parsed.append((start, end))
        if parsed != sorted(parsed, key=lambda pair: pair[0]):
            raise ValueError("device ranges must be sorted")
        for previous, current in zip(parsed, parsed[1:]):
            if current[0] < previous[1]:
                raise ValueError("overlapping device ranges")
        return tuple(parsed)

    @staticmethod
    def _parse_system_ram(value) -> list[tuple[int, int]]:
        if not isinstance(value, (list, tuple)):
            raise ValueError("system RAM must be a sequence")
        parsed = []
        for item in value:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise ValueError("system RAM range must be a pair")
            start, end = item
            if (
                not PhysMemAccessGuard._is_int(start)
                or not PhysMemAccessGuard._is_int(end)
                or start < 0
                or end <= start
            ):
                raise ValueError("invalid system RAM range")
            parsed.append((start, end))
        if parsed != sorted(parsed, key=lambda pair: pair[0]):
            raise ValueError("system RAM ranges must be sorted")
        for previous, current in zip(parsed, parsed[1:]):
            if current[0] < previous[1]:
                raise ValueError("overlapping system RAM ranges")
        return parsed

    def _parse_snapshot(self, state):
        if not isinstance(state, dict):
            raise ValueError("snapshot must be a dict")
        if state.get("version") != STATE_VERSION:
            raise ValueError("unsupported snapshot version")
        for key in ("devices", "system_ram", "mappings", "counters", "stats"):
            if key not in state:
                raise ValueError(f"missing snapshot field: {key}")

        raw_devices = state["devices"]
        if not isinstance(raw_devices, dict):
            raise ValueError("devices must be a dict")
        devices: dict[str, tuple[tuple[int, int], ...]] = {}
        all_ranges = []
        for name, value in raw_devices.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError("invalid device name")
            ranges = self._parse_device_ranges(value)
            for low, high in ranges:
                for other_low, other_high in all_ranges:
                    if low < other_high and other_low < high:
                        raise ValueError("device ranges overlap")
                all_ranges.append((low, high))
            devices[name] = ranges

        system_ram = self._parse_system_ram(state["system_ram"])

        raw_mappings = state["mappings"]
        if isinstance(raw_mappings, dict):
            raw_mappings = list(raw_mappings.values())
        if not isinstance(raw_mappings, (list, tuple)):
            raise ValueError("mappings must be a sequence")
        mappings: dict[str, MapRecord] = {}
        active_ids = set()
        for item in raw_mappings:
            if isinstance(item, MapRecord):
                values = {
                    "mapping_id": item.mapping_id,
                    "device": item.device,
                    "start": item.start,
                    "end": item.end,
                    "size": item.size,
                    "pid": item.pid,
                    "mapped_at": item.mapped_at,
                }
            elif isinstance(item, dict):
                values = item
            else:
                raise ValueError("invalid mapping record")

            mapping_id = values.get("mapping_id")
            device = values.get("device")
            start = values.get("start")
            end = values.get("end")
            size = values.get("size")
            pid = values.get("pid")
            mapped_at = values.get("mapped_at")

            if not isinstance(mapping_id, str) or not mapping_id:
                raise ValueError("invalid mapping id")
            if mapping_id in mappings:
                raise ValueError("duplicate mapping id")
            if not isinstance(device, str) or device not in devices:
                raise ValueError("mapping references unknown device")
            if not self._is_pid(pid):
                raise ValueError("invalid mapping pid")
            if (
                not self._is_int(start)
                or not self._is_int(end)
                or start < 0
                or end <= start
            ):
                raise ValueError("invalid mapping range")
            if not self._is_int(size) or size != end - start:
                raise ValueError("invalid mapping size")
            if not self._is_number(mapped_at):
                raise ValueError("invalid mapping timestamp")
            if self._contains(devices[device], start, end) is None:
                raise ValueError("mapping outside device whitelist")
            for low, high in system_ram:
                if start < high and low < end:
                    raise ValueError("mapping overlaps system RAM")
            for other in mappings.values():
                if (
                    other.pid == pid
                    and start < other.end
                    and other.start < end
                ):
                    raise ValueError("overlapping mappings for process")

            mappings[mapping_id] = MapRecord(
                mapping_id=mapping_id,
                device=device,
                start=start,
                end=end,
                size=size,
                pid=pid,
                mapped_at=mapped_at,
            )
            active_ids.add(mapping_id)

        counters = state["counters"]
        if not isinstance(counters, dict):
            raise ValueError("counters must be a dict")
        next_mapping_id = counters.get("next_mapping_id")
        if not self._is_int(next_mapping_id) or next_mapping_id < 1:
            raise ValueError("invalid mapping counter")

        raw_stats = state["stats"]
        if not isinstance(raw_stats, dict):
            raise ValueError("stats must be a dict")
        required_stats = {
            "devices",
            "device_ranges",
            "system_ram_ranges",
            "mappings",
            "mapped_bytes",
            "unmapped_bytes",
            "active_bytes",
            "processes",
            "audit_records",
            "map_requests",
            "map_rejections",
            "unmap_requests",
            "unmap_rejections",
            "release_requests",
        }
        if not required_stats <= set(raw_stats):
            raise ValueError("stats are incomplete")
        for key in required_stats:
            value = raw_stats[key]
            if not self._is_int(value) or value < 0:
                raise ValueError("invalid stats value")

        if "audit" not in state:
            raise ValueError("missing snapshot field: audit")
        raw_audit = state["audit"]
        if not isinstance(raw_audit, (list, tuple)):
            raise ValueError("audit must be a sequence")
        audit: list[AuditRecord] = []
        map_rows: dict[str, AuditRecord] = {}
        unmap_rows: dict[str, AuditRecord] = {}
        map_count = 0
        map_rejections = 0
        for item in raw_audit:
            if isinstance(item, AuditRecord):
                values = {
                    "mapping_id": item.mapping_id,
                    "pid": item.pid,
                    "device": item.device,
                    "start": item.start,
                    "end": item.end,
                    "action": item.action,
                    "at": item.at,
                    "success": item.success,
                    "code": item.code,
                }
            elif isinstance(item, dict):
                values = item
            else:
                raise ValueError("invalid audit record")

            mapping_id = values.get("mapping_id")
            pid = values.get("pid")
            device = values.get("device")
            start = values.get("start")
            end = values.get("end")
            action = values.get("action")
            at = values.get("at")
            success = values.get("success", True)
            code = values.get("code", CODE_OK)

            if not isinstance(mapping_id, str):
                raise ValueError("invalid audit mapping id")
            if not isinstance(device, str):
                raise ValueError("invalid audit device")
            if not self._is_int(start) or not self._is_int(end):
                raise ValueError("invalid audit range")
            if action not in ("map", "unmap"):
                raise ValueError("invalid audit action")
            if not isinstance(success, bool):
                raise ValueError("invalid audit success flag")
            if not isinstance(code, str) or not code:
                raise ValueError("invalid audit code")
            if not self._is_number(at):
                raise ValueError("invalid audit timestamp")

            if success:
                if not self._is_pid(pid):
                    raise ValueError("invalid audit pid")
                if not mapping_id or device not in devices:
                    raise ValueError("invalid successful audit record")
                if start < 0 or end <= start:
                    raise ValueError("invalid audit range")
                if self._contains(devices[device], start, end) is None:
                    raise ValueError("audit range outside whitelist")
                for low, high in system_ram:
                    if start < high and low < end:
                        raise ValueError("audit range overlaps system RAM")
                if action == "map":
                    if mapping_id in map_rows:
                        raise ValueError("duplicate map audit")
                    map_rows[mapping_id] = AuditRecord(
                        mapping_id=mapping_id,
                        pid=pid,
                        device=device,
                        start=start,
                        end=end,
                        action=action,
                        at=at,
                        success=True,
                        code=code,
                    )
                else:
                    if mapping_id in unmap_rows:
                        raise ValueError("duplicate unmap audit")
                    unmap_rows[mapping_id] = AuditRecord(
                        mapping_id=mapping_id,
                        pid=pid,
                        device=device,
                        start=start,
                        end=end,
                        action=action,
                        at=at,
                        success=True,
                        code=code,
                    )
            else:
                if action != "map":
                    raise ValueError("invalid rejected audit action")
                if pid < 0:
                    raise ValueError("invalid rejected audit pid")
                map_rejections += 1

            if action == "map":
                map_count += 1
            audit.append(
                AuditRecord(
                    mapping_id=mapping_id,
                    pid=pid,
                    device=device,
                    start=start,
                    end=end,
                    action=action,
                    at=at,
                    success=success,
                    code=code,
                )
            )

        for mapping_id, record in map_rows.items():
            unmapped = unmap_rows.get(mapping_id)
            if mapping_id in active_ids:
                if unmapped is not None:
                    raise ValueError("active mapping has unmap audit")
                current = mappings[mapping_id]
                if (
                    current.pid != record.pid
                    or current.device != record.device
                    or current.start != record.start
                    or current.end != record.end
                    or current.mapped_at != record.at
                ):
                    raise ValueError("mapping does not match audit")
            elif unmapped is None:
                raise ValueError("missing unmap audit")
            else:
                if (
                    unmapped.pid != record.pid
                    or unmapped.device != record.device
                    or unmapped.start != record.start
                    or unmapped.end != record.end
                ):
                    raise ValueError("unmap does not match map audit")

        if set(unmap_rows) - set(map_rows):
            raise ValueError("unmap without map audit")
        if set(active_ids) - set(map_rows):
            raise ValueError("mapping without map audit")

        mapped_bytes = sum(
            row.end - row.start
            for row in map_rows.values()
        )
        unmapped_bytes = sum(
            row.end - row.start
            for row in unmap_rows.values()
        )
        active_bytes = sum(record.size for record in mappings.values())

        if raw_stats["mapped_bytes"] != mapped_bytes:
            raise ValueError("mapped byte count mismatch")
        if raw_stats["unmapped_bytes"] != unmapped_bytes:
            raise ValueError("unmapped byte count mismatch")
        if raw_stats["active_bytes"] != active_bytes:
            raise ValueError("active byte count mismatch")
        if raw_stats["mappings"] != len(mappings):
            raise ValueError("mapping count mismatch")
        if raw_stats["devices"] != len(devices):
            raise ValueError("device count mismatch")
        if raw_stats["device_ranges"] != sum(
            len(ranges) for ranges in devices.values()
        ):
            raise ValueError("device range count mismatch")
        if raw_stats["system_ram_ranges"] != len(system_ram):
            raise ValueError("system RAM count mismatch")
        if raw_stats["processes"] != len(
            {record.pid for record in mappings.values()}
        ):
            raise ValueError("process count mismatch")
        if raw_stats["audit_records"] != len(audit):
            raise ValueError("audit count mismatch")
        if raw_stats["map_requests"] != map_count:
            raise ValueError("map request count mismatch")
        if raw_stats["map_rejections"] != map_rejections:
            raise ValueError("map rejection count mismatch")
        if raw_stats["unmap_requests"] != (
            len(unmap_rows) + raw_stats["unmap_rejections"]
        ):
            raise ValueError("unmap request count mismatch")
        if mapped_bytes - unmapped_bytes != active_bytes:
            raise ValueError("byte accounting mismatch")

        for mapping_id in set(mappings) | set(map_rows):
            suffix = mapping_id[2:] if mapping_id.startswith("m-") else ""
            if suffix.isdigit() and int(suffix) >= next_mapping_id:
                raise ValueError("mapping counter reuses id")

        used_bytes: dict[int, int] = {}
        for record in mappings.values():
            used_bytes[record.pid] = used_bytes.get(record.pid, 0) + record.size

        stats = {
            "map_requests": raw_stats["map_requests"],
            "map_rejections": raw_stats["map_rejections"],
            "unmap_requests": raw_stats["unmap_requests"],
            "unmap_rejections": raw_stats["unmap_rejections"],
            "release_requests": raw_stats["release_requests"],
            "mapped_bytes": mapped_bytes,
            "unmapped_bytes": unmapped_bytes,
        }
        return (
            devices,
            system_ram,
            mappings,
            used_bytes,
            audit,
            next_mapping_id,
            stats,
        )
