"""Fur shell LOD building: shell ladder, normalized density and shadow shell budget.

Fur is approximated with concentric shells. The shell count follows the LOD
level, every layer samples the density normalized over the whole shell stack,
and the alpha coverage has to fade out towards the outer tip. Wind is applied
per layer with a phase that advances with the layer index so the stack bends
instead of translating as one rigid block.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass

LOD_COUNT = 4


class FurShellError(ValueError):
    """Raised when a shell build is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ShellLayer:
    index: int
    height: float
    density: float
    alpha: float
    offset: tuple


@dataclass(frozen=True)
class ShellBuild:
    lod: int
    shell_count: int
    spacing: float
    shell_length: float
    shells: tuple
    overdraw: int


class FurShellLodBuilder:
    """Build the shell stack for a LOD, track wind state and snapshot it."""

    def __init__(self, *, shell_count: int = 16, min_shells: int = 2,
                 max_shells: int = 32, shell_length: float = 0.08,
                 base_density: float = 1.0, alpha_threshold: float = 0.35,
                 max_shadow_shells: int = 4,
                 shadow_budget_ratio: float = 0.25,
                 overdraw_budget: int = 96,
                 wind_strength: float = 0.0,
                 wind_direction: tuple = (1.0, 0.0)) -> None:
        self.shell_count = shell_count
        self.min_shells = min_shells
        self.max_shells = max_shells
        self.shell_length = shell_length
        self.base_density = base_density
        self.alpha_threshold = alpha_threshold
        self.max_shadow_shells = max_shadow_shells
        self.shadow_budget_ratio = shadow_budget_ratio
        self.overdraw_budget = overdraw_budget
        self.wind_strength = wind_strength
        self.wind_direction = wind_direction
        self._lod = 0
        self._lod_switches = 0
        self._builds = 0
        self._overdraw_peak = 0
        self._lock = threading.RLock()

    def shell_count_for_lod(self, lod: int) -> int:
        raise NotImplementedError

    def build_shells(self, lod: int | None = None, *, wind_phase: float = 0.0) -> ShellBuild:
        raise NotImplementedError

    def density_for_layer(self, layer: int, count: int) -> float:
        raise NotImplementedError

    def alpha_for_layer(self, layer: int, count: int) -> float:
        raise NotImplementedError

    def should_discard(self, alpha: float) -> bool:
        raise NotImplementedError

    def wind_offset(self, layer: int, count: int, wind_phase: float = 0.0) -> tuple:
        raise NotImplementedError

    def shadow_shells(self, lod: int) -> int:
        raise NotImplementedError

    def overdraw_cost(self, lod: int) -> int:
        raise NotImplementedError

    def set_lod(self, lod: int) -> None:
        raise NotImplementedError

    def set_wind(self, strength: float, direction: tuple = (1.0, 0.0)) -> None:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
