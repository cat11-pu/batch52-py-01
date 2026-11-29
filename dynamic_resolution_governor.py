"""Dynamic resolution governor: budget feedback, step hysteresis and history reset.

The render scale only moves along the configured ladder. Downgrades need a run
of over-budget frames, upgrades need a longer run of under-budget frames, and
both counters are cleared as soon as the direction flips. Temporal effects have
to be invalidated whenever the scale actually changes.
"""

from __future__ import annotations

import math
import numbers
import threading
from dataclasses import dataclass
from typing import Any, Mapping

DEFAULT_SCALES = (1.0, 0.9, 0.8, 0.7, 0.6, 0.5)

_SNAPSHOT_COUNTER_FIELDS = (
    "level",
    "over_run",
    "under_run",
    "history",
    "native_width",
    "native_height",
    "target_frame_ms",
    "samples",
    "downgrades",
    "upgrades",
    "resets",
)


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
        self._lock = threading.RLock()
        self.native_width, self.native_height = self._validate_size(
            native_width, native_height
        )
        self.scales = self._validate_scales(scales)
        self.target_frame_ms = self._validate_target_frame_ms(target_frame_ms)
        self.downgrade_frames = self._validate_frame_count(
            downgrade_frames, "downgrade_frames"
        )
        self.upgrade_frames = self._validate_frame_count(
            upgrade_frames, "upgrade_frames"
        )
        self._level = 0
        self._over_run = 0
        self._under_run = 0
        self._history = 0
        self._samples = 0
        self._downgrades = 0
        self._upgrades = 0
        self._resets = 0

    def submit_frame(self, gpu_ms: float, *, is_loading: bool = False) -> GovernorDecision:
        with self._lock:
            sample = self._validate_sample(gpu_ms)
            if is_loading:
                scale = self.scales[self._level]
                width, height = self._render_size_unlocked()
                return GovernorDecision(
                    scale=scale,
                    level=self._level,
                    width=width,
                    height=height,
                    changed=False,
                    history_reset=False,
                    sample_used=False,
                )

            self._samples += 1

            changed = False
            history_reset = False
            if sample > self.target_frame_ms:
                self._under_run = 0
                self._over_run += 1
                if (
                    self._over_run >= self.downgrade_frames
                    and self._level < len(self.scales) - 1
                ):
                    self._level += 1
                    self._downgrades += 1
                    changed = True
            else:
                self._over_run = 0
                self._under_run += 1
                if (
                    self._under_run >= self.upgrade_frames
                    and self._level > 0
                ):
                    self._level -= 1
                    self._upgrades += 1
                    changed = True

            if changed:
                self._over_run = 0
                self._under_run = 0
                self._history = 0
                self._resets += 1
                history_reset = True
            else:
                self._history += 1
                self._over_run = min(self._over_run, self.downgrade_frames)
                self._under_run = min(self._under_run, self.upgrade_frames)

            scale = self.scales[self._level]
            width, height = self._render_size_unlocked()
            return GovernorDecision(
                scale=scale,
                level=self._level,
                width=width,
                height=height,
                changed=changed,
                history_reset=history_reset,
                sample_used=True,
            )

    def current_scale(self) -> float:
        with self._lock:
            return self.scales[self._level]

    def current_level(self) -> int:
        with self._lock:
            return self._level

    def render_size(self) -> tuple:
        with self._lock:
            return self._render_size_unlocked()

    def ui_size(self) -> tuple:
        with self._lock:
            return (self.native_width, self.native_height)

    def history_frames(self) -> int:
        with self._lock:
            return self._history

    def set_output_size(self, width: int, height: int) -> None:
        width, height = self._validate_size(width, height)
        with self._lock:
            if width == self.native_width and height == self.native_height:
                return
            self.native_width = width
            self.native_height = height
            self._over_run = 0
            self._under_run = 0

    def set_target_frame_ms(self, ms: float) -> None:
        target = self._validate_target_frame_ms(ms)
        with self._lock:
            if target == self.target_frame_ms:
                return
            self.target_frame_ms = target
            self._over_run = 0
            self._under_run = 0

    def snapshot(self) -> dict:
        with self._lock:
            state = self._stats_unlocked()
            state.update(
                over_run=self._over_run,
                under_run=self._under_run,
                history=self._history,
            )
            return state

    def restore(self, state: dict) -> None:
        with self._lock:
            restored = self._validate_snapshot(state)
            (
                self._level,
                self._over_run,
                self._under_run,
                self._history,
                self.native_width,
                self.native_height,
                self.target_frame_ms,
                self._samples,
                self._downgrades,
                self._upgrades,
                self._resets,
            ) = restored

    def stats(self) -> dict:
        with self._lock:
            return self._stats_unlocked()

    def _render_size_unlocked(self) -> tuple:
        scale = self.scales[self._level]
        return (
            max(1, int(self.native_width * scale)),
            max(1, int(self.native_height * scale)),
        )

    def _stats_unlocked(self) -> dict:
        return {
            "native_width": self.native_width,
            "native_height": self.native_height,
            "level": self._level,
            "scale": self.scales[self._level],
            "target_frame_ms": self.target_frame_ms,
            "samples": self._samples,
            "downgrades": self._downgrades,
            "upgrades": self._upgrades,
            "resets": self._resets,
        }

    def _validate_snapshot(self, state: Any) -> tuple:
        try:
            if not isinstance(state, Mapping):
                raise ValueError("snapshot must be a mapping")
            if any(field not in state for field in _SNAPSHOT_COUNTER_FIELDS):
                raise ValueError("snapshot is missing fields")

            level = self._as_non_negative_int(state["level"], "level")
            if level >= len(self.scales):
                raise ValueError("level is outside the scale ladder")
            over_run = self._as_non_negative_int(state["over_run"], "over_run")
            under_run = self._as_non_negative_int(state["under_run"], "under_run")
            history = self._as_non_negative_int(state["history"], "history")
            native_width, native_height = self._validate_size(
                state["native_width"], state["native_height"]
            )
            target = self._validate_target_frame_ms(state["target_frame_ms"])
            samples = self._as_non_negative_int(state["samples"], "samples")
            downgrades = self._as_non_negative_int(
                state["downgrades"], "downgrades"
            )
            upgrades = self._as_non_negative_int(state["upgrades"], "upgrades")
            resets = self._as_non_negative_int(state["resets"], "resets")

            if over_run and under_run:
                raise ValueError("over_run and under_run cannot both be active")
            if samples < downgrades + upgrades:
                raise ValueError("samples cannot be fewer than scale changes")
            if resets != downgrades + upgrades:
                raise ValueError("resets must match scale changes")
            if level != downgrades - upgrades:
                raise ValueError("level does not match scale changes")
            if "scale" in state:
                scale = self._validate_scale_value(state["scale"], "scale")
                if scale != self.scales[level]:
                    raise ValueError("scale does not match level")
        except DynamicResolutionError as exc:
            raise DynamicResolutionError(
                "DR_SNAPSHOT_INVALID", exc.detail
            ) from exc
        except (TypeError, ValueError, OverflowError) as exc:
            raise DynamicResolutionError("DR_SNAPSHOT_INVALID", str(exc)) from exc

        return (
            level,
            over_run,
            under_run,
            history,
            native_width,
            native_height,
            target,
            samples,
            downgrades,
            upgrades,
            resets,
        )

    @staticmethod
    def _as_non_negative_int(value: Any, field: str) -> int:
        if (
            isinstance(value, bool)
            or not isinstance(value, numbers.Integral)
            or value < 0
        ):
            raise ValueError(f"{field} must be a non-negative integer")
        return int(value)

    @staticmethod
    def _validate_dimension(value: Any, field: str) -> int:
        if (
            isinstance(value, bool)
            or not isinstance(value, numbers.Integral)
            or value <= 0
        ):
            raise DynamicResolutionError("DR_INVALID_SIZE", field)
        return int(value)

    @classmethod
    def _validate_size(cls, width: Any, height: Any) -> tuple[int, int]:
        return (
            cls._validate_dimension(width, "width"),
            cls._validate_dimension(height, "height"),
        )

    @classmethod
    def _validate_target_frame_ms(cls, value: Any) -> float:
        if isinstance(value, bool) or not isinstance(value, numbers.Real):
            raise DynamicResolutionError("DR_INVALID_CONFIG", "target_frame_ms")
        try:
            target = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise DynamicResolutionError(
                "DR_INVALID_CONFIG", "target_frame_ms"
            ) from exc
        if not math.isfinite(target) or target <= 0.0:
            raise DynamicResolutionError("DR_INVALID_CONFIG", "target_frame_ms")
        return target

    @staticmethod
    def _validate_scale_value(value: Any, field: str) -> float:
        if isinstance(value, bool) or not isinstance(value, numbers.Real):
            raise DynamicResolutionError("DR_INVALID_CONFIG", field)
        try:
            scale = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise DynamicResolutionError("DR_INVALID_CONFIG", field) from exc
        if not math.isfinite(scale) or not 0.0 < scale <= 1.0:
            raise DynamicResolutionError("DR_INVALID_CONFIG", field)
        return scale

    @classmethod
    def _validate_scales(cls, scales: Any) -> tuple[float, ...]:
        if isinstance(scales, (str, bytes)) or not isinstance(
            scales, (tuple, list)
        ):
            raise DynamicResolutionError("DR_INVALID_CONFIG", "scales")
        if len(scales) < 2:
            raise DynamicResolutionError("DR_INVALID_CONFIG", "scales")

        validated = tuple(
            cls._validate_scale_value(value, "scales") for value in scales
        )
        if any(
            current >= previous
            for previous, current in zip(validated, validated[1:])
        ):
            raise DynamicResolutionError("DR_INVALID_CONFIG", "scales")
        return validated

    @staticmethod
    def _validate_frame_count(value: Any, field: str) -> int:
        if (
            isinstance(value, bool)
            or not isinstance(value, numbers.Integral)
            or value <= 0
        ):
            raise DynamicResolutionError("DR_INVALID_CONFIG", field)
        return int(value)

    @staticmethod
    def _validate_sample(gpu_ms: Any) -> float:
        if isinstance(gpu_ms, bool) or not isinstance(gpu_ms, numbers.Real):
            raise DynamicResolutionError("DR_INVALID_SAMPLE", gpu_ms)
        try:
            sample = float(gpu_ms)
        except (TypeError, ValueError, OverflowError) as exc:
            raise DynamicResolutionError("DR_INVALID_SAMPLE", gpu_ms) from exc
        if not math.isfinite(sample) or sample <= 0.0:
            raise DynamicResolutionError("DR_INVALID_SAMPLE", gpu_ms)
        return sample
