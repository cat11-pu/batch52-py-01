"""Audio bit-depth reduction with TPDF dither, noise shaping and per-channel state.

The shaper converts floating point samples in [-1.0, 1.0] into integer samples of
a target bit depth.  Quantisation error is optionally fed back (noise shaping),
dither is added in units of one LSB, and clipping is counted per sample.
"""

from __future__ import annotations

import threading

DITHER_MODES = ("none", "rect", "tpdf")

MIN_BITS = 8
MAX_BITS = 24
MAX_CHANNELS = 8
MAX_BLOCK_SAMPLES = 1 << 20
MAX_SHAPING = 0.95


class AudioShapeError(ValueError):
    """Raised when a shaping request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class AudioBitDepthShaper:
    """Reduce floating point samples to a target bit depth, one call per block."""

    def __init__(self, *, bits: int = 16, dither: str = "tpdf",
                 shaping: float = 0.0, seed: int | None = None) -> None:
        self._bits = bits
        self._dither = dither
        self._shaping = shaping
        self._seed = seed
        self._lock = threading.RLock()
        self._errors: dict[int, float] = {}
        self._clipped = 0
        self._blocks = 0
        self._samples = 0

    def configure(self, *, bits: int, dither: str = "tpdf",
                  shaping: float = 0.0) -> None:
        """Set bit depth, dither mode and shaping coefficient."""
        raise NotImplementedError

    def process(self, samples, channels: int = 1) -> list[list[int]]:
        """Quantise one interleaved block and return one integer list per channel."""
        raise NotImplementedError

    def reset(self) -> None:
        """Forget per-channel error state, clipping count and block statistics."""
        raise NotImplementedError

    def set_seed(self, seed: int) -> None:
        """Reseed the dither generator so a block can be reproduced exactly."""
        raise NotImplementedError

    def clip_count(self) -> int:
        """Number of samples that saturated since the last reset."""
        raise NotImplementedError

    def lsb(self) -> float:
        """Amplitude of one least significant bit for the current bit depth."""
        raise NotImplementedError

    def max_amplitude(self) -> int:
        """Largest representable positive integer sample."""
        raise NotImplementedError

    def min_amplitude(self) -> int:
        """Smallest representable negative integer sample."""
        raise NotImplementedError

    def error_state(self, channel: int) -> float:
        """Last quantisation residual kept for the given channel."""
        raise NotImplementedError

    def report(self) -> dict:
        """Counters and configuration of this instance."""
        raise NotImplementedError

    def config(self) -> dict:
        """Current bits, dither mode and shaping coefficient."""
        raise NotImplementedError

    def latency(self) -> int:
        """Processing latency in samples."""
        raise NotImplementedError
