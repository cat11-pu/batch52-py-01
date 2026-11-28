"""Shot boundary detection over per frame image signatures.

A signature is a triple (mean luma, histogram distance, edge strength).  Frames
are fed one by one, frame to frame distances are compared against an adaptive
threshold derived from the recent distance window, and detected boundaries are
reported as scenes.  Frame number gaps are treated as stream interruptions.
"""

from __future__ import annotations

from dataclasses import dataclass

MAX_BOUNDARIES = 10000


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
        self._distances: list[float] = []
        self._window_values: list[float] = []
        self._boundaries: list[Boundary] = []
        self._frames = 0
        self._cuts = 0
        self._gradual = 0
        self._resets = 0

    def configure(self, *, window: int, coefficient: float,
                  min_shot_frames: int) -> None:
        """Set window length, threshold coefficient and minimum shot length."""
        raise NotImplementedError

    def add_frame(self, frame_index: int, signature) -> None:
        """Feed the next frame of the stream."""
        raise NotImplementedError

    def boundaries(self) -> list[Boundary]:
        """Detected boundaries in frame order."""
        raise NotImplementedError

    def scene_count(self) -> int:
        """Number of scenes seen so far."""
        raise NotImplementedError

    def last_scene(self) -> int:
        """Number of the scene the latest frame belongs to."""
        raise NotImplementedError

    def distances(self) -> list[float]:
        """Frame to frame distances recorded so far."""
        raise NotImplementedError

    def window_stats(self) -> dict:
        """Count, mean and population standard deviation of the open window."""
        raise NotImplementedError

    @staticmethod
    def signature_distance(left, right) -> float:
        """Mean absolute difference of two signatures."""
        raise NotImplementedError

    def reset(self) -> None:
        """Drop all frames, distances and boundaries."""
        raise NotImplementedError

    def stats(self) -> dict:
        """Counter snapshot for this detector."""
        raise NotImplementedError

    def max_boundaries(self) -> int:
        """Hard cap on retained boundaries."""
        raise NotImplementedError

    def window_size(self) -> int:
        """Configured window length."""
        raise NotImplementedError

    def coefficient(self) -> float:
        """Configured threshold coefficient."""
        raise NotImplementedError

    def min_shot_frames(self) -> int:
        """Configured minimum shot length in frames."""
        raise NotImplementedError
