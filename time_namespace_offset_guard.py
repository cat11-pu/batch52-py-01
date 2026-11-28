"""Time namespace clock offsets: bounded settings, forward-only monotonic reads, generation snapshots."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass

SECOND_NS = 1_000_000_000
MAX_OFFSET_NS = 2_147_483_648 * SECOND_NS
MIN_OFFSET_NS = -MAX_OFFSET_NS
CLOCKS = ("MONOTONIC", "BOOTTIME", "REALTIME")
SNAPSHOT_VERSION = 1
_NAMESPACE_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
_SNAPSHOT_FIELDS = {
    "ns_id",
    "generation",
    "monotonic_offset_ns",
    "boottime_offset_ns",
    "drift_ns",
    "frozen",
}
_STATS_FIELDS = (
    "namespaces",
    "sets",
    "rejected",
    "reads",
    "conversions",
    "restores",
)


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
        self._validate_namespace_id(ns_id)
        with self._lock:
            if ns_id in self._namespaces:
                raise TimeNamespaceError("TNS_NAMESPACE_EXISTS", ns_id)
            if len(self._namespaces) >= self.max_namespaces:
                raise TimeNamespaceError(
                    "TNS_CAPACITY_EXCEEDED",
                    {"max_namespaces": self.max_namespaces},
                )
            state = NamespaceState(
                ns_id=ns_id,
                generation=0,
                monotonic_offset_ns=0,
                boottime_offset_ns=0,
                drift_ns=0,
                frozen=False,
            )
            self._namespaces[ns_id] = state
            return state

    def remove_namespace(self, ns_id: str) -> NamespaceState:
        with self._lock:
            state = self._get_namespace(ns_id)
            del self._namespaces[ns_id]
            return state

    def namespace(self, ns_id: str) -> NamespaceState:
        with self._lock:
            return self._get_namespace(ns_id)

    def namespaces(self) -> tuple[NamespaceState, ...]:
        with self._lock:
            return tuple(self._namespaces[ns_id] for ns_id in sorted(self._namespaces))

    def set_offset(self, ns_id: str, *, monotonic_offset_ns: int | None = None,
                   boottime_offset_ns: int | None = None) -> OffsetChange:
        with self._lock:
            state = self._get_namespace_for_set(ns_id)
            if state.frozen:
                self._reject_set("TNS_NAMESPACE_FROZEN", ns_id)
            if monotonic_offset_ns is None and boottime_offset_ns is None:
                self._reject_set("TNS_NO_OFFSET", ns_id)

            updates = {}
            if monotonic_offset_ns is not None:
                self._validate_offset(monotonic_offset_ns, "monotonic_offset_ns")
                updates["monotonic_offset_ns"] = monotonic_offset_ns
            if boottime_offset_ns is not None:
                self._validate_offset(boottime_offset_ns, "boottime_offset_ns")
                updates["boottime_offset_ns"] = boottime_offset_ns

            new_monotonic = updates.get(
                "monotonic_offset_ns", state.monotonic_offset_ns
            )
            new_boottime = updates.get("boottime_offset_ns", state.boottime_offset_ns)
            rewind_ns = (
                max(0, state.monotonic_offset_ns - new_monotonic)
                + max(0, state.boottime_offset_ns - new_boottime)
            )
            if rewind_ns:
                drift_ns = state.drift_ns + rewind_ns
                self._namespaces[ns_id] = NamespaceState(
                    ns_id=state.ns_id,
                    generation=state.generation,
                    monotonic_offset_ns=state.monotonic_offset_ns,
                    boottime_offset_ns=state.boottime_offset_ns,
                    drift_ns=drift_ns,
                    frozen=state.frozen,
                )
                self._reject_set(
                    "TNS_OFFSET_REWIND",
                    {"rewind_ns": rewind_ns, "drift_ns": drift_ns},
                )

            new_state = NamespaceState(
                ns_id=state.ns_id,
                generation=state.generation + 1,
                monotonic_offset_ns=new_monotonic,
                boottime_offset_ns=new_boottime,
                drift_ns=state.drift_ns,
                frozen=state.frozen,
            )
            self._namespaces[ns_id] = new_state
            self._counters["sets"] += 1
            return OffsetChange(
                ns_id=state.ns_id,
                generation=new_state.generation,
                previous_monotonic_ns=state.monotonic_offset_ns,
                monotonic_offset_ns=new_state.monotonic_offset_ns,
                previous_boottime_ns=state.boottime_offset_ns,
                boottime_offset_ns=new_state.boottime_offset_ns,
                drift_ns=new_state.drift_ns,
            )

    def freeze(self, ns_id: str) -> NamespaceState:
        with self._lock:
            state = self._get_namespace(ns_id)
            if state.frozen:
                return state
            frozen = self._replace_state(state, frozen=True)
            self._namespaces[ns_id] = frozen
            return frozen

    def thaw(self, ns_id: str) -> NamespaceState:
        with self._lock:
            state = self._get_namespace(ns_id)
            if not state.frozen:
                return state
            thawed = self._replace_state(state, frozen=False)
            self._namespaces[ns_id] = thawed
            return thawed

    def read_clock(self, ns_id: str, clock: str, host_ns: int) -> ClockReading:
        with self._lock:
            state = self._get_namespace(ns_id)
            self._validate_clock(clock)
            if not self._is_int(host_ns):
                raise TimeNamespaceError("TNS_READ_INVALID", host_ns)
            value_ns = host_ns + self._clock_offset(state, clock)
            self._counters["reads"] += 1
            return ClockReading(
                ns_id=state.ns_id,
                clock=clock,
                host_ns=host_ns,
                value_ns=value_ns,
                generation=state.generation,
            )

    def to_host(self, ns_id: str, ns_value: int, *, clock: str = "MONOTONIC") -> int:
        with self._lock:
            state = self._get_namespace(ns_id)
            self._validate_clock(clock)
            if not self._is_int(ns_value):
                raise TimeNamespaceError("TNS_READ_INVALID", ns_value)
            host_ns = ns_value - self._clock_offset(state, clock)
            self._counters["conversions"] += 1
            return host_ns

    def convert_between(self, src_ns_id: str, dst_ns_id: str, value_ns: int, *,
                        clock: str = "MONOTONIC") -> int:
        with self._lock:
            src = self._get_namespace(src_ns_id)
            dst = self._get_namespace(dst_ns_id)
            self._validate_clock(clock)
            if not self._is_int(value_ns):
                raise TimeNamespaceError("TNS_READ_INVALID", value_ns)
            host_ns = value_ns - self._clock_offset(src, clock)
            converted_ns = host_ns + self._clock_offset(dst, clock)
            self._counters["conversions"] += 1
            return converted_ns

    def snapshot(self) -> dict:
        with self._lock:
            namespaces = {
                ns_id: {
                    "ns_id": state.ns_id,
                    "generation": state.generation,
                    "monotonic_offset_ns": state.monotonic_offset_ns,
                    "boottime_offset_ns": state.boottime_offset_ns,
                    "drift_ns": state.drift_ns,
                    "frozen": state.frozen,
                }
                for ns_id, state in sorted(self._namespaces.items())
            }
            return {
                "version": SNAPSHOT_VERSION,
                "namespaces": namespaces,
                "stats": self._stats_unlocked(),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            namespaces, counters = self._validate_snapshot(state)
            if len(namespaces) > self.max_namespaces:
                raise TimeNamespaceError(
                    "TNS_CAPACITY_EXCEEDED",
                    {"max_namespaces": self.max_namespaces},
                )
            counters["restores"] += 1
            self._namespaces = namespaces
            self._counters = counters

    def stats(self) -> dict:
        with self._lock:
            return self._stats_unlocked()

    @staticmethod
    def _is_int(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    @staticmethod
    def _validate_namespace_id(ns_id: object) -> None:
        if not isinstance(ns_id, str) or _NAMESPACE_ID_RE.fullmatch(ns_id) is None:
            raise TimeNamespaceError("TNS_NAMESPACE_INVALID", ns_id)

    @staticmethod
    def _validate_clock(clock: object) -> None:
        if clock not in CLOCKS:
            raise TimeNamespaceError("TNS_UNKNOWN_CLOCK", clock)

    def _validate_offset(self, value: object, field: str) -> None:
        if not self._is_int(value):
            self._reject_set(
                "TNS_OFFSET_INVALID",
                {"field": field, "value": value},
            )
        if value < MIN_OFFSET_NS or value > MAX_OFFSET_NS:
            self._reject_set(
                "TNS_OFFSET_OUT_OF_RANGE",
                {"field": field, "value": value},
            )

    def _get_namespace(self, ns_id: str) -> NamespaceState:
        try:
            return self._namespaces[ns_id]
        except (KeyError, TypeError):
            raise TimeNamespaceError("TNS_UNKNOWN_NAMESPACE", ns_id) from None

    def _get_namespace_for_set(self, ns_id: str) -> NamespaceState:
        try:
            return self._namespaces[ns_id]
        except (KeyError, TypeError):
            self._reject_set("TNS_UNKNOWN_NAMESPACE", ns_id)
        raise AssertionError("unreachable")

    def _reject_set(self, code: str, detail: object) -> None:
        self._counters["rejected"] += 1
        raise TimeNamespaceError(code, detail)

    @staticmethod
    def _clock_offset(state: NamespaceState, clock: str) -> int:
        if clock == "MONOTONIC":
            return state.monotonic_offset_ns
        if clock == "BOOTTIME":
            return state.boottime_offset_ns
        return 0

    @staticmethod
    def _replace_state(state: NamespaceState, *, frozen: bool) -> NamespaceState:
        return NamespaceState(
            ns_id=state.ns_id,
            generation=state.generation,
            monotonic_offset_ns=state.monotonic_offset_ns,
            boottime_offset_ns=state.boottime_offset_ns,
            drift_ns=state.drift_ns,
            frozen=frozen,
        )

    def _stats_unlocked(self) -> dict:
        return {
            "namespaces": len(self._namespaces),
            "sets": self._counters["sets"],
            "rejected": self._counters["rejected"],
            "reads": self._counters["reads"],
            "conversions": self._counters["conversions"],
            "restores": self._counters["restores"],
        }

    def _snapshot_invalid(self, detail: object) -> None:
        raise TimeNamespaceError("TNS_SNAPSHOT_INVALID", detail)

    def _validate_snapshot(self, state: object) -> tuple[dict[str, NamespaceState], dict]:
        if not isinstance(state, dict):
            self._snapshot_invalid("snapshot must be a dict")
        version = state.get("version")
        if not self._is_int(version) or version != SNAPSHOT_VERSION:
            self._snapshot_invalid("version")
        raw_namespaces = state.get("namespaces")
        if not isinstance(raw_namespaces, dict):
            self._snapshot_invalid("namespaces")
        raw_stats = state.get("stats")
        if not isinstance(raw_stats, dict):
            self._snapshot_invalid("stats")

        namespaces: dict[str, NamespaceState] = {}
        for ns_id, raw in raw_namespaces.items():
            if not isinstance(ns_id, str) or _NAMESPACE_ID_RE.fullmatch(ns_id) is None:
                self._snapshot_invalid("namespace id")
            if not isinstance(raw, dict) or not _SNAPSHOT_FIELDS.issubset(raw):
                self._snapshot_invalid(ns_id)
            if raw["ns_id"] != ns_id:
                self._snapshot_invalid(ns_id)
            generation = raw["generation"]
            if not self._is_int(generation) or generation < 0:
                self._snapshot_invalid("generation")
            monotonic = raw["monotonic_offset_ns"]
            boottime = raw["boottime_offset_ns"]
            drift = raw["drift_ns"]
            frozen = raw["frozen"]
            if not self._is_int(monotonic) or not (
                MIN_OFFSET_NS <= monotonic <= MAX_OFFSET_NS
            ):
                self._snapshot_invalid("monotonic_offset_ns")
            if not self._is_int(boottime) or not (
                MIN_OFFSET_NS <= boottime <= MAX_OFFSET_NS
            ):
                self._snapshot_invalid("boottime_offset_ns")
            if not self._is_int(drift) or drift < 0:
                self._snapshot_invalid("drift_ns")
            if not isinstance(frozen, bool):
                self._snapshot_invalid("frozen")
            namespaces[ns_id] = NamespaceState(
                ns_id=ns_id,
                generation=generation,
                monotonic_offset_ns=monotonic,
                boottime_offset_ns=boottime,
                drift_ns=drift,
                frozen=frozen,
            )

        counters = {}
        for field in _STATS_FIELDS:
            if field not in raw_stats:
                self._snapshot_invalid(field)
            value = raw_stats[field]
            if not self._is_int(value) or value < 0:
                self._snapshot_invalid(field)
            counters[field] = value
        if counters["namespaces"] != len(namespaces):
            self._snapshot_invalid("namespaces count")
        counters.pop("namespaces")
        return namespaces, counters
