"""Floating origin rebasing for a large open world.

The renderer, the terrain streaming pass and the network layer share this
registry: it owns the render origin, keeps entity local coordinates in sync
and answers distance driven queries (culling, streaming level).
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from numbers import Number

SNAPSHOT_VERSION = 1

COUNTER_KEYS = ("registered", "unregistered", "rebases", "rejected")

LOD_BANDS = ((250.0, 0), (1000.0, 1), (4000.0, 2))
MAX_LOD = 3

SNAPSHOT_KEYS = {"version", "origin", "epoch", "entities", "counters"}
ENTITY_KEYS = {"entity", "pos", "radius", "lod_bias", "registered_epoch"}

INVALID_REQUEST = "REBASE_INVALID_REQUEST"
DUPLICATE_ENTITY = "REBASE_DUPLICATE_ENTITY"
UNKNOWN_ENTITY = "REBASE_UNKNOWN_ENTITY"
CAPACITY_EXCEEDED = "REBASE_CAPACITY_EXCEEDED"
SNAPSHOT_INVALID = "REBASE_SNAPSHOT_INVALID"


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


def _coerce_vector(value) -> tuple:
    if not isinstance(value, (tuple, list)) or len(value) != 3:
        raise ValueError("expected a three-component position")
    result = []
    for component in value:
        if isinstance(component, bool) or not isinstance(component, Number):
            raise ValueError("position components must be finite numbers")
        try:
            number = float(component)
        except (OverflowError, TypeError, ValueError) as exc:
            raise ValueError("position components must be finite numbers") from exc
        if not math.isfinite(number):
            raise ValueError("position components must be finite numbers")
        result.append(number)
    return tuple(result)


def _coerce_nonnegative(value, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Number):
        raise ValueError("%s must be a finite non-negative number" % label)
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError) as exc:
        raise ValueError("%s must be a finite non-negative number" % label) from exc
    if not math.isfinite(number) or number < 0.0:
        raise ValueError("%s must be a finite non-negative number" % label)
    return number


def _coerce_entity(value) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("entity must be a non-empty string")
    return value


def _coerce_lod_bias(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("lod_bias must be an integer")
    return value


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

    def _reject(self, code: str, detail: object = None):
        self._counters["rejected"] += 1
        raise RebaseError(code, detail)

    def _record(self, entity: str) -> EntityRecord:
        if not isinstance(entity, str) or entity not in self._entities:
            self._reject(UNKNOWN_ENTITY, entity)
        return self._entities[entity]

    def register(self, entity: str, pos, *, radius: float = 0.0,
                 lod_bias: int = 0) -> EntityRecord:
        with self._lock:
            try:
                entity = _coerce_entity(entity)
                position = _coerce_vector(pos)
                radius = _coerce_nonnegative(radius, "radius")
                lod_bias = _coerce_lod_bias(lod_bias)
            except ValueError as exc:
                self._reject(INVALID_REQUEST, str(exc))

            if entity in self._entities:
                self._reject(DUPLICATE_ENTITY, entity)
            if len(self._entities) >= self.max_entities:
                self._reject(CAPACITY_EXCEEDED, self.max_entities)

            local = (
                position[0] - self._origin[0],
                position[1] - self._origin[1],
                position[2] - self._origin[2],
            )
            record = EntityRecord(
                entity=entity,
                pos=local,
                radius=radius,
                lod_bias=lod_bias,
                registered_epoch=self._epoch,
            )
            self._entities[entity] = record
            self._counters["registered"] += 1
            return record

    def unregister(self, entity: str) -> int:
        with self._lock:
            if not isinstance(entity, str) or entity not in self._entities:
                return 0
            del self._entities[entity]
            self._counters["unregistered"] += 1
            return 1

    def maybe_rebase(self, camera_pos):
        with self._lock:
            try:
                camera = _coerce_vector(camera_pos)
            except ValueError as exc:
                self._reject(INVALID_REQUEST, str(exc))

            offset_x = camera[0] - self._origin[0]
            offset_z = camera[2] - self._origin[2]
            trigger_distance = self.threshold + self.hysteresis
            if max(abs(offset_x), abs(offset_z)) <= trigger_distance:
                return None

            offset = (offset_x, 0.0, offset_z)
            shifted = {}
            for entity, record in self._entities.items():
                shifted[entity] = EntityRecord(
                    entity=record.entity,
                    pos=(
                        record.pos[0] - offset_x,
                        record.pos[1],
                        record.pos[2] - offset_z,
                    ),
                    radius=record.radius,
                    lod_bias=record.lod_bias,
                    registered_epoch=record.registered_epoch,
                )
            self._entities = shifted
            self._origin = (camera[0], self._origin[1], camera[2])
            self._epoch += 1
            self._counters["rebases"] += 1
            return offset

    def render_pos(self, entity: str) -> tuple:
        with self._lock:
            return self._record(entity).pos

    def world_pos(self, entity: str) -> tuple:
        with self._lock:
            record = self._record(entity)
            return (
                record.pos[0] + self._origin[0],
                record.pos[1] + self._origin[1],
                record.pos[2] + self._origin[2],
            )

    def camera_render_pos(self, camera_pos) -> tuple:
        with self._lock:
            try:
                camera = _coerce_vector(camera_pos)
            except ValueError as exc:
                self._reject(INVALID_REQUEST, str(exc))
            return (
                camera[0] - self._origin[0],
                camera[1] - self._origin[1],
                camera[2] - self._origin[2],
            )

    def bounds(self, entity: str):
        with self._lock:
            record = self._record(entity)
            x, y, z = record.pos
            radius = record.radius
            return (
                (x - radius, y - radius, z - radius),
                (x + radius, y + radius, z + radius),
            )

    def visible(self, camera_pos, cull_distance: float) -> tuple:
        with self._lock:
            try:
                camera = _coerce_vector(camera_pos)
                cull_distance = _coerce_nonnegative(cull_distance, "cull_distance")
            except ValueError as exc:
                self._reject(INVALID_REQUEST, str(exc))

            camera_render = (
                camera[0] - self._origin[0],
                camera[1] - self._origin[1],
                camera[2] - self._origin[2],
            )
            visible = []
            for entity, record in self._entities.items():
                x, y, z = record.pos
                radius = record.radius
                minimum = (x - radius, y - radius, z - radius)
                maximum = (x + radius, y + radius, z + radius)
                delta = []
                for value, low, high in zip(camera_render, minimum, maximum):
                    if value < low:
                        delta.append(low - value)
                    elif value > high:
                        delta.append(value - high)
                    else:
                        delta.append(0.0)
                distance = math.hypot(*delta)
                if distance == 0.0:
                    distance = radius / 2.0
                if distance <= cull_distance:
                    visible.append((distance, entity))
            visible.sort(key=lambda item: (item[0], item[1]))
            return tuple(entity for _, entity in visible)

    def lod_of(self, entity: str) -> int:
        with self._lock:
            record = self._record(entity)
            distance = math.hypot(*record.pos)
            level = MAX_LOD
            for limit, candidate in LOD_BANDS:
                if distance < limit:
                    level = candidate
                    break
            return min(MAX_LOD, max(0, level + record.lod_bias))

    def origin(self) -> tuple:
        with self._lock:
            return self._origin

    def origin_epoch(self) -> int:
        with self._lock:
            return self._epoch

    def entities(self) -> tuple:
        with self._lock:
            return tuple(sorted(self._entities))

    def snapshot(self) -> dict:
        with self._lock:
            entities = []
            for name in sorted(self._entities):
                record = self._entities[name]
                entities.append({
                    "entity": record.entity,
                    "pos": list(record.pos),
                    "radius": record.radius,
                    "lod_bias": record.lod_bias,
                    "registered_epoch": record.registered_epoch,
                })
            return {
                "version": SNAPSHOT_VERSION,
                "origin": list(self._origin),
                "epoch": self._epoch,
                "entities": entities,
                "counters": dict(self._counters),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                origin, epoch, records, counters = self._parse_snapshot(state)
            except RebaseError:
                self._counters["rejected"] += 1
                raise
            except Exception as exc:
                self._counters["rejected"] += 1
                raise RebaseError(SNAPSHOT_INVALID, str(exc)) from exc

            if len(records) > self.max_entities:
                self._counters["rejected"] += 1
                raise RebaseError(CAPACITY_EXCEEDED, self.max_entities)

            self._origin = origin
            self._epoch = epoch
            self._entities = records
            self._counters = counters
            return None

    @staticmethod
    def _parse_snapshot(state):
        if not isinstance(state, dict) or set(state) != SNAPSHOT_KEYS:
            raise RebaseError(SNAPSHOT_INVALID, "invalid snapshot fields")
        if (isinstance(state["version"], bool)
                or state["version"] != SNAPSHOT_VERSION):
            raise RebaseError(SNAPSHOT_INVALID, "unsupported snapshot version")
        try:
            origin = _coerce_vector(state["origin"])
        except ValueError as exc:
            raise RebaseError(SNAPSHOT_INVALID, str(exc)) from exc
        epoch = state["epoch"]
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 0:
            raise RebaseError(SNAPSHOT_INVALID, "invalid epoch")

        counter_source = state["counters"]
        if (not isinstance(counter_source, dict)
                or set(counter_source) != set(COUNTER_KEYS)):
            raise RebaseError(SNAPSHOT_INVALID, "invalid counters")
        counters = {}
        for key in COUNTER_KEYS:
            value = counter_source[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise RebaseError(SNAPSHOT_INVALID, "invalid counters")
            counters[key] = value

        entity_source = state["entities"]
        if not isinstance(entity_source, list):
            raise RebaseError(SNAPSHOT_INVALID, "entities must be a list")
        records = {}
        for row in entity_source:
            if not isinstance(row, dict) or set(row) != ENTITY_KEYS:
                raise RebaseError(SNAPSHOT_INVALID, "invalid entity row")
            try:
                entity = _coerce_entity(row["entity"])
                position = _coerce_vector(row["pos"])
                radius = _coerce_nonnegative(row["radius"], "radius")
                lod_bias = _coerce_lod_bias(row["lod_bias"])
            except ValueError as exc:
                raise RebaseError(SNAPSHOT_INVALID, str(exc)) from exc
            registered_epoch = row["registered_epoch"]
            if (isinstance(registered_epoch, bool)
                    or not isinstance(registered_epoch, int)
                    or registered_epoch < 0):
                raise RebaseError(
                    SNAPSHOT_INVALID, "invalid registered_epoch"
                )
            if entity in records:
                raise RebaseError(SNAPSHOT_INVALID, "duplicate entity")
            records[entity] = EntityRecord(
                entity=entity,
                pos=position,
                radius=radius,
                lod_bias=lod_bias,
                registered_epoch=registered_epoch,
            )
        return origin, epoch, records, counters

    def stats(self) -> dict:
        with self._lock:
            result = {
                "entities": len(self._entities),
                "registered": self._counters["registered"],
                "unregistered": self._counters["unregistered"],
                "rebases": self._counters["rebases"],
                "rejected": self._counters["rejected"],
                "origin_epoch": self._epoch,
            }
            return result
