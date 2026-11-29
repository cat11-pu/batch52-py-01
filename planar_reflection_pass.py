"""Planar reflection pass: mirrored camera, oblique near plane and stencil mask.

The pass mirrors the camera through the water plane, builds an oblique
projection so the near plane hugs the reflection plane, keeps only objects above
the plane, renders into a downscaled target and blurs it by roughness.

All mutable state is guarded by one lock.  A plane switch replaces the point and
normal together, and every derived query (mirror camera, clipping plane,
visibility and target size) is recomputed from that coherent state rather than
from values cached for the previous frame.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass

QUALITY_SCALES = {"high": 1.0, "medium": 0.75, "low": 0.5}

_VECTOR_EPSILON = 1e-12


class PlanarReflectionError(ValueError):
    """Raised when a reflection pass operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Camera:
    position: tuple
    forward: tuple
    up: tuple = (0.0, 1.0, 0.0)


@dataclass(frozen=True)
class ReflectionPlane:
    point: tuple
    normal: tuple


@dataclass(frozen=True)
class MirrorCamera:
    position: tuple
    forward: tuple
    up: tuple
    winding: int
    distance: float


@dataclass(frozen=True)
class ObliqueProjection:
    matrix: tuple
    clip_plane: tuple
    near: float


def _error(code: str, detail: object = None) -> PlanarReflectionError:
    return PlanarReflectionError(code, detail)


