"""2D sprite lighting compositor: shadow polygons, occluder seams, light group masks."""

from __future__ import annotations

import math
import threading


class LightError(ValueError):
    """Raised when a lighting request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class SpriteLightCompositor:
    """Collects 2D lights, builds occluder shadows and shades sprites."""

    SNAPSHOT_VERSION = 1

    def __init__(self, *, max_lights_per_sprite: int = 4,
                 shadow_far: float = 1000.0) -> None:
        self.max_lights_per_sprite = max_lights_per_sprite
        self.shadow_far = shadow_far
        self._lock = threading.RLock()
        self._lights: dict[str, dict] = {}
        self._segments: list[tuple] = []
        self._segment_version = 0
        self._shadow_cache: dict[str, tuple] = {}
        self._polygon_builds = 0
        self._composites = 0

    # -- lights ---------------------------------------------------------

    def add_light(self, light_id, pos, radius, group, intensity) -> None:
        raise NotImplementedError

    def remove_light(self, light_id) -> bool:
        raise NotImplementedError

    def light_of(self, light_id) -> dict:
        raise NotImplementedError

    def light_count(self) -> int:
        raise NotImplementedError

    # -- occluders ------------------------------------------------------

    def set_occluders(self, segments) -> int:
        """Replace the wall segments and invalidate cached shadows."""
        raise NotImplementedError

    def segment_count(self) -> int:
        raise NotImplementedError

    def shadow_polygon(self, light_id) -> list:
        """Return one shadow quad per blocking wall segment."""
        raise NotImplementedError

    # -- shading --------------------------------------------------------

    def contribution(self, light_id, point) -> float:
        """Linear falloff from the light centre, zero outside the radius."""
        raise NotImplementedError

    def cull_lights(self, bounds) -> list:
        """Light ids whose circle intersects ``(minx, miny, maxx, maxy)``."""
        raise NotImplementedError

    def composite(self, sprite) -> list:
        """Top contributing lights for one sprite."""
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    # -- persistence ----------------------------------------------------

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state) -> None:
        raise NotImplementedError
