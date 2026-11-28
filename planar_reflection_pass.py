"""Planar reflection pass: mirrored camera, oblique near plane and stencil mask.

The pass mirrors the camera through the water plane, builds an oblique
projection so the near plane hugs the reflection plane, keeps only objects above
the plane, renders into a downscaled target and blurs it by roughness.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass

QUALITY_SCALES = {"high": 1.0, "medium": 0.75, "low": 0.5}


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


class PlanarReflectionPass:
    """Drive the mirrored camera, clipped projection and reflection target."""

    def __init__(self, *, plane_point: tuple = (0.0, 0.0, 0.0),
                 plane_normal: tuple = (0.0, 1.0, 0.0),
                 quality: str = "high", epsilon: float = 0.02,
                 max_width: int = 1920, max_height: int = 1080,
                 blur_levels: int = 4, mask_id: int = 1,
                 native_size: tuple = (1920, 1080)) -> None:
        self.plane_point = plane_point
        self.plane_normal = plane_normal
        self.quality = quality
        self.epsilon = epsilon
        self.max_width = max_width
        self.max_height = max_height
        self.blur_levels = blur_levels
        self._mask_id = mask_id
        self.native_size = native_size
        self._frames = 0
        self._rendered = 0
        self._skipped = 0
        self._lock = threading.RLock()

    def set_plane(self, point: tuple, normal: tuple) -> None:
        raise NotImplementedError

    def plane(self) -> ReflectionPlane:
        raise NotImplementedError

    def signed_distance(self, point: tuple) -> float:
        raise NotImplementedError

    def mirror_camera(self, camera: Camera) -> MirrorCamera:
        raise NotImplementedError

    def build_oblique_projection(self, camera: Camera) -> ObliqueProjection:
        raise NotImplementedError

    def should_render(self, camera: Camera) -> bool:
        raise NotImplementedError

    def objects_above(self, objects) -> list:
        raise NotImplementedError

    def reflection_size(self) -> tuple:
        raise NotImplementedError

    def set_quality(self, quality: str) -> None:
        raise NotImplementedError

    def blur_passes_for(self, roughness: float) -> int:
        raise NotImplementedError

    def mask_id(self) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
