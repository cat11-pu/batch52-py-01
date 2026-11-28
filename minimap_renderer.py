"""Minimap projection and marker rendering.

Turns world coordinates into minimap coordinates for a round or square panel,
applies the camera heading, clusters markers at low zoom and keeps marker
updates behind a refresh rate limit.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

SNAPSHOT_VERSION = 1

SHAPES = ("circle", "square")
ROTATION_MODES = ("north", "camera")

COUNTER_KEYS = ("added", "removed", "moved", "refreshes", "rejected")


class MinimapError(ValueError):
    """Refused minimap operation."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class MapPoint:
    x: float
    y: float
    angle_deg: float
    clamped: bool


@dataclass(frozen=True)
class MarkerRecord:
    marker_id: str
    pos: tuple
    kind: str
    layer: int


@dataclass(frozen=True)
class MarkerView:
    marker_id: str
    x: float
    y: float
    kind: str
    count: int


class MinimapRenderer:
    """Project world markers onto the minimap panel."""

    def __init__(self, *, radius: float = 100.0, shape: str = "circle",
                 cluster_px: float = 6.0, cluster_zoom: float = 0.5,
                 max_markers: int = 512, refresh_hz: float = 10.0) -> None:
        self.radius = radius
        self.shape = shape
        self.cluster_px = cluster_px
        self.cluster_zoom = cluster_zoom
        self.max_markers = max_markers
        self.refresh_hz = refresh_hz
        self._lock = threading.RLock()
        self._center = (0.0, 0.0)
        self._zoom = 1.0
        self._rotation_mode = "north"
        self._rotation_deg = 0.0
        self._markers = {}
        self._layers = {0}
        self._last_refresh = None
        self._counters = {key: 0 for key in COUNTER_KEYS}

    def set_view(self, center, zoom: float, *, rotation_mode: str = "north",
                 rotation_deg: float = 0.0) -> dict:
        raise NotImplementedError

    def view(self) -> dict:
        raise NotImplementedError

    def project(self, world_pos) -> MapPoint:
        raise NotImplementedError

    def add_marker(self, marker_id: str, pos, kind: str = "unit",
                   layer: int = 0) -> MarkerRecord:
        raise NotImplementedError

    def remove_marker(self, marker_id: str) -> int:
        raise NotImplementedError

    def move_marker(self, marker_id: str, pos) -> MarkerRecord:
        raise NotImplementedError

    def markers(self) -> tuple:
        raise NotImplementedError

    def set_layer_visible(self, layer: int, visible: bool) -> None:
        raise NotImplementedError

    def visible_layers(self) -> tuple:
        raise NotImplementedError

    def refresh(self, batch, now: float) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
