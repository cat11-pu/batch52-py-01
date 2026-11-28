"""Deterministic film-grain synthesis scheduling for per-frame grain layers."""

from __future__ import annotations

import threading


class GrainError(ValueError):
    """Raised when a grain request or a configuration change is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class GrainSynthesisScheduler:
    """Generate a repeatable grain layer for any (stream, absolute frame) pair."""

    def __init__(self, seed: int = 0, tile: int = 64, intensity: float = 0.15,
                 chroma: float = 0.5) -> None:
        self.seed = seed
        self.tile = tile
        self.intensity = intensity
        self.chroma = chroma
        self._lock = threading.RLock()

    def configure(self, *, seed: int | None = None, tile: int | None = None,
                  intensity: float | None = None,
                  chroma: float | None = None) -> None:
        raise NotImplementedError

    def seed_for(self, stream_id: str, frame_index: int) -> int:
        raise NotImplementedError

    def frame_grain(self, stream_id: str, frame_index: int, width: int,
                    height: int, luma: list[float] | None = None) -> list[float]:
        raise NotImplementedError

    def luma_weight(self, mean_luma: float) -> float:
        raise NotImplementedError

    def modulate(self, grain: list[float], mean_luma: float) -> list[float]:
        raise NotImplementedError

    def chroma_grain(self, stream_id: str, frame_index: int, width: int,
                     height: int) -> list[float]:
        raise NotImplementedError

    def tile_offsets(self, width: int, height: int) -> list[tuple[int, int]]:
        raise NotImplementedError

    def blend_overlap(self, left: list[float], right: list[float],
                      overlap: int) -> list[float]:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def reset(self) -> None:
        raise NotImplementedError
