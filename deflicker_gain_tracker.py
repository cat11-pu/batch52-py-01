"""Per-frame exposure deflicker gains: median target, EMA smoothing and fade exemption."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class DeflickerError(ValueError):
    """Raised when a frame cannot be accepted or a configuration is invalid."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class FrameGain:
    """Per-frame record of the gain decision."""

    frame_index: int
    gain: float
    ratio: float
    fade: bool
    skipped: str | None


class DeflickerGainTracker:
    """Track frame luma and emit a bounded, smoothed correction gain per frame."""

    def __init__(self, ema_alpha: float = 0.2, min_gain: float = 0.5,
                 max_gain: float = 4.0, fade_window: int = 3,
                 min_pixels: int = 64, black_luma: float = 8.0) -> None:
        self.ema_alpha = ema_alpha
        self.min_gain = min_gain
        self.max_gain = max_gain
        self.fade_window = fade_window
        self.min_pixels = min_pixels
        self.black_luma = black_luma
        self._lock = threading.RLock()

    def configure(self, *, ema_alpha: float | None = None,
                  min_gain: float | None = None, max_gain: float | None = None,
                  fade_window: int | None = None,
                  min_pixels: int | None = None,
                  black_luma: float | None = None) -> None:
        raise NotImplementedError

    def add_frame(self, frame_index: int, mean_luma: float,
                  pixel_count: int) -> float:
        raise NotImplementedError

    def target_luma(self) -> float:
        raise NotImplementedError

    def set_target(self, value: float) -> None:
        raise NotImplementedError

    def clear_target(self) -> None:
        raise NotImplementedError

    def gain_for_frame(self, frame_index: int) -> float:
        raise NotImplementedError

    def is_fade(self, frame_index: int) -> bool:
        raise NotImplementedError

    def frame_count(self) -> int:
        raise NotImplementedError

    def samples(self) -> list[float]:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def reset(self) -> None:
        raise NotImplementedError