def _vector3(value: object, code: str, detail: object = None) -> tuple:
    """Return a finite three-component float tuple."""
    if isinstance(value, (str, bytes)):
        raise _error(code, detail)
    try:
        components = tuple(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise _error(code, detail) from None
    if len(components) != 3:
        raise _error(code, detail)
    result = []
    for component in components:
        if isinstance(component, bool):
            raise _error(code, detail)
        try:
            number = float(component)
        except (TypeError, ValueError):
            raise _error(code, detail) from None
        if not math.isfinite(number):
            raise _error(code, detail)
        result.append(number)
    return tuple(result)


def _positive_int(value: object, code: str, detail: object = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise _error(code, detail)
    return value


def _non_negative_int(value: object, code: str, detail: object = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise _error(code, detail)
    return value


def _dot(a: tuple, b: tuple) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _length(value: tuple) -> float:
    return math.sqrt(_dot(value, value))


def _scale(value: tuple, factor: float) -> tuple:
    return (value[0] * factor, value[1] * factor, value[2] * factor)


def _sub(a: tuple, b: tuple) -> tuple:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a: tuple, b: tuple) -> tuple:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _normalise(value: tuple, code: str, detail: object = None) -> tuple:
    length = _length(value)
    if not math.isfinite(length) or length <= _VECTOR_EPSILON:
        raise _error(code, detail)
    inverse = 1.0 / length
    return _scale(value, inverse)


def _normalise_plane(point: object, normal: object) -> tuple:
    plane_point = _vector3(point, "REFLECTION_INVALID_PLANE", point)
    plane_normal = _vector3(normal, "REFLECTION_INVALID_PLANE", normal)
    plane_normal = _normalise(
        plane_normal, "REFLECTION_INVALID_PLANE", normal)
    return plane_point, plane_normal


def _restore_plane(point: object, normal: object) -> tuple:
    """Like _normalise_plane, but preserve an exact already-unit normal."""
    plane_point = _vector3(point, "REFLECTION_INVALID_PLANE", point)
    plane_normal = _vector3(normal, "REFLECTION_INVALID_PLANE", normal)
    length = _length(plane_normal)
    if not math.isfinite(length) or length <= _VECTOR_EPSILON:
        raise _error("REFLECTION_INVALID_PLANE", normal)
    if abs(length - 1.0) > 1e-12:
        plane_normal = _scale(plane_normal, 1.0 / length)
    return plane_point, plane_normal


def _camera_vectors(camera: Camera) -> tuple:
    if not isinstance(camera, Camera):
        raise _error("REFLECTION_INVALID_CAMERA", camera)
    position = _vector3(
        camera.position, "REFLECTION_INVALID_CAMERA", camera.position)
    forward = _vector3(
        camera.forward, "REFLECTION_INVALID_CAMERA", camera.forward)
    up = _vector3(camera.up, "REFLECTION_INVALID_CAMERA", camera.up)
    if (_length(forward) <= _VECTOR_EPSILON
            or _length(up) <= _VECTOR_EPSILON):
        raise _error("REFLECTION_INVALID_CAMERA")
    return position, forward, up


def _camera_basis(camera: Camera, handedness: int = 1) -> tuple:
    position, forward, up = _camera_vectors(camera)
    forward_axis = _normalise(
        forward, "REFLECTION_INVALID_CAMERA", camera.forward)
    up_orthogonal = _sub(
        up, _scale(forward_axis, _dot(up, forward_axis)))
    if _length(up_orthogonal) <= _VECTOR_EPSILON:
        # A camera looking exactly along its declared up vector is degenerate
        # as a view basis, but it is still a valid mirror request.  Pick a
        # stable reference axis so the projection can be rebuilt.
        reference = (
            (0.0, 0.0, 1.0)
            if abs(forward_axis[2]) <= 0.9
            else (1.0, 0.0, 0.0)
        )
        up_orthogonal = _sub(
            reference, _scale(forward_axis, _dot(reference, forward_axis)))
    up_axis = _normalise(up_orthogonal, "REFLECTION_INVALID_CAMERA")
    right = _normalise(
        _cross(forward_axis, up_axis), "REFLECTION_INVALID_CAMERA")
    if handedness < 0:
        # Mirroring reverses handedness.  Preserve the reflected right axis;
        # rebuilding it as if the basis were right-handed would mirror the
        # image horizontally, which is exactly the paddle-side bug.
        right = _scale(right, -1.0)
    return position, forward_axis, right, up_axis


def _positive_size(value: object) -> tuple:
    if isinstance(value, (str, bytes)):
        raise _error("REFLECTION_INVALID_ARGUMENT", value)
    try:
        components = tuple(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise _error("REFLECTION_INVALID_ARGUMENT", value) from None
    if len(components) != 2:
        raise _error("REFLECTION_INVALID_ARGUMENT", value)
    width = _positive_int(
        components[0], "REFLECTION_INVALID_ARGUMENT", value)
    height = _positive_int(
        components[1], "REFLECTION_INVALID_ARGUMENT", value)
    return width, height


class PlanarReflectionPass:
    """Drive the mirrored camera, clipped projection and reflection target."""

    def __init__(self, *, plane_point: tuple = (0.0, 0.0, 0.0),
                 plane_normal: tuple = (0.0, 1.0, 0.0),
                 quality: str = "high", epsilon: float = 0.02,
                 max_width: int = 1920, max_height: int = 1080,
                 blur_levels: int = 4, mask_id: int = 1,
                 native_size: tuple = (1920, 1080)) -> None:
        point, normal = _normalise_plane(plane_point, plane_normal)
        if not isinstance(quality, str) or quality not in QUALITY_SCALES:
            raise _error("REFLECTION_INVALID_QUALITY", quality)
        if isinstance(epsilon, bool):
            raise _error("REFLECTION_INVALID_ARGUMENT", epsilon)
        try:
            parsed_epsilon = float(epsilon)
        except (TypeError, ValueError):
            raise _error("REFLECTION_INVALID_ARGUMENT", epsilon) from None
        if not math.isfinite(parsed_epsilon) or parsed_epsilon <= 0.0:
            raise _error("REFLECTION_INVALID_ARGUMENT", epsilon)
        parsed_max_width = _positive_int(
            max_width, "REFLECTION_INVALID_ARGUMENT", max_width)
        parsed_max_height = _positive_int(
            max_height, "REFLECTION_INVALID_ARGUMENT", max_height)
        parsed_blur_levels = _non_negative_int(
            blur_levels, "REFLECTION_INVALID_ARGUMENT", blur_levels)
        parsed_native_size = _positive_size(native_size)
        if isinstance(mask_id, bool) or not isinstance(mask_id, int):
            raise _error("REFLECTION_INVALID_ARGUMENT", mask_id)

        self._plane_point = point
        self._plane_normal = normal
        self._quality = quality
        self._epsilon = parsed_epsilon
        self._max_width = parsed_max_width
        self._max_height = parsed_max_height
        self._blur_levels = parsed_blur_levels
        self._mask_id = mask_id
        self._native_size = parsed_native_size
        self._frames = 0
        self._rendered = 0
        self._skipped = 0
        self._lock = threading.RLock()

    def set_plane(self, point: tuple, normal: tuple) -> None:
        parsed_point, parsed_normal = _normalise_plane(point, normal)
        with self._lock:
            self._plane_point = parsed_point
            self._plane_normal = parsed_normal

    def plane(self) -> ReflectionPlane:
        with self._lock:
            return ReflectionPlane(self._plane_point, self._plane_normal)

    def signed_distance(self, point: tuple) -> float:
        parsed_point = _vector3(
            point, "REFLECTION_INVALID_ARGUMENT", point)
        with self._lock:
            return _dot(
                _sub(parsed_point, self._plane_point), self._plane_normal)

    def mirror_camera(self, camera: Camera) -> MirrorCamera:
        position, forward, up = _camera_vectors(camera)
        with self._lock:
            distance = _dot(
                _sub(position, self._plane_point), self._plane_normal)
            normal = self._plane_normal

        # Reflecting all vectors, not just the position, is necessary for a
        # correct view direction.  Reflection reverses handedness.
        offset = _scale(normal, 2.0 * distance)
        mirrored_position = _sub(position, offset)
        mirrored_forward = _sub(
            forward, _scale(normal, 2.0 * _dot(forward, normal)))
        mirrored_up = _sub(up, _scale(normal, 2.0 * _dot(up, normal)))
        return MirrorCamera(
            mirrored_position,
            mirrored_forward,
            mirrored_up,
            -1,
            distance,
        )

    def build_oblique_projection(self, camera: Camera) -> ObliqueProjection:
        position, _, _, _ = _camera_basis(camera)
        with self._lock:
            point = self._plane_point
            normal = self._plane_normal
            epsilon = self._epsilon
            width, height = self._reflection_size_locked()
            distance = _dot(_sub(position, point), normal)
            near = abs(distance) + epsilon

            # Keep the mirror camera and its clipping plane in the same
            # transaction, so a concurrent plane switch cannot produce a
            # mirror from one plane and a clip plane from another.
            mirrored = self.mirror_camera(camera)
            _, mirror_forward, mirror_right, mirror_up = _camera_basis(
                Camera(mirrored.position, mirrored.forward, mirrored.up),
                mirrored.winding,
            )

            # Clip plane in mirrored-camera space.  Its positive side is the
            # retained side (above the water).  Move it along the normal by
            # epsilon so the near plane never intersects the reflection plane.
            normal_camera = (
                _dot(mirror_right, normal),
                _dot(mirror_up, normal),
                -_dot(mirror_forward, normal),
            )
            plane_offset = (
                _dot(_sub(mirrored.position, point), normal) - epsilon)
            clip_plane = (
                normal_camera[0],
                normal_camera[1],
                normal_camera[2],
                plane_offset,
            )

            far = max(1000.0, near * 1000.0)
            fov = math.radians(60.0)
            aspect = max(width / height, 1e-9)
            projection = self._perspective_matrix(near, far, aspect, fov)
            projection = self._apply_oblique_clip(projection, clip_plane)
            return ObliqueProjection(
                tuple(float(value) for value in projection),
                tuple(float(value) for value in clip_plane),
                float(near),
            )

    @staticmethod
    def _perspective_matrix(
            near: float, far: float, aspect: float, fov: float) -> list:
        # Column-major OpenGL-style perspective matrix (view looks down -Z).
        focal = 1.0 / math.tan(fov * 0.5)
        return [
            focal / aspect, 0.0, 0.0, 0.0,
            0.0, focal, 0.0, 0.0,
            0.0, 0.0, -(far + near) / (far - near), -1.0,
            0.0, 0.0, -2.0 * far * near / (far - near), 0.0,
        ]

    @staticmethod
    def _apply_oblique_clip(projection: list, clip_plane: tuple) -> list:
        """Lengyel's oblique near-plane transform, in column-major order."""
        qx = (1.0 if clip_plane[0] >= 0.0 else -1.0) / projection[0]
        qy = (1.0 if clip_plane[1] >= 0.0 else -1.0) / projection[5]
        qz = -1.0
        qw = (1.0 + projection[10]) / projection[14]
        denominator = (
            clip_plane[0] * qx
            + clip_plane[1] * qy
            + clip_plane[2] * qz
            + clip_plane[3] * qw
        )
        if not math.isfinite(denominator) or abs(denominator) < _VECTOR_EPSILON:
            raise _error("REFLECTION_INVALID_CAMERA")

        factor = 2.0 / denominator
        c = tuple(component * factor for component in clip_plane)
        result = list(projection)
        result[2] = c[0]
        result[6] = c[1]
        result[10] = c[2] + 1.0
        result[14] = c[3]
        return result

    def should_render(self, camera: Camera) -> bool:
        position, forward, _ = _camera_vectors(camera)
        with self._lock:
            distance = _dot(
                _sub(position, self._plane_point), self._plane_normal)
            facing = _dot(forward, self._plane_normal) < 0.0
            result = distance > 0.0 and facing
            self._frames += 1
            if result:
                self._rendered += 1
            else:
                self._skipped += 1
            return result

    def objects_above(self, objects) -> list:
        if isinstance(objects, (str, bytes)):
            raise _error("REFLECTION_INVALID_ARGUMENT", objects)
        try:
            candidates = list(objects)
        except TypeError:
            raise _error("REFLECTION_INVALID_ARGUMENT", objects) from None

        with self._lock:
            point = self._plane_point
            normal = self._plane_normal
            epsilon = self._epsilon
            result = []
            for item in candidates:
                if isinstance(item, (str, bytes)):
                    raise _error("REFLECTION_INVALID_ARGUMENT", item)
                try:
                    obj, position = item[0], item[1]
                except (TypeError, KeyError, IndexError):
                    raise _error("REFLECTION_INVALID_ARGUMENT", item) from None
                parsed_position = _vector3(
                    position, "REFLECTION_INVALID_ARGUMENT", position)
                distance = _dot(
                    _sub(parsed_position, point), normal)
                if distance > epsilon:
                    result.append(obj)
            return result

    def _reflection_size_locked(self) -> tuple:
        scale = QUALITY_SCALES[self._quality]
        width = int(self._native_size[0] * scale)
        height = int(self._native_size[1] * scale)
        width = max(1, min(width, self._max_width))
        height = max(1, min(height, self._max_height))
        return width, height

    def reflection_size(self) -> tuple:
        with self._lock:
            return self._reflection_size_locked()

    def set_quality(self, quality: str) -> None:
        if not isinstance(quality, str) or quality not in QUALITY_SCALES:
            raise _error("REFLECTION_INVALID_QUALITY", quality)
        with self._lock:
            self._quality = quality

    def blur_passes_for(self, roughness: float) -> int:
        if isinstance(roughness, bool):
            raise _error("REFLECTION_INVALID_ARGUMENT", roughness)
        try:
            parsed = float(roughness)
        except (TypeError, ValueError):
            raise _error("REFLECTION_INVALID_ARGUMENT", roughness) from None
        if not math.isfinite(parsed) or parsed < 0.0 or parsed > 1.0:
            raise _error("REFLECTION_INVALID_ARGUMENT", roughness)
        with self._lock:
            levels = self._blur_levels
        return max(0, min(levels, int(math.floor(parsed * levels + 0.5))))

    def mask_id(self) -> int:
        with self._lock:
            return self._mask_id

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "plane_point": self._plane_point,
                "plane_normal": self._plane_normal,
                "quality": self._quality,
                "native_size": self._native_size,
                "max_width": self._max_width,
                "max_height": self._max_height,
                "epsilon": self._epsilon,
                "blur_levels": self._blur_levels,
                "mask_id": self._mask_id,
                "stats": self.stats(),
            }

    def restore(self, state: dict) -> None:
        if not isinstance(state, dict):
            raise _error("REFLECTION_SNAPSHOT_INVALID", state)

        required = (
            "plane_point",
            "plane_normal",
            "quality",
            "native_size",
            "stats",
        )
        if any(key not in state for key in required):
            raise _error("REFLECTION_SNAPSHOT_INVALID", state)

        try:
            point, normal = _restore_plane(
                state["plane_point"], state["plane_normal"])
            quality = state["quality"]
            if not isinstance(quality, str) or quality not in QUALITY_SCALES:
                raise _error("REFLECTION_INVALID_QUALITY", quality)
            native_size = _positive_size(state["native_size"])

            stats = state["stats"]
            if not isinstance(stats, dict):
                raise _error("REFLECTION_SNAPSHOT_INVALID", stats)
            counters = {}
            for key in ("frames", "rendered", "skipped"):
                if key not in stats:
                    raise _error("REFLECTION_SNAPSHOT_INVALID", stats)
                counters[key] = _non_negative_int(
                    stats[key], "REFLECTION_SNAPSHOT_INVALID", stats)
            if (counters["rendered"] + counters["skipped"]
                    != counters["frames"]):
                raise _error("REFLECTION_SNAPSHOT_INVALID", stats)

            with self._lock:
                max_width = self._max_width
                max_height = self._max_height
                epsilon = self._epsilon
                blur_levels = self._blur_levels
                mask_id = self._mask_id

            if "max_width" in state:
                max_width = _positive_int(
                    state["max_width"], "REFLECTION_SNAPSHOT_INVALID",
                    state["max_width"])
            if "max_height" in state:
                max_height = _positive_int(
                    state["max_height"], "REFLECTION_SNAPSHOT_INVALID",
                    state["max_height"])
            if "epsilon" in state:
                raw_epsilon = state["epsilon"]
                if isinstance(raw_epsilon, bool):
                    raise _error("REFLECTION_SNAPSHOT_INVALID", raw_epsilon)
                try:
                    epsilon = float(raw_epsilon)
                except (TypeError, ValueError):
                    raise _error(
                        "REFLECTION_SNAPSHOT_INVALID", raw_epsilon) from None
                if not math.isfinite(epsilon) or epsilon <= 0.0:
                    raise _error("REFLECTION_SNAPSHOT_INVALID", raw_epsilon)
            if "blur_levels" in state:
                blur_levels = _non_negative_int(
                    state["blur_levels"], "REFLECTION_SNAPSHOT_INVALID",
                    state["blur_levels"])
            if "mask_id" in state:
                raw_mask = state["mask_id"]
                if isinstance(raw_mask, bool) or not isinstance(raw_mask, int):
                    raise _error("REFLECTION_SNAPSHOT_INVALID", raw_mask)
                mask_id = raw_mask
        except PlanarReflectionError as exc:
            if exc.code == "REFLECTION_INVALID_QUALITY":
                raise _error("REFLECTION_SNAPSHOT_INVALID", state) from exc
            if exc.code in {
                "REFLECTION_INVALID_PLANE",
                "REFLECTION_INVALID_ARGUMENT",
            }:
                raise _error("REFLECTION_SNAPSHOT_INVALID", state) from exc
            raise

        # Everything has been validated; commit as one indivisible update.
        with self._lock:
            self._plane_point = point
            self._plane_normal = normal
            self._quality = quality
            self._native_size = native_size
            self._max_width = max_width
            self._max_height = max_height
            self._epsilon = epsilon
            self._blur_levels = blur_levels
            self._mask_id = mask_id
            self._frames = counters["frames"]
            self._rendered = counters["rendered"]
            self._skipped = counters["skipped"]

    def stats(self) -> dict:
        with self._lock:
            return {
                "frames": self._frames,
                "rendered": self._rendered,
                "skipped": self._skipped,
            }
