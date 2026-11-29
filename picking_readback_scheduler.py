"""GPU picking readback scheduler.

Mouse picking is answered by reading a small pixel region back from the GPU one
frame later.  The scheduler batches requests per frame, merges hover probes,
keeps every click, invalidates work that belongs to an older camera version and
runs a fixed number of readback buffers.
"""

from __future__ import annotations

import copy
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
        self._consumed = set()
        self._frame_merged = 0
        self._counters = {key: 0 for key in COUNTER_KEYS}

    def request(self, x: int, y: int, kind: str = CLICK, *,
                camera_version: int = 0) -> PickingToken:
        if (type(x) is not int or type(y) is not int or x < 0 or y < 0
                or kind not in KINDS
                or type(camera_version) is not int or camera_version < 0):
            with self._lock:
                self._counters["rejected"] += 1
            raise PickingError(
                "PICKING_INVALID_REQUEST",
                {"x": x, "y": y, "kind": kind,
                 "camera_version": camera_version},
            )
        with self._lock:
            if len(self._pending) >= self.max_queue:
                self._counters["rejected"] += 1
                raise PickingError(
                    "PICKING_POOL_EXHAUSTED",
                    {"pending": len(self._pending),
                     "max_queue": self.max_queue},
                )
            token_id = self._next_token
            self._next_token += 1
            token = PickingToken(
                token_id=token_id,
                kind=kind,
                x=x,
                y=y,
                camera_version=camera_version,
                frame=self._frame + 1,
            )
            self._counters["requested"] += 1
            if kind == HOVER:
                for index in range(len(self._pending) - 1, -1, -1):
                    earlier = self._pending[index]
                    if earlier.frame == token.frame and earlier.kind == HOVER:
                        del self._pending[index]
                        self._counters["merged"] += 1
                        self._frame_merged += 1
                        break
            self._pending.append(token)
            return token

    def flush_frame(self):
        with self._lock:
            available = self.pool_size - len(self._in_flight)
            if available <= 0 or not self._pending:
                self._frame_merged = 0
                return None
            dispatched = self._pending[:available]
            self._pending = self._pending[available:]
            min_x = min(token.x for token in dispatched)
            min_y = min(token.y for token in dispatched)
            max_x = max(token.x for token in dispatched)
            max_y = max(token.y for token in dispatched)
            region = (min_x, min_y, max_x, max_y)
            for token in dispatched:
                self._in_flight[token.token_id] = token
            self._frame += 1
            self._counters["frames"] += 1
            self._counters["dispatched"] += len(dispatched)
            batch = ReadbackBatch(
                frame=self._frame,
                region=region,
                tokens=tuple(dispatched),
                merged=self._frame_merged,
            )
            self._frame_merged = 0
            return batch

    def resolve(self, token_id: int, picks) -> PickingResult:
        with self._lock:
            if token_id in self._consumed:
                raise PickingError(
                    "PICKING_TOKEN_CONSUMED",
                    {"token_id": token_id},
                )
            token = self._in_flight.pop(token_id, None)
            if token is None:
                self._counters["rejected"] += 1
                raise PickingError(
                    "PICKING_UNKNOWN_TOKEN",
                    {"token_id": token_id},
                )
            self._consumed.add(token_id)
            self._counters["resolved"] += 1
            best = None
            for entry in picks:
                px, py, entity_id = entry
                if type(entity_id) is not int or entity_id <= 0:
                    continue
                distance = (px - token.x) ** 2 + (py - token.y) ** 2
                if (best is None or distance < best[0]
                        or (distance == best[0] and entity_id < best[1])):
                    best = (distance, entity_id)
            if best is None:
                self._counters["misses"] += 1
                return PickingResult(
                    token_id=token_id,
                    status=MISS,
                    entity_id=None,
                    reason="no_entity",
                )
            self._counters["hits"] += 1
            return PickingResult(
                token_id=token_id,
                status=HIT,
                entity_id=best[1],
                reason="nearest_pixel",
            )

    def cancel_stale(self, camera_version: int) -> int:
        if type(camera_version) is not int or camera_version < 0:
            raise PickingError(
                "PICKING_INVALID_REQUEST",
                {"camera_version": camera_version},
            )
        with self._lock:
            if camera_version <= self._camera_version:
                return 0
            stale_pending = [
                token for token in self._pending
                if token.camera_version < camera_version
            ]
            stale_flight = [
                token_id for token_id, token in self._in_flight.items()
                if token.camera_version < camera_version
            ]
            for token in stale_pending:
                self._pending.remove(token)
            for token_id in stale_flight:
                del self._in_flight[token_id]
            stale_count = len(stale_pending) + len(stale_flight)
            for token in stale_pending:
                self._cancelled.add(token.token_id)
            for token_id in stale_flight:
                self._cancelled.add(token_id)
            self._counters["cancelled"] += stale_count
            self._camera_version = camera_version
            return stale_count

    def release(self, token_id: int) -> bool:
        with self._lock:
            token = self._in_flight.pop(token_id, None)
            if token is None:
                return False
            self._consumed.add(token_id)
            return True

    def pending(self) -> tuple:
        with self._lock:
            return tuple(self._pending)

    def in_flight(self) -> tuple:
        with self._lock:
            return tuple(self._in_flight.values())

    def pool_used(self) -> int:
        with self._lock:
            return len(self._in_flight)

    def camera_version(self) -> int:
        with self._lock:
            return self._camera_version

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": SNAPSHOT_VERSION,
                "frame": self._frame,
                "camera_version": self._camera_version,
                "next_token": self._next_token,
                "pending": [
                    self._token_to_row(token) for token in self._pending
                ],
                "in_flight": [
                    self._token_to_row(token)
                    for token in self._in_flight.values()
                ],
                "cancelled": sorted(self._cancelled),
                "counters": copy.deepcopy(self._counters),
            }

    def restore(self, state: dict) -> None:
        self._validate_snapshot(state)
        with self._lock:
            pending = [
                self._row_to_token(row) for row in state["pending"]
            ]
            in_flight = [
                self._row_to_token(row) for row in state["in_flight"]
            ]
            pending_ids = [token.token_id for token in pending]
            flight_ids = [token.token_id for token in in_flight]
            if len(set(pending_ids)) != len(pending_ids):
                raise PickingError(
                    "PICKING_SNAPSHOT_INVALID",
                    {"detail": "duplicate pending token"},
                )
            if len(set(flight_ids)) != len(flight_ids):
                raise PickingError(
                    "PICKING_SNAPSHOT_INVALID",
                    {"detail": "duplicate in-flight token"},
                )
            if set(pending_ids) & set(flight_ids):
                raise PickingError(
                    "PICKING_SNAPSHOT_INVALID",
                    {"detail": "token in both queues"},
                )
            cancelled = set(state["cancelled"])
            live = set(pending_ids) | set(flight_ids)
            if cancelled & live:
                raise PickingError(
                    "PICKING_SNAPSHOT_INVALID",
                    {"detail": "cancelled token still live"},
                )
            all_ids = live | cancelled
            if all_ids and max(all_ids) >= state["next_token"]:
                raise PickingError(
                    "PICKING_SNAPSHOT_INVALID",
                    {"detail": "next_token behind existing tokens"},
                )
            counters = state["counters"]
            restored_counters = {key: counters[key] for key in COUNTER_KEYS}
            self._frame = state["frame"]
            self._camera_version = state["camera_version"]
            self._next_token = state["next_token"]
            self._pending = pending
            self._in_flight = {
                token.token_id: token for token in in_flight
            }
            self._cancelled = cancelled
            self._consumed = set()
            self._frame_merged = 0
            self._counters = restored_counters

    def stats(self) -> dict:
        with self._lock:
            return dict(self._counters)

    @staticmethod
    def _token_to_row(token: PickingToken) -> dict:
        return {
            "token_id": token.token_id,
            "kind": token.kind,
            "x": token.x,
            "y": token.y,
            "camera_version": token.camera_version,
            "frame": token.frame,
        }

    @staticmethod
    def _row_to_token(row: dict) -> PickingToken:
        return PickingToken(
            token_id=row["token_id"],
            kind=row["kind"],
            x=row["x"],
            y=row["y"],
            camera_version=row["camera_version"],
            frame=row["frame"],
        )

    @staticmethod
    def _validate_snapshot(state) -> None:
        if not isinstance(state, dict):
            raise PickingError(
                "PICKING_SNAPSHOT_INVALID",
                {"detail": "state must be a dict"},
            )
        expected = {
            "version", "frame", "camera_version", "next_token",
            "pending", "in_flight", "cancelled", "counters",
        }
        if set(state) != expected:
            raise PickingError(
                "PICKING_SNAPSHOT_INVALID",
                {"detail": "snapshot keys mismatch"},
            )
        if state["version"] != SNAPSHOT_VERSION:
            raise PickingError(
                "PICKING_SNAPSHOT_INVALID",
                {"detail": "unsupported snapshot version"},
            )
        for key in ("frame", "camera_version", "next_token"):
            if type(state[key]) is not int or state[key] < 0:
                raise PickingError(
                    "PICKING_SNAPSHOT_INVALID",
                    {"field": key},
                )
        if state["next_token"] < 1:
            raise PickingError(
                "PICKING_SNAPSHOT_INVALID",
                {"field": "next_token"},
            )
        if not isinstance(state["pending"], list) \
                or not isinstance(state["in_flight"], list):
            raise PickingError(
                "PICKING_SNAPSHOT_INVALID",
                {"detail": "queues must be lists"},
            )
        if not isinstance(state["cancelled"], list) \
                or any(type(token_id) is not int or token_id < 1
                       for token_id in state["cancelled"]):
            raise PickingError(
                "PICKING_SNAPSHOT_INVALID",
                {"field": "cancelled"},
            )
        if len(set(state["cancelled"])) != len(state["cancelled"]):
            raise PickingError(
                "PICKING_SNAPSHOT_INVALID",
                {"field": "cancelled"},
            )
        for field in ("pending", "in_flight"):
            for row in state[field]:
                PickingReadbackScheduler._validate_token_row(row)
        counters = state["counters"]
        if not isinstance(counters, dict) or set(counters) != set(COUNTER_KEYS):
            raise PickingError(
                "PICKING_SNAPSHOT_INVALID",
                {"field": "counters"},
            )
        for key in COUNTER_KEYS:
            if type(counters[key]) is not int or counters[key] < 0:
                raise PickingError(
                    "PICKING_SNAPSHOT_INVALID",
                    {"field": f"counters.{key}"},
                )

    @staticmethod
    def _validate_token_row(row) -> None:
        if not isinstance(row, dict):
            raise PickingError(
                "PICKING_SNAPSHOT_INVALID",
                {"detail": "request row must be a dict"},
            )
        expected = {
            "token_id", "kind", "x", "y", "camera_version", "frame",
        }
        if set(row) != expected:
            raise PickingError(
                "PICKING_SNAPSHOT_INVALID",
                {"detail": "request row keys mismatch"},
            )
        if type(row["token_id"]) is not int or row["token_id"] < 1:
            raise PickingError(
                "PICKING_SNAPSHOT_INVALID",
                {"field": "token_id"},
            )
        if row["kind"] not in KINDS:
            raise PickingError(
                "PICKING_SNAPSHOT_INVALID",
                {"field": "kind"},
            )
        for key in ("x", "y", "camera_version", "frame"):
            if type(row[key]) is not int or row[key] < 0:
                raise PickingError(
                    "PICKING_SNAPSHOT_INVALID",
                    {"field": key},
                )
