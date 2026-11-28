"""Cross-process descriptor transfer guard: target state, fd type policy, per-tenant quota."""

from __future__ import annotations

import threading
from dataclasses import dataclass

SNAPSHOT_VERSION = 1
STATES = ("RUNNING", "ZOMBIE", "EXITED")
BLACKLISTED_FD_TYPES = frozenset({"epoll", "io_uring", "inotify"})
MODES = ("r", "w", "rw")


class PidfdTransferError(ValueError):
    """Raised when a descriptor transfer is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ProcessRecord:
    pid: int
    uid: int
    ns: str
    state: str
    start_time: int


@dataclass(frozen=True)
class DescriptorInfo:
    pid: int
    fd: int
    fd_type: str
    mode: str


@dataclass(frozen=True)
class TargetVerdict:
    allowed: bool
    code: str | None
    detail: str | None


@dataclass(frozen=True)
class HandleRecord:
    handle_id: str
    tenant: str
    pid: int
    fd: int
    fd_type: str
    valid: bool


@dataclass(frozen=True)
class TransferResult:
    tenant: str
    pid: int
    fd: int
    fd_type: str
    handle_id: str
    quota_left: int


class PidfdTransferGuard:
    """Own target checks, descriptor policy, per-tenant quota and handle lifecycle."""

    def __init__(self, *, default_quota: int = 16) -> None:
        self.default_quota = default_quota
        self._lock = threading.RLock()
        self._processes: dict[int, ProcessRecord] = {}
        self._descriptors: dict[tuple[int, int], DescriptorInfo] = {}
        self._handles: dict[str, HandleRecord] = {}
        self._quotas: dict[str, int] = {}
        self._counters = {
            "transfers": 0,
            "refused": 0,
            "revokes": 0,
            "reuses": 0,
            "restores": 0,
        }

    def register_process(self, pid: int, *, uid: int, ns: str = "init",
                         state: str = "RUNNING", start_time: int = 1) -> ProcessRecord:
        raise NotImplementedError

    def process(self, pid: int) -> ProcessRecord:
        raise NotImplementedError

    def mark_state(self, pid: int, state: str) -> ProcessRecord:
        raise NotImplementedError

    def reap_process(self, pid: int) -> ProcessRecord:
        raise NotImplementedError

    def describe_fd(self, pid: int, fd: int, *, fd_type: str,
                    mode: str = "r") -> DescriptorInfo:
        raise NotImplementedError

    def descriptor(self, pid: int, fd: int) -> DescriptorInfo:
        raise NotImplementedError

    def check_target(self, tenant: str, pid: int, *, caller_uid: int,
                     caller_ns: str = "init") -> TargetVerdict:
        raise NotImplementedError

    def set_quota(self, tenant: str, quota: int) -> int:
        raise NotImplementedError

    def quota(self, tenant: str) -> int:
        raise NotImplementedError

    def quota_used(self, tenant: str) -> int:
        raise NotImplementedError

    def transfer(self, tenant: str, pid: int, fd: int, *, caller_uid: int,
                 caller_ns: str = "init", now: int | None = None) -> TransferResult:
        raise NotImplementedError

    def revoke_handle(self, handle_id: str) -> HandleRecord:
        raise NotImplementedError

    def handle_valid(self, handle_id: str) -> bool:
        raise NotImplementedError

    def handles(self, tenant: str | None = None) -> tuple[HandleRecord, ...]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
