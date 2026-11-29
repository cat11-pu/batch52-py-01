"""Per frame bit budget planning against a VBV style rate buffer.

The planner keeps a virtual buffer that drains at the configured bitrate for the
display duration of the frame and fills with the bits granted to that frame.
Frames are granted at most what fits into the buffer without overflowing, and a
padding amount is inserted when the buffer would fall below its safety level.
"""

from __future__ import annotations

import threading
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
        self._lock = threading.Lock()
        self._buffer_bits = 0
        self._bitrate_bps = 0
        self._initial_fullness = 0.0
        self._low_watermark = 0.1
        self._level = 0
        self._segment = 0
        self._last_frame_index = None
        self._frames = 0
        self._granted = 0
        self._wanted = 0
        self._compressed = 0
        self._padding = 0

    def configure(self, *, buffer_bits: int, bitrate_bps: int,
                  initial_fullness: float, low_watermark: float = 0.1) -> None:
        """Set buffer size, bitrate, initial fill ratio and safety level."""
        if not isinstance(buffer_bits, int) or buffer_bits <= 0:
            raise VbvError("VBV_BAD_CONFIG",
                           ("buffer_bits", buffer_bits))
        if not isinstance(bitrate_bps, int) or bitrate_bps <= 0:
            raise VbvError("VBV_BAD_CONFIG",
                           ("bitrate_bps", bitrate_bps))
        if not 0.0 < initial_fullness <= 1.0:
            raise VbvError("VBV_BAD_CONFIG",
                           ("initial_fullness", initial_fullness))
        if not 0.0 < low_watermark <= 0.5:
            raise VbvError("VBV_BAD_CONFIG",
                           ("low_watermark", low_watermark))
        with self._lock:
            self._buffer_bits = buffer_bits
            self._bitrate_bps = bitrate_bps
            self._initial_fullness = initial_fullness
            self._low_watermark = low_watermark
            self._level = round(buffer_bits * initial_fullness)
            self._segment = 0
            self._last_frame_index = None
            self._frames = 0
            self._granted = 0
            self._wanted = 0
            self._compressed = 0
            self._padding = 0

    def plan_frame(self, frame_index: int, duration_ms: int,
                   wanted_bits: int) -> FramePlan:
        """Decide the bit budget of one frame."""
        if not isinstance(duration_ms, int) or not 1 <= duration_ms <= MAX_DURATION_MS:
            raise VbvError("VBV_BAD_DURATION", ("duration_ms", duration_ms))
        if not isinstance(wanted_bits, int) or wanted_bits < 0:
            raise VbvError("VBV_BAD_WANTED", ("wanted_bits", wanted_bits))
        with self._lock:
            if (self._last_frame_index is not None
                    and frame_index <= self._last_frame_index):
                raise VbvError("VBV_BAD_ORDER", ("frame_index", frame_index))
            self._last_frame_index = frame_index

            drained = self._bitrate_bps * duration_ms // 1000
            level = self._level - drained
            underflow = level < 0
            if underflow:
                level = 0

            headroom = self._buffer_bits - level
            granted = wanted_bits if wanted_bits <= headroom else headroom
            compressed = granted < wanted_bits
            level += granted

            low_watermark_bits = round(self._buffer_bits * self._low_watermark)
            padding = 0
            if level < low_watermark_bits and granted < drained:
                padding = low_watermark_bits - level
                level += padding

            self._level = level
            self._frames += 1
            self._granted += granted
            self._wanted += wanted_bits
            if compressed:
                self._compressed += 1
            self._padding += padding

            return FramePlan(
                frame_index=frame_index,
                granted_bits=granted,
                wanted_bits=wanted_bits,
                drained_bits=drained,
                padding_bits=padding,
                compressed=compressed,
                underflow=underflow,
                buffer_after=level,
            )

    def begin_segment(self, segment_index: int) -> None:
        """Start a new segment with its own buffer accounting."""
        with self._lock:
            if not isinstance(segment_index, int) or segment_index <= self._segment:
                raise VbvError("VBV_BAD_SEGMENT",
                               ("segment_index", segment_index))
            self._segment = segment_index
            self._level = round(self._buffer_bits * self._initial_fullness)

    def buffer_level(self) -> int:
        """Bits currently held in the virtual buffer."""
        with self._lock:
            return self._level

    def fullness_ratio(self) -> float:
        """Buffer level divided by the buffer size."""
        with self._lock:
            if self._buffer_bits <= 0:
                return 0.0
            return self._level / self._buffer_bits

    def capacity_bits(self) -> int:
        """Configured buffer size in bits."""
        with self._lock:
            return self._buffer_bits

    def bitrate_bps(self) -> int:
        """Configured bitrate in bits per second."""
        with self._lock:
            return self._bitrate_bps

    def low_watermark_bits(self) -> int:
        """Safety level below which padding is inserted."""
        with self._lock:
            return round(self._buffer_bits * self._low_watermark)

    def segment_index(self) -> int:
        """Current segment number."""
        with self._lock:
            return self._segment

    def drain_for(self, duration_ms: int) -> int:
        """Bits drained from the buffer during a frame of the given duration."""
        if not isinstance(duration_ms, int) or not 1 <= duration_ms <= MAX_DURATION_MS:
            raise VbvError("VBV_BAD_DURATION", ("duration_ms", duration_ms))
        with self._lock:
            return self._bitrate_bps * duration_ms // 1000

    def stats(self) -> dict:
        """Counter snapshot for this planner."""
        with self._lock:
            return {
                "frames": self._frames,
                "granted_bits": self._granted,
                "wanted_bits": self._wanted,
                "compressed_frames": self._compressed,
                "padding_bits": self._padding,
            }
