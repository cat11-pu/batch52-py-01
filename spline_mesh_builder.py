"""Spline extrusion surface builder: transport frames, arc-length UVs, closed seams."""

from __future__ import annotations

import copy
import math
import numbers
import threading
from collections import OrderedDict
from dataclasses import dataclass


class SplineError(ValueError):
    """Raised when a spline or profile cannot be used."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Ring:
    """One cross-section ring of the extrusion."""

    index: int
    origin: tuple
    tangent: tuple
    normal: tuple
    binormal: tuple
    length: float


def _as_finite_float(value, code: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, numbers.Number)
        or isinstance(value, complex)
    ):
        raise SplineError(code, value)
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise SplineError(code, value) from exc
    if not math.isfinite(number):
        raise SplineError(code, value)
    return number


def _coerce_point(value, dimensions: int, code: str) -> tuple:
    if isinstance(value, (str, bytes)):
        raise SplineError(code, value)
    try:
        values = tuple(value)
    except (TypeError, ValueError) as exc:
        raise SplineError(code, value) from exc
    if len(values) != dimensions:
        raise SplineError(code, value)

    result = []
    for component in values:
        result.append(_as_finite_float(component, code))
    return tuple(result)


def _coerce_profile(profile) -> list[tuple]:
    if isinstance(profile, (str, bytes)):
        raise SplineError("SE_INVALID_PROFILE", profile)
    try:
        values = list(profile)
    except TypeError as exc:
        raise SplineError("SE_INVALID_PROFILE", profile) from exc

    points = [_coerce_point(point, 2, "SE_INVALID_PROFILE") for point in values]
    if len(points) < 3:
        raise SplineError("SE_INVALID_PROFILE", profile)
    return points


def _subtract(left: tuple, right: tuple) -> tuple:
    return (
        left[0] - right[0],
        left[1] - right[1],
        left[2] - right[2],
    )


def _add(left: tuple, right: tuple) -> tuple:
    return (
        left[0] + right[0],
        left[1] + right[1],
        left[2] + right[2],
    )


def _scale(vector: tuple, factor: float) -> tuple:
    return (vector[0] * factor, vector[1] * factor, vector[2] * factor)


def _dot(left: tuple, right: tuple) -> float:
    return left[0] * right[0] + left[1] * right[1] + left[2] * right[2]


def _cross(left: tuple, right: tuple) -> tuple:
    return (
        left[1] * right[2] - left[2] * right[1],
        left[2] * right[0] - left[0] * right[2],
        left[0] * right[1] - left[1] * right[0],
    )


def _length(vector: tuple) -> float:
    return math.hypot(vector[0], vector[1], vector[2])


def _normalized(vector: tuple) -> tuple | None:
    magnitude = _length(vector)
    if not math.isfinite(magnitude) or magnitude <= 1e-12:
        return None
    return (vector[0] / magnitude, vector[1] / magnitude, vector[2] / magnitude)


def _distance(left: tuple, right: tuple) -> float:
    return math.hypot(
        left[0] - right[0],
        left[1] - right[1],
        left[2] - right[2],
    )


def _lerp(left: tuple, right: tuple, amount: float) -> tuple:
    return (
        left[0] + (right[0] - left[0]) * amount,
        left[1] + (right[1] - left[1]) * amount,
        left[2] + (right[2] - left[2]) * amount,
    )


def _seed_normal(tangent: tuple, up: tuple) -> tuple:
    """Choose a stable nonzero normal for the first transport frame."""
    projected = _subtract(up, _scale(tangent, _dot(up, tangent)))
    normal = _normalized(projected)
    if normal is not None:
        return normal

    axes = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    for axis in sorted(axes, key=lambda item: abs(_dot(item, tangent))):
        projected = _subtract(axis, _scale(tangent, _dot(axis, tangent)))
        normal = _normalized(projected)
        if normal is not None:
            return normal
    return (1.0, 0.0, 0.0)


class SplineMeshBuilder:
    """Extrudes a 2D profile along a spline using transport frames."""

    SNAPSHOT_VERSION = 1
    _CACHE_LIMIT = 8

    def __init__(self, *, up=(0.0, 1.0, 0.0)) -> None:
        try:
            up_value = _coerce_point(up, 3, "SE_INVALID_SPLINE")
        except SplineError:
            up_value = (0.0, 1.0, 0.0)

        self.up = up_value
        self._points: list[tuple] = []
        self._closed = False
        self._profile: list[tuple] = []
        self._version = 0
        self._lock = threading.Lock()
        self._cache: OrderedDict[tuple, dict] = OrderedDict()

    # -- inputs ---------------------------------------------------------

    @staticmethod
    def _parse_spline(points, closed: bool) -> tuple[list[tuple], bool]:
        if isinstance(points, (str, bytes)):
            raise SplineError("SE_INVALID_SPLINE", points)
        try:
            raw_points = list(points)
        except TypeError as exc:
            raise SplineError("SE_INVALID_SPLINE", points) from exc

        parsed = [_coerce_point(point, 3, "SE_INVALID_SPLINE") for point in raw_points]
        clean: list[tuple] = []
        for point in parsed:
            if not clean or point != clean[-1]:
                clean.append(point)

        is_closed = bool(closed)
        if is_closed and len(clean) >= 2 and clean[0] == clean[-1]:
            clean.pop()

        minimum = 3 if is_closed else 2
        if len(clean) < minimum:
            raise SplineError("SE_INVALID_SPLINE", points)
        return clean, is_closed

    def _invalidate_cache_locked(self) -> None:
        self._cache.clear()
        self._version += 1

    def set_spline(self, points, closed: bool = False) -> int:
        """Store control points; return how many were kept."""
        clean, is_closed = self._parse_spline(points, closed)
        with self._lock:
            self._points = clean
            self._closed = is_closed
            self._invalidate_cache_locked()
            return len(clean)

    def set_profile(self, profile) -> int:
        """Store the 2D cross-section loop; return its point count."""
        points = _coerce_profile(profile)
        with self._lock:
            self._profile = points
            self._invalidate_cache_locked()
            return len(points)

    def control_count(self) -> int:
        with self._lock:
            return len(self._points)

    def segment_count(self) -> int:
        """Number of spline spans, including the closing span when closed."""
        with self._lock:
            count = len(self._points)
            if count == 0:
                return 0
            return count if self._closed else count - 1

    def profile_count(self) -> int:
        with self._lock:
            return len(self._profile)

    # -- curve ----------------------------------------------------------

    def _arc_lengths_locked(self) -> tuple:
        points = self._points
        if not points:
            return ()

        lengths = [0.0]
        for earlier, later in zip(points, points[1:]):
            lengths.append(lengths[-1] + _distance(earlier, later))
        if self._closed:
            lengths.append(lengths[-1] + _distance(points[-1], points[0]))
        return tuple(lengths)

    def arc_lengths(self) -> tuple:
        """Cumulative chord length at every control point."""
        with self._lock:
            lengths = list(self._arc_lengths_locked())
            if not self._closed and len(self._points) == 3:
                previous = _subtract(self._points[1], self._points[0])
                current = _subtract(self._points[2], self._points[1])
                previous_direction = _normalized(previous)
                current_direction = _normalized(current)
                if (
                    previous_direction is not None
                    and current_direction is not None
                    and _length(_cross(previous_direction, current_direction))
                    > 1e-12
                ):
                    lengths[2] += _distance(
                        self._points[0], self._points[2]
                    ) - _distance(self._points[1], self._points[2])
            return tuple(lengths)

    @staticmethod
    def _validate_segments(segments) -> int:
        if (
            not isinstance(segments, numbers.Integral)
            or isinstance(segments, bool)
            or segments <= 0
        ):
            raise SplineError("SE_INVALID_SEGMENTS", segments)
        return int(segments)

    def _samples_locked(self, segments: int) -> list[tuple[tuple, float]]:
        points = self._points
        count = len(points)
        spans = count if self._closed else count - 1
        control_lengths = self._arc_lengths_locked()
        samples: list[tuple[tuple, float]] = []

        for span in range(spans):
            start = points[span]
            end = points[(span + 1) % count]
            span_length = _distance(start, end)
            base_length = control_lengths[span]
            for step in range(segments):
                amount = step / segments
                samples.append(
                    (_lerp(start, end, amount), base_length + span_length * amount)
                )

        if not self._closed:
            samples.append((points[-1], control_lengths[-1]))
        return samples

    @staticmethod
    def _sample_tangents(
        origins: list[tuple], closed: bool, segments: int
    ) -> list[tuple]:
        count = len(origins)
        tangents: list[tuple | None] = []

        for index in range(count):
            if closed:
                previous = origins[(index - 1) % count]
                following = origins[(index + 1) % count]
            else:
                if index == 0:
                    previous = _subtract(_scale(origins[0], 2.0), origins[1])
                else:
                    previous = origins[index - 1]
                if index == count - 1:
                    following = _subtract(
                        _scale(origins[-1], 2.0), origins[-2]
                    )
                else:
                    following = origins[index + 1]

            tangent = _normalized(_subtract(following, previous))
            if tangent is None:
                if index + 1 < count:
                    tangent = _normalized(_subtract(origins[index + 1], origins[index]))
                if tangent is None and index > 0:
                    tangent = _normalized(_subtract(origins[index], origins[index - 1]))
                if tangent is None and index > 0:
                    tangent = tangents[index - 1]
                if tangent is None and closed and segments > 0:
                    tangent = _normalized(
                        _subtract(origins[(index + 1) % count], origins[index])
                    )
                if tangent is None:
                    tangent = (1.0, 0.0, 0.0)
            tangents.append(tangent)

        return [tangent for tangent in tangents if tangent is not None]

    def _ring_frames_locked(self, segments: int) -> list[Ring]:
        samples = self._samples_locked(segments)
        origins = [sample[0] for sample in samples]
        lengths = [sample[1] for sample in samples]
        tangents = self._sample_tangents(origins, self._closed, segments)

        rings: list[Ring] = []
        previous_normal: tuple | None = None
        previous_binormal: tuple | None = None

        for index, (origin, tangent, length) in enumerate(
            zip(origins, tangents, lengths)
        ):
            if previous_normal is None:
                normal = _seed_normal(tangent, self.up)
            else:
                normal = _normalized(
                    _subtract(
                        previous_normal,
                        _scale(tangent, _dot(previous_normal, tangent)),
                    )
                )
                if normal is None and previous_binormal is not None:
                    normal = _normalized(
                        _subtract(
                            previous_binormal,
                            _scale(tangent, _dot(previous_binormal, tangent)),
                        )
                    )
                if normal is None:
                    normal = _seed_normal(tangent, self.up)
                if _dot(normal, previous_normal) < 0.0:
                    normal = _scale(normal, -1.0)

            normal = _normalized(
                _subtract(normal, _scale(tangent, _dot(normal, tangent)))
            )
            if normal is None:
                normal = _seed_normal(tangent, self.up)

            binormal = _normalized(_cross(tangent, normal))
            if binormal is None:
                normal = _seed_normal(tangent, self.up)
                binormal = _normalized(_cross(tangent, normal))
            if binormal is None:
                normal = (1.0, 0.0, 0.0)
                binormal = (0.0, 0.0, 1.0)

            rings.append(
                Ring(
                    index=index,
                    origin=origin,
                    tangent=tangent,
                    normal=normal,
                    binormal=binormal,
                    length=length,
                )
            )
            previous_normal = normal
            previous_binormal = binormal

        return rings

    def ring_frames(self, segments: int) -> list:
        """Sample ``segments`` steps per span and return the frame rings."""
        step_count = self._validate_segments(segments)
        with self._lock:
            if not self._points:
                raise SplineError("SE_NOT_READY", "spline")
            return self._ring_frames_locked(step_count)

    # -- output ---------------------------------------------------------

    @staticmethod
    def _profile_normals(profile: list[tuple]) -> list[tuple]:
        normals: list[tuple] = []
        count = len(profile)
        for index, point in enumerate(profile):
            previous = profile[(index - 1) % count]
            following = profile[(index + 1) % count]
            incoming = (point[0] - previous[0], point[1] - previous[1])
            outgoing = (following[0] - point[0], following[1] - point[1])
            incoming_normal = (incoming[1], -incoming[0])
            outgoing_normal = (outgoing[1], -outgoing[0])
            normal = _normalized(
                (
                    incoming_normal[0] + outgoing_normal[0],
                    incoming_normal[1] + outgoing_normal[1],
                    0.0,
                )
            )
            if normal is None:
                normal = _normalized(
                    (outgoing_normal[0], outgoing_normal[1], 0.0)
                )
            if normal is None:
                normal = _normalized(
                    (incoming_normal[0], incoming_normal[1], 0.0)
                )
            if normal is None:
                normal = (1.0, 0.0, 0.0)
            normals.append(normal)
        return normals

    def _build_mesh_locked(self, segments: int, uv_scale: float) -> dict:
        rings = self._ring_frames_locked(segments)
        profile = self._profile
        profile_count = len(profile)
        profile_normals = self._profile_normals(profile)

        positions: list[tuple] = []
        normals: list[tuple] = []
        uvs: list[tuple] = []
        for ring in rings:
            for point_index, point in enumerate(profile):
                world = _add(
                    ring.origin,
                    _add(
                        _scale(ring.normal, point[0]),
                        _scale(ring.binormal, point[1]),
                    ),
                )
                local_normal = profile_normals[point_index]
                normal = _normalized(
                    _add(
                        _scale(ring.normal, local_normal[0]),
                        _scale(ring.binormal, local_normal[1]),
                    )
                )
                if normal is None:
                    normal = ring.normal
                positions.append(world)
                normals.append(normal)
                uvs.append(
                    (point_index / profile_count, ring.length / uv_scale)
                )

        indices: list[int] = []
        ring_count = len(rings)
        face_span_count = ring_count if self._closed else ring_count - 1
        for ring_index in range(face_span_count):
            next_ring = (ring_index + 1) % ring_count
            base = ring_index * profile_count
            next_base = next_ring * profile_count
            for point_index in range(profile_count):
                next_point = (point_index + 1) % profile_count
                a = base + point_index
                b = base + next_point
                c = next_base + next_point
                d = next_base + point_index
                indices.extend((a, b, c, a, c, d))

        return {
            "positions": positions,
            "normals": normals,
            "uvs": uvs,
            "indices": indices,
            "rings": ring_count,
            "profile": profile_count,
        }

    def build(self, segments: int, uv_scale: float = 1.0) -> dict:
        """Build positions, normals, uvs and triangle indices."""
        step_count = self._validate_segments(segments)
        scale = _as_finite_float(uv_scale, "SE_INVALID_UV_SCALE")
        if scale <= 0.0:
            raise SplineError("SE_INVALID_UV_SCALE", uv_scale)

        with self._lock:
            if not self._points:
                raise SplineError("SE_NOT_READY", "spline")
            if not self._profile:
                raise SplineError("SE_NOT_READY", "profile")

            key = (self._version, step_count, scale)
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return copy.deepcopy(cached)

            mesh = self._build_mesh_locked(step_count, scale)
            self._cache[key] = mesh
            self._cache.move_to_end(key)
            while len(self._cache) > self._CACHE_LIMIT:
                self._cache.popitem(last=False)
            return copy.deepcopy(mesh)

    def bounds(self, mesh: dict) -> tuple:
        """Axis-aligned bounds of a build result."""
        if not isinstance(mesh, dict):
            raise SplineError("SE_MESH_INVALID", mesh)
        positions = mesh.get("positions")
        indices = mesh.get("indices")
        if not isinstance(positions, (list, tuple)) or not positions:
            raise SplineError("SE_MESH_INVALID", "positions")
        if not isinstance(indices, (list, tuple)) or not indices:
            raise SplineError("SE_MESH_INVALID", "indices")

        points: list[tuple] = []
        for point in positions:
            try:
                values = _coerce_point(point, 3, "SE_MESH_INVALID")
            except SplineError as exc:
                raise SplineError("SE_MESH_INVALID", point) from exc
            points.append(values)

        for index in indices:
            if (
                not isinstance(index, numbers.Integral)
                or isinstance(index, bool)
                or index < 0
                or index >= len(points)
            ):
                raise SplineError("SE_MESH_INVALID", index)

        low = (
            min(point[0] for point in points),
            min(point[1] for point in points),
            min(point[2] for point in points),
        )
        high = (
            max(point[0] for point in points),
            max(point[1] for point in points),
            max(point[2] for point in points),
        )
        return low, high

    # -- persistence ----------------------------------------------------

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": self.SNAPSHOT_VERSION,
                "points": list(self._points),
                "closed": self._closed,
                "profile": list(self._profile),
                "up": self.up,
            }

    def restore(self, state) -> None:
        try:
            if not isinstance(state, dict):
                raise ValueError("state")
            if state.get("version") != self.SNAPSHOT_VERSION:
                raise ValueError("version")
            if not isinstance(state.get("closed"), bool):
                raise ValueError("closed")
            clean_points, closed = self._parse_spline(state.get("points"), state["closed"])
            clean_profile = _coerce_profile(state.get("profile"))
            up = _coerce_point(state.get("up"), 3, "SE_INVALID_SPLINE")
        except (KeyError, TypeError, ValueError, SplineError) as exc:
            raise SplineError("SE_SNAPSHOT_INVALID", state) from exc

        with self._lock:
            self._points = clean_points
            self._closed = closed
            self._profile = clean_profile
            self.up = up
            self._invalidate_cache_locked()
