"""Particle batch renderer: batch merging by material/blend/texture, transparency ordering, depth state."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass

BLEND_OPAQUE = "opaque"
BLEND_ALPHA = "alpha"
BLEND_ADDITIVE = "additive"
BLEND_MULTIPLY = "multiply"

BLEND_MODES = (BLEND_OPAQUE, BLEND_ALPHA, BLEND_ADDITIVE, BLEND_MULTIPLY)
TRANSPARENT_BLENDS = (BLEND_ALPHA, BLEND_ADDITIVE, BLEND_MULTIPLY)

LAYER_OPAQUE = "opaque"
LAYER_TRANSPARENT = "transparent"

SNAPSHOT_VERSION = 1


class ParticleError(ValueError):
    """Raised when a particle submission or query is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Particle:
    """One submitted particle, with the depth-write flag derived from its blend mode."""

    particle_id: str
    material: str
    blend: str
    texture: str
    position: tuple[float, float, float]
    size: float
    depth_write: bool

    @property
    def transparent(self) -> bool:
        return self.blend in TRANSPARENT_BLENDS


@dataclass(frozen=True)
class Batch:
    """A merged draw batch: particles share material, blend mode and texture."""

    batch_id: int
    material: str
    blend: str
    texture: str
    layer: str
    particle_ids: tuple[str, ...]
    depth_test: bool
    depth_write: bool


@dataclass(frozen=True)
class DrawCall:
    """One ordered draw invocation over a contiguous run of particles."""

    order: int
    batch_id: int
    layer: str
    particle_ids: tuple[str, ...]


class ParticleBatchRenderer:
    """Groups submitted particles into batches and yields a stable draw plan."""

    SNAPSHOT_VERSION = SNAPSHOT_VERSION

    def __init__(self, *, max_particles_per_batch: int = 512,
                 camera_position=(0.0, 0.0, 0.0)) -> None:
        self.max_particles_per_batch = max_particles_per_batch
        self._camera = tuple(camera_position)
        self._particles: dict[str, Particle] = {}
        self._counters = {"submitted": 0, "removed": 0, "rejected": 0}
        self._lock = threading.RLock()

    # -- submission -----------------------------------------------------

    def submit(self, particle_id, *, material, blend, texture, position,
               size=1.0, depth_write=None) -> Particle:
        """Validate and store one particle; returns the stored Particle."""
        raise NotImplementedError

    def remove(self, particle_id) -> bool:
        """Drop one particle; returns False when the id is unknown."""
        raise NotImplementedError

    def clear(self) -> None:
        """Drop every particle while keeping the accumulated counters."""
        raise NotImplementedError

    def particle(self, particle_id) -> Particle:
        """Return one stored particle; unknown ids raise PARTICLE_UNKNOWN."""
        raise NotImplementedError

    # -- camera ---------------------------------------------------------

    def set_camera_position(self, position) -> None:
        """Move the camera; invalid positions raise CAMERA_INVALID."""
        raise NotImplementedError

    def camera_position(self) -> tuple[float, float, float]:
        """Return the current camera position."""
        raise NotImplementedError

    # -- batch building -------------------------------------------------

    def build_batches(self) -> tuple[Batch, ...]:
        """Rebuild and return the batches in stable key order."""
        raise NotImplementedError

    def _sort_transparent(self, particles) -> tuple[Particle, ...]:
        """Order transparent particles for drawing; called by the plan builder."""
        raise NotImplementedError

    def draw_plan(self) -> tuple[DrawCall, ...]:
        """Build the ordered draw plan from the current particles."""
        raise NotImplementedError

    def depth_state(self, batch_id) -> dict:
        """Return the depth test/write state of one built batch."""
        raise NotImplementedError

    # -- introspection ---------------------------------------------------

    def stats(self) -> dict:
        """Return counters plus the batch counts derived from the live particles."""
        raise NotImplementedError

    def snapshot(self) -> dict:
        """Return a detached snapshot of particles, camera and counters."""
        raise NotImplementedError

    def restore(self, state) -> None:
        """Replace live state with a validated snapshot; malformed input raises SNAPSHOT_INVALID."""
        raise NotImplementedError
