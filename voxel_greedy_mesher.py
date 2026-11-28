"""Greedy voxel face meshing for a single 16-cube chunk."""

from __future__ import annotations

import threading
from dataclasses import dataclass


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


class VoxelGreedyMesher:
    """Turn voxels into merged, material-aware quads."""

    def __init__(self, *, chunk_size: int = 16,
                 quad_budget: int = 1024) -> None:
        self.chunk_size = chunk_size
        self.quad_budget = quad_budget
        self._lock = threading.RLock()

    def set_voxel(self, x: int, y: int, z: int, material: int,
                  ao: int = 0) -> None:
        raise NotImplementedError

    def get_voxel(self, x: int, y: int, z: int) -> int:
        raise NotImplementedError

    def clear_voxel(self, x: int, y: int, z: int) -> None:
        raise NotImplementedError

    def neighbor_chunk(self, direction: tuple[int, int, int], provider) -> None:
        raise NotImplementedError

    def mark_dirty(self, chunk_pos: tuple[int, int, int]) -> None:
        raise NotImplementedError

    def dirty(self) -> list[tuple[int, int, int]]:
        raise NotImplementedError

    def build(self, chunk_pos: tuple[int, int, int]) -> dict:
        raise NotImplementedError

    def set_quad_budget(self, n: int) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def reset_stats(self) -> None:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
