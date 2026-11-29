"""Tolerance-based vertex welding with attribute-aware merge rules."""

from __future__ import annotations

import copy
import math
import numbers
import threading
from collections.abc import Sequence


_SNAPSHOT_VERSION = 1


class WeldError(ValueError):
    """Raised when a weld request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def _is_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


def _vector(value: object, size: int | None = None,
            minimum_size: int | None = None) -> tuple[float, ...] | None:
    if isinstance(value, (str, bytes, bytearray)):
        return None
    if not isinstance(value, Sequence):
        return None
    if size is not None and len(value) != size:
        return None
    if minimum_size is not None and len(value) < minimum_size:
        return None
    if not all(_is_number(component) for component in value):
        return None
    return tuple(float(component) for component in value)


def _position(value: object) -> tuple[float, float, float] | None:
    result = _vector(value, size=3)
    if result is None:
        return None
    return result  # type: ignore[return-value]


def _validate_epsilon(value: object) -> float:
    if not _is_number(value) or float(value) <= 0.0:
        raise WeldError("WELD_INVALID_EPSILON", value)
    return float(value)


def _validate_vertices(vertices: object) -> list[tuple[float, float, float]]:
    if not isinstance(vertices, list) or not vertices:
        raise WeldError("WELD_INVALID_MESH", "vertices must be a non-empty list")

    positions: list[tuple[float, float, float]] = []
    for index, vertex in enumerate(vertices):
        if not isinstance(vertex, dict) or "pos" not in vertex:
            raise WeldError("WELD_INVALID_MESH", index)
        position = _position(vertex["pos"])
        if position is None:
            raise WeldError("WELD_INVALID_MESH", index)

        if "uv" in vertex and _vector(vertex["uv"], minimum_size=2) is None:
            raise WeldError("WELD_INVALID_MESH", index)
        if "normal" in vertex and _vector(vertex["normal"], size=3) is None:
            raise WeldError("WELD_INVALID_MESH", index)
        positions.append(position)

    return positions


def _validate_indices(indices: object, vertex_count: int) -> list[int]:
    if not isinstance(indices, (list, tuple)):
        raise WeldError("WELD_INVALID_INDEX_MESH", "indices must be a list")
    if len(indices) % 3 != 0:
        raise WeldError("WELD_INVALID_INDEX_MESH", len(indices))

    result: list[int] = []
    for index in indices:
        if isinstance(index, bool) or not isinstance(index, int):
            raise WeldError("WELD_INVALID_INDEX", index)
        if index < 0 or index >= vertex_count:
            raise WeldError("WELD_INVALID_INDEX", index)
        result.append(index)
    return result


def _distance(left: Sequence[float], right: Sequence[float]) -> float:
    return math.dist(left, right)


def _bounds_from_positions(
    positions: Sequence[Sequence[float]],
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    if not positions:
        raise WeldError("WELD_INVALID_MESH", "vertices must not be empty")
    minimum = tuple(min(position[axis] for position in positions)
                    for axis in range(3))
    maximum = tuple(max(position[axis] for position in positions)
                    for axis in range(3))
    return minimum, maximum


class MeshWeldDeduper:
    """Merge nearby vertices and remap triangle indices."""

    def __init__(self, *, max_influences: int = 4,
                 uv_threshold: float = 1e-4,
                 normal_threshold: float = 1e-3) -> None:
        if not self._valid_influence_count(max_influences):
            raise WeldError("WELD_INVALID_INFLUENCES", max_influences)
        if not self._valid_threshold(uv_threshold):
            raise WeldError("WELD_INVALID_EPSILON", uv_threshold)
        if not self._valid_threshold(normal_threshold):
            raise WeldError("WELD_INVALID_EPSILON", normal_threshold)

        self.max_influences = int(max_influences)
        self.uv_threshold = float(uv_threshold)
        self.normal_threshold = float(normal_threshold)
        self._lock = threading.RLock()
        self._stats = {
            "welds": 0,
            "vertices_in": 0,
            "vertices_out": 0,
            "removed": 0,
        }

    @staticmethod
    def _valid_influence_count(value: object) -> bool:
        return (isinstance(value, int) and not isinstance(value, bool)
                and value >= 1)

    @staticmethod
    def _valid_threshold(value: object) -> bool:
        return _is_number(value) and float(value) >= 0.0

    @staticmethod
    def _seam_value(vertex: dict) -> object:
        seam = vertex.get("seam", False)
        return False if seam is None else seam

    @classmethod
    def _attributes_compatible(cls, left: dict, right: dict,
                               uv_threshold: float,
                               normal_threshold: float) -> bool:
        if cls._seam_value(left) != cls._seam_value(right):
            return False

        if "uv" in left and "uv" in right:
            left_uv = _vector(left["uv"], minimum_size=2)
            right_uv = _vector(right["uv"], minimum_size=2)
            if (left_uv is None or right_uv is None
                    or len(left_uv) != len(right_uv)
                    or _distance(left_uv, right_uv) > uv_threshold):
                return False

        if "normal" in left and "normal" in right:
            left_normal = _vector(left["normal"], size=3)
            right_normal = _vector(right["normal"], size=3)
            if (left_normal is None or right_normal is None
                    or _distance(left_normal, right_normal)
                    > normal_threshold):
                return False

        return True

    def weld(self, vertices, indices, epsilon: float) -> dict:
        epsilon = _validate_epsilon(epsilon)
        positions = _validate_vertices(vertices)
        triangle_indices = _validate_indices(indices, len(vertices))

        with self._lock:
            uv_threshold = self.uv_threshold
            normal_threshold = self.normal_threshold
            cells: dict[tuple[int, int, int], list[int]] = {}
            output_vertices: list[dict] = []
            output_positions: list[tuple[float, float, float]] = []
            remap = [0] * len(vertices)

            for index, vertex in enumerate(vertices):
                position = positions[index]
                cell = (
                    math.floor(position[0] / epsilon),
                    math.floor(position[1] / epsilon),
                    math.floor(position[2] / epsilon),
                )

                best: int | None = None
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        for dz in (-1, 0, 1):
                            candidates = cells.get(
                                (cell[0] + dx, cell[1] + dy, cell[2] + dz),
                                (),
                            )
                            for candidate in candidates:
                                if best is not None and candidate >= best:
                                    continue
                                candidate_position = output_positions[candidate]
                                if math.dist(
                                        position, candidate_position
                                ) > epsilon:
                                    continue
                                if not self._attributes_compatible(
                                        vertex, output_vertices[candidate],
                                        uv_threshold, normal_threshold):
                                    continue
                                best = candidate

                if best is None:
                    best = len(output_vertices)
                    output_vertices.append(copy.deepcopy(vertex))
                    output_positions.append(position)
                    cells.setdefault(cell, []).append(best)
                remap[index] = best

            welded_indices: list[int] = []
            removed_triangles = 0
            for offset in range(0, len(triangle_indices), 3):
                first = remap[triangle_indices[offset]]
                second = remap[triangle_indices[offset + 1]]
                third = remap[triangle_indices[offset + 2]]
                if first == second == third:
                    removed_triangles += 1
                else:
                    welded_indices.extend((first, second, third))

            result_bounds = _bounds_from_positions(output_positions)
            self._stats["welds"] += 1
            self._stats["vertices_in"] += len(vertices)
            self._stats["vertices_out"] += len(output_vertices)
            self._stats["removed"] += removed_triangles
            welded = len(vertices) - len(output_vertices)

            return {
                "vertices": output_vertices,
                "indices": welded_indices,
                "welded": welded,
                "removed_triangles": removed_triangles,
                "bounds": result_bounds,
            }

    def bounds(self, vertices) -> tuple:
        positions = _validate_vertices(vertices)
        return _bounds_from_positions(positions)

    def normalize_weights(self, weights) -> list:
        with self._lock:
            if not isinstance(weights, list):
                raise WeldError("WELD_INVALID_WEIGHTS", "weights must be a list")

            totals: dict[str, float] = {}
            for item in weights:
                if not isinstance(item, (list, tuple)) or len(item) != 2:
                    raise WeldError("WELD_INVALID_WEIGHTS", item)
                bone, weight = item
                if not isinstance(bone, str) or not _is_number(weight):
                    raise WeldError("WELD_INVALID_WEIGHTS", item)
                totals[bone] = totals.get(bone, 0.0) + float(weight)

            positive = [(bone, weight) for bone, weight in totals.items()
                        if weight > 0.0]
            if not positive:
                raise WeldError("WELD_INVALID_WEIGHTS", weights)

            positive.sort(key=lambda item: (-item[1], item[0]))
            positive = positive[:self.max_influences]
            try:
                total = math.fsum(weight for _, weight in positive)
            except OverflowError as exc:
                raise WeldError("WELD_INVALID_WEIGHTS", weights) from exc
            if not math.isfinite(total) or total <= 0.0:
                raise WeldError("WELD_INVALID_WEIGHTS", weights)

            return [(bone, weight / total) for bone, weight in positive]

    def grid_cell(self, pos, epsilon: float) -> tuple[int, int, int]:
        epsilon = _validate_epsilon(epsilon)
        position = _position(pos)
        if position is None:
            raise WeldError("WELD_INVALID_MESH", pos)
        return (
            math.floor(position[0] / epsilon),
            math.floor(position[1] / epsilon),
            math.floor(position[2] / epsilon),
        )

    def set_max_influences(self, n: int) -> None:
        if not self._valid_influence_count(n):
            raise WeldError("WELD_INVALID_INFLUENCES", n)
        with self._lock:
            self.max_influences = int(n)

    def config(self) -> dict:
        with self._lock:
            return {
                "max_influences": self.max_influences,
                "uv_threshold": self.uv_threshold,
                "normal_threshold": self.normal_threshold,
            }

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def reset_stats(self) -> None:
        with self._lock:
            for key in self._stats:
                self._stats[key] = 0

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": _SNAPSHOT_VERSION,
                "max_influences": self.max_influences,
                "uv_threshold": self.uv_threshold,
                "normal_threshold": self.normal_threshold,
                "stats": copy.deepcopy(self._stats),
            }

    def restore(self, state: dict) -> None:
        if not isinstance(state, dict):
            raise WeldError("WELD_SNAPSHOT_INVALID", state)

        required = {
            "version",
            "max_influences",
            "uv_threshold",
            "normal_threshold",
            "stats",
        }
        if set(state) != required:
            raise WeldError("WELD_SNAPSHOT_INVALID", state)

        version = state["version"]
        max_influences = state["max_influences"]
        uv_threshold = state["uv_threshold"]
        normal_threshold = state["normal_threshold"]
        stats = state["stats"]
        stat_keys = {"welds", "vertices_in", "vertices_out", "removed"}

        if (isinstance(version, bool) or not isinstance(version, int)
                or version != _SNAPSHOT_VERSION):
            raise WeldError("WELD_SNAPSHOT_INVALID", "version")
        if not self._valid_influence_count(max_influences):
            raise WeldError("WELD_SNAPSHOT_INVALID", "max_influences")
        if not self._valid_threshold(uv_threshold):
            raise WeldError("WELD_SNAPSHOT_INVALID", "uv_threshold")
        if not self._valid_threshold(normal_threshold):
            raise WeldError("WELD_SNAPSHOT_INVALID", "normal_threshold")
        if not isinstance(stats, dict) or set(stats) != stat_keys:
            raise WeldError("WELD_SNAPSHOT_INVALID", "stats")
        if any(isinstance(stats[key], bool)
               or not isinstance(stats[key], int)
               or stats[key] < 0
               for key in stat_keys):
            raise WeldError("WELD_SNAPSHOT_INVALID", "stats")

        with self._lock:
            self.max_influences = int(max_influences)
            self.uv_threshold = float(uv_threshold)
            self.normal_threshold = float(normal_threshold)
            self._stats = {key: int(stats[key]) for key in stat_keys}
