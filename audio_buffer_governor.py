"""Adaptive capture buffer governor driven by device callback health."""

from __future__ import annotations

import threading

WARN_LADDER_CLIPPED = "ladder-clipped"
WARN_TARGET_ABOVE_CAP = "target-above-cap"

STATS_KEYS = (
    "callbacks",
    "underruns",
    "escalations",
    "deescalations",
    "degraded_events",
)


class AudioBufferError(ValueError):
    """Raised when the governor refuses a configuration or a state change."""

    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


class AudioBufferGovernor:
    """Keep the capture buffer as small as the callback schedule allows."""

    def __init__(self, *, sample_rate=48000):
        self._sample_rate = sample_rate
        self._lock = threading.RLock()
        self._ladder = ()
        self._allowed = ()
        self._target_ms = 0
        self._max_ms = 0
        self._dwell_callbacks = 0
        self._tier = 0
        self._dwell = 0
        self._degraded = False
        self._warnings = []
        self._counters = {key: 0 for key in STATS_KEYS}

    def configure(self, ladder, target_ms, max_ms, dwell_callbacks):
        """Install the allowed buffer ladder and the latency budget."""
        raise NotImplementedError

    def allowed_ladder(self):
        """Return the buffer sizes that fit under the latency cap, ascending."""
        raise NotImplementedError

    def current_frames(self):
        """Return the number of frames the device is currently holding."""
        raise NotImplementedError

    def latency_ms(self):
        """Return the buffering latency of the current tier in milliseconds."""
        raise NotImplementedError

    def on_callback(self, underrun):
        """Feed one device callback result and return the next buffer size."""
        raise NotImplementedError

    def is_degraded(self):
        """Report whether the governor has given up on the latency budget."""
        raise NotImplementedError

    def status(self):
        """Return tier, frames, latency, dwell progress and the degraded flag."""
        raise NotImplementedError

    def warnings(self):
        """Return the advisories raised by the last configuration."""
        raise NotImplementedError

    def reset(self):
        """Return to the initial tier and zero every counter."""
        raise NotImplementedError

    def stats(self):
        """Return the five monotonic counters."""
        raise NotImplementedError

    def snapshot(self):
        """Return a detached snapshot of configuration and runtime state."""
        raise NotImplementedError

    def restore(self, state):
        """Rebuild the governor from a snapshot produced by snapshot()."""
        raise NotImplementedError
