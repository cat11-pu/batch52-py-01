"""Thumbnail render scheduling with versioned cache and byte-budget LRU."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class SchedulerError(ValueError):
    """Raised when a thumbnail request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class RenderTask:
    """A queued or finished thumbnail render request."""

    request_id: str
    asset_id: str
    version: int
    priority: int
    seq: int
    state: str


class ThumbnailRenderScheduler:
    """Queue thumbnail renders and keep a bounded, versioned cache."""

    def __init__(self, *, byte_budget: int = 8 * 1024 * 1024,
                 max_attempts: int = 3) -> None:
        self.byte_budget = byte_budget
        self.max_attempts = max_attempts
        self._lock = threading.RLock()

    def request(self, asset_id: str, version: int,
                priority: int = 0) -> str:
        raise NotImplementedError

    def begin(self, request_id: str) -> None:
        raise NotImplementedError

    def complete(self, request_id: str, payload) -> None:
        raise NotImplementedError

    def fail(self, request_id: str, reason: str = "error") -> None:
        raise NotImplementedError

    def cancel(self, prefix: str) -> int:
        raise NotImplementedError

    def get(self, asset_id: str, version):
        raise NotImplementedError

    def set_budget(self, n: int) -> None:
        raise NotImplementedError

    def pin(self, asset_id: str, version=None) -> None:
        raise NotImplementedError

    def unpin(self, asset_id: str) -> None:
        raise NotImplementedError

    def pending(self) -> list[str]:
        raise NotImplementedError

    def task(self, request_id: str):
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def reset_stats(self) -> None:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
