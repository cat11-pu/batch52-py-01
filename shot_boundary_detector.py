"""Shot boundary detection over per frame image signatures.

A signature is a triple (mean luma, histogram distance, edge strength).  Frames
are fed one by one, frame to frame distances are compared against an adaptive
threshold derived from the recent distance window, and detected boundaries are
reported as scenes.  Frame number gaps are treated as stream interruptions.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

MAX_BOUNDARIES = 10000
WINDOW_MIN = 2
WINDOW_MAX = 64
MIN_SHOT_MIN = 1
MIN_SHOT_MAX = 1000
GRADUAL_MIN_RISE = 3

KIND_CUT = "cut"
KIND_GRADUAL = "gradual"
KIND_RESET = "reset"


class ShotError(ValueError):
    """Raised when a frame or configuration is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Boundary:
    """One detected scene boundary."""

    frame_index: int
    scene: int
    distance: float
    kind: str


class ShotBoundaryDetector:
    """Detect scene boundaries from a stream of frame signatures."""

    def __init__(self, *, window: int = 8, coefficient: float = 3.0,
                 min_shot_frames: int = 6) -> None:
        self._window = window
        self._coefficient = coefficient
        self._min_shot_frames = min_shot_frames
        self._last_frame = None
        self._last_signature = None
        self._signature_before_pending = None
        self._pending_frame = None
        self._pending_distance = None
        self._rise: list[tuple[int, float]] = []
        self._distances: deque[float] = deque(maxlen=MAX_BOUNDARIES)
        self._window_values: deque[float] = deque(maxlen=window)
        self._boundaries: list[Boundary] = []
        self._frames = 0
        self._cuts = 0
        self._gradual = 0
        self._resets = 0

    def configure(self, *, window: int, coefficient: float,
                  min_shot_frames: int) -> None:
        """Set window length, threshold coefficient and minimum shot length."""
        self._validate_config(window, coefficient, min_shot_frames)
        self._window = window
        self._coefficient = float(coefficient)
        self._min_shot_frames = min_shot_frames
        kept = list(self._window_values)[-window:]
        self._window_values = deque(kept, maxlen=window)

    def add_frame(self, frame_index: int, signature) -> None:
        """Feed the next frame of the stream."""
        self._validate_signature(signature)
        if not isinstance(frame_index, int) or isinstance(frame_index, bool):
            raise ShotError("SHOT_BAD_ORDER", "frame_index must be an integer")
        if self._last_frame is not None and frame_index <= self._last_frame:
            raise ShotError(
                "SHOT_BAD_ORDER",
                f"frame_index {frame_index} does not follow {self._last_frame}",
            )

        gap = self._last_frame is not None and frame_index > self._last_frame + 1
        if gap:
            self._handle_gap(frame_index)

        if self._last_signature is not None:
            distance = self.signature_distance(self._last_signature, signature)
            self._distances.append(distance)
            if not gap:
                self._process_distance(frame_index, signature, distance)

        self._last_frame = frame_index
        self._last_signature = tuple(signature)
        self._frames += 1

    def boundaries(self) -> list[Boundary]:
        """Detected boundaries in frame order."""
        return list(self._boundaries)

    def scene_count(self) -> int:
        """Number of scenes seen so far."""
        return len(self._boundaries) + (1 if self._frames else 0)

    def last_scene(self) -> int:
        """Number of the scene the latest frame belongs to."""
        return self.scene_count()

    def distances(self) -> list[float]:
        """Frame to frame distances recorded so far."""
        return list(self._distances)

    def window_stats(self) -> dict:
        """Count, mean and population standard deviation of the open window."""
        count = len(self._window_values)
        if count == 0:
            return {"count": 0, "mean": 0.0, "std": 0.0}
        mean = sum(self._window_values) / count
        variance = sum((value - mean) ** 2 for value in self._window_values) / count
        return {"count": count, "mean": float(mean), "std": math.sqrt(variance)}

    @staticmethod
    def signature_distance(left, right) -> float:
        """Mean absolute difference of two signatures."""
        ShotBoundaryDetector._validate_signature(left)
        ShotBoundaryDetector._validate_signature(right)
        return sum(abs(a - b) for a, b in zip(left, right)) / 3.0

    def reset(self) -> None:
        """Drop all frames, distances and boundaries."""
        self._last_frame = None
        self._last_signature = None
        self._signature_before_pending = None
        self._pending_frame = None
        self._pending_distance = None
        self._rise = []
        self._distances.clear()
        self._window_values.clear()
        self._boundaries = []
        self._frames = 0
        self._cuts = 0
        self._gradual = 0
        self._resets = 0

    def stats(self) -> dict:
        """Counter snapshot for this detector."""
        return {
            "frames": self._frames,
            "cuts": self._cuts,
            "gradual": self._gradual,
            "resets": self._resets,
        }

    def max_boundaries(self) -> int:
        """Hard cap on retained boundaries."""
        return MAX_BOUNDARIES

    def window_size(self) -> int:
        """Configured window length."""
        return self._window

    def coefficient(self) -> float:
        """Configured threshold coefficient."""
        return self._coefficient

    def min_shot_frames(self) -> int:
        """Configured minimum shot length in frames."""
        return self._min_shot_frames

    @staticmethod
    def _validate_config(window, coefficient, min_shot_frames) -> None:
        if (not isinstance(window, int) or isinstance(window, bool)
                or not WINDOW_MIN <= window <= WINDOW_MAX):
            raise ShotError(
                "SHOT_BAD_CONFIG",
                f"window must be an integer in [{WINDOW_MIN}, {WINDOW_MAX}]",
            )
        if (isinstance(coefficient, bool)
                or not isinstance(coefficient, (int, float))
                or not math.isfinite(coefficient)
                or coefficient <= 0):
            raise ShotError(
                "SHOT_BAD_CONFIG",
                "coefficient must be a finite number greater than zero",
            )
        if (not isinstance(min_shot_frames, int)
                or isinstance(min_shot_frames, bool)
                or not MIN_SHOT_MIN <= min_shot_frames <= MIN_SHOT_MAX):
            raise ShotError(
                "SHOT_BAD_CONFIG",
                "min_shot_frames must be an integer in "
                f"[{MIN_SHOT_MIN}, {MIN_SHOT_MAX}]",
            )

    @staticmethod
    def _validate_signature(signature) -> None:
        if isinstance(signature, (str, bytes)):
            raise ShotError("SHOT_BAD_SIGNATURE", "signature must be a sequence of 3 numbers")
        try:
            components = list(signature)
        except TypeError as exc:
            raise ShotError(
                "SHOT_BAD_SIGNATURE", "signature must be a sequence of 3 numbers"
            ) from exc
        if len(components) != 3:
            raise ShotError(
                "SHOT_BAD_SIGNATURE",
                f"signature must have exactly 3 components, got {len(components)}",
            )
        for component in components:
            if isinstance(component, bool) or not isinstance(component, (int, float)):
                raise ShotError(
                    "SHOT_BAD_SIGNATURE", "signature components must be finite numbers"
                )
            if not math.isfinite(component):
                raise ShotError(
                    "SHOT_BAD_SIGNATURE", "signature components must be finite"
                )

    def _handle_gap(self, frame_index: int) -> None:
        self._window_values.clear()
        self._rise = []
        self._pending_frame = None
        self._pending_distance = None
        self._signature_before_pending = None
        self._emit_boundary(frame_index, 0.0, KIND_RESET)

    def _process_distance(self, frame_index, signature, distance) -> None:
        if self._pending_distance is not None:
            if signature == self._signature_before_pending:
                self._pending_frame = None
                self._pending_distance = None
                self._signature_before_pending = None
                self._rise = []
                return
            self._confirm_pending(frame_index)

        if len(self._window_values) < self._window:
            self._window_values.append(distance)
            return

        if self._rise and distance <= self._rise[-1][1]:
            self._rise = []
        self._rise.append((frame_index, distance))

        if len(self._rise) >= GRADUAL_MIN_RISE:
            start_frame = self._rise[0][0]
            self._window_values.clear()
            self._rise = []
            self._pending_frame = None
            self._pending_distance = None
            self._signature_before_pending = None
            self._emit_boundary(start_frame, distance, KIND_GRADUAL)
            return

        stats = self.window_stats()
        threshold = stats["mean"] + self._coefficient * stats["std"]
        if distance > threshold:
            self._pending_frame = frame_index
            self._pending_distance = distance
            self._signature_before_pending = self._last_signature
        else:
            self._window_values.append(distance)

    def _confirm_pending(self, frame_index: int) -> None:
        distance = self._pending_distance
        spike_frame = self._pending_frame
        self._pending_frame = None
        self._pending_distance = None
        self._signature_before_pending = None
        self._window_values.clear()
        self._rise = []
        self._emit_boundary(spike_frame, distance, KIND_CUT)

    def _emit_boundary(self, frame_index: int, distance: float, kind: str) -> None:
        scene = self.scene_count() + 1
        if kind in (KIND_CUT, KIND_GRADUAL) and self._boundaries:
            previous = self._boundaries[-1]
            if (previous.kind != KIND_RESET
                    and frame_index - previous.frame_index < self._min_shot_frames):
                if distance > previous.distance:
                    self._drop_boundary(previous)
                    scene = previous.scene
                else:
                    return

        boundary = Boundary(frame_index, scene, float(distance), kind)
        self._boundaries.append(boundary)
        if kind == KIND_CUT:
            self._cuts += 1
        elif kind == KIND_GRADUAL:
            self._gradual += 1
        else:
            self._resets += 1

        while len(self._boundaries) > MAX_BOUNDARIES:
            self._drop_boundary(self._boundaries[0])

    def _drop_boundary(self, boundary: Boundary) -> None:
        try:
            self._boundaries.remove(boundary)
        except ValueError:
            return
        if boundary.kind == KIND_CUT:
            self._cuts -= 1
        elif boundary.kind == KIND_GRADUAL:
            self._gradual -= 1
        else:
            self._resets -= 1
