"""Path tracer sample budget: per-frame allocation, roulette and firefly clamp.

Every frame the sample budget is split over the pixels. Paths stop at the depth
limit, deeper bounces are killed by Russian roulette, the accumulated buffer is
weighted by the sample counts, and changing camera or scene invalidates it.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass


class PathTracerError(ValueError):
    """Raised when a sampling request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Allocation:
    width: int
    height: int
    samples: int
    total: int
    budget: int
    clamped: str


@dataclass(frozen=True)
class PathResult:
    terminated: bool
    bounces: int
    weight: float
    roulette_at: object


@dataclass(frozen=True)
class PixelState:
    value: float
    samples: int


class PathTracerBudget:
    """Split the frame budget, trace paths and accumulate pixel radiance."""

    _MASK64 = (1 << 64) - 1

    def __init__(self, *, frame_budget: int = 1000000, min_spp: int = 1,
                 max_spp: int = 1024, max_depth: int = 8,
                 rr_start_depth: int = 3, firefly_threshold: float = 50.0,
                 camera_id: int = 0, scene_version: int = 0) -> None:
        self.frame_budget = frame_budget
        self.min_spp = min_spp
        self.max_spp = max_spp
        self.max_depth = max_depth
        self.rr_start_depth = rr_start_depth
        self.firefly_threshold = firefly_threshold
        self._camera_id = camera_id
        self._scene_version = scene_version
        self._buffer = {}
        self._buffer_samples = 0
        self._traced_samples = 0
        self._allocations = 0
        self._resets = 0
        self._last_reset_reason = None
        self._lock = threading.RLock()

    @staticmethod
    def _is_int(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    @staticmethod
    def _is_number(value: object) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    @classmethod
    def _mix64(cls, z: int) -> int:
        z = (z + 0x9E3779B97F4A7C15) & cls._MASK64
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & cls._MASK64
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & cls._MASK64
        return z ^ (z >> 31)

    def allocate(self, width: int, height: int, *, budget: int | None = None) -> Allocation:
        amount = self.frame_budget if budget is None else budget
        if (not self._is_int(width) or not self._is_int(height)
                or width <= 0 or height <= 0
                or not self._is_int(amount) or amount <= 0
                or not self._is_int(self.min_spp) or self.min_spp <= 0
                or not self._is_int(self.max_spp) or self.max_spp < self.min_spp):
            raise PathTracerError("PATH_INVALID_ALLOCATION",
                                  (width, height, budget))
        pixels = width * height
        raw = amount // pixels
        samples = min(max(raw, self.min_spp), self.max_spp)
        if raw < self.min_spp:
            clamped = "min"
        elif raw > self.max_spp:
            clamped = "max"
        else:
            clamped = "none"
        with self._lock:
            self._allocations += 1
        return Allocation(width=width, height=height, samples=samples,
                          total=samples * pixels, budget=amount, clamped=clamped)

    def seed_for_pixel(self, x: int, y: int, frame: int) -> int:
        if (not self._is_int(x) or not self._is_int(y)
                or not self._is_int(frame) or x < 0 or y < 0 or frame < 0):
            raise PathTracerError("PATH_INVALID_ARGUMENT", (x, y, frame))
        h = self._mix64(x & self._MASK64)
        h = self._mix64(h ^ (y & self._MASK64))
        h = self._mix64(h ^ (frame & self._MASK64))
        return h

    def trace_path(self, *, depth: int = 8, survival: float = 0.25,
                   roll: float = 0.0, weight: float = 1.0) -> PathResult:
        if (not self._is_int(depth) or depth < 1
                or not self._is_int(self.max_depth) or depth > self.max_depth
                or not self._is_int(self.rr_start_depth) or self.rr_start_depth < 0
                or not self._is_number(survival) or not math.isfinite(survival)
                or survival <= 0.0 or survival > 1.0
                or not self._is_number(roll) or not math.isfinite(roll)
                or roll < 0.0 or roll >= 1.0
                or not self._is_number(weight) or not math.isfinite(weight)
                or weight < 0.0):
            raise PathTracerError("PATH_INVALID_ARGUMENT",
                                  (depth, survival, roll, weight))
        with self._lock:
            self._traced_samples += 1
        if depth < self.rr_start_depth:
            return PathResult(terminated=False, bounces=depth,
                              weight=float(weight), roulette_at=None)
        terminated = roll >= survival
        compensated = float(weight) / float(survival)
        return PathResult(terminated=terminated, bounces=depth,
                          weight=compensated, roulette_at=depth)

    def accumulate(self, x: int, y: int, value: float, *, weight: int = 1) -> PixelState:
        if (not self._is_int(x) or not self._is_int(y) or x < 0 or y < 0
                or not self._is_number(value) or not math.isfinite(value)
                or value < 0.0
                or not self._is_int(weight) or weight < 1):
            raise PathTracerError("PATH_INVALID_ARGUMENT", (x, y, value, weight))
        with self._lock:
            old_value, old_samples = self._buffer.get((x, y), (0.0, 0))
            samples = old_samples + weight
            averaged = (old_value * old_samples + float(value) * weight) / samples
            self._buffer[(x, y)] = (averaged, samples)
            self._buffer_samples += weight
        return PixelState(value=self._clamp_readout(averaged), samples=samples)

    def pixel(self, x: int, y: int) -> PixelState:
        if not self._is_int(x) or not self._is_int(y) or x < 0 or y < 0:
            raise PathTracerError("PATH_INVALID_ARGUMENT", (x, y))
        with self._lock:
            value, samples = self._buffer.get((x, y), (0.0, 0))
        return PixelState(value=self._clamp_readout(value), samples=samples)

    def _clamp_readout(self, value: float) -> float:
        threshold = self.firefly_threshold
        if (not self._is_number(threshold) or not math.isfinite(threshold)
                or threshold <= 0.0):
            raise PathTracerError("PATH_INVALID_ARGUMENT", threshold)
        return min(value, float(threshold))

    def clamp_firefly(self, value: float) -> float:
        if not self._is_number(value) or not math.isfinite(value) or value < 0.0:
            raise PathTracerError("PATH_INVALID_ARGUMENT", value)
        return self._clamp_readout(float(value))

    def set_camera(self, camera_id: int) -> bool:
        if not self._is_int(camera_id):
            raise PathTracerError("PATH_INVALID_ARGUMENT", camera_id)
        with self._lock:
            if camera_id == self._camera_id:
                return False
            self._camera_id = camera_id
            self._reset_locked("camera_change")
            return True

    def set_scene(self, scene_version: int) -> bool:
        if not self._is_int(scene_version):
            raise PathTracerError("PATH_INVALID_ARGUMENT", scene_version)
        with self._lock:
            if scene_version == self._scene_version:
                return False
            self._scene_version = scene_version
            self._reset_locked("scene_change")
            return True

    def reset(self, reason: str = "") -> None:
        if not isinstance(reason, str) or not reason:
            raise PathTracerError("PATH_INVALID_ARGUMENT", reason)
        with self._lock:
            self._reset_locked(reason)

    def _reset_locked(self, reason: str) -> None:
        self._buffer = {}
        self._buffer_samples = 0
        self._resets += 1
        self._last_reset_reason = reason

    def current_camera(self) -> int:
        with self._lock:
            return self._camera_id

    def current_scene(self) -> int:
        with self._lock:
            return self._scene_version

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "camera_id": self._camera_id,
                "scene_version": self._scene_version,
                "buffer": [
                    {"x": x, "y": y, "value": value, "samples": samples}
                    for (x, y), (value, samples) in sorted(self._buffer.items())
                ],
                "stats": self._stats_locked(),
            }

    def _stats_locked(self) -> dict:
        return {
            "samples": self._buffer_samples,
            "allocations": self._allocations,
            "resets": self._resets,
            "traced": self._traced_samples,
        }

    def restore(self, state: dict) -> None:
        parsed = self._parse_snapshot(state)
        with self._lock:
            self._camera_id = parsed["camera_id"]
            self._scene_version = parsed["scene_version"]
            self._buffer = parsed["buffer"]
            self._buffer_samples = parsed["stats"]["samples"]
            self._allocations = parsed["stats"]["allocations"]
            self._resets = parsed["stats"]["resets"]
            self._traced_samples = parsed["stats"]["traced"]

    @classmethod
    def _parse_snapshot(cls, state: object) -> dict:
        invalid = PathTracerError("PATH_SNAPSHOT_INVALID")
        if not isinstance(state, dict):
            raise invalid
        try:
            camera_id = state["camera_id"]
            scene_version = state["scene_version"]
            entries = state["buffer"]
            stats = state["stats"]
        except KeyError:
            raise invalid from None
        if not cls._is_int(camera_id) or not cls._is_int(scene_version):
            raise invalid
        if not isinstance(entries, list) or not isinstance(stats, dict):
            raise invalid
        buffer = {}
        total = 0
        for entry in entries:
            if not isinstance(entry, dict):
                raise invalid
            try:
                x, y = entry["x"], entry["y"]
                value, samples = entry["value"], entry["samples"]
            except KeyError:
                raise invalid from None
            if (not cls._is_int(x) or not cls._is_int(y) or x < 0 or y < 0
                    or not cls._is_number(value) or not math.isfinite(value)
                    or value < 0.0
                    or not cls._is_int(samples) or samples < 1):
                raise invalid
            buffer[(x, y)] = (float(value), samples)
            total += samples
        try:
            parsed_stats = {
                "samples": stats["samples"],
                "allocations": stats["allocations"],
                "resets": stats["resets"],
                "traced": stats["traced"],
            }
        except KeyError:
            raise invalid from None
        for key, item in parsed_stats.items():
            if not cls._is_int(item) or item < 0:
                raise invalid
        if parsed_stats["samples"] != total:
            raise invalid
        return {"camera_id": camera_id, "scene_version": scene_version,
                "buffer": buffer, "stats": parsed_stats}

    def stats(self) -> dict:
        with self._lock:
            return self._stats_locked()
