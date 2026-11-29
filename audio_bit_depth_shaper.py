"""Audio bit-depth reduction with TPDF dither, noise shaping and per-channel state.

The shaper converts floating point samples in [-1.0, 1.0] into integer samples of
a target bit depth.  Quantisation error is optionally fed back (noise shaping),
dither is added in units of one LSB, and clipping is counted per sample.
"""

from __future__ import annotations

import math
import numbers
import random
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
        bits, dither, shaping = self._validated_config(bits, dither, shaping)
        self._bits = bits
        self._dither = dither
        self._shaping = shaping
        self._seed = seed
        self._lock = threading.RLock()
        self._rng = random.Random(seed)
        self._errors: dict[int, float] = {}
        self._clipped = 0
        self._blocks = 0
        self._samples = 0

    @staticmethod
    def _validated_config(bits: object, dither: object,
                          shaping: object) -> tuple[int, str, float]:
        if (not isinstance(bits, numbers.Integral) or isinstance(bits, bool)
                or not MIN_BITS <= int(bits) <= MAX_BITS):
            raise AudioShapeError("SHAPER_BAD_BITS", bits)
        if not isinstance(dither, str) or dither not in DITHER_MODES:
            raise AudioShapeError("SHAPER_BAD_DITHER", dither)
        if (not isinstance(shaping, numbers.Real) or isinstance(shaping, bool)
                or not math.isfinite(float(shaping))
                or not 0.0 <= float(shaping) <= MAX_SHAPING):
            raise AudioShapeError("SHAPER_BAD_SHAPING", shaping)
        return int(bits), dither, float(shaping)

    @staticmethod
    def _validated_channels(channels: object) -> int:
        if (not isinstance(channels, numbers.Integral) or isinstance(channels, bool)
                or not 1 <= int(channels) <= MAX_CHANNELS):
            raise AudioShapeError("SHAPER_BAD_CHANNELS", channels)
        return int(channels)

    @staticmethod
    def _validated_block(samples: object, channels: int) -> list[float]:
        try:
            length = len(samples)  # type: ignore[arg-type]
        except TypeError:
            length = None

        if length is not None:
            if length > MAX_BLOCK_SAMPLES:
                raise AudioShapeError("SHAPER_BAD_BLOCK", length)
            values = list(samples)  # type: ignore[arg-type]
        else:
            values = []
            for sample in samples:  # type: ignore[union-attr]
                values.append(sample)
                if len(values) > MAX_BLOCK_SAMPLES:
                    raise AudioShapeError("SHAPER_BAD_BLOCK", MAX_BLOCK_SAMPLES + 1)

        if len(values) % channels:
            raise AudioShapeError("SHAPER_BAD_BLOCK", len(values))

        checked: list[float] = []
        for index, sample in enumerate(values):
            try:
                value = float(sample)
            except (TypeError, ValueError, OverflowError):
                raise AudioShapeError("SHAPER_BAD_SAMPLE", (index, sample)) from None
            if not math.isfinite(value):
                raise AudioShapeError("SHAPER_BAD_SAMPLE", (index, sample))
            checked.append(value)
        return checked

    @staticmethod
    def _round_away_from_zero(value: float) -> int:
        if value >= 0.0:
            return math.floor(value + 0.5)
        return math.ceil(value - 0.5)

    def _dither_value(self) -> float:
        if self._dither == "rect":
            return self._rng.random() - 0.5
        if self._dither == "tpdf":
            return self._rng.random() - self._rng.random()
        return 0.0

    def configure(self, *, bits: int, dither: str = "tpdf",
                  shaping: float = 0.0) -> None:
        """Set bit depth, dither mode and shaping coefficient."""
        bits, dither, shaping = self._validated_config(bits, dither, shaping)
        with self._lock:
            self._bits = bits
            self._dither = dither
            self._shaping = shaping

    def process(self, samples, channels: int = 1) -> list[list[int]]:
        """Quantise one interleaved block and return one integer list per channel."""
        channel_count = self._validated_channels(channels)
        values = self._validated_block(samples, channel_count)

        with self._lock:
            scale = float(1 << (self._bits - 1))
            maximum = self.max_amplitude()
            minimum = self.min_amplitude()
            outputs: list[list[int]] = [[] for _ in range(channel_count)]
            clipped = 0

            for index, sample in enumerate(values):
                channel = index % channel_count
                target = sample * scale + self._shaping * self._errors.get(channel, 0.0)
                target += self._dither_value()

                if target >= maximum + 0.5:
                    quantized = maximum
                    clipped += 1
                elif target <= minimum - 0.5:
                    quantized = minimum
                    clipped += 1
                else:
                    quantized = self._round_away_from_zero(target)
                    if quantized > maximum:
                        quantized = maximum
                        clipped += 1
                    elif quantized < minimum:
                        quantized = minimum
                        clipped += 1

                outputs[channel].append(quantized)
                self._errors[channel] = target - quantized

            self._clipped += clipped
            self._blocks += 1
            self._samples += len(values)
            return outputs

    def reset(self) -> None:
        """Forget per-channel error state, clipping count and block statistics."""
        with self._lock:
            self._errors.clear()
            self._clipped = 0
            self._blocks = 0
            self._samples = 0

    def set_seed(self, seed: int) -> None:
        """Reseed the dither generator so a block can be reproduced exactly."""
        with self._lock:
            self._seed = seed
            self._rng.seed(seed)

    def clip_count(self) -> int:
        """Number of samples that saturated since the last reset."""
        with self._lock:
            return self._clipped

    def lsb(self) -> float:
        """Amplitude of one least significant bit for the current bit depth."""
        with self._lock:
            return 1.0 / (1 << (self._bits - 1))

    def max_amplitude(self) -> int:
        """Largest representable positive integer sample."""
        with self._lock:
            return (1 << (self._bits - 1)) - 1

    def min_amplitude(self) -> int:
        """Smallest representable negative integer sample."""
        with self._lock:
            return -(1 << (self._bits - 1))

    def error_state(self, channel: int) -> float:
        """Last quantisation residual kept for the given channel."""
        with self._lock:
            return self._errors.get(channel, 0.0)

    def report(self) -> dict:
        """Counters and configuration of this instance."""
        with self._lock:
            return {
                "bits": self._bits,
                "dither": self._dither,
                "shaping": self._shaping,
                "blocks": self._blocks,
                "samples": self._samples,
                "clipped": self._clipped,
            }

    def config(self) -> dict:
        """Current bits, dither mode and shaping coefficient."""
        with self._lock:
            return {
                "bits": self._bits,
                "dither": self._dither,
                "shaping": self._shaping,
            }

    def latency(self) -> int:
        """Processing latency in samples."""
        return 0
