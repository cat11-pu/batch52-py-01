"""Spline extrusion surface builder: transport frames, arc-length UVs, closed seams."""

from __future__ import annotations

import math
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


class SplineMeshBuilder:
    """Extrudes a 2D profile along a spline using transport frames."""

    SNAPSHOT_VERSION = 1

    def __init__(self, *, up=(0.0, 1.0, 0.0)) -> None:
        self.up = tuple(up)
        self._points: list[tuple] = []
        self._closed = False
        self._profile: list[tuple] = []

    # -- inputs ---------------------------------------------------------

    def set_spline(self, points, closed: bool = False) -> int:
        """Store control points; return how many were kept."""
        raise NotImplementedError

    def set_profile(self, profile) -> int:
        """Store the 2D cross-section loop; return its point count."""
        raise NotImplementedError

    def control_count(self) -> int:
        raise NotImplementedError

    def segment_count(self) -> int:
        """Number of spline spans, including the closing span when closed."""
        raise NotImplementedError

    def profile_count(self) -> int:
        raise NotImplementedError

    # -- curve ----------------------------------------------------------

    def arc_lengths(self) -> tuple:
        """Cumulative chord length at every control point."""
        raise NotImplementedError

    def ring_frames(self, segments: int) -> list:
        """Sample ``segments`` steps per span and return the frame rings."""
        raise NotImplementedError

    # -- output ---------------------------------------------------------

    def build(self, segments: int, uv_scale: float = 1.0) -> dict:
        """Build positions, normals, uvs and triangle indices."""
        raise NotImplementedError

    def bounds(self, mesh: dict) -> tuple:
        """Axis-aligned bounds of a build result."""
        raise NotImplementedError

    # -- persistence ----------------------------------------------------

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state) -> None:
        raise NotImplementedError
