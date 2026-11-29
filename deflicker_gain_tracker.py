"""Per-frame exposure deflicker gains: median target, EMA smoothing and fade exemption."""

from __future__ import annotations

import heapq
import math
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
        self._validate_config(ema_alpha, min_gain, max_gain,
                              fade_window, min_pixels, black_luma)
        self.ema_alpha = ema_alpha
        self.min_gain = min_gain
        self.max_gain = max_gain
        self.fade_window = fade_window
        self.min_pixels = min_pixels
        self.black_luma = black_luma
        self._lock = threading.RLock()
        self._reset_state()

    @staticmethod
    def _is_real(value: object) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool) \
            and math.isfinite(value)

    @classmethod
    def _validate_config(cls, ema_alpha: object, min_gain: object,
                         max_gain: object, fade_window: object,
                         min_pixels: object, black_luma: object) -> None:
        if not cls._is_real(ema_alpha) or not 0.0 <= float(ema_alpha) <= 1.0:
            raise DeflickerError("invalid_config", "ema_alpha")
        if not cls._is_real(min_gain) or not cls._is_real(max_gain) \
                or float(min_gain) > float(max_gain):
            raise DeflickerError("invalid_config", "gain_bounds")
        if not isinstance(fade_window, int) or isinstance(fade_window, bool) \
                or fade_window < 1:
            raise DeflickerError("invalid_config", "fade_window")
        if not isinstance(min_pixels, int) or isinstance(min_pixels, bool) \
                or min_pixels < 1:
            raise DeflickerError("invalid_config", "min_pixels")
        if not cls._is_real(black_luma) or float(black_luma) < 0.0:
            raise DeflickerError("invalid_config", "black_luma")

    def _reset_state(self) -> None:
        self._samples: list[float] = []
        self._low: list[float] = []
        self._high: list[float] = []
        self._ema_gain: float | None = None
        self._streak = 0
        self._last_luma: float | None = None
        self._target: float | None = None
        self._records: dict[int, FrameGain] = {}
        self._frames = 0
        self._corrected = 0
        self._skipped_fade = 0
        self._skipped_dark = 0
        self._skipped_small = 0

    def _median_locked(self) -> float | None:
        if not self._low:
            return None
        if len(self._low) > len(self._high):
            return float(-self._low[0])
        return (-self._low[0] + self._high[0]) / 2.0

    def _push_sample_locked(self, value: float) -> None:
        self._samples.append(value)
        if not self._low or value <= -self._low[0]:
            heapq.heappush(self._low, -value)
        else:
            heapq.heappush(self._high, value)
        if len(self._low) > len(self._high) + 1:
            heapq.heappush(self._high, -heapq.heappop(self._low))
        elif len(self._high) > len(self._low):
            heapq.heappush(self._low, -heapq.heappop(self._high))

    def configure(self, *, ema_alpha: float | None = None,
                  min_gain: float | None = None, max_gain: float | None = None,
                  fade_window: int | None = None,
                  min_pixels: int | None = None,
                  black_luma: float | None = None) -> None:
        with self._lock:
            next_alpha = self.ema_alpha if ema_alpha is None else ema_alpha
            next_min = self.min_gain if min_gain is None else min_gain
            next_max = self.max_gain if max_gain is None else max_gain
            next_window = self.fade_window if fade_window is None else fade_window
            next_pixels = self.min_pixels if min_pixels is None else min_pixels
            next_black = self.black_luma if black_luma is None else black_luma
            self._validate_config(next_alpha, next_min, next_max,
                                  next_window, next_pixels, next_black)
            self.ema_alpha = next_alpha
            self.min_gain = next_min
            self.max_gain = next_max
            self.fade_window = next_window
            self.min_pixels = next_pixels
            self.black_luma = next_black

    def add_frame(self, frame_index: int, mean_luma: float,
                  pixel_count: int) -> float:
        if not isinstance(frame_index, int) or isinstance(frame_index, bool) \
                or frame_index < 0:
            raise DeflickerError("invalid_frame", "frame_index")
        if not self._is_real(mean_luma) or float(mean_luma) < 0.0:
            raise DeflickerError("invalid_frame", "mean_luma")
        if not isinstance(pixel_count, int) or isinstance(pixel_count, bool) \
                or pixel_count < 0:
            raise DeflickerError("invalid_frame", "pixel_count")

        with self._lock:
            self._frames += 1

            in_fade = abs(self._streak) >= self.fade_window
            if self._last_luma is not None:
                delta = float(mean_luma) - self._last_luma
                if delta > 0.0:
                    self._streak = self._streak + 1 if self._streak > 0 else 1
                elif delta < 0.0:
                    self._streak = self._streak - 1 if self._streak < 0 else -1
                else:
                    self._streak = 0
            self._last_luma = float(mean_luma)

            skip_reason: str | None = None
            if pixel_count < self.min_pixels:
                skip_reason = "small"
                self._skipped_small += 1
            elif float(mean_luma) <= self.black_luma:
                skip_reason = "dark"
                self._skipped_dark += 1
            elif in_fade:
                skip_reason = "fade"
                self._skipped_fade += 1

            if skip_reason is not None:
                ratio = 1.0
                if skip_reason == "fade":
                    target = self._target if self._target is not None \
                        else self._median_locked()
                    if target is not None and mean_luma > 0.0:
                        ratio = float(target) / float(mean_luma)
                record = FrameGain(frame_index, 1.0, ratio,
                                   skip_reason == "fade", skip_reason)
                self._records[frame_index] = record
                return 1.0

            self._push_sample_locked(float(mean_luma))
            target = self._target if self._target is not None \
                else self._median_locked()
            ratio = float(target) / float(mean_luma)

            if self._ema_gain is None:
                next_gain = ratio
            else:
                next_gain = self.ema_alpha * ratio \
                    + (1.0 - self.ema_alpha) * self._ema_gain
            next_gain = min(self.max_gain, max(self.min_gain, next_gain))
            self._ema_gain = next_gain
            self._corrected += 1
            self._records[frame_index] = FrameGain(
                frame_index, next_gain, ratio, False, None)
            return next_gain

    def target_luma(self) -> float:
        with self._lock:
            if self._target is not None:
                return float(self._target)
            return self._median_locked()

    def set_target(self, value: float) -> None:
        if not self._is_real(value):
            raise DeflickerError("invalid_config", "target")
        with self._lock:
            self._target = float(value)

    def clear_target(self) -> None:
        with self._lock:
            self._target = None

    def gain_for_frame(self, frame_index: int) -> float:
        with self._lock:
            record = self._records.get(frame_index)
            if record is None:
                raise DeflickerError("invalid_frame", "unknown_frame")
            return record.gain

    def is_fade(self, frame_index: int) -> bool:
        with self._lock:
            record = self._records.get(frame_index)
            return bool(record.fade) if record is not None else False

    def frame_count(self) -> int:
        with self._lock:
            return self._frames

    def samples(self) -> list[float]:
        with self._lock:
            return list(self._samples)

    def stats(self) -> dict:
        with self._lock:
            return {
                "frames": self._frames,
                "corrected": self._corrected,
                "skipped_fade": self._skipped_fade,
                "skipped_dark": self._skipped_dark,
                "skipped_small": self._skipped_small,
                "median": self._median_locked(),
            }

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": 1,
                "config": {
                    "ema_alpha": self.ema_alpha,
                    "min_gain": self.min_gain,
                    "max_gain": self.max_gain,
                    "fade_window": self.fade_window,
                    "min_pixels": self.min_pixels,
                    "black_luma": self.black_luma,
                },
                "samples": list(self._samples),
                "low": list(self._low),
                "high": list(self._high),
                "ema_gain": self._ema_gain,
                "streak": self._streak,
                "last_luma": self._last_luma,
                "target": self._target,
                "counts": {
                    "frames": self._frames,
                    "corrected": self._corrected,
                    "skipped_fade": self._skipped_fade,
                    "skipped_dark": self._skipped_dark,
                    "skipped_small": self._skipped_small,
                },
                "records": [
                    {
                        "frame_index": record.frame_index,
                        "gain": record.gain,
                        "ratio": record.ratio,
                        "fade": record.fade,
                        "skipped": record.skipped,
                    }
                    for record in self._records.values()
                ],
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                if not isinstance(state, dict) or state.get("version") != 1:
                    raise ValueError("version")
                config = state["config"]
                counts = state["counts"]
                records = state["records"]
                samples = state["samples"]
                low = state["low"]
                high = state["high"]
                if not (isinstance(config, dict) and isinstance(counts, dict)
                        and isinstance(records, list) and isinstance(samples, list)
                        and isinstance(low, list) and isinstance(high, list)):
                    raise ValueError("shape")
                self._validate_config(
                    config["ema_alpha"], config["min_gain"], config["max_gain"],
                    config["fade_window"], config["min_pixels"],
                    config["black_luma"])
                ema_gain = state["ema_gain"]
                if ema_gain is not None and not self._is_real(ema_gain):
                    raise ValueError("ema_gain")
                target = state["target"]
                if target is not None and not self._is_real(target):
                    raise ValueError("target")
                last_luma = state["last_luma"]
                if last_luma is not None and not self._is_real(last_luma):
                    raise ValueError("last_luma")
                streak = state["streak"]
                if not isinstance(streak, int) or isinstance(streak, bool):
                    raise ValueError("streak")
                restored_records: dict[int, FrameGain] = {}
                for item in records:
                    frame_index = item["frame_index"]
                    if not isinstance(frame_index, int) \
                            or isinstance(frame_index, bool) or frame_index < 0:
                        raise ValueError("record")
                    restored_records[frame_index] = FrameGain(
                        frame_index,
                        float(item["gain"]),
                        float(item["ratio"]),
                        bool(item["fade"]),
                        item["skipped"],
                    )
                expected_counts = ("frames", "corrected", "skipped_fade",
                                   "skipped_dark", "skipped_small")
                if any(not isinstance(counts[key], int) for key in expected_counts):
                    raise ValueError("counts")
            except (KeyError, TypeError, ValueError) as exc:
                raise DeflickerError("invalid_snapshot", str(exc)) from exc

            self.ema_alpha = config["ema_alpha"]
            self.min_gain = config["min_gain"]
            self.max_gain = config["max_gain"]
            self.fade_window = config["fade_window"]
            self.min_pixels = config["min_pixels"]
            self.black_luma = config["black_luma"]
            self._samples = [float(value) for value in samples]
            self._low = [float(value) for value in low]
            self._high = [float(value) for value in high]
            heapq.heapify(self._low)
            heapq.heapify(self._high)
            self._ema_gain = None if ema_gain is None else float(ema_gain)
            self._streak = streak
            self._last_luma = None if last_luma is None else float(last_luma)
            self._target = None if target is None else float(target)
            self._records = restored_records
            self._frames = counts["frames"]
            self._corrected = counts["corrected"]
            self._skipped_fade = counts["skipped_fade"]
            self._skipped_dark = counts["skipped_dark"]
            self._skipped_small = counts["skipped_small"]

    def reset(self) -> None:
        with self._lock:
            self._reset_state()
