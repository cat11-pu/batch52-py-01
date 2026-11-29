"""Greedy voxel face meshing for a single 16-cube chunk."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Callable


class MeshError(ValueError):
    """Raised when a voxel or chunk operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Quad:
    """One axis-aligned greedy quad in chunk-local voxel units."""

    axis: str
    sign: int
    plane: int
    u0: int
    v0: int
    u1: int
    v1: int
    material: int
    ao: int

    def area(self) -> int:
        return (self.u1 - self.u0) * (self.v1 - self.v0)


_AXES = (
    ("x", 0, 1, 2),
    ("y", 1, 0, 2),
    ("z", 2, 0, 1),
)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class VoxelGreedyMesher:
    """Turn voxels into merged, material-aware quads."""

    _VERSION = 1

    def __init__(self, *, chunk_size: int = 16,
                 quad_budget: int = 1024) -> None:
        if not _is_int(chunk_size) or chunk_size < 1:
            raise MeshError("CHUNK_SIZE_INVALID", chunk_size)
        if not _is_int(quad_budget) or quad_budget < 1:
            raise MeshError("BUDGET_INVALID", quad_budget)

        self.chunk_size = chunk_size
        self.quad_budget = quad_budget

        self._lock = threading.RLock()
        self._voxels: dict[tuple[int, int, int], tuple[int, int]] = {}
        self._dirty: set[tuple[int, int, int]] = set()
        self._providers: dict[
            tuple[int, int, int],
            Callable[[tuple[int, int, int], int, int, int], int],
        ] = {}
        self._stats = {
            "builds": 0,
            "quads_emitted": 0,
            "budget_exhausted": 0,
            "quad_budget": quad_budget,
        }

        # A plan is (generation, all quads for the chunk, next quad index).
        self._generation = 0
        self._plans: dict[
            tuple[int, int, int],
            tuple[int, list[Quad], int],
        ] = {}

    # ------------------------------------------------------------------
    # Voxel access

    def _check_coord(self, x: int, y: int, z: int) -> None:
        if (not _is_int(x) or not _is_int(y) or not _is_int(z)
                or not (0 <= x < self.chunk_size)
                or not (0 <= y < self.chunk_size)
                or not (0 <= z < self.chunk_size)):
            raise MeshError("VOXEL_OUT_OF_RANGE", (x, y, z))

    def set_voxel(self, x: int, y: int, z: int, material: int,
                  ao: int = 0) -> None:
        self._check_coord(x, y, z)
        if not _is_int(material) or material < 0:
            raise MeshError("VOXEL_INVALID_MATERIAL", material)
        if not _is_int(ao) or ao < 0:
            raise MeshError("VOXEL_INVALID_AO", ao)

        with self._lock:
            key = (x, y, z)
            if material == 0:
                self._voxels.pop(key, None)
            else:
                self._voxels[key] = (material, ao)
            self._invalidate_plans()

    def get_voxel(self, x: int, y: int, z: int) -> int:
        self._check_coord(x, y, z)
        with self._lock:
            value = self._voxels.get((x, y, z))
            return 0 if value is None else value[0]

    def clear_voxel(self, x: int, y: int, z: int) -> None:
        self._check_coord(x, y, z)
        with self._lock:
            self._voxels.pop((x, y, z), None)
            self._invalidate_plans()

    # ------------------------------------------------------------------
    # Neighbours and dirty chunks

    def neighbor_chunk(self, direction: tuple[int, int, int],
                       provider: Callable[
                           [tuple[int, int, int], int, int, int], int
                       ] | None) -> None:
        key = tuple(direction)
        if len(key) != 3:
            raise MeshError("NEIGHBOR_DIRECTION_INVALID", direction)
        with self._lock:
            if provider is None:
                self._providers.pop(key, None)
            else:
                self._providers[key] = provider
            self._invalidate_plans()

    def mark_dirty(self, chunk_pos: tuple[int, int, int]) -> None:
        with self._lock:
            self._dirty.add(tuple(chunk_pos))

    def dirty(self) -> list[tuple[int, int, int]]:
        with self._lock:
            return sorted(self._dirty)

    # ------------------------------------------------------------------
    # Meshing

    def _invalidate_plans(self) -> None:
        self._generation += 1
        self._plans.clear()

    def _external_materials(
        self,
        chunk_pos: tuple[int, int, int],
        axis_index: int,
        u_index: int,
        v_index: int,
        sign: int,
        providers: Mapping[
            tuple[int, int, int],
            Callable[[tuple[int, int, int], int, int, int], int],
        ],
    ) -> list[list[int]]:
        """Sample the outside face of a chunk boundary."""

        size = self.chunk_size
        offset = [0, 0, 0]
        offset[axis_index] = sign
        direction = tuple(offset)
        neighbour_pos = tuple(
            chunk_pos[i] + offset[i] for i in range(3)
        )
        provider = providers.get(direction)

        fixed = [0, 0, 0]
        fixed[axis_index] = size - 1 if sign < 0 else 0

        materials = [[0] * size for _ in range(size)]
        if provider is None:
            return materials

        for u in range(size):
            for v in range(size):
                coord = list(fixed)
                coord[u_index] = u
                coord[v_index] = v
                material = provider(
                    neighbour_pos, coord[0], coord[1], coord[2],
                )
                materials[u][v] = 0 if material is None else int(material)
        return materials

    def _greedy_plane(
        self,
        grid: list[list[tuple[int, int] | None]],
        axis: str,
        sign: int,
        plane: int,
    ) -> list[Quad]:
        """Merge a rectangular face mask into as few quads as possible."""

        size = self.chunk_size
        quads: list[Quad] = []

        for u in range(size):
            for v in range(size):
                value = grid[u][v]
                if value is None:
                    continue

                u1 = u + 1
                while u1 < size and grid[u1][v] == value:
                    u1 += 1

                v1 = v + 1
                while v1 < size:
                    if any(grid[uu][v1] != value
                           for uu in range(u, u1)):
                        break
                    v1 += 1

                for uu in range(u, u1):
                    for vv in range(v, v1):
                        grid[uu][vv] = None

                material, ao = value
                quads.append(Quad(
                    axis=axis,
                    sign=sign,
                    plane=plane,
                    u0=u,
                    v0=v,
                    u1=u1,
                    v1=v1,
                    material=material,
                    ao=ao,
                ))

        quads.sort(key=lambda quad: (quad.plane, quad.u0, quad.v0))
        return quads

    def _generate_quads(
        self,
        chunk_pos: tuple[int, int, int],
        voxels: Mapping[tuple[int, int, int], tuple[int, int]],
        providers: Mapping[
            tuple[int, int, int],
            Callable[[tuple[int, int, int], int, int, int], int],
        ],
    ) -> list[Quad]:
        size = self.chunk_size
        result: list[Quad] = []

        for axis, axis_index, u_index, v_index in _AXES:
            for sign in (-1, 1):
                if sign < 0:
                    planes = range(size)
                else:
                    planes = range(1, size + 1)

                for plane in planes:
                    coord_axis = plane if sign < 0 else plane - 1
                    neighbour_axis = (
                        coord_axis - 1 if sign < 0 else coord_axis + 1
                    )

                    external = None
                    if ((sign < 0 and neighbour_axis < 0)
                            or (sign > 0 and neighbour_axis >= size)):
                        external = self._external_materials(
                            chunk_pos, axis_index, u_index, v_index,
                            sign, providers,
                        )

                    grid: list[list[tuple[int, int] | None]] = [
                        [None] * size for _ in range(size)
                    ]

                    for u in range(size):
                        for v in range(size):
                            coord = [0, 0, 0]
                            coord[axis_index] = coord_axis
                            coord[u_index] = u
                            coord[v_index] = v
                            value = voxels.get(tuple(coord))
                            if value is None:
                                continue

                            if external is not None:
                                neighbour_material = external[u][v]
                            else:
                                neighbour = list(coord)
                                neighbour[axis_index] = neighbour_axis
                                neighbour_value = voxels.get(
                                    tuple(neighbour)
                                )
                                neighbour_material = (
                                    0 if neighbour_value is None
                                    else neighbour_value[0]
                                )

                            if neighbour_material == 0:
                                grid[u][v] = value

                    result.extend(self._greedy_plane(
                        grid, axis, sign, plane,
                    ))

        return result

    def _get_or_create_plan(
        self,
        chunk_pos: tuple[int, int, int],
    ) -> tuple[list[Quad], int]:
        entry = self._plans.get(chunk_pos)
        if entry is not None and entry[0] == self._generation:
            return entry[1], entry[2]

        while True:
            generation = self._generation
            voxels = dict(self._voxels)
            providers = dict(self._providers)
            quads = self._generate_quads(
                chunk_pos, voxels, providers,
            )
            # A provider is allowed to call back into the mesher.  If that
            # happened, the plan is based on a stale snapshot: rebuild it.
            if generation == self._generation:
                return quads, 0

    def build(self, chunk_pos: tuple[int, int, int]) -> dict:
        chunk_pos = tuple(chunk_pos)
        with self._lock:
            quads, cursor = self._get_or_create_plan(chunk_pos)
            total = len(quads)

            take = min(self.quad_budget, total - cursor)
            emitted = quads[cursor:cursor + take]
            new_cursor = cursor + take
            completed = new_cursor >= total

            if completed:
                self._plans.pop(chunk_pos, None)
                self._dirty.discard(chunk_pos)
            else:
                self._plans[chunk_pos] = (
                    self._generation, quads, new_cursor,
                )
                self._dirty.add(chunk_pos)

            self._stats["builds"] += 1
            self._stats["quads_emitted"] += len(emitted)
            if not completed:
                self._stats["budget_exhausted"] += 1

            return {
                "chunk": chunk_pos,
                "quads": emitted,
                "vertices": len(emitted) * 4,
                "completed": completed,
                "remaining": total - new_cursor,
            }

    # ------------------------------------------------------------------
    # Configuration, statistics and snapshots

    def set_quad_budget(self, n: int) -> None:
        if not _is_int(n) or n < 1:
            raise MeshError("BUDGET_INVALID", n)
        with self._lock:
            self.quad_budget = n
            self._stats["quad_budget"] = n

    def stats(self) -> dict:
        with self._lock:
            return {
                "builds": self._stats["builds"],
                "quads_emitted": self._stats["quads_emitted"],
                "budget_exhausted": self._stats["budget_exhausted"],
                "quad_budget": self.quad_budget,
            }

    def reset_stats(self) -> None:
        with self._lock:
            self._stats = {
                "builds": 0,
                "quads_emitted": 0,
                "budget_exhausted": 0,
                "quad_budget": self.quad_budget,
            }

    def snapshot(self) -> dict:
        with self._lock:
            voxels = [
                [x, y, z, material, ao]
                for (x, y, z), (material, ao)
                in sorted(self._voxels.items())
            ]
            dirty = [list(pos) for pos in sorted(self._dirty)]
            return {
                "version": self._VERSION,
                "chunk_size": self.chunk_size,
                "quad_budget": self.quad_budget,
                "voxels": voxels,
                "dirty": dirty,
            }

    @staticmethod
    def _snapshot_error(detail: object = None) -> MeshError:
        return MeshError("MESH_SNAPSHOT_INVALID", detail)

    def restore(self, state: dict) -> None:
        if not isinstance(state, Mapping):
            raise self._snapshot_error(state)

        required = {
            "version", "chunk_size", "quad_budget", "voxels", "dirty",
        }
        if not required.issubset(state):
            raise self._snapshot_error("missing keys")

        version = state["version"]
        chunk_size = state["chunk_size"]
        quad_budget = state["quad_budget"]
        raw_voxels = state["voxels"]
        raw_dirty = state["dirty"]

        if version != self._VERSION:
            raise self._snapshot_error("unsupported version")
        if not _is_int(chunk_size) or chunk_size < 1:
            raise self._snapshot_error("chunk_size")
        if not _is_int(quad_budget) or quad_budget < 1:
            raise self._snapshot_error("quad_budget")
        if not isinstance(raw_voxels, (list, tuple)):
            raise self._snapshot_error("voxels")
        if not isinstance(raw_dirty, (list, tuple)):
            raise self._snapshot_error("dirty")

        voxels: dict[tuple[int, int, int], tuple[int, int]] = {}
        for entry in raw_voxels:
            if not isinstance(entry, (list, tuple)) or len(entry) != 5:
                raise self._snapshot_error("voxel entry")
            x, y, z, material, ao = entry
            if (not _is_int(x) or not _is_int(y) or not _is_int(z)
                    or not (0 <= x < chunk_size)
                    or not (0 <= y < chunk_size)
                    or not (0 <= z < chunk_size)):
                raise self._snapshot_error("voxel coordinate")
            if not _is_int(material) or material < 0:
                raise self._snapshot_error("voxel material")
            if not _is_int(ao) or ao < 0:
                raise self._snapshot_error("voxel ao")
            key = (x, y, z)
            if key in voxels:
                raise self._snapshot_error("duplicate voxel")
            if material != 0:
                voxels[key] = (material, ao)

        dirty: set[tuple[int, int, int]] = set()
        for entry in raw_dirty:
            if not isinstance(entry, (list, tuple)) or len(entry) != 3:
                raise self._snapshot_error("dirty entry")
            if not all(_is_int(value) for value in entry):
                raise self._snapshot_error("dirty coordinate")
            dirty.add((entry[0], entry[1], entry[2]))

        with self._lock:
            self.chunk_size = chunk_size
            self.quad_budget = quad_budget
            self._voxels = voxels
            self._dirty = dirty
            self._stats["quad_budget"] = quad_budget
            self._invalidate_plans()
