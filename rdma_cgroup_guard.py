"""RDMA cgroup accounting: handle and object quotas per device with hard admission limits."""

from __future__ import annotations

import json
import os
import tempfile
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

    _SNAPSHOT_VERSION = 1
    _STAT_COUNTERS = ("acquired_handles", "released_handles",
                      "acquired_objects", "released_objects", "rejections")

    def __init__(self, *, cgroup: str = "default", max_total_handles: int = 64,
                 state_path: str | None = None) -> None:
        self.cgroup = cgroup
        self.max_total_handles = max_total_handles
        self.state_path = state_path
        self._lock = threading.RLock()
        self._quotas: dict[str, DeviceQuota] = {}
        self._handles: dict[str, int] = {}
        self._objects: dict[str, int] = {}
        self._tokens: dict[str, str] = {}
        self._token_seq = 0
        self._stats = {name: 0 for name in self._STAT_COUNTERS}
        if state_path is not None and os.path.exists(state_path):
            self._load()

    @staticmethod
    def _is_positive_int(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value > 0

    @staticmethod
    def _is_non_negative_int(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value >= 0

    def _require_device(self, device: object) -> str:
        if not isinstance(device, str) or device not in self._quotas:
            raise RdmaError("RDMA_DEVICE_UNKNOWN", {"device": device})
        return device

    def _usage_of(self, device: str) -> Usage:
        return Usage(device, self._handles[device], self._objects[device])

    def _persist(self) -> None:
        if self.state_path is None:
            return
        payload = {"snapshot": self.snapshot(), "token_seq": self._token_seq}
        directory = os.path.dirname(os.path.abspath(self.state_path))
        fd, tmp_path = tempfile.mkstemp(prefix=".rdma-guard-", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.state_path)
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def _load(self) -> None:
        try:
            with open(self.state_path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError) as exc:
            raise RdmaError("RDMA_SNAPSHOT_INVALID",
                            {"path": self.state_path, "error": str(exc)})
        if not isinstance(payload, dict) or "snapshot" not in payload:
            raise RdmaError("RDMA_SNAPSHOT_INVALID", {"path": self.state_path})
        self.restore(payload["snapshot"])
        token_seq = payload.get("token_seq")
        if self._is_non_negative_int(token_seq) and token_seq > self._token_seq:
            self._token_seq = token_seq

    def register_device(self, device: str, *, hca_handle_limit: int,
                        hca_object_limit: int) -> DeviceQuota:
        with self._lock:
            if not isinstance(device, str) or not device:
                raise RdmaError("RDMA_INVALID_REQUEST", {"device": device})
            if device in self._quotas:
                raise RdmaError("RDMA_DEVICE_EXISTS", {"device": device})
            if not self._is_positive_int(hca_handle_limit):
                raise RdmaError("RDMA_CONFIG_INVALID",
                                {"hca_handle_limit": hca_handle_limit})
            if not self._is_positive_int(hca_object_limit):
                raise RdmaError("RDMA_CONFIG_INVALID",
                                {"hca_object_limit": hca_object_limit})
            quota = DeviceQuota(device, hca_handle_limit, hca_object_limit)
            self._quotas[device] = quota
            self._handles[device] = 0
            self._objects[device] = 0
            self._persist()
            return quota

    def remove_device(self, device: str) -> int:
        with self._lock:
            self._require_device(device)
            reclaimed = self._objects[device]
            del self._quotas[device]
            del self._handles[device]
            del self._objects[device]
            self._tokens = {token: owner for token, owner in self._tokens.items()
                            if owner != device}
            self._persist()
            return reclaimed

    def devices(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._quotas))

    def limits(self, device: str) -> DeviceQuota:
        with self._lock:
            return self._quotas[self._require_device(device)]

    def acquire_handle(self, device: str, count: int = 1) -> Usage:
        with self._lock:
            try:
                self._require_device(device)
                if not self._is_positive_int(count):
                    raise RdmaError("RDMA_INVALID_REQUEST", {"count": count})
                quota = self._quotas[device]
                if self._handles[device] + count > quota.hca_handle_limit:
                    raise RdmaError("RDMA_QUOTA_EXCEEDED", {
                        "device": device,
                        "hca_handle_limit": quota.hca_handle_limit,
                    })
                if sum(self._handles.values()) + count > self.max_total_handles:
                    raise RdmaError("RDMA_QUOTA_EXCEEDED", {
                        "max_total_handles": self.max_total_handles,
                    })
                self._handles[device] += count
                self._stats["acquired_handles"] += 1
                self._persist()
                return self._usage_of(device)
            except RdmaError:
                self._stats["rejections"] += 1
                self._persist()
                raise

    def release_handle(self, device: str, count: int = 1) -> Usage:
        with self._lock:
            try:
                self._require_device(device)
                if not self._is_positive_int(count):
                    raise RdmaError("RDMA_INVALID_REQUEST", {"count": count})
                if count > self._handles[device]:
                    raise RdmaError("RDMA_RELEASE_UNDERFLOW", {
                        "device": device,
                        "hca_handle": self._handles[device],
                    })
                self._handles[device] -= count
                self._stats["released_handles"] += 1
                self._persist()
                return self._usage_of(device)
            except RdmaError:
                self._stats["rejections"] += 1
                self._persist()
                raise

    def acquire_object(self, device: str) -> ObjectToken:
        with self._lock:
            try:
                self._require_device(device)
                quota = self._quotas[device]
                if self._objects[device] >= quota.hca_object_limit:
                    raise RdmaError("RDMA_QUOTA_EXCEEDED", {
                        "device": device,
                        "hca_object_limit": quota.hca_object_limit,
                    })
                self._token_seq += 1
                token = f"obj-{self._token_seq}"
                self._tokens[token] = device
                self._objects[device] += 1
                self._stats["acquired_objects"] += 1
                self._persist()
                return ObjectToken(token, device)
            except RdmaError:
                self._stats["rejections"] += 1
                self._persist()
                raise

    def release_object(self, token: str) -> Usage:
        with self._lock:
            try:
                if not isinstance(token, str) or token not in self._tokens:
                    raise RdmaError("RDMA_OBJECT_UNKNOWN", {"token": token})
                device = self._tokens.pop(token)
                self._objects[device] -= 1
                self._stats["released_objects"] += 1
                self._persist()
                return self._usage_of(device)
            except RdmaError:
                self._stats["rejections"] += 1
                self._persist()
                raise

    def usage(self, device: str) -> Usage:
        with self._lock:
            return self._usage_of(self._require_device(device))

    def usage_total(self) -> dict:
        with self._lock:
            return {"hca_handle": sum(self._handles.values()),
                    "hca_object": sum(self._objects.values())}

    def active_objects(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._tokens))

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": self._SNAPSHOT_VERSION,
                "devices": {device: {
                    "hca_handle_limit": quota.hca_handle_limit,
                    "hca_object_limit": quota.hca_object_limit,
                } for device, quota in self._quotas.items()},
                "handles": dict(self._handles),
                "objects": dict(self._objects),
                "tokens": dict(self._tokens),
                "stats": self.stats(),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            quotas, handles, objects, tokens, stats = self._validate(state)
            self._quotas = quotas
            self._handles = handles
            self._objects = objects
            self._tokens = tokens
            self._stats = stats
            token_seq = stats["acquired_objects"]
            for token in tokens:
                suffix = token.rsplit("-", 1)[-1]
                if suffix.isdigit():
                    token_seq = max(token_seq, int(suffix))
            self._token_seq = token_seq
            self._persist()

    def _validate(self, state: object):
        def invalid(detail: object) -> RdmaError:
            return RdmaError("RDMA_SNAPSHOT_INVALID", detail)

        if not isinstance(state, dict):
            raise invalid({"reason": "state must be a mapping"})
        required = {"version", "devices", "handles", "objects", "tokens", "stats"}
        if not required.issubset(state):
            raise invalid({"reason": "missing keys",
                           "missing": sorted(required - set(state))})
        if state["version"] != self._SNAPSHOT_VERSION:
            raise invalid({"reason": "unsupported version",
                           "version": state["version"]})
        raw_devices = state["devices"]
        if not isinstance(raw_devices, dict):
            raise invalid({"reason": "devices must be a mapping"})
        quotas: dict[str, DeviceQuota] = {}
        for device, limits in raw_devices.items():
            if not isinstance(device, str) or not device:
                raise invalid({"reason": "invalid device name", "device": device})
            if not isinstance(limits, dict):
                raise invalid({"reason": "invalid limits", "device": device})
            handle_limit = limits.get("hca_handle_limit")
            object_limit = limits.get("hca_object_limit")
            if not self._is_positive_int(handle_limit):
                raise invalid({"reason": "invalid hca_handle_limit",
                               "device": device})
            if not self._is_positive_int(object_limit):
                raise invalid({"reason": "invalid hca_object_limit",
                               "device": device})
            quotas[device] = DeviceQuota(device, handle_limit, object_limit)

        def usage_map(raw: object, field: str) -> dict[str, int]:
            if not isinstance(raw, dict):
                raise invalid({"reason": f"{field} must be a mapping"})
            result: dict[str, int] = {}
            for device, value in raw.items():
                if device not in quotas:
                    raise invalid({"reason": f"{field} references unknown device",
                                   "device": device})
                if not self._is_non_negative_int(value):
                    raise invalid({"reason": f"{field} has invalid count",
                                   "device": device})
                result[device] = value
            for device in quotas:
                result.setdefault(device, 0)
            return result

        handles = usage_map(state["handles"], "handles")
        objects = usage_map(state["objects"], "objects")

        raw_tokens = state["tokens"]
        if not isinstance(raw_tokens, dict):
            raise invalid({"reason": "tokens must be a mapping"})
        tokens: dict[str, str] = {}
        for token, device in raw_tokens.items():
            if not isinstance(token, str) or not token:
                raise invalid({"reason": "invalid token", "token": token})
            if device not in quotas:
                raise invalid({"reason": "token references unknown device",
                               "token": token})
            tokens[token] = device

        raw_stats = state["stats"]
        if not isinstance(raw_stats, dict):
            raise invalid({"reason": "stats must be a mapping"})
        stats: dict[str, int] = {}
        for name in self._STAT_COUNTERS:
            value = raw_stats.get(name)
            if not self._is_non_negative_int(value):
                raise invalid({"reason": "invalid stats counter", "stat": name})
            stats[name] = value
        if not self._is_non_negative_int(raw_stats.get("devices")):
            raise invalid({"reason": "invalid stats counter", "stat": "devices"})
        return quotas, handles, objects, tokens, stats

    def stats(self) -> dict:
        with self._lock:
            return {**self._stats, "devices": len(self._quotas)}
