"""Cross-process descriptor transfer guard: target state, fd type policy, per-tenant quota."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass

SNAPSHOT_VERSION = 1
STATES = ("RUNNING", "ZOMBIE", "EXITED")
BLACKLISTED_FD_TYPES = frozenset({"epoll", "io_uring", "inotify"})
MODES = ("r", "w", "rw")
_NAMESPACE_RE = re.compile(r"[A-Za-z0-9:_.-]{1,64}\Z")
_HANDLE_RE = re.compile(r"h-([0-9]+)\Z")
_STATS_KEYS = frozenset(
    {"processes", "transfers", "refused", "revokes", "reuses", "handles", "restores"}
)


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
        if not self._is_nonnegative_int(default_quota):
            raise PidfdTransferError("PIDFD_QUOTA_INVALID", default_quota)
        self.default_quota = default_quota
        self._lock = threading.RLock()
        self._processes: dict[int, ProcessRecord] = {}
        self._descriptors: dict[tuple[int, int], DescriptorInfo] = {}
        self._handles: dict[str, HandleRecord] = {}
        self._handle_starts: dict[str, int] = {}
        self._quotas: dict[str, int] = {}
        self._next_handle = 1
        self._counters = {
            "transfers": 0,
            "refused": 0,
            "revokes": 0,
            "reuses": 0,
            "restores": 0,
        }

    @staticmethod
    def _is_int(value: object) -> bool:
        return type(value) is int

    @classmethod
    def _is_nonnegative_int(cls, value: object) -> bool:
        return cls._is_int(value) and value >= 0

    @classmethod
    def _is_positive_int(cls, value: object) -> bool:
        return cls._is_int(value) and value > 0

    @staticmethod
    def _valid_namespace(value: object) -> bool:
        return isinstance(value, str) and _NAMESPACE_RE.fullmatch(value) is not None

    @staticmethod
    def _valid_fd_type(value: object) -> bool:
        return (
            isinstance(value, str)
            and bool(value)
            and value == value.lower()
            and not any(char.isspace() for char in value)
        )

    @classmethod
    def _valid_process_values(
        cls, *, pid: object, uid: object, ns: object, state: object, start_time: object
    ) -> bool:
        return (
            cls._is_int(pid)
            and pid > 0
            and cls._is_nonnegative_int(uid)
            and cls._valid_namespace(ns)
            and state in STATES
            and cls._is_nonnegative_int(start_time)
        )

    @classmethod
    def _valid_descriptor_values(
        cls, *, pid: object, fd: object, fd_type: object, mode: object
    ) -> bool:
        return (
            cls._is_int(pid)
            and pid > 0
            and cls._is_nonnegative_int(fd)
            and cls._valid_fd_type(fd_type)
            and mode in MODES
        )

    @staticmethod
    def _handle_number(handle_id: str) -> int:
        match = _HANDLE_RE.fullmatch(handle_id)
        if match is None:
            raise ValueError("invalid handle id")
        return int(match.group(1))

    def _invalidate_pid_handles(self, pid: int) -> None:
        for handle_id, handle in tuple(self._handles.items()):
            if handle.pid == pid and handle.valid:
                self._handles[handle_id] = HandleRecord(
                    handle_id=handle.handle_id,
                    tenant=handle.tenant,
                    pid=handle.pid,
                    fd=handle.fd,
                    fd_type=handle.fd_type,
                    valid=False,
                )

    def _quota_for(self, tenant: str) -> int:
        return self._quotas.get(tenant, self.default_quota)

    def _quota_used_for(self, tenant: str) -> int:
        return sum(
            1
            for handle in self._handles.values()
            if handle.tenant == tenant and handle.valid
        )

    @staticmethod
    def _snapshot_invalid(detail: object = None) -> PidfdTransferError:
        return PidfdTransferError("PIDFD_SNAPSHOT_INVALID", detail)

    def _parse_snapshot(self, state: object) -> tuple[
        dict[int, ProcessRecord],
        dict[tuple[int, int], DescriptorInfo],
        dict[str, HandleRecord],
        dict[str, int],
        dict[str, int],
        int,
    ]:
        if not isinstance(state, dict):
            raise self._snapshot_invalid("snapshot must be a dict")

        required = {"version", "processes", "descriptors", "handles", "quotas", "stats"}
        if not required.issubset(state):
            raise self._snapshot_invalid("missing snapshot fields")
        if not self._is_int(state["version"]) or state["version"] != SNAPSHOT_VERSION:
            raise self._snapshot_invalid("unsupported snapshot version")

        raw_processes = state["processes"]
        raw_descriptors = state["descriptors"]
        raw_handles = state["handles"]
        raw_quotas = state["quotas"]
        raw_stats = state["stats"]
        if not isinstance(raw_processes, dict):
            raise self._snapshot_invalid("processes must be a dict")
        if not isinstance(raw_descriptors, list):
            raise self._snapshot_invalid("descriptors must be a list")
        if not isinstance(raw_handles, list):
            raise self._snapshot_invalid("handles must be a list")
        if not isinstance(raw_quotas, dict):
            raise self._snapshot_invalid("quotas must be a dict")
        if not isinstance(raw_stats, dict) or not _STATS_KEYS.issubset(raw_stats):
            raise self._snapshot_invalid("stats must contain all counters")

        processes: dict[int, ProcessRecord] = {}
        for key, value in raw_processes.items():
            if not isinstance(value, dict):
                raise self._snapshot_invalid("process entry must be a dict")
            try:
                pid = value["pid"]
                uid = value["uid"]
                ns = value["ns"]
                process_state = value["state"]
                start_time = value["start_time"]
            except (KeyError, TypeError) as exc:
                raise self._snapshot_invalid("malformed process entry") from exc
            if not self._valid_process_values(
                pid=pid,
                uid=uid,
                ns=ns,
                state=process_state,
                start_time=start_time,
            ):
                raise self._snapshot_invalid("invalid process entry")
            key_matches_pid = (
                (type(key) is int and key == pid)
                or (isinstance(key, str) and key == str(pid))
            )
            if not key_matches_pid or pid in processes:
                raise self._snapshot_invalid("process key does not match pid")
            processes[pid] = ProcessRecord(pid, uid, ns, process_state, start_time)

        descriptors: dict[tuple[int, int], DescriptorInfo] = {}
        for value in raw_descriptors:
            if not isinstance(value, dict):
                raise self._snapshot_invalid("descriptor entry must be a dict")
            try:
                pid = value["pid"]
                fd = value["fd"]
                fd_type = value["fd_type"]
                mode = value["mode"]
            except (KeyError, TypeError) as exc:
                raise self._snapshot_invalid("malformed descriptor entry") from exc
            if not self._valid_descriptor_values(
                pid=pid, fd=fd, fd_type=fd_type, mode=mode
            ):
                raise self._snapshot_invalid("invalid descriptor entry")
            if pid not in processes:
                raise self._snapshot_invalid("descriptor refers to unknown pid")
            key = (pid, fd)
            if key in descriptors:
                raise self._snapshot_invalid("duplicate descriptor")
            descriptors[key] = DescriptorInfo(pid, fd, fd_type, mode)

        handles: dict[str, HandleRecord] = {}
        max_handle_number = 0
        handle_numbers: set[int] = set()
        for value in raw_handles:
            if not isinstance(value, dict):
                raise self._snapshot_invalid("handle entry must be a dict")
            try:
                handle_id = value["handle_id"]
                tenant = value["tenant"]
                pid = value["pid"]
                fd = value["fd"]
                fd_type = value["fd_type"]
                valid = value["valid"]
            except (KeyError, TypeError) as exc:
                raise self._snapshot_invalid("malformed handle entry") from exc
            if (
                not isinstance(handle_id, str)
                or _HANDLE_RE.fullmatch(handle_id) is None
                or not isinstance(tenant, str)
                or not tenant
                or not self._is_int(pid)
                or pid <= 0
                or not self._is_nonnegative_int(fd)
                or not self._valid_fd_type(fd_type)
                or type(valid) is not bool
            ):
                raise self._snapshot_invalid("invalid handle entry")
            if handle_id in handles:
                raise self._snapshot_invalid("duplicate handle id")

            handle = HandleRecord(handle_id, tenant, pid, fd, fd_type, valid)
            handles[handle_id] = handle
            handle_number = self._handle_number(handle_id)
            if handle_number <= 0 or handle_number in handle_numbers:
                raise self._snapshot_invalid("invalid handle id")
            handle_numbers.add(handle_number)
            max_handle_number = max(max_handle_number, handle_number)

            if valid:
                process = processes.get(pid)
                descriptor = descriptors.get((pid, fd))
                if process is None:
                    raise self._snapshot_invalid("valid handle refers to unknown pid")
                if descriptor is None or descriptor.fd_type != fd_type:
                    raise self._snapshot_invalid("valid handle has no matching descriptor")

        quotas: dict[str, int] = {}
        for tenant, quota in raw_quotas.items():
            if (
                not isinstance(tenant, str)
                or not tenant
                or not self._is_nonnegative_int(quota)
            ):
                raise self._snapshot_invalid("invalid quota entry")
            quotas[tenant] = quota

        counters: dict[str, int] = {}
        for key in _STATS_KEYS:
            if not self._is_nonnegative_int(raw_stats.get(key)):
                raise self._snapshot_invalid("invalid stats entry")
            if key not in {"processes", "handles"}:
                counters[key] = raw_stats[key]
        if raw_stats["processes"] != len(processes):
            raise self._snapshot_invalid("process stats do not match snapshot")
        if raw_stats["handles"] != sum(1 for handle in handles.values() if handle.valid):
            raise self._snapshot_invalid("handle stats do not match snapshot")

        next_handle = max(max_handle_number, counters["transfers"]) + 1
        return processes, descriptors, handles, quotas, counters, next_handle

    def register_process(self, pid: int, *, uid: int, ns: str = "init",
                         state: str = "RUNNING", start_time: int = 1) -> ProcessRecord:
        if not self._valid_process_values(
            pid=pid, uid=uid, ns=ns, state=state, start_time=start_time
        ):
            raise PidfdTransferError("PIDFD_PROCESS_INVALID")
        record = ProcessRecord(pid, uid, ns, state, start_time)
        with self._lock:
            old = self._processes.get(pid)
            if old is not None:
                if old.start_time == start_time:
                    raise PidfdTransferError("PIDFD_PROCESS_EXISTS")
                self._invalidate_pid_handles(pid)
                for key in tuple(self._descriptors):
                    if key[0] == pid:
                        del self._descriptors[key]
                self._counters["reuses"] += 1
            self._processes[pid] = record
            return record

    def process(self, pid: int) -> ProcessRecord:
        with self._lock:
            if not self._is_positive_int(pid):
                raise PidfdTransferError("PIDFD_TARGET_UNKNOWN")
            try:
                return self._processes[pid]
            except (KeyError, TypeError) as exc:
                raise PidfdTransferError("PIDFD_TARGET_UNKNOWN") from exc

    def mark_state(self, pid: int, state: str) -> ProcessRecord:
        with self._lock:
            if not self._is_positive_int(pid):
                raise PidfdTransferError("PIDFD_TARGET_UNKNOWN")
            try:
                old = self._processes[pid]
            except (KeyError, TypeError) as exc:
                raise PidfdTransferError("PIDFD_TARGET_UNKNOWN") from exc
            if state not in STATES:
                raise PidfdTransferError("PIDFD_PROCESS_INVALID")
            record = ProcessRecord(
                old.pid, old.uid, old.ns, state, old.start_time
            )
            self._processes[pid] = record
            return record

    def reap_process(self, pid: int) -> ProcessRecord:
        with self._lock:
            if not self._is_positive_int(pid):
                raise PidfdTransferError("PIDFD_TARGET_UNKNOWN")
            try:
                old = self._processes.pop(pid)
            except (KeyError, TypeError) as exc:
                raise PidfdTransferError("PIDFD_TARGET_UNKNOWN") from exc
            self._invalidate_pid_handles(pid)
            for key in tuple(self._descriptors):
                if key[0] == pid:
                    del self._descriptors[key]
            return old

    def describe_fd(self, pid: int, fd: int, *, fd_type: str | None = None,
                    mode: str = "r") -> DescriptorInfo:
        with self._lock:
            if not self._is_positive_int(pid) or pid not in self._processes:
                raise PidfdTransferError("PIDFD_TARGET_UNKNOWN")
            if fd_type is None:
                try:
                    return self._descriptors[(pid, fd)]
                except (KeyError, TypeError) as exc:
                    raise PidfdTransferError("PIDFD_DESCRIPTOR_INVALID") from exc
            if not self._valid_descriptor_values(
                pid=pid, fd=fd, fd_type=fd_type, mode=mode
            ):
                raise PidfdTransferError("PIDFD_DESCRIPTOR_INVALID")
            info = DescriptorInfo(pid, fd, fd_type, mode)
            self._descriptors[(pid, fd)] = info
            return info

    def descriptor(self, pid: int, fd: int) -> DescriptorInfo:
        with self._lock:
            if not self._is_positive_int(pid) or not self._is_nonnegative_int(fd):
                raise PidfdTransferError("PIDFD_FD_UNKNOWN")
            try:
                return self._descriptors[(pid, fd)]
            except (KeyError, TypeError) as exc:
                raise PidfdTransferError("PIDFD_FD_UNKNOWN") from exc

    def check_target(self, tenant: str, pid: int, *, caller_uid: int,
                     caller_ns: str = "init") -> TargetVerdict:
        del tenant
        with self._lock:
            if not self._is_positive_int(pid):
                return TargetVerdict(False, "PIDFD_TARGET_UNKNOWN", None)
            try:
                target = self._processes[pid]
            except (KeyError, TypeError):
                return TargetVerdict(False, "PIDFD_TARGET_UNKNOWN", None)
            if target.state != "RUNNING":
                return TargetVerdict(False, "PIDFD_TARGET_EXITED", target.state)
            if caller_ns != target.ns:
                return TargetVerdict(False, "PIDFD_NAMESPACE_MISMATCH", None)
            if (
                not self._is_nonnegative_int(caller_uid)
                or (caller_uid != target.uid and caller_uid != 0)
            ):
                return TargetVerdict(False, "PIDFD_UID_MISMATCH", None)
            return TargetVerdict(True, None, None)

    def set_quota(self, tenant: str, quota: int) -> int:
        if not self._is_nonnegative_int(quota):
            raise PidfdTransferError("PIDFD_QUOTA_INVALID")
        with self._lock:
            self._quotas[tenant] = quota
            return quota

    def quota(self, tenant: str) -> int:
        with self._lock:
            return self._quota_for(tenant)

    def quota_used(self, tenant: str) -> int:
        with self._lock:
            return self._quota_used_for(tenant)

    def transfer(self, tenant: str, pid: int, fd: int, *, caller_uid: int,
                 caller_ns: str = "init", now: int | None = None) -> TransferResult:
        del now
        with self._lock:
            verdict = self.check_target(
                tenant, pid, caller_uid=caller_uid, caller_ns=caller_ns
            )
            if not verdict.allowed:
                self._counters["refused"] += 1
                raise PidfdTransferError(verdict.code, verdict.detail)

            if not self._is_nonnegative_int(fd):
                self._counters["refused"] += 1
                raise PidfdTransferError("PIDFD_FD_UNKNOWN")
            try:
                descriptor = self._descriptors[(pid, fd)]
            except (KeyError, TypeError) as exc:
                self._counters["refused"] += 1
                raise PidfdTransferError("PIDFD_FD_UNKNOWN") from exc
            if descriptor.fd_type in BLACKLISTED_FD_TYPES:
                self._counters["refused"] += 1
                raise PidfdTransferError(
                    "PIDFD_FD_TYPE_BLOCKED", descriptor.fd_type
                )

            quota = self._quota_for(tenant)
            used = self._quota_used_for(tenant)
            if used >= quota:
                self._counters["refused"] += 1
                raise PidfdTransferError("PIDFD_QUOTA_EXHAUSTED")

            number = self._next_handle
            self._next_handle += 1
            handle_id = f"h-{number:04d}"
            handle = HandleRecord(
                handle_id=handle_id,
                tenant=tenant,
                pid=pid,
                fd=fd,
                fd_type=descriptor.fd_type,
                valid=True,
            )
            self._handles[handle_id] = handle
            process = self._processes[pid]
            self._handle_starts[handle_id] = process.start_time
            self._counters["transfers"] += 1
            return TransferResult(
                tenant=tenant,
                pid=pid,
                fd=fd,
                fd_type=descriptor.fd_type,
                handle_id=handle_id,
                quota_left=quota - used - 1,
            )

    def revoke_handle(self, handle_id: str) -> HandleRecord:
        with self._lock:
            try:
                handle = self._handles[handle_id]
            except (KeyError, TypeError) as exc:
                raise PidfdTransferError("PIDFD_HANDLE_UNKNOWN") from exc
            if not handle.valid:
                return handle
            revoked = HandleRecord(
                handle_id=handle.handle_id,
                tenant=handle.tenant,
                pid=handle.pid,
                fd=handle.fd,
                fd_type=handle.fd_type,
                valid=False,
            )
            self._handles[handle_id] = revoked
            self._counters["revokes"] += 1
            return revoked

    def handle_valid(self, handle_id: str) -> bool:
        with self._lock:
            try:
                handle = self._handles[handle_id]
            except (KeyError, TypeError) as exc:
                raise PidfdTransferError("PIDFD_HANDLE_UNKNOWN") from exc
            if not handle.valid:
                return False
            process = self._processes.get(handle.pid)
            return (
                process is not None
                and self._handle_starts.get(handle_id) == process.start_time
            )

    def handles(self, tenant: str | None = None) -> tuple[HandleRecord, ...]:
        with self._lock:
            selected = [
                handle
                for handle in self._handles.values()
                if tenant is None or handle.tenant == tenant
            ]
            selected.sort(key=lambda handle: self._handle_number(handle.handle_id))
            return tuple(selected)

    def snapshot(self) -> dict:
        with self._lock:
            processes = {
                str(pid): {
                    "pid": record.pid,
                    "uid": record.uid,
                    "ns": record.ns,
                    "state": record.state,
                    "start_time": record.start_time,
                }
                for pid, record in sorted(self._processes.items())
            }
            descriptors = [
                {
                    "pid": descriptor.pid,
                    "fd": descriptor.fd,
                    "fd_type": descriptor.fd_type,
                    "mode": descriptor.mode,
                }
                for _, descriptor in sorted(self._descriptors.items())
            ]
            handles = [
                {
                    "handle_id": handle.handle_id,
                    "tenant": handle.tenant,
                    "pid": handle.pid,
                    "fd": handle.fd,
                    "fd_type": handle.fd_type,
                    "valid": handle.valid,
                }
                for handle in sorted(
                    self._handles.values(),
                    key=lambda item: self._handle_number(item.handle_id),
                )
            ]
            tenants = set(self._quotas)
            tenants.update(handle.tenant for handle in self._handles.values())
            quotas = {
                tenant: self._quota_for(tenant)
                for tenant in sorted(tenants)
            }
            return {
                "version": SNAPSHOT_VERSION,
                "processes": processes,
                "descriptors": descriptors,
                "handles": handles,
                "quotas": quotas,
                "stats": self.stats(),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                (
                    processes,
                    descriptors,
                    handles,
                    quotas,
                    counters,
                    next_handle,
                ) = self._parse_snapshot(state)
            except PidfdTransferError:
                raise
            except Exception as exc:
                raise self._snapshot_invalid(str(exc)) from exc

            handle_starts = {
                handle_id: processes[handle.pid].start_time
                for handle_id, handle in handles.items()
                if handle.valid
            }
            self._processes = processes
            self._descriptors = descriptors
            self._handles = handles
            self._handle_starts = handle_starts
            self._quotas = quotas
            self._next_handle = next_handle
            self._counters = counters
            self._counters["restores"] += 1

    def stats(self) -> dict:
        with self._lock:
            return {
                "processes": len(self._processes),
                "transfers": self._counters["transfers"],
                "refused": self._counters["refused"],
                "revokes": self._counters["revokes"],
                "reuses": self._counters["reuses"],
                "handles": sum(1 for handle in self._handles.values() if handle.valid),
                "restores": self._counters["restores"],
            }
