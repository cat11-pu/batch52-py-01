"""Dynamic resolution governor: budget feedback, step hysteresis and history reset.

The render scale only moves along the configured ladder. Downgrades need a run
of over-budget frames, upgrades need a longer run of under-budget frames, and
both counters are cleared as soon as the direction flips. Temporal effects have
to be invalidated whenever the scale actually changes.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

DEFAULT_SCALES = (1.0, 0.9, 0.8, 0.7, 0.6, 0.5)


class DynamicResolutionError(ValueError):
    """Raised when a governor operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class GovernorDecision:
    scale: float
    level: int
    width: int
    height: int
    changed: bool
    history_reset: bool
    sample_used: bool


class DynamicResolutionGovernor:
    """Drive the render scale from GPU frame samples."""

    def __init__(self, *, native_width: int = 3840, native_height: int = 2160,
                 scales: tuple = DEFAULT_SCALES, target_frame_ms: float = 16.7,
                 downgrade_frames: int = 3, upgrade_frames: int = 8) -> None:
        self.native_width = native_width
        self.native_height = native_height
        self.scales = scales
        self.target_frame_ms = target_frame_ms
        self.downgrade_frames = downgrade_frames
        self.upgrade_frames = upgrade_frames
        self._level = 0
        self._over_run = 0
        self._under_run = 0
        self._history = 0
        self._samples = 0
        self._downgrades = 0
        self._upgrades = 0
        self._resets = 0
        self._lock = threading.RLock()

    def submit_frame(self, gpu_ms: float, *, is_loading: bool = False) -> GovernorDecision:
        raise NotImplementedError

    def current_scale(self) -> float:
        raise NotImplementedError

    def current_level(self) -> int:
        raise NotImplementedError

    def render_size(self) -> tuple:
        raise NotImplementedError

    def ui_size(self) -> tuple:
        raise NotImplementedError

    def history_frames(self) -> int:
        raise NotImplementedError

    def set_output_size(self, width: int, height: int) -> None:
        raise NotImplementedError

    def set_target_frame_ms(self, ms: float) -> None:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
