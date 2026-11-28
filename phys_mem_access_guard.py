"""Physical memory access guard.

Tracks the whitelisted physical ranges of each device, the system RAM windows
that must never be mapped, and the bytes every process has already mapped.
A mapping request has to be contained in one single whitelisted range, must
not touch system RAM, and both mapping and unmapping are audited.
"""

from __future__ import annotations

import threading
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

    def register_device(self, device: str, ranges) -> int:
        raise NotImplementedError

    def reserve_system_ram(self, start: int, end: int) -> int:
        raise NotImplementedError

    def map_region(self, device: str, start: int, end: int, *, pid: int,
                   now: float | None = None) -> MapRecord:
        raise NotImplementedError

    def unmap_region(self, mapping_id: str, *,
                     now: float | None = None) -> int:
        raise NotImplementedError

    def release_process(self, pid: int, *, now: float | None = None) -> int:
        raise NotImplementedError

    def quota_status(self, pid: int) -> dict:
        raise NotImplementedError

    def list_mappings(self, pid: int | None = None) -> tuple:
        raise NotImplementedError

    def check_range(self, device: str, start: int, end: int) -> RangeCheck:
        raise NotImplementedError

    def audit_records(self, *, limit: int | None = None) -> tuple:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
