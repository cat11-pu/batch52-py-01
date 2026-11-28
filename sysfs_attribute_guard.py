"""sysfs attribute admission: class policy, value domain, leases and original-value restore."""

from __future__ import annotations

import threading
from dataclasses import dataclass

SUPPORTED_KINDS = ("int", "enum", "str")
WRITE_MODES = ("temp", "persistent")
MAX_STRING_LENGTH = 64
SNAPSHOT_VERSION = 1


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

    def define_class(self, device_class: str, specs) -> tuple[AttributeSpec, ...]:
        raise NotImplementedError

    def class_specs(self, device_class: str) -> tuple[AttributeSpec, ...]:
        raise NotImplementedError

    def attach_device(self, device_id: str, *, device_class: str,
                      values: dict | None = None) -> DeviceRecord:
        raise NotImplementedError

    def detach_device(self, device_id: str) -> tuple[RestoreTask, ...]:
        raise NotImplementedError

    def device(self, device_id: str) -> DeviceRecord:
        raise NotImplementedError

    def devices(self) -> tuple[DeviceRecord, ...]:
        raise NotImplementedError

    def write_attribute(self, device_id: str, path: str, value, *, mode: str = "temp",
                        lease_s: int | None = None, now_ns: int = 0) -> WriteResult:
        raise NotImplementedError

    def read_attribute(self, device_id: str, path: str) -> str:
        raise NotImplementedError

    def expire_leases(self, now_ns: int) -> int:
        raise NotImplementedError

    def pending_restores(self) -> tuple[RestoreTask, ...]:
        raise NotImplementedError

    def complete_restore(self, device_id: str, path: str, now_ns: int = 0) -> RestoreResult:
        raise NotImplementedError

    def restore_pending(self, now_ns: int = 0) -> tuple[RestoreResult, ...]:
        raise NotImplementedError

    def set_readback_fault(self, device_id: str, path: str, value: str | None) -> None:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
