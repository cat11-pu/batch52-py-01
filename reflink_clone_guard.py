"""Copy-on-write clone admission: same-filesystem checks, shared extents, quota ledger."""

from __future__ import annotations

import threading
from dataclasses import dataclass

SNAPSHOT_VERSION = 1


class ReflinkError(ValueError):
    """Raised when a clone or a bookkeeping operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Extent:
    start: int
    length: int
    shared: bool


@dataclass(frozen=True)
class FileState:
    path: str
    tenant: str
    filesystem: str
    extents: tuple[Extent, ...]
    shared_bytes: int
    exclusive_bytes: int


@dataclass(frozen=True)
class CloneRecord:
    source: str
    target: str
    tenant: str
    bytes: int
    extents: int


@dataclass(frozen=True)
class SplitRecord:
    path: str
    start: int
    length: int
    shared_delta: int
    exclusive_delta: int


class ReflinkCloneGuard:
    """Admit clone and dedup work per tenant and keep the shared/extent ledger."""

    def __init__(self, *, quota_default: int = 1000, max_files: int = 64) -> None:
        self.quota_default = quota_default
        self.max_files = max_files
        self._lock = threading.RLock()

    def register_filesystem(self, fsid: str, mount_point: str) -> str:
        raise NotImplementedError

    def filesystem_of(self, path: str) -> str:
        raise NotImplementedError

    def register_tenant(self, tenant: str, *, quota: int | None = None) -> str:
        raise NotImplementedError

    def create_file(self, path: str, *, tenant: str, extents) -> FileState:
        raise NotImplementedError

    def clone_file(self, source: str, target: str, *, tenant: str) -> CloneRecord:
        raise NotImplementedError

    def write_extent(self, path: str, start: int, length: int) -> SplitRecord:
        raise NotImplementedError

    def unlink(self, path: str, *, tenant: str) -> int:
        raise NotImplementedError

    def file_state(self, path: str) -> FileState:
        raise NotImplementedError

    def shared_bytes(self, path: str) -> int:
        raise NotImplementedError

    def exclusive_bytes(self, path: str) -> int:
        raise NotImplementedError

    def tenant_usage(self, tenant: str) -> dict:
        raise NotImplementedError

    def quota_remaining(self, tenant: str) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
