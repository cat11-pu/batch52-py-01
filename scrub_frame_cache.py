"""Scrub frame cache: versioned frames, keyframe back-search, LRU budget and cancellation."""

from __future__ import annotations

import threading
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
        self.budget_bytes = budget_bytes
        self._lock = threading.RLock()

    def request(self, stream_id: str, version: int, time_ms: int,
                direction: int = 0) -> ScrubResult:
        raise NotImplementedError

    def keyframe_before(self, stream_id: str, version: int,
                        time_ms: int) -> int:
        raise NotImplementedError

    def put_frame(self, stream_id: str, version: int, time_ms: int,
                  is_keyframe: bool, data: bytes) -> None:
        raise NotImplementedError

    def frame_at(self, stream_id: str, version: int, time_ms: int) -> bytes | None:
        raise NotImplementedError

    def set_budget(self, budget_bytes: int) -> int:
        raise NotImplementedError

    def cancel(self, request_id: int) -> bool:
        raise NotImplementedError

    def complete(self, request_id: int, data: bytes) -> ScrubResult:
        raise NotImplementedError

    def pending_count(self) -> int:
        raise NotImplementedError

    def pinned_count(self) -> int:
        raise NotImplementedError

    def cache_size(self) -> int:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def reset(self) -> None:
        raise NotImplementedError
