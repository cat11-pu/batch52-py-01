"""Per frame bit budget planning against a VBV style rate buffer.

The planner keeps a virtual buffer that drains at the configured bitrate for the
display duration of the frame and fills with the bits granted to that frame.
Frames are granted at most what fits into the buffer without overflowing, and a
padding amount is inserted when the buffer would fall below its safety level.
"""

from __future__ import annotations

from dataclasses import dataclass

MAX_DURATION_MS = 10000


class VbvError(ValueError):
    """Raised when a budget request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class FramePlan:
    """Budget decision for one frame."""

    frame_index: int
    granted_bits: int
    wanted_bits: int
    drained_bits: int
    padding_bits: int
    compressed: bool
    underflow: bool
    buffer_after: int


class VbvBudgetPlanner:
    """Plan per frame bit budgets for a fixed size rate buffer."""

    def __init__(self) -> None:
        self._buffer_bits = 0
        self._bitrate_bps = 0
        self._initial_fullness = 0.0
        self._low_watermark = 0.1
        self._level = 0
        self._segment = 0
        self._frames = 0
        self._granted = 0
        self._wanted = 0
        self._compressed = 0
        self._padding = 0

    def configure(self, *, buffer_bits: int, bitrate_bps: int,
                  initial_fullness: float, low_watermark: float = 0.1) -> None:
        """Set buffer size, bitrate, initial fill ratio and safety level."""
        raise NotImplementedError

    def plan_frame(self, frame_index: int, duration_ms: int,
                   wanted_bits: int) -> FramePlan:
        """Decide the bit budget of one frame."""
        raise NotImplementedError

    def begin_segment(self, segment_index: int) -> None:
        """Start a new segment with its own buffer accounting."""
        raise NotImplementedError

    def buffer_level(self) -> int:
        """Bits currently held in the virtual buffer."""
        raise NotImplementedError

    def fullness_ratio(self) -> float:
        """Buffer level divided by the buffer size."""
        raise NotImplementedError

    def capacity_bits(self) -> int:
        """Configured buffer size in bits."""
        raise NotImplementedError

    def bitrate_bps(self) -> int:
        """Configured bitrate in bits per second."""
        raise NotImplementedError

    def low_watermark_bits(self) -> int:
        """Safety level below which padding is inserted."""
        raise NotImplementedError

    def segment_index(self) -> int:
        """Current segment number."""
        raise NotImplementedError

    def drain_for(self, duration_ms: int) -> int:
        """Bits drained from the buffer during a frame of the given duration."""
        raise NotImplementedError

    def stats(self) -> dict:
        """Counter snapshot for this planner."""
        raise NotImplementedError
