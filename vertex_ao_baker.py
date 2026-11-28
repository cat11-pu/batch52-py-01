"""Vertex ambient occlusion baker: hemisphere sampling, seam sharing, incremental rebake."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass


class AoError(ValueError):
    """Raised when a bake request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Mesh:
    """Triangulated mesh: positions indexed by the triangle list."""

    positions: tuple
    indices: tuple


class VertexAoBaker:
    """Bakes per-vertex ambient occlusion with an incremental dirty queue."""

    SNAPSHOT_VERSION = 1

    def __init__(self, *, samples: int = 64, radius: float = 1.0,
                 budget: int | None = None) -> None:
        self.samples = samples
        self.radius = radius
        self.budget = budget
        self._lock = threading.RLock()
        self._mesh: Mesh | None = None
        self._occluders: list[tuple] = []
        self._results: dict[int, float] = {}
        self._queue: set[int] = set()
        self._bakes = 0
        self._dirty_marks = 0

    # -- inputs ---------------------------------------------------------

    def set_mesh(self, mesh) -> int:
        """Install a mesh and queue every vertex for baking."""
        raise NotImplementedError

    def set_occluders(self, occluders) -> int:
        """Replace the sphere occluder set; return how many were accepted."""
        raise NotImplementedError

    # -- sampling -------------------------------------------------------

    def occluded(self, origin, direction, max_dist: float) -> bool:
        """True when the ray hits any occluder closer than ``max_dist``."""
        raise NotImplementedError

    def sample_directions(self, normal) -> list:
        """Deterministic unit-length directions in the hemisphere around ``normal``."""
        raise NotImplementedError

    # -- baking ---------------------------------------------------------

    def build(self, mesh=None, budget: int | None = None) -> int:
        """Bake queued vertices, honouring the budget; return how many were baked."""
        raise NotImplementedError

    def ao_for(self, vertex_id: int) -> float:
        raise NotImplementedError

    def dirty(self, vertex_ids) -> int:
        """Queue vertices for rebake; return how many were newly queued."""
        raise NotImplementedError

    def pending(self) -> int:
        raise NotImplementedError

    def baked_count(self) -> int:
        raise NotImplementedError

    def seam_groups(self) -> dict:
        """Vertex ids grouped by quantized position."""
        raise NotImplementedError

    def results(self) -> dict:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    # -- persistence ----------------------------------------------------

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state) -> None:
        raise NotImplementedError
