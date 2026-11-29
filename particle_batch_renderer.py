"""Particle batch renderer: batch merging by material/blend/texture, transparency ordering, depth state."""

from __future__ import annotations

import copy
import math
import numbers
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
        if (isinstance(max_particles_per_batch, bool)
                or not isinstance(max_particles_per_batch, int)
                or max_particles_per_batch <= 0):
            raise ParticleError(
                "PARTICLE_INVALID",
                {"field": "max_particles_per_batch",
                 "reason": "must be a positive integer"},
            )
        self.max_particles_per_batch = max_particles_per_batch
        self._camera = self._validate_position(camera_position, "CAMERA_INVALID")
        self._particles: dict[str, Particle] = {}
        self._counters = {"submitted": 0, "removed": 0, "rejected": 0}
        self._lock = threading.RLock()

    # -- validation helpers --------------------------------------------

    @staticmethod
    def _validate_non_empty_string(value, field: str, code: str) -> str:
        if not isinstance(value, str) or not value:
            raise ParticleError(
                code, {"field": field, "reason": "must be a non-empty string"})
        return value

    @classmethod
    def _validate_position(cls, value, code: str) -> tuple[float, float, float]:
        if isinstance(value, (str, bytes, bytearray)):
            raise ParticleError(
                code, {"field": "position", "reason": "must contain three finite numbers"})
        try:
            coordinates = list(value)
        except (TypeError, ValueError):
            raise ParticleError(
                code, {"field": "position", "reason": "must contain three finite numbers"}
            ) from None
        if len(coordinates) != 3:
            raise ParticleError(
                code, {"field": "position", "reason": "must contain three finite numbers"})

        result = []
        for coordinate in coordinates:
            if isinstance(coordinate, bool) or not isinstance(coordinate, numbers.Real):
                raise ParticleError(
                    code, {"field": "position", "reason": "coordinates must be finite real numbers"})
            try:
                number = float(coordinate)
            except (TypeError, ValueError, OverflowError):
                raise ParticleError(
                    code,
                    {"field": "position", "reason": "coordinates must be finite real numbers"},
                ) from None
            if not math.isfinite(number):
                raise ParticleError(
                    code, {"field": "position", "reason": "coordinates must be finite real numbers"})
            result.append(number)
        return tuple(result)

    @classmethod
    def _validate_size(cls, value) -> float:
        if isinstance(value, bool) or not isinstance(value, numbers.Real):
            raise ParticleError(
                "PARTICLE_INVALID",
                {"field": "size", "reason": "must be a positive finite number"},
            )
        try:
            size = float(value)
        except (TypeError, ValueError, OverflowError):
            raise ParticleError(
                "PARTICLE_INVALID",
                {"field": "size", "reason": "must be a positive finite number"},
            ) from None
        if not math.isfinite(size) or size <= 0.0:
            raise ParticleError(
                "PARTICLE_INVALID",
                {"field": "size", "reason": "must be a positive finite number"},
            )
        return size

    @classmethod
    def _validate_blend(cls, value) -> str:
        if not isinstance(value, str) or value not in BLEND_MODES:
            raise ParticleError(
                "PARTICLE_INVALID",
                {"field": "blend", "reason": f"must be one of {BLEND_MODES}"},
            )
        return value

    @classmethod
    def _make_submitted_particle(cls, particle_id, material, blend, texture,
                                 position, size, depth_write) -> Particle:
        particle_id = cls._validate_non_empty_string(
            particle_id, "particle_id", "PARTICLE_INVALID")
        material = cls._validate_non_empty_string(
            material, "material", "PARTICLE_INVALID")
        texture = cls._validate_non_empty_string(
            texture, "texture", "PARTICLE_INVALID")
        blend = cls._validate_blend(blend)
        position = cls._validate_position(position, "PARTICLE_INVALID")
        size = cls._validate_size(size)

        if blend in TRANSPARENT_BLENDS:
            if isinstance(depth_write, bool):
                raise ParticleError(
                    "PARTICLE_DEPTH_CONFLICT",
                    {"field": "depth_write",
                     "reason": "transparent particles cannot control depth writes"},
                )
            if depth_write is not None:
                raise ParticleError(
                    "PARTICLE_INVALID",
                    {"field": "depth_write", "reason": "must be a boolean or None"},
                )
            stored_depth_write = False
        else:
            if depth_write is None:
                stored_depth_write = True
            elif isinstance(depth_write, bool):
                stored_depth_write = depth_write
            else:
                raise ParticleError(
                    "PARTICLE_INVALID",
                    {"field": "depth_write", "reason": "must be a boolean or None"},
                )

        return Particle(particle_id, material, blend, texture, position,
                        size, stored_depth_write)

    @staticmethod
    def _batch_key(particle: Particle) -> tuple[str, str, str]:
        return (particle.material, particle.blend, particle.texture)

    # -- submission -----------------------------------------------------

    def submit(self, particle_id, *, material, blend, texture, position,
               size=1.0, depth_write=None) -> Particle:
        """Validate and store one particle; returns the stored Particle."""
        with self._lock:
            try:
                particle = self._make_submitted_particle(
                    particle_id, material, blend, texture, position, size,
                    depth_write,
                )
                if particle.particle_id in self._particles:
                    raise ParticleError(
                        "PARTICLE_DUPLICATE",
                        {"particle_id": particle.particle_id},
                    )
                key = self._batch_key(particle)
                batch_size = sum(
                    1 for existing in self._particles.values()
                    if self._batch_key(existing) == key
                )
                if batch_size >= self.max_particles_per_batch:
                    raise ParticleError(
                        "BATCH_CAPACITY_EXCEEDED",
                        {"key": key,
                         "max_particles_per_batch": self.max_particles_per_batch},
                    )
            except ParticleError:
                self._counters["rejected"] += 1
                raise

            self._particles[particle.particle_id] = particle
            self._counters["submitted"] += 1
            return particle

    def remove(self, particle_id) -> bool:
        """Drop one particle; returns False when the id is unknown."""
        with self._lock:
            try:
                self._particles.pop(particle_id)
            except (KeyError, TypeError):
                return False
            self._counters["removed"] += 1
            return True

    def clear(self) -> None:
        """Drop every particle while keeping the accumulated counters."""
        with self._lock:
            self._particles.clear()

    def particle(self, particle_id) -> Particle:
        """Return one stored particle; unknown ids raise PARTICLE_UNKNOWN."""
        with self._lock:
            try:
                return self._particles[particle_id]
            except (KeyError, TypeError):
                raise ParticleError(
                    "PARTICLE_UNKNOWN", {"particle_id": particle_id}) from None

    # -- camera ---------------------------------------------------------

    def set_camera_position(self, position) -> None:
        """Move the camera; invalid positions raise CAMERA_INVALID."""
        with self._lock:
            self._camera = self._validate_position(position, "CAMERA_INVALID")

    def camera_position(self) -> tuple[float, float, float]:
        """Return the current camera position."""
        with self._lock:
            return self._camera

    # -- batch building -------------------------------------------------

    def build_batches(self) -> tuple[Batch, ...]:
        """Rebuild and return the batches in stable key order."""
        with self._lock:
            return self._build_batches_locked()

    def _build_batches_locked(self) -> tuple[Batch, ...]:
        groups: dict[tuple[str, str, str], list[Particle]] = {}
        for particle in self._particles.values():
            groups.setdefault(self._batch_key(particle), []).append(particle)

        batches = []
        for batch_id, key in enumerate(sorted(groups), start=1):
            material, blend, texture = key
            group = groups[key]
            if blend == BLEND_OPAQUE:
                ordered = tuple(sorted(group, key=lambda p: p.particle_id))
                layer = LAYER_OPAQUE
                depth_test = True
                depth_write = all(p.depth_write for p in group)
            else:
                ordered = self._sort_transparent(group)
                layer = LAYER_TRANSPARENT
                depth_test = True
                depth_write = False
            batches.append(Batch(
                batch_id=batch_id,
                material=material,
                blend=blend,
                texture=texture,
                layer=layer,
                particle_ids=tuple(p.particle_id for p in ordered),
                depth_test=depth_test,
                depth_write=depth_write,
            ))
        return tuple(batches)

    def _sort_transparent(self, particles) -> tuple[Particle, ...]:
        """Order transparent particles for drawing; called by the plan builder."""
        camera = self._camera

        def sort_key(particle: Particle):
            px, py, pz = particle.position
            cx, cy, cz = camera
            distance = math.hypot(px - cx, py - cy, pz - cz)
            return (-distance, particle.particle_id)

        return tuple(sorted(particles, key=sort_key))

    def draw_plan(self) -> tuple[DrawCall, ...]:
        """Build the ordered draw plan from the current particles."""
        with self._lock:
            batches = self._build_batches_locked()
            calls: list[DrawCall] = []

            for batch in batches:
                if batch.layer != LAYER_OPAQUE:
                    continue
                calls.append(DrawCall(
                    order=len(calls),
                    batch_id=batch.batch_id,
                    layer=batch.layer,
                    particle_ids=batch.particle_ids,
                ))

            transparent_particles = []
            batch_for_particle: dict[str, int] = {}
            for batch in batches:
                if batch.layer != LAYER_TRANSPARENT:
                    continue
                for particle_id in batch.particle_ids:
                    transparent_particles.append(self._particles[particle_id])
                    batch_for_particle[particle_id] = batch.batch_id

            ordered = self._sort_transparent(transparent_particles)
            run_particle_ids: list[str] = []
            run_batch_id = None
            for particle in ordered:
                batch_id = batch_for_particle[particle.particle_id]
                if run_batch_id is None:
                    run_batch_id = batch_id
                elif batch_id != run_batch_id:
                    calls.append(DrawCall(
                        order=len(calls),
                        batch_id=run_batch_id,
                        layer=LAYER_TRANSPARENT,
                        particle_ids=tuple(run_particle_ids),
                    ))
                    run_particle_ids = []
                    run_batch_id = batch_id
                run_particle_ids.append(particle.particle_id)

            if run_batch_id is not None:
                calls.append(DrawCall(
                    order=len(calls),
                    batch_id=run_batch_id,
                    layer=LAYER_TRANSPARENT,
                    particle_ids=tuple(run_particle_ids),
                ))

            return tuple(calls)

    def depth_state(self, batch_id) -> dict:
        """Return the depth test/write state of one built batch."""
        with self._lock:
            if isinstance(batch_id, bool) or not isinstance(batch_id, int):
                raise ParticleError(
                    "PARTICLE_UNKNOWN", {"batch_id": batch_id})
            for batch in self._build_batches_locked():
                if batch.batch_id == batch_id:
                    return {
                        "batch_id": batch.batch_id,
                        "layer": batch.layer,
                        "depth_test": batch.depth_test,
                        "depth_write": batch.depth_write,
                    }
            raise ParticleError("PARTICLE_UNKNOWN", {"batch_id": batch_id})

    # -- introspection ---------------------------------------------------

    def stats(self) -> dict:
        """Return counters plus the batch counts derived from the live particles."""
        with self._lock:
            batches = self._build_batches_locked()
            return {
                "submitted": self._counters["submitted"],
                "removed": self._counters["removed"],
                "rejected": self._counters["rejected"],
                "particles": len(self._particles),
                "batches": len(batches),
                "opaque_batches": sum(
                    batch.layer == LAYER_OPAQUE for batch in batches),
                "transparent_batches": sum(
                    batch.layer == LAYER_TRANSPARENT for batch in batches),
            }

    def snapshot(self) -> dict:
        """Return a detached snapshot of particles, camera and counters."""
        with self._lock:
            particles = []
            for particle in sorted(
                    self._particles.values(), key=lambda p: p.particle_id):
                particles.append({
                    "particle_id": particle.particle_id,
                    "material": particle.material,
                    "blend": particle.blend,
                    "texture": particle.texture,
                    "position": particle.position,
                    "size": particle.size,
                    "depth_write": particle.depth_write,
                })
            return copy.deepcopy({
                "version": SNAPSHOT_VERSION,
                "particles": particles,
                "camera": self._camera,
                "counters": dict(self._counters),
            })

    def restore(self, state) -> None:
        """Replace live state with a validated snapshot; malformed input raises SNAPSHOT_INVALID."""
        with self._lock:
            try:
                if not isinstance(state, dict) or set(state) != {
                        "version", "particles", "camera", "counters"}:
                    raise ValueError("snapshot must contain exactly version, particles, camera and counters")
                version = state["version"]
                if (isinstance(version, bool)
                        or not isinstance(version, int)
                        or version != SNAPSHOT_VERSION):
                    raise ValueError("unsupported snapshot version")

                raw_particles = state["particles"]
                if not isinstance(raw_particles, list):
                    raise ValueError("particles must be a list")
                particles: dict[str, Particle] = {}
                batch_sizes: dict[tuple[str, str, str], int] = {}
                expected_fields = {
                    "particle_id", "material", "blend", "texture",
                    "position", "size", "depth_write",
                }
                for raw_particle in raw_particles:
                    if (not isinstance(raw_particle, dict)
                            or set(raw_particle) != expected_fields):
                        raise ValueError("invalid particle record")
                    particle_id = self._validate_non_empty_string(
                        raw_particle["particle_id"], "particle_id",
                        "PARTICLE_INVALID")
                    material = self._validate_non_empty_string(
                        raw_particle["material"], "material",
                        "PARTICLE_INVALID")
                    texture = self._validate_non_empty_string(
                        raw_particle["texture"], "texture",
                        "PARTICLE_INVALID")
                    blend = self._validate_blend(raw_particle["blend"])
                    position = self._validate_position(
                        raw_particle["position"], "PARTICLE_INVALID")
                    size = self._validate_size(raw_particle["size"])
                    depth_write = raw_particle["depth_write"]
                    if not isinstance(depth_write, bool):
                        raise ValueError("depth_write must be a boolean")
                    if blend in TRANSPARENT_BLENDS and depth_write:
                        raise ValueError(
                            "transparent particles must not write depth")
                    if particle_id in particles:
                        raise ValueError("duplicate particle id")
                    particle = Particle(
                        particle_id, material, blend, texture, position,
                        size, depth_write,
                    )
                    particles[particle_id] = particle
                    key = self._batch_key(particle)
                    batch_sizes[key] = batch_sizes.get(key, 0) + 1
                    if batch_sizes[key] > self.max_particles_per_batch:
                        raise ValueError("snapshot exceeds batch capacity")

                camera = self._validate_position(
                    state["camera"], "CAMERA_INVALID")

                raw_counters = state["counters"]
                if (not isinstance(raw_counters, dict)
                        or set(raw_counters) != {
                            "submitted", "removed", "rejected"}):
                    raise ValueError("counters must contain exactly three values")
                counters = {}
                for name in ("submitted", "removed", "rejected"):
                    value = raw_counters[name]
                    if (isinstance(value, bool)
                            or not isinstance(value, int)
                            or value < 0):
                        raise ValueError(
                            "counter values must be non-negative integers")
                    counters[name] = value
            except ParticleError as exc:
                raise ParticleError("SNAPSHOT_INVALID", exc.detail) from None
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise ParticleError("SNAPSHOT_INVALID", str(exc)) from None

            self._particles = particles
            self._camera = camera
            self._counters = counters
