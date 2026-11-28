"""Deterministic lightmap chart packing with symmetric padding."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class PackError(ValueError):
    """Raised when a chart table or packing request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ChartSpec:
    """A chart registered for atlas packing, in source pixels."""

    chart_id: str
    width: int
    height: int
    scale: float
    rotatable: bool


@dataclass(frozen=True)
class ChartPlacement:
    """Where a chart landed inside the atlas."""

    chart_id: str
    x: int
    y: int
    width: int
    height: int
    rotated: bool


class LightmapChartPacker:
    """Pack lightmap charts into a fixed-size atlas."""

    def __init__(self, *, padding: int = 2, max_charts: int = 256) -> None:
        self.padding = padding
        self.max_charts = max_charts
        self._lock = threading.RLock()

    def add_chart(self, chart_id: str, w: int, h: int, scale: float = 1.0,
                  rotatable: bool = False) -> ChartSpec:
        raise NotImplementedError

    def remove_chart(self, chart_id: str) -> bool:
        raise NotImplementedError

    def charts(self) -> list[ChartSpec]:
        raise NotImplementedError

    def pack(self, max_size) -> dict[str, ChartPlacement]:
        raise NotImplementedError

    def repack(self, max_size) -> dict[str, ChartPlacement]:
        raise NotImplementedError

    def occupancy(self) -> float:
        raise NotImplementedError

    def assignments(self) -> dict[str, ChartPlacement]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def reset_stats(self) -> None:
        raise NotImplementedError
