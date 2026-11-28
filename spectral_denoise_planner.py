"""Spectral denoise planner: noise estimate, floored per-bin gains, overlap-add."""

from __future__ import annotations

import threading

DEFAULT_SMOOTHING = 0.6


class SpectralDenoiseError(ValueError):
    """Raised when the denoise planner refuses a configuration or a block."""

    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


def hann_window(size):
    """Return the periodic Hann window of length ``size`` as a tuple."""
    raise NotImplementedError


class SpectralDenoisePlanner:
    """Plan one denoise pass over a multi channel PCM stream."""

    def __init__(self, *, channels=2, smoothing=DEFAULT_SMOOTHING):
        self._channels = channels
        self._smoothing = smoothing
        self._lock = threading.RLock()
        self._fft_size = 0
        self._hop = 0
        self._over_subtraction = 0.0
        self._gain_floor_db = 0.0
        self._bypass = False
        self._profile = None
        self._consumed = 0
        self._counters = {"blocks": 0, "samples": 0, "bypassed": 0}

    def configure(self, fft_size, hop, over_subtraction=2.0, gain_floor_db=-18.0):
        """Install the STFT geometry and the subtraction depth."""
        raise NotImplementedError

    def config(self):
        """Return the active geometry and tuning values."""
        raise NotImplementedError

    def estimate_noise(self, quiet_frames):
        """Average the magnitude spectrum of the supplied quiet frames."""
        raise NotImplementedError

    def noise_profile(self, channel):
        """Return the estimated noise magnitude per bin for one channel."""
        raise NotImplementedError

    def process(self, block):
        """Denoise one block of per-channel samples and return the same shape."""
        raise NotImplementedError

    def set_bypass(self, enabled):
        """Turn the sample-identical bypass path on or off."""
        raise NotImplementedError

    def is_bypass(self):
        """Report whether the bypass path is active."""
        raise NotImplementedError

    def frame_count(self):
        """Return how many hop frames have been advanced so far."""
        raise NotImplementedError

    def reset(self):
        """Drop the noise estimate, the sample carry and the counters."""
        raise NotImplementedError

    def stats(self):
        """Return the block, sample and bypassed-block counters."""
        raise NotImplementedError

    def snapshot(self):
        """Return a detached snapshot of geometry, profile and counters."""
        raise NotImplementedError

    def restore(self, state):
        """Rebuild the planner from a snapshot produced by snapshot()."""
        raise NotImplementedError
