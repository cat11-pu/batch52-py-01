"""RDMA cgroup accounting: handle and object quotas per device with hard admission limits."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class RdmaError(ValueError):
    """Raised when an RDMA quota request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class DeviceQuota:
    device: str
    hca_handle_limit: int
    hca_object_limit: int


@dataclass(frozen=True)
class Usage:
    device: str
    hca_handle: int
    hca_object: int


@dataclass(frozen=True)
class ObjectToken:
    token: str
    device: str


class RdmaCgroupGuard:
    """Account RDMA handles and objects for one cgroup."""

    def __init__(self, *, cgroup: str = "default", max_total_handles: int = 64,
                 state_path: str | None = None) -> None:
        self.cgroup = cgroup
        self.max_total_handles = max_total_handles
        self.state_path = state_path
        self._lock = threading.RLock()

    def register_device(self, device: str, *, hca_handle_limit: int,
                        hca_object_limit: int) -> DeviceQuota:
        raise NotImplementedError

    def remove_device(self, device: str) -> int:
        raise NotImplementedError

    def devices(self) -> tuple[str, ...]:
        raise NotImplementedError

    def limits(self, device: str) -> DeviceQuota:
        raise NotImplementedError

    def acquire_handle(self, device: str, count: int = 1) -> Usage:
        raise NotImplementedError

    def release_handle(self, device: str, count: int = 1) -> Usage:
        raise NotImplementedError

    def acquire_object(self, device: str) -> ObjectToken:
        raise NotImplementedError

    def release_object(self, token: str) -> Usage:
        raise NotImplementedError

    def usage(self, device: str) -> Usage:
        raise NotImplementedError

    def usage_total(self) -> dict:
        raise NotImplementedError

    def active_objects(self) -> tuple[str, ...]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
