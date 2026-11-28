"""Tolerance-based vertex welding with attribute-aware merge rules."""

from __future__ import annotations

import threading


class WeldError(ValueError):
    """Raised when a weld request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class MeshWeldDeduper:
    """Merge nearby vertices and remap triangle indices."""

    def __init__(self, *, max_influences: int = 4,
                 uv_threshold: float = 1e-4,
                 normal_threshold: float = 1e-3) -> None:
        self.max_influences = max_influences
        self.uv_threshold = uv_threshold
        self.normal_threshold = normal_threshold
        self._lock = threading.RLock()

    def weld(self, vertices, indices, epsilon: float) -> dict:
        raise NotImplementedError

    def bounds(self, vertices) -> tuple:
        raise NotImplementedError

    def normalize_weights(self, weights) -> list:
        raise NotImplementedError

    def grid_cell(self, pos, epsilon: float) -> tuple[int, int, int]:
        raise NotImplementedError

    def set_max_influences(self, n: int) -> None:
        raise NotImplementedError

    def config(self) -> dict:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def reset_stats(self) -> None:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
