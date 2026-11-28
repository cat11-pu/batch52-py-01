"""Time namespace clock offsets: bounded settings, forward-only monotonic reads, generation snapshots."""

from __future__ import annotations

import threading
from dataclasses import dataclass

SECOND_NS = 1_000_000_000
MAX_OFFSET_NS = 2_147_483_648 * SECOND_NS
MIN_OFFSET_NS = -MAX_OFFSET_NS
CLOCKS = ("MONOTONIC", "BOOTTIME", "REALTIME")
SNAPSHOT_VERSION = 1


class TimeNamespaceError(ValueError):
    """Raised when a namespace operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class NamespaceState:
    ns_id: str
    generation: int
    monotonic_offset_ns: int
    boottime_offset_ns: int
    drift_ns: int
    frozen: bool


@dataclass(frozen=True)
class ClockReading:
    ns_id: str
    clock: str
    host_ns: int
    value_ns: int
    generation: int


@dataclass(frozen=True)
class OffsetChange:
    ns_id: str
    generation: int
    previous_monotonic_ns: int
    monotonic_offset_ns: int
    previous_boottime_ns: int
    boottime_offset_ns: int
    drift_ns: int


class TimeNamespaceGuard:
    """Track per-namespace clock offsets and answer clock reads, conversions and snapshots."""

    def __init__(self, *, max_namespaces: int = 64) -> None:
        self.max_namespaces = max_namespaces
        self._lock = threading.RLock()
        self._namespaces: dict[str, NamespaceState] = {}
        self._counters = {
            "sets": 0,
            "rejected": 0,
            "reads": 0,
            "conversions": 0,
            "restores": 0,
        }

    def create_namespace(self, ns_id: str) -> NamespaceState:
        raise NotImplementedError

    def remove_namespace(self, ns_id: str) -> NamespaceState:
        raise NotImplementedError

    def namespace(self, ns_id: str) -> NamespaceState:
        raise NotImplementedError

    def namespaces(self) -> tuple[NamespaceState, ...]:
        raise NotImplementedError

    def set_offset(self, ns_id: str, *, monotonic_offset_ns: int | None = None,
                   boottime_offset_ns: int | None = None) -> OffsetChange:
        raise NotImplementedError

    def freeze(self, ns_id: str) -> NamespaceState:
        raise NotImplementedError

    def thaw(self, ns_id: str) -> NamespaceState:
        raise NotImplementedError

    def read_clock(self, ns_id: str, clock: str, host_ns: int) -> ClockReading:
        raise NotImplementedError

    def to_host(self, ns_id: str, ns_value: int, *, clock: str = "MONOTONIC") -> int:
        raise NotImplementedError

    def convert_between(self, src_ns_id: str, dst_ns_id: str, value_ns: int, *,
                        clock: str = "MONOTONIC") -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
