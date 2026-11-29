"""Adaptive bitrate switching guard: ladder, buffer floor, keyframe alignment, PTS rebasing."""

from __future__ import annotations

import bisect
import copy
import math
import threading
from dataclasses import dataclass


class AbrError(ValueError):
    """Raised when an adaptive bitrate operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Rendition:
    """One bitrate rung of the live ladder."""

    rendition_id: str
    bitrate_kbps: int
    width: int
    height: int
    fps: float
    time_base: int


@dataclass(frozen=True)
class SwitchPlan:
    """Advice produced by the bandwidth and buffer policy."""

    target: str
    reason: str
    upgrade: bool
    budget_kbps: int
    buffer_ms: float


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_nonnegative_int(value: object) -> bool:
    return _is_int(value) and value >= 0


def _is_positive_int(value: object) -> bool:
    return _is_int(value) and value > 0


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _positive_finite_number(value: object) -> float | None:
    number = _finite_number(value)
    return number if number is not None and number > 0.0 else None


def _nonnegative_finite_number(value: object) -> float | None:
    number = _finite_number(value)
    return number if number is not None and number >= 0.0 else None


class AbrSwitchGuard:
    """Tracks the ladder, keyframe index, pending switch and output timeline."""

    SNAPSHOT_VERSION = 1
    MAX_BUFFER_MS = 86_400_000.0
    _COUNTER_KEYS = (
        "plans",
        "requests",
        "switches",
        "cancels",
        "discarded",
        "keyframes",
        "frames",
        "restores",
    )
    _TIMELINE_KEYS = {"offset", "last_out", "last_duration_ms"}

    def __init__(self, *, buffer_floor_ms: float = 1200.0,
                 bandwidth_safety: float = 0.85,
                 keyframe_retention: int = 128) -> None:
        floor = _nonnegative_finite_number(buffer_floor_ms)
        if floor is None:
            raise AbrError("ABR_INVALID_PLAN",
                           "buffer_floor_ms must be finite and non-negative")
        safety = _nonnegative_finite_number(bandwidth_safety)
        if safety is None:
            raise AbrError("ABR_INVALID_PLAN",
                           "bandwidth_safety must be finite and non-negative")
        if not _is_nonnegative_int(keyframe_retention):
            raise AbrError("ABR_INVALID_RENDITION",
                           "keyframe_retention must be a non-negative integer")

        self.buffer_floor_ms = floor
        self.bandwidth_safety = safety
        self.keyframe_retention = keyframe_retention
        self._lock = threading.RLock()

        self._renditions: dict[str, Rendition] = {}
        self._active: str | None = None
        self._pending: dict[str, int | str] | None = None
        self._keyframes: dict[str, list[int]] = {}
        self._buffer_ms = 0.0
        self._timeline = self._empty_timeline()
        self._last_raw: dict[str, int] = {}
        self._counters = {key: 0 for key in self._COUNTER_KEYS}

    # -- validation and small state helpers -----------------------------

    @staticmethod
    def _empty_timeline() -> dict[str, float | None]:
        return {"offset": 0.0, "last_out": None, "last_duration_ms": None}

    @staticmethod
    def _validate_rendition_id(rendition_id: object) -> str | None:
        if not isinstance(rendition_id, str) or not rendition_id.strip():
            return None
        return rendition_id

    def _require_rendition(self, rendition_id: object) -> Rendition:
        validated = self._validate_rendition_id(rendition_id)
        if validated is None or validated not in self._renditions:
            raise AbrError("ABR_UNKNOWN_RENDITION", rendition_id)
        return self._renditions[validated]

    def _sorted_renditions(self) -> list[Rendition]:
        return sorted(self._renditions.values(),
                      key=lambda rendition: (rendition.bitrate_kbps,
                                             rendition.rendition_id))

    def _add_buffered(self, duration_ms: float) -> None:
        remaining = self.MAX_BUFFER_MS - self._buffer_ms
        if remaining > 0.0:
            self._buffer_ms += min(duration_ms, remaining)
        if self._buffer_ms > self.MAX_BUFFER_MS:
            self._buffer_ms = self.MAX_BUFFER_MS

    # -- ladder ---------------------------------------------------------

    def register_rendition(self, rendition_id, *, bitrate_kbps, width, height,
                           fps=30.0, time_base=0) -> Rendition:
        """Register one rung and return its immutable record."""
        with self._lock:
            validated_id = self._validate_rendition_id(rendition_id)
            validated_fps = _positive_finite_number(fps)
            if (validated_id is None
                    or not _is_positive_int(bitrate_kbps)
                    or not _is_positive_int(width)
                    or not _is_positive_int(height)
                    or validated_fps is None
                    or not _is_nonnegative_int(time_base)):
                raise AbrError("ABR_INVALID_RENDITION", rendition_id)

            if validated_id in self._renditions:
                raise AbrError("ABR_DUPLICATE_RENDITION", validated_id)

            rendition = Rendition(
                rendition_id=validated_id,
                bitrate_kbps=bitrate_kbps,
                width=width,
                height=height,
                fps=validated_fps,
                time_base=time_base,
            )
            self._renditions[validated_id] = rendition
            self._keyframes[validated_id] = []
            return rendition

    def renditions(self) -> list[Rendition]:
        """Return the ladder ordered by bitrate and then by rendition id."""
        with self._lock:
            return self._sorted_renditions()

    def set_active(self, rendition_id) -> Rendition:
        """Force the current rung, clearing any pending switch and timeline anchors."""
        with self._lock:
            rendition = self._require_rendition(rendition_id)
            self._active = rendition.rendition_id
            self._pending = None
            self._timeline = self._empty_timeline()
            self._last_raw.clear()
            return rendition

    def active(self):
        """Return the current rendition id, or None before one is selected."""
        with self._lock:
            return self._active

    # -- decision -------------------------------------------------------

    def plan_switch(self, bandwidth_kbps, *, buffer_ms=None) -> SwitchPlan:
        """Advise a target rung from the bandwidth budget and the buffer level."""
        with self._lock:
            bandwidth = _positive_finite_number(bandwidth_kbps)
            if bandwidth is None:
                raise AbrError("ABR_INVALID_PLAN", bandwidth_kbps)

            if buffer_ms is None:
                level = self._buffer_ms
            else:
                validated_buffer = _nonnegative_finite_number(buffer_ms)
                if validated_buffer is None:
                    raise AbrError("ABR_INVALID_PLAN", buffer_ms)
                level = validated_buffer

            ladder = self._sorted_renditions()
            if not ladder:
                raise AbrError("ABR_EMPTY_LADDER")

            raw_budget = self.bandwidth_safety * bandwidth
            if not math.isfinite(raw_budget):
                raise AbrError("ABR_INVALID_PLAN", bandwidth_kbps)
            budget = math.floor(raw_budget)

            if budget < ladder[0].bitrate_kbps:
                target = ladder[0]
                reason = "floor"
                upgrade = False
            else:
                target = ladder[0]
                for rendition in ladder:
                    if rendition.bitrate_kbps <= budget:
                        target = rendition
                    else:
                        break
                reason = "hold"
                upgrade = False

                if self._active is None:
                    reason = "upgrade"
                else:
                    current = self._renditions.get(self._active)
                    if current is not None and target.bitrate_kbps > current.bitrate_kbps:
                        if level >= self.buffer_floor_ms:
                            reason = "upgrade"
                            upgrade = True
                        else:
                            target = current
                            reason = "buffer_low"
                    elif current is not None and target.bitrate_kbps < current.bitrate_kbps:
                        reason = "downgrade"

            plan = SwitchPlan(
                target=target.rendition_id,
                reason=reason,
                upgrade=upgrade,
                budget_kbps=int(budget),
                buffer_ms=float(level),
            )
            self._counters["plans"] += 1
            return plan

    # -- keyframe index -------------------------------------------------

    def observe_keyframe(self, rendition_id, *, pts) -> list[int]:
        """Record a keyframe timestamp and return the sorted index copy."""
        with self._lock:
            rendition = self._require_rendition(rendition_id)
            if not _is_nonnegative_int(pts):
                raise AbrError("ABR_INVALID_FRAME", pts)

            index = self._keyframes[rendition.rendition_id]
            position = bisect.bisect_left(index, pts)
            if position == len(index) or index[position] != pts:
                index.insert(position, pts)
            if len(index) > self.keyframe_retention:
                del index[:len(index) - self.keyframe_retention]

            self._counters["keyframes"] += 1
            return list(index)

    def keyframe_index(self, rendition_id) -> list[int]:
        """Return the sorted keyframe index copy of one rung."""
        with self._lock:
            rendition = self._require_rendition(rendition_id)
            return list(self._keyframes[rendition.rendition_id])

    # -- switch lifecycle ----------------------------------------------

    @staticmethod
    def _pending_response(pending: dict[str, int | str],
                          active: str | None) -> dict:
        return {
            "status": "pending",
            "target": pending["target"],
            "at_pts": pending["at_pts"],
            "switch_pts": pending["switch_pts"],
            "active": active,
        }

    def request_switch(self, rendition_id, *, at_pts) -> dict:
        """Create a pending switch anchored on a keyframe of the target rung."""
        with self._lock:
            target = self._require_rendition(rendition_id).rendition_id
            if not _is_nonnegative_int(at_pts):
                raise AbrError("ABR_INVALID_FRAME", at_pts)

            if target == self._active:
                return {
                    "status": "current",
                    "target": target,
                    "active": self._active,
                }

            if self._pending is not None:
                if (self._pending["target"] == target
                        and self._pending["at_pts"] == at_pts):
                    return self._pending_response(self._pending, self._active)
                raise AbrError("ABR_SWITCH_IN_PROGRESS",
                               self._pending["target"])

            index = self._keyframes[target]
            position = bisect.bisect_right(index, at_pts) - 1
            if position < 0:
                raise AbrError("ABR_NO_KEYFRAME", at_pts)

            self._pending = {
                "target": target,
                "at_pts": at_pts,
                "switch_pts": index[position],
            }
            self._counters["requests"] += 1
            return self._pending_response(self._pending, self._active)

    def pending_switch(self):
        """Return a copy of the pending switch, or None when idle."""
        with self._lock:
            if self._pending is None:
                return None
            return dict(self._pending)

    def cancel_switch(self, *, reason="timeout") -> dict:
        """Drop the pending switch and keep playing the current rung."""
        with self._lock:
            if self._pending is None:
                raise AbrError("ABR_NO_PENDING_SWITCH")

            target = self._pending["target"]
            self._pending = None
            self._counters["cancels"] += 1
            return {
                "status": "cancelled",
                "target": target,
                "reason": reason,
                "active": self._active,
            }

    # -- frames and buffer ---------------------------------------------

    def on_frame(self, rendition_id, *, pts, duration_ms=40.0, keyframe=False) -> dict:
        """Feed one decoded frame and return its placement on the output timeline."""
        with self._lock:
            rendition = self._require_rendition(rendition_id)
            target_id = self._pending["target"] if self._pending is not None else None
            if (rendition.rendition_id != self._active
                    and rendition.rendition_id != target_id):
                raise AbrError("ABR_NOT_ACTIVE", rendition.rendition_id)

            duration = _positive_finite_number(duration_ms)
            if (not _is_nonnegative_int(pts)
                    or duration is None
                    or not isinstance(keyframe, bool)):
                raise AbrError("ABR_INVALID_FRAME")

            previous = self._last_raw.get(rendition.rendition_id)
            if previous is not None and pts <= previous:
                raise AbrError("ABR_INVALID_FRAME", pts)

            self._last_raw[rendition.rendition_id] = pts
            self._counters["frames"] += 1

            if target_id is not None and rendition.rendition_id == target_id:
                switch_pts = int(self._pending["switch_pts"])
                if pts < switch_pts:
                    self._counters["discarded"] += 1
                    return {
                        "accepted": False,
                        "switched": False,
                        "rendition": rendition.rendition_id,
                        "pts": pts,
                        "out_pts": None,
                    }

                if pts != switch_pts or not keyframe:
                    self._counters["discarded"] += 1
                    return {
                        "accepted": False,
                        "switched": False,
                        "rendition": rendition.rendition_id,
                        "pts": pts,
                        "out_pts": None,
                    }

                if self._timeline["last_out"] is None:
                    out_pts = pts - rendition.time_base
                    offset = 0.0
                else:
                    out_pts = (float(self._timeline["last_out"])
                               + float(self._timeline["last_duration_ms"]))
                    target_base = pts - rendition.time_base
                    offset = out_pts - target_base

                self._active = rendition.rendition_id
                self._pending = None
                self._timeline = {
                    "offset": float(offset),
                    "last_out": float(out_pts),
                    "last_duration_ms": duration,
                }
                self._counters["switches"] += 1
                switched = True
            else:
                out_pts = (pts - rendition.time_base
                           + float(self._timeline["offset"]))
                self._timeline = {
                    "offset": float(self._timeline["offset"]),
                    "last_out": float(out_pts),
                    "last_duration_ms": duration,
                }
                switched = False

            self._add_buffered(duration)
            return {
                "accepted": True,
                "switched": switched,
                "rendition": rendition.rendition_id,
                "pts": pts,
                "out_pts": out_pts,
            }

    def on_render(self, played_ms) -> float:
        """Consume playback time from the buffer and return the remaining level."""
        with self._lock:
            played = _positive_finite_number(played_ms)
            if played is None:
                raise AbrError("ABR_INVALID_FRAME", played_ms)
            self._buffer_ms = max(0.0, self._buffer_ms - played)
            return self._buffer_ms

    def buffered_ms(self) -> float:
        """Return the current buffered media duration in milliseconds."""
        with self._lock:
            return self._buffer_ms

    # -- reporting and restart -----------------------------------------

    def stats(self) -> dict:
        """Return the eight operation counters."""
        with self._lock:
            return {key: int(self._counters[key]) for key in self._COUNTER_KEYS}

    def snapshot(self) -> dict:
        """Return a detached nine-field state snapshot."""
        with self._lock:
            return {
                "version": self.SNAPSHOT_VERSION,
                "renditions": [
                    {
                        "rendition_id": rendition.rendition_id,
                        "bitrate_kbps": rendition.bitrate_kbps,
                        "width": rendition.width,
                        "height": rendition.height,
                        "fps": rendition.fps,
                        "time_base": rendition.time_base,
                    }
                    for rendition in self._sorted_renditions()
                ],
                "active": self._active,
                "pending": copy.deepcopy(self._pending),
                "keyframes": copy.deepcopy(self._keyframes),
                "buffer_ms": float(self._buffer_ms),
                "timeline": copy.deepcopy(self._timeline),
                "last_raw": copy.deepcopy(self._last_raw),
                "counters": {key: int(self._counters[key])
                             for key in self._COUNTER_KEYS},
            }

    @staticmethod
    def _snapshot_error(detail: object = None) -> AbrError:
        return AbrError("ABR_SNAPSHOT_INVALID", detail)

    def _restore_renditions(self, records: object) -> dict[str, Rendition]:
        if not isinstance(records, list):
            raise self._snapshot_error("renditions")

        restored: dict[str, Rendition] = {}
        expected_fields = {
            "rendition_id", "bitrate_kbps", "width", "height", "fps", "time_base",
        }
        for record in records:
            if not isinstance(record, dict) or set(record) != expected_fields:
                raise self._snapshot_error("rendition")

            rendition_id = self._validate_rendition_id(record["rendition_id"])
            fps = _positive_finite_number(record["fps"])
            if (rendition_id is None
                    or not _is_positive_int(record["bitrate_kbps"])
                    or not _is_positive_int(record["width"])
                    or not _is_positive_int(record["height"])
                    or fps is None
                    or not _is_nonnegative_int(record["time_base"])
                    or rendition_id in restored):
                raise self._snapshot_error("rendition")

            restored[rendition_id] = Rendition(
                rendition_id=rendition_id,
                bitrate_kbps=record["bitrate_kbps"],
                width=record["width"],
                height=record["height"],
                fps=fps,
                time_base=record["time_base"],
            )
        return restored

    def _restore_keyframes(self, records: object,
                           renditions: dict[str, Rendition]) -> dict[str, list[int]]:
        if not isinstance(records, dict) or set(records) != set(renditions):
            raise self._snapshot_error("keyframes")

        restored: dict[str, list[int]] = {}
        for rendition_id, points in records.items():
            if not isinstance(points, list):
                raise self._snapshot_error("keyframes")
            if len(points) > self.keyframe_retention:
                raise self._snapshot_error("keyframes")
            if any(not _is_nonnegative_int(pts) for pts in points):
                raise self._snapshot_error("keyframes")
            if any(left >= right for left, right in zip(points, points[1:])):
                raise self._snapshot_error("keyframes")
            restored[rendition_id] = list(points)
        return restored

    def _restore_pending(self, pending: object,
                         renditions: dict[str, Rendition],
                         keyframes: dict[str, list[int]]) -> dict[str, int | str] | None:
        if pending is None:
            return None
        if not isinstance(pending, dict):
            raise self._snapshot_error("pending")
        if set(pending) != {"target", "at_pts", "switch_pts"}:
            raise self._snapshot_error("pending")

        target = pending["target"]
        at_pts = pending["at_pts"]
        switch_pts = pending["switch_pts"]
        if (not isinstance(target, str)
                or target not in renditions
                or not _is_nonnegative_int(at_pts)
                or not _is_nonnegative_int(switch_pts)
                or switch_pts > at_pts):
            raise self._snapshot_error("pending")
        return {
            "target": target,
            "at_pts": at_pts,
            "switch_pts": switch_pts,
        }

    def _restore_timeline(self, timeline: object) -> dict[str, float | None]:
        if not isinstance(timeline, dict) or set(timeline) != self._TIMELINE_KEYS:
            raise self._snapshot_error("timeline")

        offset = _finite_number(timeline["offset"])
        last_out = timeline["last_out"]
        last_duration = timeline["last_duration_ms"]
        if offset is None:
            raise self._snapshot_error("timeline")

        if last_out is None and last_duration is None:
            if offset != 0.0:
                raise self._snapshot_error("timeline")
            return self._empty_timeline()
        if last_out is None or last_duration is None:
            raise self._snapshot_error("timeline")

        validated_out = _finite_number(last_out)
        validated_duration = _positive_finite_number(last_duration)
        if validated_out is None or validated_duration is None:
            raise self._snapshot_error("timeline")
        return {
            "offset": float(offset),
            "last_out": float(validated_out),
            "last_duration_ms": float(validated_duration),
        }

    def _restore_last_raw(self, last_raw: object,
                          renditions: dict[str, Rendition]) -> dict[str, int]:
        if not isinstance(last_raw, dict):
            raise self._snapshot_error("last_raw")
        restored: dict[str, int] = {}
        for rendition_id, pts in last_raw.items():
            if (not isinstance(rendition_id, str)
                    or rendition_id not in renditions
                    or not _is_nonnegative_int(pts)):
                raise self._snapshot_error("last_raw")
            restored[rendition_id] = pts
        return restored

    def _restore_buffer(self, buffer_ms: object) -> float:
        buffer_level = _nonnegative_finite_number(buffer_ms)
        if buffer_level is None or buffer_level > self.MAX_BUFFER_MS:
            raise self._snapshot_error("buffer_ms")
        return buffer_level

    def _restore_counters(self, counters: object) -> dict[str, int]:
        if not isinstance(counters, dict) or set(counters) != set(self._COUNTER_KEYS):
            raise self._snapshot_error("counters")
        restored: dict[str, int] = {}
        for key in self._COUNTER_KEYS:
            value = counters[key]
            if not _is_nonnegative_int(value):
                raise self._snapshot_error("counters")
            restored[key] = value
        return restored

    def restore(self, state) -> None:
        """Replace the whole state from a snapshot, refusing malformed input."""
        with self._lock:
            if not isinstance(state, dict):
                raise self._snapshot_error()
            expected_fields = {
                "version", "renditions", "active", "pending", "keyframes",
                "buffer_ms", "timeline", "last_raw", "counters",
            }
            if set(state) != expected_fields:
                raise self._snapshot_error()
            if (not _is_int(state["version"])
                    or state["version"] != self.SNAPSHOT_VERSION):
                raise self._snapshot_error("version")

            try:
                snapshot = copy.deepcopy(state)
            except Exception as exc:
                raise self._snapshot_error(exc) from None
            renditions = self._restore_renditions(snapshot["renditions"])

            active = snapshot["active"]
            if active is not None and (not isinstance(active, str)
                                       or active not in renditions):
                raise self._snapshot_error("active")

            keyframes = self._restore_keyframes(snapshot["keyframes"], renditions)
            pending = self._restore_pending(snapshot["pending"], renditions, keyframes)
            timeline = self._restore_timeline(snapshot["timeline"])
            last_raw = self._restore_last_raw(snapshot["last_raw"], renditions)
            buffer_level = self._restore_buffer(snapshot["buffer_ms"])
            counters = self._restore_counters(snapshot["counters"])

            counters["restores"] += 1
            self._renditions = renditions
            self._active = active
            self._pending = pending
            self._keyframes = keyframes
            self._buffer_ms = buffer_level
            self._timeline = timeline
            self._last_raw = last_raw
            self._counters = counters
