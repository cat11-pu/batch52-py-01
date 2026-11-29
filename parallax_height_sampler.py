"""Parallax height sampling: capped marching, grazing fade, mip choice and cache.

The sampler walks along the view direction inside the height field. The step
count grows as the view gets more grazing but is hard capped, the effect fades
out near parallel view, offset UVs are wrapped or clamped, and results are
cached per texture version.
"""

from __future__ import annotations

import math
import threading
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass


_WRAP_MODES = ("wrap", "clamp")
_REFINE_ITERATIONS = 4
_CEIL_EPSILON = 1e-12


class ParallaxError(ValueError):
    """Raised when a sampling request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_real(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_finite(value: object) -> bool:
    if not _is_real(value):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, ValueError):
        return False


def _smoothstep(value: float) -> float:
    value = min(1.0, max(0.0, value))
    return value * value * (3.0 - 2.0 * value)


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
        self._validate_step_config(base_steps, max_steps, min_steps)
        self._validate_fade_config(grazing_fade_deg)
        if not _is_finite(height_scale) or float(height_scale) <= 0.0:
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "height_scale")
        low, high = self._validated_height_range(height_range)
        if not _is_int(mip_levels) or mip_levels <= 0:
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "mip_levels")
        if wrap_mode not in _WRAP_MODES:
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "wrap_mode")
        if not _is_int(cache_size) or cache_size < 0:
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "cache_size")

        self.base_steps = base_steps
        self.max_steps = max_steps
        self.min_steps = min_steps
        self.grazing_fade_deg = float(grazing_fade_deg)
        self.height_scale = float(height_scale)
        self.height_range = (low, high)
        self.mip_levels = mip_levels
        self.wrap_mode = wrap_mode
        self.cache_size = cache_size
        self._version = 0
        self._cache: OrderedDict = OrderedDict()
        self._cache_hits = 0
        self._cache_misses = 0
        self._samples = 0
        self._lock = threading.RLock()

    def step_count(self, cos_angle: float) -> int:
        self._validate_step_config(
            self.base_steps, self.max_steps, self.min_steps)
        cosine = self._validated_cosine(cos_angle)
        if cosine <= 0.0:
            return self.max_steps
        try:
            desired = math.ceil(self.base_steps / cosine - _CEIL_EPSILON)
        except OverflowError:
            return self.max_steps
        return max(self.min_steps, min(self.max_steps, desired))

    def fade_for_angle(self, cos_angle: float) -> float:
        self._validate_fade_config(self.grazing_fade_deg)
        cosine = self._validated_cosine(cos_angle)
        threshold = math.sin(math.radians(self.grazing_fade_deg))
        if cosine <= 0.0:
            return 0.0
        return _smoothstep(cosine / threshold)

    def sample(self, u: float, v: float, heights, width: int, height: int,
               view_dir: tuple = (0.0, 1.0), cos_angle: float = 1.0) -> SampleResult:
        with self._lock:
            self._validate_live_config()
            if not _is_finite(u) or not _is_finite(v):
                raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "coordinates")
            self._validate_texture(heights, width, height)
            direction = self._validated_view_dir(view_dir)
            cosine = self._validated_cosine(cos_angle)

            u = float(u)
            v = float(v)
            steps_total = self.step_count(cosine)
            faded = self.fade_for_angle(cosine)
            mip = self.mip_for(1.0, 1.0)

            if faded <= 0.0:
                self._samples += 1
                self._cache_misses += 1
                result_u, result_v = self.wrap_uv(u, v)
                return SampleResult(result_u, result_v, False, 0, 0.0,
                                    mip, False)

            key = (self._version, u, v, mip)
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                self._cache_hits += 1
                self._samples += 1
                return SampleResult(cached.u, cached.v, cached.hit,
                                    cached.steps, cached.faded, cached.mip,
                                    True)

            result = self._march(
                u, v, heights, width, height, direction, cosine, faded, mip)
            self._cache_misses += 1
            self._samples += 1
            if self.cache_size > 0:
                self._cache[key] = result
                while len(self._cache) > self.cache_size:
                    self._cache.popitem(last=False)
            return result

    def wrap_uv(self, u: float, v: float) -> tuple:
        mode = self.wrap_mode
        if mode not in _WRAP_MODES:
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "wrap_mode")
        if not _is_finite(u) or not _is_finite(v):
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "coordinates")
        u = float(u)
        v = float(v)
        if mode == "clamp":
            return (min(1.0, max(0.0, u)), min(1.0, max(0.0, v)))
        return (u - math.floor(u), v - math.floor(v))

    def mip_for(self, screen_derivative: float, distance: float) -> int:
        if not _is_int(self.mip_levels) or self.mip_levels <= 0:
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "mip_levels")
        if not _is_finite(screen_derivative) or float(screen_derivative) < 0.0:
            raise ParallaxError(
                "PARALLAX_INVALID_ARGUMENT", "screen_derivative")
        if not _is_finite(distance) or float(distance) < 0.0:
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "distance")

        derivative = float(screen_derivative)
        view_distance = float(distance)
        derivative_level = 0
        distance_level = 0
        if derivative > 0.0:
            derivative_level = math.floor(math.log2(derivative)) + 1
        if view_distance > 0.0:
            distance_level = math.floor(math.log10(view_distance))
        level = max(0, derivative_level, distance_level)
        return min(self.mip_levels - 1, int(level))

    def set_height_range(self, low: float, high: float) -> None:
        validated = self._validated_height_range((low, high))
        with self._lock:
            self.height_range = validated
            self._cache.clear()

    def set_wrap_mode(self, mode: str) -> None:
        if mode not in _WRAP_MODES:
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "wrap_mode")
        with self._lock:
            self.wrap_mode = mode
            self._cache.clear()

    def invalidate_texture(self) -> int:
        with self._lock:
            self._version += 1
            self._cache.clear()
            return self._version

    def texture_version(self) -> int:
        with self._lock:
            return self._version

    def cache_key(self, u: float, v: float, mip: int) -> tuple:
        if not _is_finite(u) or not _is_finite(v):
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "coordinates")
        if not _is_int(mip) or mip < 0 or mip >= self.mip_levels:
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "mip")
        with self._lock:
            return (self._version, float(u), float(v), mip)

    def cache_entries(self) -> int:
        with self._lock:
            return len(self._cache)

    def snapshot(self) -> dict:
        with self._lock:
            cache_state = [
                {
                    "key": list(key),
                    "result": {
                        "u": result.u,
                        "v": result.v,
                        "hit": result.hit,
                        "steps": result.steps,
                        "faded": result.faded,
                        "mip": result.mip,
                        "cached": result.cached,
                    },
                }
                for key, result in self._cache.items()
            ]
            return {
                "version": self._version,
                "wrap_mode": self.wrap_mode,
                "height_range": [self.height_range[0], self.height_range[1]],
                "stats": self.stats(),
                "cache": cache_state,
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            candidate = self._validated_snapshot(state)
            self._version = candidate["version"]
            self.wrap_mode = candidate["wrap_mode"]
            self.height_range = candidate["height_range"]
            self._cache = candidate["cache"]
            self._cache_hits = candidate["cache_hits"]
            self._cache_misses = candidate["cache_misses"]
            self._samples = candidate["samples"]

    def stats(self) -> dict:
        with self._lock:
            return {
                "version": self._version,
                "cache_hits": self._cache_hits,
                "cache_misses": self._cache_misses,
                "samples": self._samples,
            }

    def _march(self, u: float, v: float, heights, width: int, height: int,
               direction: tuple, cosine: float, faded: float,
               mip: int) -> SampleResult:
        low, high = self.height_range
        span = high - low
        steps_total = self.step_count(cosine)
        dir_u, dir_v = direction
        theoretical_steps = self._uncapped_step_count(cosine)
        needs_refinement = theoretical_steps > steps_total

        def height_at(ratio: float) -> float:
            sample_u, sample_v = self.wrap_uv(
                u + dir_u * self.height_scale * ratio,
                v + dir_v * self.height_scale * ratio)
            column = min(width - 1, max(0, int(sample_u * width)))
            row = min(height - 1, max(0, int(sample_v * height)))
            texel = heights[row * width + column]
            if not _is_finite(texel):
                raise ParallaxError(
                    "PARALLAX_INVALID_ARGUMENT", "texture_value")
            normalized = min(1.0, max(0.0, float(texel)))
            return low + span * normalized

        def ray_height(ratio: float) -> float:
            return high - span * ratio

        for step in range(1, steps_total + 1):
            ratio = step / steps_total
            if height_at(ratio) > ray_height(ratio):
                hit_ratio = ratio
                if needs_refinement:
                    lower = (step - 1) / steps_total
                    upper = ratio
                    for _ in range(_REFINE_ITERATIONS):
                        middle = (lower + upper) * 0.5
                        if height_at(middle) > ray_height(middle):
                            upper = middle
                        else:
                            lower = middle
                    hit_ratio = upper
                offset = self.height_scale * hit_ratio * faded
                result_u, result_v = self.wrap_uv(
                    u + dir_u * offset, v + dir_v * offset)
                return SampleResult(result_u, result_v, True, step, faded,
                                    mip, False)

        result_u, result_v = self.wrap_uv(u, v)
        return SampleResult(result_u, result_v, False, steps_total, faded,
                            mip, False)

    def _uncapped_step_count(self, cosine: float) -> int:
        if cosine <= 0.0:
            return self.max_steps * 2
        try:
            desired = math.ceil(self.base_steps / cosine - _CEIL_EPSILON)
        except OverflowError:
            return self.max_steps * 2
        return max(self.min_steps, desired)

    @staticmethod
    def _validate_step_config(base_steps, max_steps, min_steps) -> None:
        if not _is_int(base_steps) or not _is_int(max_steps) or not (
                _is_int(min_steps)):
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "steps")
        if base_steps < 1 or min_steps < 1 or max_steps < min_steps:
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "steps")

    @staticmethod
    def _validate_fade_config(grazing_fade_deg) -> None:
        if not _is_finite(grazing_fade_deg) or not (
                0.0 < float(grazing_fade_deg) <= 90.0):
            raise ParallaxError(
                "PARALLAX_INVALID_ARGUMENT", "grazing_fade_deg")

    @staticmethod
    def _validated_height_range(height_range) -> tuple:
        if not isinstance(height_range, (tuple, list)) or (
                len(height_range) != 2):
            raise ParallaxError("PARALLAX_INVALID_RANGE", "height_range")
        low, high = height_range
        if not _is_finite(low) or not _is_finite(high):
            raise ParallaxError("PARALLAX_INVALID_RANGE", "height_range")
        low = float(low)
        high = float(high)
        if not (0.0 <= low < high <= 1.0):
            raise ParallaxError("PARALLAX_INVALID_RANGE", "height_range")
        return (low, high)

    @staticmethod
    def _validated_cosine(cos_angle) -> float:
        if not _is_finite(cos_angle):
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "cos_angle")
        cosine = float(cos_angle)
        if not (0.0 <= cosine <= 1.0):
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "cos_angle")
        return cosine

    @staticmethod
    def _validated_view_dir(view_dir) -> tuple:
        try:
            dir_u, dir_v = view_dir
        except (TypeError, ValueError):
            raise ParallaxError(
                "PARALLAX_INVALID_ARGUMENT", "view_dir") from None
        if not _is_finite(dir_u) or not _is_finite(dir_v):
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "view_dir")
        dir_u = float(dir_u)
        dir_v = float(dir_v)
        length = math.hypot(dir_u, dir_v)
        if length <= 0.0:
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "view_dir")
        return (dir_u / length, dir_v / length)

    def _validate_live_config(self) -> None:
        self._validate_step_config(
            self.base_steps, self.max_steps, self.min_steps)
        self._validate_fade_config(self.grazing_fade_deg)
        if not _is_finite(self.height_scale) or self.height_scale <= 0.0:
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "height_scale")
        self._validated_height_range(self.height_range)
        if not _is_int(self.mip_levels) or self.mip_levels <= 0:
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "mip_levels")
        if self.wrap_mode not in _WRAP_MODES:
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "wrap_mode")
        if not _is_int(self.cache_size) or self.cache_size < 0:
            raise ParallaxError("PARALLAX_INVALID_ARGUMENT", "cache_size")

    @staticmethod
    def _validate_texture(heights, width: int, height: int) -> None:
        if not _is_int(width) or not _is_int(height):
            raise ParallaxError(
                "PARALLAX_INVALID_ARGUMENT", "dimensions")
        if width <= 0 or height <= 0:
            raise ParallaxError(
                "PARALLAX_INVALID_ARGUMENT", "dimensions")
        try:
            actual_length = len(heights)
        except TypeError:
            raise ParallaxError(
                "PARALLAX_TEXTURE_MISMATCH", "heights") from None
        if actual_length != width * height:
            raise ParallaxError("PARALLAX_TEXTURE_MISMATCH", "heights")

    def _validated_snapshot(self, state: object) -> dict:
        try:
            if not isinstance(state, Mapping):
                raise ValueError
            version = state["version"]
            wrap_mode = state["wrap_mode"]
            height_range = state["height_range"]
            stats = state["stats"]
            if not _is_int(version) or version < 0 or version < self._version:
                raise ValueError
            if wrap_mode not in _WRAP_MODES:
                raise ValueError
            low, high = self._validated_height_range(height_range)
            if not isinstance(stats, Mapping):
                raise ValueError
            stat_version = stats["version"]
            cache_hits = stats["cache_hits"]
            cache_misses = stats["cache_misses"]
            samples = stats["samples"]
            values = (stat_version, cache_hits, cache_misses, samples)
            if not all(_is_int(value) and value >= 0 for value in values):
                raise ValueError
            if stat_version != version:
                raise ValueError
            if cache_hits + cache_misses != samples:
                raise ValueError

            cache_state = state.get("cache", [])
            if not isinstance(cache_state, (list, tuple)):
                raise ValueError
            cache = OrderedDict()
            for entry in cache_state:
                if not isinstance(entry, Mapping):
                    raise ValueError
                raw_key = entry["key"]
                raw_result = entry["result"]
                if not isinstance(raw_key, (tuple, list)) or (
                        len(raw_key) != 4):
                    raise ValueError
                key_version, key_u, key_v, key_mip = raw_key
                if not _is_int(key_version) or key_version != version:
                    raise ValueError
                if not _is_finite(key_u) or not _is_finite(key_v):
                    raise ValueError
                if not _is_int(key_mip) or not (
                        0 <= key_mip < self.mip_levels):
                    raise ValueError
                key = (key_version, float(key_u), float(key_v), key_mip)
                if key in cache:
                    raise ValueError
                result = self._validated_snapshot_result(raw_result)
                if result.mip != key_mip:
                    raise ValueError
                cache[key] = result
            while len(cache) > self.cache_size:
                cache.popitem(last=False)
            return {
                "version": version,
                "wrap_mode": wrap_mode,
                "height_range": (low, high),
                "cache_hits": cache_hits,
                "cache_misses": cache_misses,
                "samples": samples,
                "cache": cache,
            }
        except (KeyError, TypeError, ValueError, OverflowError, ParallaxError):
            raise ParallaxError("PARALLAX_SNAPSHOT_INVALID") from None

    def _validated_snapshot_result(self, raw_result) -> SampleResult:
        if not isinstance(raw_result, Mapping):
            raise ValueError
        result_u = raw_result["u"]
        result_v = raw_result["v"]
        hit = raw_result["hit"]
        steps = raw_result["steps"]
        faded = raw_result["faded"]
        mip = raw_result["mip"]
        cached = raw_result["cached"]
        if not _is_finite(result_u) or not _is_finite(result_v):
            raise ValueError
        if not isinstance(hit, bool) or not isinstance(cached, bool):
            raise ValueError
        if not _is_int(steps) or not (0 <= steps <= self.max_steps):
            raise ValueError
        if not _is_finite(faded) or not (0.0 <= float(faded) <= 1.0):
            raise ValueError
        if not _is_int(mip) or not (0 <= mip < self.mip_levels):
            raise ValueError
        if not 0.0 <= float(result_u) <= 1.0 or not (
                0.0 <= float(result_v) <= 1.0):
            raise ValueError
        return SampleResult(
            u=float(result_u),
            v=float(result_v),
            hit=hit,
            steps=steps,
            faded=float(faded),
            mip=mip,
            cached=cached,
        )
