"""Cascade shadow guard: cascade splits, light basis, depth offsets and seam correction."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass


class CascadeError(ValueError):
    """Raised when a cascade shadow query is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class CascadeFrame:
    """Orthographic light frame of one cascade."""

    cascade: int
    direction: tuple[float, float, float]
    right: tuple[float, float, float]
    up: tuple[float, float, float]
    half_extent: float
    texel: float
    near: float
    far: float


class CascadeShadowGuard:
    """Computes cascade splits, light frames, depth offsets and seam corrections."""

    SNAPSHOT_VERSION = 1

    def __init__(self, *, cascade_count: int = 4, split_lambda: float = 0.75,
                 max_distance: float = 120.0, resolution: int = 1024,
                 depth_bias: float = 0.002, blend_ratio: float = 0.12) -> None:
        self.cascade_count = cascade_count
        self.split_lambda = split_lambda
        self.max_distance = max_distance
        self.resolution = resolution
        self.depth_bias = depth_bias
        self.blend_ratio = blend_ratio
        self._near = None
        self._far = None
        self._splits: tuple[float, ...] = ()
        self._counters = {"splits_computed": 0, "selections": 0, "matrices": 0,
                          "offsets": 0, "seams": 0, "restores": 0}
        self._lock = threading.RLock()

    # -- splits ---------------------------------------------------------

    def compute_splits(self, near, far) -> tuple[float, ...]:
        """Return the cascade split distances, the last one pinned to far."""
        raise NotImplementedError

    def cascade_range(self, cascade) -> tuple[float, float]:
        """Return the (start, end) depth range covered by one cascade."""
        raise NotImplementedError

    def cascade_index(self, depth) -> int:
        """Return the cascade that owns one camera depth."""
        raise NotImplementedError

    def select_cascade(self, camera_depth, *, screen_ratio=0.0) -> int:
        """Pick the cascade to sample; screen_ratio is recorded, never used for the pick."""
        raise NotImplementedError

    # -- blending -------------------------------------------------------

    def blend_weight(self, depth) -> float:
        """Return the weight of the near cascade inside an overlap band."""
        raise NotImplementedError

    def correct_seam(self, near_cascade, far_cascade, depth_near, depth_far,
                     light_direction, *, weight=0.5) -> float:
        """Rebase both sampled depths onto one bias and blend them across the seam."""
        raise NotImplementedError

    # -- light frame ----------------------------------------------------

    def light_frame(self, cascade, light_direction) -> CascadeFrame:
        """Return the orthographic light frame of one cascade."""
        raise NotImplementedError

    def texel_world_size(self, cascade) -> float:
        """Return the world size of one shadow-map texel for the cascade."""
        raise NotImplementedError

    def depth_offset(self, cascade, light_direction) -> float:
        """Return the depth bias used when sampling the cascade."""
        raise NotImplementedError

    # -- introspection ---------------------------------------------------

    def stats(self) -> dict:
        """Return the accumulated query counters."""
        raise NotImplementedError

    def snapshot(self) -> dict:
        """Return a detached snapshot of the split table and counters."""
        raise NotImplementedError

    def restore(self, state) -> None:
        """Replace the split table with a validated snapshot."""
        raise NotImplementedError
