"""GPU picking readback scheduler.

Mouse picking is answered by reading a small pixel region back from the GPU one
frame later.  The scheduler batches requests per frame, merges hover probes,
keeps every click, invalidates work that belongs to an older camera version and
runs a fixed number of readback buffers.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

SNAPSHOT_VERSION = 1

CLICK = "click"
HOVER = "hover"
KINDS = (CLICK, HOVER)

HIT = "hit"
MISS = "miss"

COUNTER_KEYS = ("requested", "dispatched", "resolved", "hits", "misses",
                "merged", "cancelled", "rejected", "frames")


class PickingError(ValueError):
    """Refused picking operation."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class PickingToken:
    token_id: int
    kind: str
    x: int
    y: int
    camera_version: int
    frame: int


@dataclass(frozen=True)
class ReadbackBatch:
    frame: int
    region: tuple
    tokens: tuple
    merged: int


@dataclass(frozen=True)
class PickingResult:
    token_id: int
    status: str
    entity_id: int | None
    reason: str


class PickingReadbackScheduler:
    """Queue picking requests and map readback pixels back to entities."""

    def __init__(self, *, pool_size: int = 4, max_queue: int = 32) -> None:
        self.pool_size = pool_size
        self.max_queue = max_queue
        self._lock = threading.RLock()
        self._frame = 0
        self._next_token = 1
        self._camera_version = 0
        self._pending = []
        self._in_flight = {}
        self._cancelled = set()
        self._counters = {key: 0 for key in COUNTER_KEYS}

    def request(self, x: int, y: int, kind: str = CLICK, *,
                camera_version: int = 0) -> PickingToken:
        raise NotImplementedError

    def flush_frame(self):
        raise NotImplementedError

    def resolve(self, token_id: int, picks) -> PickingResult:
        raise NotImplementedError

    def cancel_stale(self, camera_version: int) -> int:
        raise NotImplementedError

    def release(self, token_id: int) -> bool:
        raise NotImplementedError

    def pending(self) -> tuple:
        raise NotImplementedError

    def in_flight(self) -> tuple:
        raise NotImplementedError

    def pool_used(self) -> int:
        raise NotImplementedError

    def camera_version(self) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
