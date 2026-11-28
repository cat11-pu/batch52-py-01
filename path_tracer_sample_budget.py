"""Path tracer sample budget: per-frame allocation, roulette and firefly clamp.

Every frame the sample budget is split over the pixels. Paths stop at the depth
limit, deeper bounces are killed by Russian roulette, the accumulated buffer is
weighted by the sample counts, and changing camera or scene invalidates it.
"""

from __future__ import annotations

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
        self._traced_samples = 0
        self._allocations = 0
        self._resets = 0
        self._lock = threading.RLock()

    def allocate(self, width: int, height: int, *, budget: int | None = None) -> Allocation:
        raise NotImplementedError

    def seed_for_pixel(self, x: int, y: int, frame: int) -> int:
        raise NotImplementedError

    def trace_path(self, *, depth: int = 8, survival: float = 0.25,
                   roll: float = 0.0, weight: float = 1.0) -> PathResult:
        raise NotImplementedError

    def accumulate(self, x: int, y: int, value: float, *, weight: int = 1) -> PixelState:
        raise NotImplementedError

    def pixel(self, x: int, y: int) -> PixelState:
        raise NotImplementedError

    def clamp_firefly(self, value: float) -> float:
        raise NotImplementedError

    def set_camera(self, camera_id: int) -> bool:
        raise NotImplementedError

    def set_scene(self, scene_version: int) -> bool:
        raise NotImplementedError

    def reset(self, reason: str = "") -> None:
        raise NotImplementedError

    def current_camera(self) -> int:
        raise NotImplementedError

    def current_scene(self) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
