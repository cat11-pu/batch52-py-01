"""Scrub frame cache: versioned frames, keyframe back-search, LRU budget and cancellation."""

from __future__ import annotations

import copy
import threading
from collections import OrderedDict
from dataclasses import dataclass


class ScrubCacheError(ValueError):
    """Raised when a scrub request or a cache operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class CacheFrame:
    """One decoded frame held by the cache."""

    stream_id: str
    version: int
    time_ms: int
    is_keyframe: bool
    data: bytes


@dataclass(frozen=True)
class ScrubResult:
    """Answer to a scrub request: ready frame or queued decode."""

    request_id: int
    status: str
    time_ms: int
    keyframe_ms: int
    data: bytes


class ScrubFrameCache:
    """Answer timeline scrubs from a byte-budgeted frame cache."""

    def __init__(self, budget_bytes: int = 8_000_000) -> None:
        if not isinstance(budget_bytes, int) or budget_bytes < 0:
            raise ScrubCacheError("invalid_budget")
        self.budget_bytes = budget_bytes
        self._lock = threading.RLock()
        # key: (stream_id, version, time_ms) -> CacheFrame, front = LRU oldest
        self._frames: OrderedDict[tuple[str, int, int], CacheFrame] = OrderedDict()
        self._pin_counts: dict[tuple[str, int, int], int] = {}
        self._pinned_bytes = 0
        self._total_bytes = 0
        # request id -> pending request record
        self._pending: dict[int, dict] = {}
        # stream_id -> newest version ever seen
        self._active_version: dict[str, int] = {}
        self._next_request_id = 1

    # ------------------------------------------------------------------ utils
    @staticmethod
    def _validate(stream_id: object, version: object, time_ms: object) -> None:
        if not isinstance(stream_id, str) or stream_id == "":
            raise ScrubCacheError("invalid_stream")
        if not isinstance(version, int) or version < 0:
            raise ScrubCacheError("invalid_version")
        if not isinstance(time_ms, int) or time_ms < 0:
            raise ScrubCacheError("invalid_time")

    def _activate_version(self, stream_id: str, version: int) -> None:
        """Forget every frame and pending request of older stream versions."""
        previous = self._active_version.get(stream_id)
        if previous is not None and previous >= version:
            self._active_version[stream_id] = version
            return
        stale_requests = [
            request_id
            for request_id, record in self._pending.items()
            if record["stream_id"] == stream_id and record["version"] < version
        ]
        for request_id in stale_requests:
            self._release_pins(self._pending.pop(request_id)["pins"])
        stale_keys = [
            key for key in self._frames
            if key[0] == stream_id and key[1] < version
        ]
        for key in stale_keys:
            self._remove_frame(key)
        self._active_version[stream_id] = version

    def _remove_frame(self, key: tuple[str, int, int]) -> None:
        frame = self._frames.pop(key, None)
        if frame is None:
            return
        self._total_bytes -= len(frame.data)
        if self._pin_counts.pop(key, 0) > 0:
            self._pinned_bytes -= len(frame.data)

    def _release_pins(self, keys: list[tuple[str, int, int]]) -> None:
        for key in keys:
            count = self._pin_counts.get(key, 0)
            if count <= 1:
                self._pin_counts.pop(key, None)
                frame = self._frames.get(key)
                if frame is not None:
                    self._pinned_bytes -= len(frame.data)
            else:
                self._pin_counts[key] = count - 1

    def _add_pins(self, keys: list[tuple[str, int, int]]) -> None:
        for key in keys:
            frame = self._frames.get(key)
            if frame is None:
                continue
            previous = self._pin_counts.get(key, 0)
            if previous == 0:
                self._pinned_bytes += len(frame.data)
            self._pin_counts[key] = previous + 1

    def _decode_path(self, stream_id: str, version: int,
                     time_ms: int) -> list[tuple[str, int, int]]:
        return [
            key
            for key in self._frames
            if key[0] == stream_id
            and key[1] == version
            and key[2] <= time_ms
        ]

    def _enforce_budget(self) -> None:
        """Evict unpinned LRU-oldest frames while unpinned bytes exceed budget."""
        if not self._frames:
            return
        scanned = 0
        size = len(self._frames)
        while self._total_bytes - self._pinned_bytes > self.budget_bytes \
                and scanned < size:
            key, _frame = next(iter(self._frames.items()))
            if key in self._pin_counts:
                self._frames.move_to_end(key)
                scanned += 1
                continue
            self._remove_frame(key)
            scanned = 0
            size -= 1

    # -------------------------------------------------------------- public API
    def request(self, stream_id: str, version: int, time_ms: int,
                direction: int = 0) -> ScrubResult:
        self._validate(stream_id, version, time_ms)
        if direction not in (-1, 0, 1):
            raise ScrubCacheError("invalid_direction")
        with self._lock:
            self._activate_version(stream_id, version)
            key = (stream_id, version, time_ms)
            frame = self._frames.get(key)
            path_keys = self._decode_path(stream_id, version, time_ms)
            if frame is not None:
                # Exact hit: serve immediately; decode path stays pinned.
                self._frames.move_to_end(key)
                self._add_pins(path_keys)
                keyframe_ms = self.keyframe_before(stream_id, version, time_ms)
                return ScrubResult(0, "ready", time_ms, keyframe_ms, frame.data)

            request_id = self._next_request_id
            self._next_request_id += 1
            self._add_pins(path_keys)
            self._pending[request_id] = {
                "stream_id": stream_id,
                "version": version,
                "time_ms": time_ms,
                "direction": direction,
                "pins": path_keys,
            }
            keyframe_ms = self.keyframe_before(stream_id, version, time_ms)
            return ScrubResult(request_id, "pending", time_ms, keyframe_ms, b"")

    def keyframe_before(self, stream_id: str, version: int,
                        time_ms: int) -> int:
        self._validate(stream_id, version, time_ms)
        with self._lock:
            best = -1
            for (candidate_stream, candidate_version,
                 candidate_time), frame in self._frames.items():
                if (candidate_stream == stream_id
                        and candidate_version == version
                        and frame.is_keyframe
                        and candidate_time <= time_ms
                        and candidate_time > best):
                    best = candidate_time
            return best

    def put_frame(self, stream_id: str, version: int, time_ms: int,
                  is_keyframe: bool, data: bytes) -> None:
        self._validate(stream_id, version, time_ms)
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise ScrubCacheError("invalid_data")
        payload = bytes(data)
        with self._lock:
            self._activate_version(stream_id, version)
            key = (stream_id, version, time_ms)
            self._remove_frame(key)
            self._frames[key] = CacheFrame(
                stream_id, version, time_ms, bool(is_keyframe), payload)
            self._total_bytes += len(payload)
            self._enforce_budget()

    def frame_at(self, stream_id: str, version: int, time_ms: int) -> bytes | None:
        self._validate(stream_id, version, time_ms)
        with self._lock:
            key = (stream_id, version, time_ms)
            frame = self._frames.get(key)
            if frame is None:
                return None
            self._frames.move_to_end(key)
            return frame.data

    def set_budget(self, budget_bytes: int) -> int:
        if not isinstance(budget_bytes, int) or budget_bytes < 0:
            raise ScrubCacheError("invalid_budget")
        with self._lock:
            self.budget_bytes = budget_bytes
            self._enforce_budget()
            return self.budget_bytes

    def cancel(self, request_id: int) -> bool:
        with self._lock:
            record = self._pending.pop(request_id, None)
            if record is None:
                return False
            self._release_pins(record["pins"])
            self._enforce_budget()
            return True

    def complete(self, request_id: int, data: bytes) -> ScrubResult:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise ScrubCacheError("invalid_data")
        payload = bytes(data)
        with self._lock:
            record = self._pending.pop(request_id, None)
            if record is None:
                raise ScrubCacheError("unknown_request")
            stream_id = record["stream_id"]
            version = record["version"]
            time_ms = record["time_ms"]
            self._release_pins(record["pins"])
            key = (stream_id, version, time_ms)
            self._remove_frame(key)
            self._frames[key] = CacheFrame(
                stream_id, version, time_ms, False, payload)
            self._total_bytes += len(payload)
            self._enforce_budget()
            keyframe_ms = self.keyframe_before(stream_id, version, time_ms)
            return ScrubResult(request_id, "ready", time_ms, keyframe_ms, payload)

    def pending_count(self) -> int:
        with self._lock:
            return len(self._pending)

    def pinned_count(self) -> int:
        with self._lock:
            return len(self._pin_counts)

    def cache_size(self) -> int:
        with self._lock:
            return self._total_bytes

    def stats(self) -> dict:
        with self._lock:
            return {
                "frame_count": len(self._frames),
                "pinned_count": len(self._pin_counts),
                "pinned_bytes": self._pinned_bytes,
                "cache_size": self._total_bytes,
                "budget_bytes": self.budget_bytes,
                "pending_count": len(self._pending),
                "next_request_id": self._next_request_id,
                "stream_count": len(self._active_version),
            }

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "budget_bytes": self.budget_bytes,
                "frames": [
                    {
                        "stream_id": frame.stream_id,
                        "version": frame.version,
                        "time_ms": frame.time_ms,
                        "is_keyframe": frame.is_keyframe,
                        "data": bytes(frame.data),
                    }
                    for frame in self._frames.values()
                ],
                "pin_counts": copy.deepcopy(self._pin_counts),
                "pinned_bytes": self._pinned_bytes,
                "total_bytes": self._total_bytes,
                "active_version": copy.deepcopy(self._active_version),
                "next_request_id": self._next_request_id,
                "pending": [
                    {
                        "request_id": request_id,
                        "stream_id": record["stream_id"],
                        "version": record["version"],
                        "time_ms": record["time_ms"],
                        "direction": record["direction"],
                        "pins": [list(key) for key in record["pins"]],
                    }
                    for request_id, record in self._pending.items()
                ],
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            frames: OrderedDict[tuple[str, int, int], CacheFrame] = OrderedDict()
            total_bytes = 0
            for entry in state["frames"]:
                payload = bytes(entry["data"])
                key = (entry["stream_id"], entry["version"], entry["time_ms"])
                frames[key] = CacheFrame(
                    entry["stream_id"], entry["version"], entry["time_ms"],
                    bool(entry["is_keyframe"]), payload)
                total_bytes += len(payload)
            pin_counts = {
                tuple(key): count
                for key, count in state.get("pin_counts", {}).items()
            }
            pending = {}
            for entry in state.get("pending", []):
                pending[entry["request_id"]] = {
                    "stream_id": entry["stream_id"],
                    "version": entry["version"],
                    "time_ms": entry["time_ms"],
                    "direction": entry["direction"],
                    "pins": [tuple(key) for key in entry["pins"]],
                }
            self._frames = frames
            self._pin_counts = pin_counts
            self._pinned_bytes = state.get("pinned_bytes", 0)
            self._total_bytes = state.get("total_bytes", total_bytes)
            self.budget_bytes = state["budget_bytes"]
            self._active_version = copy.deepcopy(state.get("active_version", {}))
            self._next_request_id = state.get("next_request_id", 1)
            self._pending = pending

    def reset(self) -> None:
        with self._lock:
            self._frames.clear()
            self._pin_counts.clear()
            self._pending.clear()
            self._active_version.clear()
            self._pinned_bytes = 0
            self._total_bytes = 0
            self._next_request_id = 1
