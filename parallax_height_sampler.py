"""Parallax height sampling: capped marching, grazing fade, mip choice and cache.

The sampler walks along the view direction inside the height field. The step
count grows as the view gets more grazing but is hard capped, the effect fades
out near parallel view, offset UVs are wrapped or clamped, and results are
cached per texture version.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass


class ParallaxError(ValueError):
    """Raised when a sampling request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class SampleResult:
    u: float
    v: float
    hit: bool
    steps: int
    faded: float
    mip: int
    cached: bool


class ParallaxHeightSampler:
    """March a height field along the view direction and cache the result."""

    def __init__(self, *, base_steps: int = 8, max_steps: int = 32,
                 min_steps: int = 4, grazing_fade_deg: float = 12.0,
                 height_scale: float = 0.05,
                 height_range: tuple = (0.0, 1.0), mip_levels: int = 4,
                 wrap_mode: str = "wrap", cache_size: int = 64) -> None:
        self.base_steps = base_steps
        self.max_steps = max_steps
        self.min_steps = min_steps
        self.grazing_fade_deg = grazing_fade_deg
        self.height_scale = height_scale
        self.height_range = height_range
        self.mip_levels = mip_levels
        self.wrap_mode = wrap_mode
        self.cache_size = cache_size
        self._version = 0
        self._cache = {}
        self._cache_hits = 0
        self._cache_misses = 0
        self._samples = 0
        self._lock = threading.RLock()

    def step_count(self, cos_angle: float) -> int:
        raise NotImplementedError

    def fade_for_angle(self, cos_angle: float) -> float:
        raise NotImplementedError

    def sample(self, u: float, v: float, heights, width: int, height: int,
               view_dir: tuple = (0.0, 1.0), cos_angle: float = 1.0) -> SampleResult:
        raise NotImplementedError

    def wrap_uv(self, u: float, v: float) -> tuple:
        raise NotImplementedError

    def mip_for(self, screen_derivative: float, distance: float) -> int:
        raise NotImplementedError

    def set_height_range(self, low: float, high: float) -> None:
        raise NotImplementedError

    def set_wrap_mode(self, mode: str) -> None:
        raise NotImplementedError

    def invalidate_texture(self) -> int:
        raise NotImplementedError

    def texture_version(self) -> int:
        raise NotImplementedError

    def cache_key(self, u: float, v: float, mip: int) -> tuple:
        raise NotImplementedError

    def cache_entries(self) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
