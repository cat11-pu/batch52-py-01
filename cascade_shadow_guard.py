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
    _COUNTER_KEYS = ("splits_computed", "selections", "matrices",
                     "offsets", "seams", "restores")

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
        if not _is_real(near) or not _is_real(far) or near <= 0.0 or far <= near:
            raise CascadeError("CASCADE_RANGE_INVALID",
                               {"near": near, "far": far})
        count = self.cascade_count
        ratio = far / near
        span = far - near
        blend = self.split_lambda
        splits = []
        for i in range(1, count + 1):
            if i == count:
                splits.append(float(far))
                continue
            p = i / count
            log_term = near * (ratio ** p)
            uniform_term = near + span * p
            splits.append(blend * log_term + (1.0 - blend) * uniform_term)
        table = tuple(splits)
        with self._lock:
            self._near = float(near)
            self._far = float(far)
            self._splits = table
            self._counters["splits_computed"] += 1
        return table

    def cascade_range(self, cascade) -> tuple[float, float]:
        """Return the (start, end) depth range covered by one cascade."""
        with self._lock:
            self._ensure_configured()
            index = self._validate_cascade(cascade)
            start = self._near if index == 0 else self._splits[index - 1]
            return start, self._splits[index]

    def cascade_index(self, depth) -> int:
        """Return the cascade that owns one camera depth."""
        with self._lock:
            self._ensure_configured()
            if not _is_real(depth) or depth < 0.0:
                raise CascadeError("CASCADE_DEPTH_INVALID", {"depth": depth})
            index = 0
            last = self.cascade_count - 1
            for split in self._splits:
                if depth >= split:
                    index += 1
                else:
                    break
            return min(index, last)

    def select_cascade(self, camera_depth, *, screen_ratio=0.0) -> int:
        """Pick the cascade to sample; screen_ratio is recorded, never used for the pick."""
        if not _is_real(screen_ratio) or not (0.0 <= screen_ratio <= 1.0):
            raise CascadeError("CASCADE_RATIO_INVALID",
                               {"screen_ratio": screen_ratio})
        with self._lock:
            self._ensure_configured()
            if not _is_real(camera_depth) or camera_depth < 0.0:
                raise CascadeError("CASCADE_DEPTH_INVALID",
                                   {"depth": camera_depth})
            selected = self.cascade_count - 1
            for index, split in enumerate(self._splits):
                if camera_depth <= split:
                    selected = index
                    break
            self._counters["selections"] += 1
            return selected

    # -- blending -------------------------------------------------------

    def blend_weight(self, depth) -> float:
        """Return the weight of the near cascade inside an overlap band."""
        with self._lock:
            self._ensure_configured()
            if not _is_real(depth) or depth < 0.0:
                raise CascadeError("CASCADE_DEPTH_INVALID", {"depth": depth})
            last = self.cascade_count - 1
            for index in range(last):
                split = self._splits[index]
                band_width = self.blend_ratio * (split - self._near)
                band_start = split - band_width
                if band_start <= depth < split:
                    return (split - depth) / band_width
            return 1.0

    def correct_seam(self, near_cascade, far_cascade, depth_near, depth_far,
                     light_direction, *, weight=0.5) -> float:
        """Rebase both sampled depths onto one bias and blend them across the seam."""
        with self._lock:
            self._ensure_configured()
            near_index = self._validate_cascade(near_cascade)
            far_index = self._validate_cascade(far_cascade)
            if near_index >= far_index:
                raise CascadeError("CASCADE_INDEX_INVALID",
                                   {"near_cascade": near_cascade,
                                    "far_cascade": far_cascade})
            if not _is_real(weight) or not (0.0 <= weight <= 1.0):
                raise CascadeError("CASCADE_WEIGHT_INVALID", {"weight": weight})
            if (not _is_real(depth_near) or depth_near < 0.0
                    or not _is_real(depth_far) or depth_far < 0.0):
                raise CascadeError("CASCADE_DEPTH_INVALID",
                                   {"depth_near": depth_near,
                                    "depth_far": depth_far})
            direction = self._validate_direction(light_direction)
            near_bias = self._depth_offset(near_index, direction)
            far_bias = self._depth_offset(far_index, direction)
            rebased_near = depth_near - near_bias
            rebased_far = depth_far - far_bias
            corrected = weight * rebased_near + (1.0 - weight) * rebased_far
            self._counters["seams"] += 1
            return corrected

    # -- light frame ----------------------------------------------------

    def light_frame(self, cascade, light_direction) -> CascadeFrame:
        """Return the orthographic light frame of one cascade."""
        with self._lock:
            self._ensure_configured()
            index = self._validate_cascade(cascade)
            direction = self._validate_direction(light_direction)
            if abs(direction[2]) > 0.99:
                up = (0.0, 1.0, 0.0)
            else:
                up = (0.0, 0.0, 1.0)
            right = _normalize(_cross(direction, up))
            up = _orthogonalize(up, right)
            half_extent = self._span(index) / 2.0
            frame = CascadeFrame(
                cascade=index,
                direction=direction,
                right=right,
                up=up,
                half_extent=half_extent,
                texel=self._texel_world_size(index),
                near=0.0,
                far=2.0 * self.max_distance,
            )
            self._counters["matrices"] += 1
            return frame

    def texel_world_size(self, cascade) -> float:
        """Return the world size of one shadow-map texel for the cascade."""
        with self._lock:
            self._ensure_configured()
            index = self._validate_cascade(cascade)
            return self._texel_world_size(index)

    def depth_offset(self, cascade, light_direction) -> float:
        """Return the depth bias used when sampling the cascade."""
        with self._lock:
            self._ensure_configured()
            index = self._validate_cascade(cascade)
            direction = self._validate_direction(light_direction)
            offset = self._depth_offset(index, direction)
            self._counters["offsets"] += 1
            return offset

    # -- introspection ---------------------------------------------------

    def stats(self) -> dict:
        """Return the accumulated query counters."""
        with self._lock:
            return dict(self._counters)

    def snapshot(self) -> dict:
        """Return a detached snapshot of the split table and counters."""
        with self._lock:
            return {
                "version": self.SNAPSHOT_VERSION,
                "near": self._near,
                "far": self._far,
                "splits": list(self._splits),
                "counters": dict(self._counters),
            }

    def restore(self, state) -> None:
        """Replace the split table with a validated snapshot."""
        near, far, splits, counters = self._validate_snapshot(state)
        with self._lock:
            self._near = near
            self._far = far
            self._splits = splits
            self._counters = counters
            self._counters["restores"] += 1

    # -- internals -------------------------------------------------------

    def _ensure_configured(self) -> None:
        if not self._splits:
            raise CascadeError("CASCADE_NOT_CONFIGURED",
                               {"cascade_count": self.cascade_count})

    def _validate_cascade(self, cascade) -> int:
        if not _is_real(cascade) or isinstance(cascade, bool):
            raise CascadeError("CASCADE_INDEX_INVALID", {"cascade": cascade})
        index = int(cascade)
        if not 0 <= index < self.cascade_count:
            raise CascadeError("CASCADE_INDEX_INVALID", {"cascade": cascade})
        return index

    def _validate_direction(self, light_direction):
        if not isinstance(light_direction, (tuple, list)):
            raise CascadeError("CASCADE_LIGHT_INVALID",
                               {"direction": light_direction})
        if len(light_direction) != 3:
            raise CascadeError("CASCADE_LIGHT_INVALID",
                               {"direction": light_direction})
        if not all(_is_real(component) for component in light_direction):
            raise CascadeError("CASCADE_LIGHT_INVALID",
                               {"direction": light_direction})
        direction = tuple(float(component) for component in light_direction)
        norm = math.sqrt(sum(component * component for component in direction))
        if norm == 0.0:
            raise CascadeError("CASCADE_LIGHT_INVALID",
                               {"direction": light_direction})
        return tuple(component / norm for component in direction)

    def _span(self, cascade) -> float:
        start = self._near if cascade == 0 else self._splits[cascade - 1]
        return self._splits[cascade] - start

    def _texel_world_size(self, cascade) -> float:
        return 2.0 * self._span(cascade) / self.resolution

    def _depth_offset(self, cascade, direction) -> float:
        z_magnitude = abs(direction[2])
        if z_magnitude < 0.25:
            factor = min(8.0, 0.25 / z_magnitude) if z_magnitude > 0.0 else 8.0
            return self.depth_bias + self._texel_world_size(cascade) * factor
        return self.depth_bias

    def _validate_snapshot(self, state):
        invalid = CascadeError("SNAPSHOT_INVALID", {"state": state})
        if not isinstance(state, dict):
            raise invalid
        if set(state.keys()) != {"version", "near", "far", "splits", "counters"}:
            raise invalid
        if state["version"] != self.SNAPSHOT_VERSION:
            raise invalid
        near, far = state["near"], state["far"]
        if not _is_real(near) or not _is_real(far) or near <= 0.0 or far <= near:
            raise invalid
        raw_splits = state["splits"]
        if not isinstance(raw_splits, (tuple, list)) or len(raw_splits) != self.cascade_count:
            raise invalid
        if not all(_is_real(split) for split in raw_splits):
            raise invalid
        splits = tuple(float(split) for split in raw_splits)
        if any(previous >= current for previous, current in zip(splits, splits[1:])):
            raise invalid
        counters = state["counters"]
        if not isinstance(counters, dict) or set(counters.keys()) != set(self._COUNTER_KEYS):
            raise invalid
        if not all(_is_real(value) and value >= 0 for value in counters.values()):
            raise invalid
        restored_counters = {key: int(counters[key]) for key in self._COUNTER_KEYS}
        return float(near), float(far), splits, restored_counters


def _is_real(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _cross(left, right):
    return (
        left[1] * right[2] - left[2] * right[1],
        left[2] * right[0] - left[0] * right[2],
        left[0] * right[1] - left[1] * right[0],
    )


def _normalize(vector):
    norm = math.sqrt(sum(component * component for component in vector))
    return tuple(component / norm for component in vector)


def _orthogonalize(vector, unit_basis):
    projection = sum(component * basis for component, basis in zip(vector, unit_basis))
    orthogonal = tuple(component - projection * basis
                       for component, basis in zip(vector, unit_basis))
    return _normalize(orthogonal)
