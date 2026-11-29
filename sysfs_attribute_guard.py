"""sysfs attribute admission: class policy, value domain, leases and original-value restore."""

from __future__ import annotations

import copy
import re
import threading
from dataclasses import dataclass

SUPPORTED_KINDS = ("int", "enum", "str")
WRITE_MODES = ("temp", "persistent")
MAX_STRING_LENGTH = 64
SNAPSHOT_VERSION = 1

_INTEGER_RE = re.compile(r"[+-]?[0-9]+")
_SPEC_KEYS = {"path", "kind", "minimum", "maximum", "choices", "write_once"}
_DEVICE_KEYS = {"device_class", "values", "write_counts"}
_PENDING_KEYS = {"device_id", "path", "target_value", "reason", "deadline_ns"}
_STAT_KEYS = {"classes", "devices", "writes", "refused", "reverts", "restores"}
_COUNTER_KEYS = ("writes", "refused", "reverts", "restores")


class SysfsError(ValueError):
    """Raised when an attribute operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class AttributeSpec:
    path: str
    kind: str
    minimum: int | None = None
    maximum: int | None = None
    choices: tuple[str, ...] = ()
    write_once: bool = False


@dataclass(frozen=True)
class DeviceRecord:
    device_id: str
    device_class: str
    values: tuple[tuple[str, str], ...]
    write_counts: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class WriteResult:
    device_id: str
    path: str
    previous: str
    written: str
    mode: str
    lease_deadline_ns: int | None


@dataclass(frozen=True)
class RestoreTask:
    device_id: str
    path: str
    target_value: str
    reason: str
    deadline_ns: int | None


@dataclass(frozen=True)
class RestoreResult:
    device_id: str
    path: str
    restored_value: str
    reason: str


class SysfsAttributeGuard:
    """Admit attribute writes per device class and keep original values restorable."""

    def __init__(self, *, default_lease_s: int = 300, max_devices: int = 256) -> None:
        self.default_lease_s = default_lease_s
        self.max_devices = max_devices
        self._lock = threading.RLock()
        self._classes: dict[str, tuple[AttributeSpec, ...]] = {}
        self._devices: dict[str, dict] = {}
        self._pending: dict[tuple[str, str], RestoreTask] = {}
        self._readback_faults: dict[tuple[str, str], str] = {}
        self._counters = {"writes": 0, "refused": 0, "reverts": 0, "restores": 0}

    # ------------------------------------------------------------------
    # Class and device policy
    # ------------------------------------------------------------------

    def _normalize_specs(self, specs) -> tuple[AttributeSpec, ...]:
        try:
            items = list(specs)
        except TypeError:
            raise SysfsError("SYSFS_SCHEMA_INVALID", "specs must be iterable")
        if not items:
            raise SysfsError("SYSFS_SCHEMA_INVALID", "attribute table is empty")

        normalized: list[AttributeSpec] = []
        seen: set[str] = set()
        for item in items:
            if not isinstance(item, AttributeSpec):
                raise SysfsError("SYSFS_SCHEMA_INVALID", "spec must be AttributeSpec")

            path = item.path
            if not isinstance(path, str) or not path:
                raise SysfsError("SYSFS_SCHEMA_INVALID", "invalid attribute path")
            if path in seen:
                raise SysfsError("SYSFS_SCHEMA_INVALID", f"duplicate attribute {path!r}")
            seen.add(path)

            kind = item.kind
            if kind not in SUPPORTED_KINDS:
                raise SysfsError("SYSFS_SCHEMA_INVALID", f"unsupported kind {kind!r}")

            minimum = item.minimum
            maximum = item.maximum
            if minimum is not None and type(minimum) is not int:
                raise SysfsError("SYSFS_SCHEMA_INVALID", "minimum must be an integer")
            if maximum is not None and type(maximum) is not int:
                raise SysfsError("SYSFS_SCHEMA_INVALID", "maximum must be an integer")
            if kind == "int":
                if type(minimum) is not int or type(maximum) is not int:
                    raise SysfsError("SYSFS_SCHEMA_INVALID", "int bounds are required")
                if minimum > maximum:
                    raise SysfsError("SYSFS_SCHEMA_INVALID", "minimum exceeds maximum")

            choices = item.choices
            if choices is None:
                choices = ()
            elif isinstance(choices, str):
                choices = (choices,)
            else:
                try:
                    choices = tuple(choices)
                except TypeError:
                    raise SysfsError("SYSFS_SCHEMA_INVALID", "choices must be iterable")
            if any(not isinstance(choice, str) for choice in choices):
                raise SysfsError("SYSFS_SCHEMA_INVALID", "choices must be strings")
            if kind == "enum" and not choices:
                raise SysfsError("SYSFS_SCHEMA_INVALID", "enum choices are required")

            normalized.append(
                AttributeSpec(path, kind, minimum, maximum, choices, item.write_once)
            )

        normalized.sort(key=lambda spec: spec.path)
        return tuple(normalized)

    def define_class(self, device_class: str, specs) -> tuple[AttributeSpec, ...]:
        with self._lock:
            normalized = self._normalize_specs(specs)
            self._classes[device_class] = normalized
            return normalized

    def class_specs(self, device_class: str) -> tuple[AttributeSpec, ...]:
        with self._lock:
            try:
                return self._classes[device_class]
            except KeyError:
                raise SysfsError("SYSFS_UNKNOWN_CLASS", device_class)

    def _spec_map(self, device_class: str) -> dict[str, AttributeSpec]:
        return {spec.path: spec for spec in self._classes[device_class]}

    def _coerce_value(self, spec: AttributeSpec, value) -> str:
        if spec.kind == "int":
            if type(value) is int:
                number = value
            elif isinstance(value, str) and _INTEGER_RE.fullmatch(value):
                number = int(value, 10)
            else:
                raise SysfsError("SYSFS_VALUE_OUT_OF_RANGE", value)
            if number < spec.minimum or number > spec.maximum:
                raise SysfsError("SYSFS_VALUE_OUT_OF_RANGE", value)
            return str(number)

        if spec.kind == "enum":
            if not isinstance(value, str) or value not in spec.choices:
                raise SysfsError("SYSFS_VALUE_INVALID", value)
            return value

        if not isinstance(value, str):
            raise SysfsError("SYSFS_VALUE_INVALID", value)
        if not 1 <= len(value) <= MAX_STRING_LENGTH:
            raise SysfsError("SYSFS_VALUE_INVALID", value)
        if any(character.isspace() for character in value):
            raise SysfsError("SYSFS_VALUE_INVALID", value)
        return value

    def _initial_values(self, specs: tuple[AttributeSpec, ...], values) -> dict[str, str]:
        if values is None:
            supplied = {}
        elif isinstance(values, dict):
            supplied = values
        else:
            raise SysfsError("SYSFS_VALUE_INVALID", "values must be a mapping")

        spec_map = {spec.path: spec for spec in specs}
        for path in supplied:
            if path not in spec_map:
                raise SysfsError("SYSFS_UNKNOWN_ATTRIBUTE", path)

        resolved: dict[str, str] = {}
        for spec in specs:
            if spec.path in supplied:
                resolved[spec.path] = self._coerce_value(spec, supplied[spec.path])
            elif spec.kind == "int":
                resolved[spec.path] = str(spec.minimum)
            elif spec.kind == "enum":
                resolved[spec.path] = spec.choices[0]
            else:
                resolved[spec.path] = ""
        return {path: resolved[path] for path in sorted(resolved)}

    def _record_locked(self, device_id: str) -> DeviceRecord:
        device = self._devices[device_id]
        values = tuple(sorted(device["values"].items()))
        write_counts = tuple(sorted(device["write_counts"].items()))
        return DeviceRecord(device_id, device["device_class"], values, write_counts)

    def attach_device(self, device_id: str, *, device_class: str,
                      values: dict | None = None) -> DeviceRecord:
        with self._lock:
            if device_class not in self._classes:
                raise SysfsError("SYSFS_UNKNOWN_CLASS", device_class)
            if device_id in self._devices:
                raise SysfsError("SYSFS_DEVICE_EXISTS", device_id)

            specs = self._classes[device_class]
            resolved = self._initial_values(specs, values)

            if len(self._devices) >= self.max_devices:
                raise SysfsError("SYSFS_CAPACITY_EXCEEDED", device_id)

            self._devices[device_id] = {
                "device_class": device_class,
                "values": resolved,
                "write_counts": {spec.path: 0 for spec in specs},
            }
            return self._record_locked(device_id)

    def detach_device(self, device_id: str) -> tuple[RestoreTask, ...]:
        with self._lock:
            if device_id not in self._devices:
                raise SysfsError("SYSFS_UNKNOWN_DEVICE", device_id)

            del self._devices[device_id]
            for key in [key for key in self._readback_faults if key[0] == device_id]:
                del self._readback_faults[key]

            detached: list[RestoreTask] = []
            for key in sorted(self._pending):
                if key[0] != device_id:
                    continue
                task = self._pending[key]
                pending = RestoreTask(
                    task.device_id, task.path, task.target_value, "detach",
                    task.deadline_ns,
                )
                self._pending[key] = pending
                detached.append(pending)
            return tuple(detached)

    def device(self, device_id: str) -> DeviceRecord:
        with self._lock:
            if device_id not in self._devices:
                raise SysfsError("SYSFS_UNKNOWN_DEVICE", device_id)
            return self._record_locked(device_id)

    def devices(self) -> tuple[DeviceRecord, ...]:
        with self._lock:
            return tuple(self._record_locked(device_id)
                         for device_id in sorted(self._devices))

    # ------------------------------------------------------------------
    # Attribute access
    # ------------------------------------------------------------------

    def _lookup_attribute(self, device_id: str, path: str):
        if device_id not in self._devices:
            raise SysfsError("SYSFS_UNKNOWN_DEVICE", device_id)
        device = self._devices[device_id]
        spec = self._spec_map(device["device_class"]).get(path)
        if spec is None:
            raise SysfsError("SYSFS_UNKNOWN_ATTRIBUTE", path)
        return device, spec

    def read_attribute(self, device_id: str, path: str) -> str:
        with self._lock:
            device, _ = self._lookup_attribute(device_id, path)
            return device["values"][path]

    def _readback_value(self, device_id: str, path: str) -> str:
        fault = self._readback_faults.get((device_id, path))
        if fault is not None:
            return fault
        return self._devices[device_id]["values"][path]

    def write_attribute(self, device_id: str, path: str, value, *, mode: str = "temp",
                        lease_s: int | None = None, now_ns: int = 0) -> WriteResult:
        with self._lock:
            try:
                device, spec = self._lookup_attribute(device_id, path)
                if mode not in WRITE_MODES:
                    raise SysfsError("SYSFS_MODE_INVALID", mode)

                count = device["write_counts"][path]
                if spec.write_once and count > 0:
                    raise SysfsError("SYSFS_WRITE_ONCE", path)

                written = self._coerce_value(spec, value)
                previous = device["values"][path]

                lease_deadline = None
                pending = None
                if mode == "temp":
                    seconds = self.default_lease_s if lease_s is None else lease_s
                    lease_deadline = int(now_ns) + int(seconds * 1_000_000_000)
                    existing = self._pending.get((device_id, path))
                    if existing is None:
                        target = previous
                        reason = "lease"
                    else:
                        target = existing.target_value
                        reason = existing.reason
                    pending = RestoreTask(
                        device_id, path, target, reason, lease_deadline
                    )

                device["values"][path] = written
                if self._readback_value(device_id, path) != written:
                    device["values"][path] = previous
                    self._counters["reverts"] += 1
                    raise SysfsError("SYSFS_READBACK_MISMATCH", path)

                if pending is not None:
                    self._pending[(device_id, path)] = pending
                device["write_counts"][path] = count + 1
                self._counters["writes"] += 1
                return WriteResult(
                    device_id, path, previous, written, mode, lease_deadline
                )
            except SysfsError:
                self._counters["refused"] += 1
                raise

    def set_readback_fault(self, device_id: str, path: str, value: str | None) -> None:
        with self._lock:
            key = (device_id, path)
            if value is None:
                self._readback_faults.pop(key, None)
            else:
                self._readback_faults[key] = str(value)

    # ------------------------------------------------------------------
    # Lease expiry and restore tasks
    # ------------------------------------------------------------------

    def expire_leases(self, now_ns: int) -> int:
        with self._lock:
            due = [
                key for key, task in self._pending.items()
                if task.deadline_ns is not None
                and task.deadline_ns <= now_ns
                and key[0] in self._devices
            ]
            reverted = 0
            for key in sorted(due):
                task = self._pending[key]
                device = self._devices.get(task.device_id)
                if device is None or task.path not in device["values"]:
                    continue
                device["values"][task.path] = task.target_value
                del self._pending[key]
                self._counters["reverts"] += 1
                reverted += 1
            return reverted

    def pending_restores(self) -> tuple[RestoreTask, ...]:
        with self._lock:
            return tuple(self._pending[key] for key in sorted(self._pending))

    def complete_restore(self, device_id: str, path: str, now_ns: int = 0) -> RestoreResult:
        with self._lock:
            key = (device_id, path)
            task = self._pending.get(key)
            if task is None:
                raise SysfsError("SYSFS_RESTORE_NOT_FOUND", key)
            if device_id not in self._devices:
                raise SysfsError("SYSFS_UNKNOWN_DEVICE", device_id)
            device = self._devices[device_id]
            if path not in device["values"]:
                raise SysfsError("SYSFS_UNKNOWN_ATTRIBUTE", path)

            device["values"][path] = task.target_value
            del self._pending[key]
            self._counters["restores"] += 1
            return RestoreResult(
                device_id, path, task.target_value, task.reason
            )

    def restore_pending(self, now_ns: int = 0) -> tuple[RestoreResult, ...]:
        with self._lock:
            results: list[RestoreResult] = []
            for key in sorted(self._pending):
                task = self._pending[key]
                device = self._devices.get(task.device_id)
                if device is None or task.path not in device["values"]:
                    continue
                device["values"][task.path] = task.target_value
                del self._pending[key]
                self._counters["restores"] += 1
                results.append(RestoreResult(
                    task.device_id, task.path, task.target_value, task.reason
                ))
            return tuple(results)

    # ------------------------------------------------------------------
    # Snapshot / restore
    # ------------------------------------------------------------------

    def _stats_locked(self) -> dict:
        return {
            "classes": len(self._classes),
            "devices": len(self._devices),
            "writes": self._counters["writes"],
            "refused": self._counters["refused"],
            "reverts": self._counters["reverts"],
            "restores": self._counters["restores"],
        }

    def stats(self) -> dict:
        with self._lock:
            return self._stats_locked()

    def snapshot(self) -> dict:
        with self._lock:
            classes = {}
            for device_class in sorted(self._classes):
                classes[device_class] = [
                    {
                        "path": spec.path,
                        "kind": spec.kind,
                        "minimum": spec.minimum,
                        "maximum": spec.maximum,
                        "choices": list(spec.choices),
                        "write_once": spec.write_once,
                    }
                    for spec in self._classes[device_class]
                ]

            devices = {}
            for device_id in sorted(self._devices):
                device = self._devices[device_id]
                devices[device_id] = {
                    "device_class": device["device_class"],
                    "values": {
                        path: device["values"][path]
                        for path in sorted(device["values"])
                    },
                    "write_counts": {
                        path: device["write_counts"][path]
                        for path in sorted(device["write_counts"])
                    },
                }

            pending = []
            for key in sorted(self._pending):
                task = self._pending[key]
                pending.append({
                    "device_id": task.device_id,
                    "path": task.path,
                    "target_value": task.target_value,
                    "reason": task.reason,
                    "deadline_ns": task.deadline_ns,
                })

            return copy.deepcopy({
                "version": SNAPSHOT_VERSION,
                "classes": classes,
                "devices": devices,
                "pending": pending,
                "stats": self._stats_locked(),
            })

    @staticmethod
    def _snapshot_invalid(detail: object = None) -> SysfsError:
        return SysfsError("SYSFS_SNAPSHOT_INVALID", detail)

    def _parse_snapshot_specs(self, raw_specs) -> tuple[AttributeSpec, ...]:
        if not isinstance(raw_specs, (list, tuple)):
            raise self._snapshot_invalid("classes entry must be a list")
        specs: list[AttributeSpec] = []
        for entry in raw_specs:
            if not isinstance(entry, dict) or set(entry) != _SPEC_KEYS:
                raise self._snapshot_invalid("malformed class spec")
            choices = entry["choices"]
            if not isinstance(choices, (list, tuple)):
                raise self._snapshot_invalid("choices must be a list")
            minimum = entry["minimum"]
            maximum = entry["maximum"]
            if minimum is not None and type(minimum) is not int:
                raise self._snapshot_invalid("bad minimum")
            if maximum is not None and type(maximum) is not int:
                raise self._snapshot_invalid("bad maximum")
            if not isinstance(entry["path"], str):
                raise self._snapshot_invalid("bad path")
            if not isinstance(entry["kind"], str):
                raise self._snapshot_invalid("bad kind")
            if type(entry["write_once"]) is not bool:
                raise self._snapshot_invalid("bad write_once")
            specs.append(AttributeSpec(
                entry["path"], entry["kind"], minimum, maximum,
                tuple(choices), entry["write_once"],
            ))
        try:
            return self._normalize_specs(specs)
        except SysfsError as exc:
            raise self._snapshot_invalid(exc.detail)

    def _parse_snapshot(self, state: dict):
        if not isinstance(state, dict):
            raise self._snapshot_invalid("state must be a mapping")
        if set(state) != {"version", "classes", "devices", "pending", "stats"}:
            raise self._snapshot_invalid("missing or unexpected top-level keys")
        if type(state["version"]) is not int or state["version"] != SNAPSHOT_VERSION:
            raise self._snapshot_invalid("unsupported version")

        raw_classes = state["classes"]
        if not isinstance(raw_classes, dict):
            raise self._snapshot_invalid("classes must be a mapping")
        classes: dict[str, tuple[AttributeSpec, ...]] = {}
        for device_class, raw_specs in raw_classes.items():
            if not isinstance(device_class, str) or not device_class:
                raise self._snapshot_invalid("bad class name")
            classes[device_class] = self._parse_snapshot_specs(raw_specs)

        raw_devices = state["devices"]
        if not isinstance(raw_devices, dict):
            raise self._snapshot_invalid("devices must be a mapping")
        devices: dict[str, dict] = {}
        for device_id, entry in raw_devices.items():
            if not isinstance(device_id, str) or not device_id:
                raise self._snapshot_invalid("bad device id")
            if not isinstance(entry, dict) or set(entry) != _DEVICE_KEYS:
                raise self._snapshot_invalid("malformed device entry")
            device_class = entry["device_class"]
            if not isinstance(device_class, str) or device_class not in classes:
                raise self._snapshot_invalid("unknown device class in snapshot")

            raw_values = entry["values"]
            raw_counts = entry["write_counts"]
            if not isinstance(raw_values, dict) or not isinstance(raw_counts, dict):
                raise self._snapshot_invalid("values and write_counts must be mappings")

            spec_map = {spec.path: spec for spec in classes[device_class]}
            if set(raw_values) != set(spec_map) or set(raw_counts) != set(spec_map):
                raise self._snapshot_invalid("device attributes do not match class")

            values: dict[str, str] = {}
            for spec in classes[device_class]:
                path = spec.path
                value = raw_values[path]
                count = raw_counts[path]
                if not isinstance(value, str):
                    raise self._snapshot_invalid("attribute value must be a string")
                if spec.kind == "str":
                    # The class default for a string attribute is the empty
                    # string, even though explicit writes require 1..64 chars.
                    if len(value) > MAX_STRING_LENGTH or any(
                            character.isspace() for character in value):
                        raise self._snapshot_invalid("invalid stored string")
                else:
                    self._coerce_value(spec, value)
                if type(count) is not int or count < 0:
                    raise self._snapshot_invalid("write count must be non-negative int")
                values[path] = value

            devices[device_id] = {
                "device_class": device_class,
                "values": {path: values[path] for path in sorted(values)},
                "write_counts": {
                    path: raw_counts[path] for path in sorted(raw_counts)
                },
            }

        raw_pending = state["pending"]
        if not isinstance(raw_pending, (list, tuple)):
            raise self._snapshot_invalid("pending must be a list")
        pending: dict[tuple[str, str], RestoreTask] = {}
        for entry in raw_pending:
            if not isinstance(entry, dict) or set(entry) != _PENDING_KEYS:
                raise self._snapshot_invalid("malformed pending task")
            device_id = entry["device_id"]
            path = entry["path"]
            target_value = entry["target_value"]
            reason = entry["reason"]
            deadline_ns = entry["deadline_ns"]
            if not isinstance(device_id, str) or not isinstance(path, str):
                raise self._snapshot_invalid("bad pending target")
            if not isinstance(target_value, str) or not isinstance(reason, str):
                raise self._snapshot_invalid("bad pending value or reason")
            if deadline_ns is not None and type(deadline_ns) is not int:
                raise self._snapshot_invalid("bad pending deadline")

            key = (device_id, path)
            if key in pending:
                raise self._snapshot_invalid("duplicate pending task")
            if device_id in devices and path not in devices[device_id]["values"]:
                raise self._snapshot_invalid("pending path is not in device class")
            pending[key] = RestoreTask(
                device_id, path, target_value, reason, deadline_ns
            )

        raw_stats = state["stats"]
        if not isinstance(raw_stats, dict) or set(raw_stats) != _STAT_KEYS:
            raise self._snapshot_invalid("malformed stats")
        for name in _STAT_KEYS:
            value = raw_stats[name]
            if type(value) is not int or value < 0:
                raise self._snapshot_invalid("stats must be non-negative ints")
        if raw_stats["classes"] != len(classes):
            raise self._snapshot_invalid("class count does not match")
        if raw_stats["devices"] != len(devices):
            raise self._snapshot_invalid("device count does not match")

        counters = {name: raw_stats[name] for name in _COUNTER_KEYS}
        return classes, devices, pending, counters

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                classes, devices, pending, counters = self._parse_snapshot(state)
            except SysfsError as exc:
                if exc.code == "SYSFS_SNAPSHOT_INVALID":
                    raise
                raise self._snapshot_invalid(exc.detail)
            except Exception as exc:
                raise self._snapshot_invalid(str(exc))

            if len(devices) > self.max_devices:
                raise SysfsError("SYSFS_CAPACITY_EXCEEDED", len(devices))

            self._classes = classes
            self._devices = devices
            self._pending = pending
            self._counters = counters
            self._readback_faults = {}
