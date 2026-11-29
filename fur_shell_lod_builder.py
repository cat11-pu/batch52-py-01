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

# Per-layer wind phase step so the shell stack bends instead of translating.
WIND_PHASE_STEP = math.pi / 8.0
# Fullscreen tap cost charged per shell for overdraw accounting.
OVERDRAW_TAPS_PER_SHELL = 4

_SNAPSHOT_FIELDS = (
    "lod",
    "shell_count",
    "shell_length",
    "alpha_threshold",
    "wind_strength",
    "wind_direction",
    "stats",
)
_SNAPSHOT_STAT_FIELDS = ("lod_switches", "builds", "overdraw_peak")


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
        self._lock = threading.RLock()
        self._validate_shell_config(
            shell_count=shell_count, min_shells=min_shells,
            max_shells=max_shells, shell_length=shell_length,
            base_density=base_density, alpha_threshold=alpha_threshold,
            max_shadow_shells=max_shadow_shells,
            shadow_budget_ratio=shadow_budget_ratio,
            overdraw_budget=overdraw_budget)
        self._validate_wind(wind_strength, wind_direction)
        self.shell_count = shell_count
        self.min_shells = min_shells
        self.max_shells = max_shells
        self.shell_length = float(shell_length)
        self.base_density = float(base_density)
        self.alpha_threshold = float(alpha_threshold)
        self.max_shadow_shells = max_shadow_shells
        self.shadow_budget_ratio = float(shadow_budget_ratio)
        self.overdraw_budget = overdraw_budget
        self.wind_strength = float(wind_strength)
        self.wind_direction = (float(wind_direction[0]),
                               float(wind_direction[1]))
        self._lod = 0
        self._lod_switches = 0
        self._builds = 0
        self._overdraw_peak = 0

    # ------------------------------------------------------------------
    # validation helpers

    @staticmethod
    def _is_int(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    @staticmethod
    def _is_num(value: object) -> bool:
        return (isinstance(value, (int, float))
                and not isinstance(value, bool) and math.isfinite(value))

    @classmethod
    def _validate_shell_config(cls, *, shell_count, min_shells, max_shells,
                               shell_length, base_density, alpha_threshold,
                               max_shadow_shells, shadow_budget_ratio,
                               overdraw_budget) -> None:
        if not (cls._is_int(shell_count) and cls._is_int(min_shells)
                and cls._is_int(max_shells)):
            raise FurShellError("FUR_INVALID_SHELLS", "shell counts must be int")
        if min_shells < 1 or max_shells < min_shells:
            raise FurShellError("FUR_INVALID_SHELLS", "bad min/max shells")
        if not min_shells <= shell_count <= max_shells:
            raise FurShellError("FUR_INVALID_SHELLS", "shell_count out of range")
        if not cls._is_num(shell_length) or shell_length <= 0.0:
            raise FurShellError("FUR_INVALID_SHELLS", "bad shell_length")
        if not cls._is_num(base_density) or base_density <= 0.0:
            raise FurShellError("FUR_INVALID_SHELLS", "bad base_density")
        if not cls._is_num(alpha_threshold) or not 0.0 <= alpha_threshold <= 1.0:
            raise FurShellError("FUR_INVALID_SHELLS", "bad alpha_threshold")
        if not cls._is_int(max_shadow_shells) or max_shadow_shells < 1:
            raise FurShellError("FUR_INVALID_SHELLS", "bad max_shadow_shells")
        if (not cls._is_num(shadow_budget_ratio)
                or not 0.0 < shadow_budget_ratio <= 1.0):
            raise FurShellError("FUR_INVALID_SHELLS", "bad shadow_budget_ratio")
        if not cls._is_int(overdraw_budget) or overdraw_budget < 1:
            raise FurShellError("FUR_INVALID_SHELLS", "bad overdraw_budget")

    @classmethod
    def _validate_wind(cls, strength, direction) -> None:
        if not cls._is_num(strength) or strength < 0.0:
            raise FurShellError("FUR_INVALID_WIND", "bad wind_strength")
        if (not isinstance(direction, (tuple, list)) or len(direction) != 2
                or not all(cls._is_num(axis) for axis in direction)):
            raise FurShellError("FUR_INVALID_WIND", "bad wind_direction")
        if math.hypot(float(direction[0]), float(direction[1])) <= 0.0:
            raise FurShellError("FUR_INVALID_WIND", "zero wind_direction")

    @classmethod
    def _validate_lod(cls, lod) -> None:
        if not cls._is_int(lod) or not 0 <= lod < LOD_COUNT:
            raise FurShellError("FUR_INVALID_LOD", lod)

    def _check_shell_config(self) -> None:
        self._validate_shell_config(
            shell_count=self.shell_count, min_shells=self.min_shells,
            max_shells=self.max_shells, shell_length=self.shell_length,
            base_density=self.base_density,
            alpha_threshold=self.alpha_threshold,
            max_shadow_shells=self.max_shadow_shells,
            shadow_budget_ratio=self.shadow_budget_ratio,
            overdraw_budget=self.overdraw_budget)

    @staticmethod
    def _check_layer(layer, count) -> None:
        if (not FurShellLodBuilder._is_int(layer)
                or not FurShellLodBuilder._is_int(count)
                or count < 1 or not 0 <= layer < count):
            raise FurShellError("FUR_INVALID_SHELLS", (layer, count))

    # ------------------------------------------------------------------
    # shell ladder

    def shell_count_for_lod(self, lod: int) -> int:
        with self._lock:
            self._validate_lod(lod)
            self._check_shell_config()
            count = self.shell_count >> lod
            return max(self.min_shells, min(self.max_shells, count))

    def build_shells(self, lod: int | None = None, *, wind_phase: float = 0.0) -> ShellBuild:
        with self._lock:
            if lod is None:
                lod = self._lod
            self._validate_lod(lod)
            self._check_shell_config()
            self._validate_wind(self.wind_strength, self.wind_direction)
            if not self._is_num(wind_phase):
                raise FurShellError("FUR_INVALID_WIND", "bad wind_phase")
            count = self.shell_count_for_lod(lod)
            spacing = self.shell_length / count
            overdraw = self.overdraw_cost(lod)
            if overdraw > self.overdraw_budget:
                raise FurShellError("FUR_OVERDRAW_BUDGET", overdraw)
            shells = tuple(
                ShellLayer(
                    index=index,
                    height=(index + 1) * spacing,
                    density=self.density_for_layer(index, count),
                    alpha=self.alpha_for_layer(index, count),
                    offset=self.wind_offset(index, count, wind_phase),
                )
                for index in range(count)
            )
            self._builds += 1
            self._overdraw_peak = max(self._overdraw_peak, overdraw)
            return ShellBuild(
                lod=lod,
                shell_count=count,
                spacing=spacing,
                shell_length=self.shell_length,
                shells=shells,
                overdraw=overdraw,
            )

    def density_for_layer(self, layer: int, count: int) -> float:
        with self._lock:
            self._check_layer(layer, count)
            weights = [self.base_density * (count - index)
                       for index in range(count)]
            total = sum(weights)
            return weights[layer] / total

    def alpha_for_layer(self, layer: int, count: int) -> float:
        with self._lock:
            self._check_layer(layer, count)
            if count == 1:
                return 1.0
            return 1.0 - layer / (count - 1)

    def should_discard(self, alpha: float) -> bool:
        with self._lock:
            self._check_shell_config()
            if not self._is_num(alpha):
                raise FurShellError("FUR_INVALID_SHELLS", "bad alpha")
            return alpha < self.alpha_threshold

    def wind_offset(self, layer: int, count: int, wind_phase: float = 0.0) -> tuple:
        with self._lock:
            self._check_layer(layer, count)
            self._validate_wind(self.wind_strength, self.wind_direction)
            if not self._is_num(wind_phase):
                raise FurShellError("FUR_INVALID_WIND", "bad wind_phase")
            if self.wind_strength == 0.0:
                return (0.0, 0.0)
            norm = math.hypot(*self.wind_direction)
            dir_x, dir_y = (self.wind_direction[0] / norm,
                            self.wind_direction[1] / norm)
            height_ratio = layer / (count - 1) if count > 1 else 0.0
            phase = wind_phase + layer * WIND_PHASE_STEP
            magnitude = (self.wind_strength * height_ratio * height_ratio
                         * math.cos(phase))
            return (magnitude * dir_x, magnitude * dir_y)

    def shadow_shells(self, lod: int) -> int:
        with self._lock:
            self._validate_lod(lod)
            self._check_shell_config()
            count = self.shell_count_for_lod(lod)
            budgeted = int(count * self.shadow_budget_ratio)
            return max(1, min(self.max_shadow_shells, budgeted, count))

    def overdraw_cost(self, lod: int) -> int:
        with self._lock:
            self._validate_lod(lod)
            self._check_shell_config()
            return self.shell_count_for_lod(lod) * OVERDRAW_TAPS_PER_SHELL

    def set_lod(self, lod: int) -> None:
        with self._lock:
            self._validate_lod(lod)
            if lod != self._lod:
                self._lod = lod
                self._lod_switches += 1

    def set_wind(self, strength: float, direction: tuple = (1.0, 0.0)) -> None:
        with self._lock:
            self._validate_wind(strength, direction)
            self.wind_strength = float(strength)
            self.wind_direction = (float(direction[0]), float(direction[1]))

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "lod": self._lod,
                "shell_count": self.shell_count,
                "shell_length": self.shell_length,
                "alpha_threshold": self.alpha_threshold,
                "wind_strength": self.wind_strength,
                "wind_direction": [self.wind_direction[0],
                                   self.wind_direction[1]],
                "stats": {
                    "lod_switches": self._lod_switches,
                    "builds": self._builds,
                    "overdraw_peak": self._overdraw_peak,
                },
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                if not isinstance(state, dict):
                    raise FurShellError("FUR_SNAPSHOT_INVALID", "not a mapping")
                if any(field not in state for field in _SNAPSHOT_FIELDS):
                    raise FurShellError("FUR_SNAPSHOT_INVALID", "missing fields")
                lod = state["lod"]
                shell_count = state["shell_count"]
                shell_length = state["shell_length"]
                alpha_threshold = state["alpha_threshold"]
                wind_strength = state["wind_strength"]
                wind_direction = state["wind_direction"]
                stats = state["stats"]
                self._validate_lod(lod)
                self._validate_shell_config(
                    shell_count=shell_count, min_shells=self.min_shells,
                    max_shells=self.max_shells, shell_length=shell_length,
                    base_density=self.base_density,
                    alpha_threshold=alpha_threshold,
                    max_shadow_shells=self.max_shadow_shells,
                    shadow_budget_ratio=self.shadow_budget_ratio,
                    overdraw_budget=self.overdraw_budget)
                self._validate_wind(wind_strength, wind_direction)
                if not isinstance(stats, dict) or any(
                        field not in stats for field in _SNAPSHOT_STAT_FIELDS):
                    raise FurShellError("FUR_SNAPSHOT_INVALID", "bad stats")
                counters = {}
                for field in _SNAPSHOT_STAT_FIELDS:
                    value = stats[field]
                    if not self._is_int(value) or value < 0:
                        raise FurShellError("FUR_SNAPSHOT_INVALID",
                                            "bad stat counter")
                    counters[field] = value
            except FurShellError as exc:
                if exc.code == "FUR_SNAPSHOT_INVALID":
                    raise
                raise FurShellError("FUR_SNAPSHOT_INVALID", exc.detail) from exc
            self._lod = lod
            self.shell_count = shell_count
            self.shell_length = float(shell_length)
            self.alpha_threshold = float(alpha_threshold)
            self.wind_strength = float(wind_strength)
            self.wind_direction = (float(wind_direction[0]),
                                   float(wind_direction[1]))
            self._lod_switches = counters["lod_switches"]
            self._builds = counters["builds"]
            self._overdraw_peak = counters["overdraw_peak"]

    def stats(self) -> dict:
        with self._lock:
            return {
                "lod": self._lod,
                "shell_count": self.shell_count_for_lod(self._lod),
                "lod_switches": self._lod_switches,
                "builds": self._builds,
                "overdraw_peak": self._overdraw_peak,
            }
