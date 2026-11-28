"""Floating origin rebasing for a large open world.

The renderer, the terrain streaming pass and the network layer share this
registry: it owns the render origin, keeps entity local coordinates in sync
and answers distance driven queries (culling, streaming level).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

SNAPSHOT_VERSION = 1

COUNTER_KEYS = ("registered", "unregistered", "rebases", "rejected")

LOD_BANDS = ((250.0, 0), (1000.0, 1), (4000.0, 2))
MAX_LOD = 3


class RebaseError(ValueError):
    """Refused floating origin operation."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class EntityRecord:
    entity: str
    pos: tuple
    radius: float
    lod_bias: int
    registered_epoch: int


class FloatingOriginRebaser:
    """Keep one render origin and a table of registered entities."""

    def __init__(self, *, threshold: float = 8000.0, hysteresis: float = 500.0,
                 max_entities: int = 1024) -> None:
        self.threshold = threshold
        self.hysteresis = hysteresis
        self.max_entities = max_entities
        self._lock = threading.RLock()
        self._entities = {}
        self._origin = (0.0, 0.0, 0.0)
        self._epoch = 0
        self._counters = {key: 0 for key in COUNTER_KEYS}

    def register(self, entity: str, pos, *, radius: float = 0.0,
                 lod_bias: int = 0) -> EntityRecord:
        raise NotImplementedError

    def unregister(self, entity: str) -> int:
        raise NotImplementedError

    def maybe_rebase(self, camera_pos):
        raise NotImplementedError

    def render_pos(self, entity: str) -> tuple:
        raise NotImplementedError

    def world_pos(self, entity: str) -> tuple:
        raise NotImplementedError

    def camera_render_pos(self, camera_pos) -> tuple:
        raise NotImplementedError

    def bounds(self, entity: str):
        raise NotImplementedError

    def visible(self, camera_pos, cull_distance: float) -> tuple:
        raise NotImplementedError

    def lod_of(self, entity: str) -> int:
        raise NotImplementedError

    def origin(self) -> tuple:
        raise NotImplementedError

    def origin_epoch(self) -> int:
        raise NotImplementedError

    def entities(self) -> tuple:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
