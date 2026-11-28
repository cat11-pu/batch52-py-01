"""Sample accurate noise gate with hysteresis, hold timing and look-ahead.

The controller keeps a small state machine (closed, attacking, open, holding,
releasing), ramps gain per sample and returns the processed block together with
the state reached at the end of the block.  Detection is the loudest channel of
the current sample, so channels of one block are gated together.
"""

from __future__ import annotations

import threading

STATES = ("closed", "attacking", "open", "holding", "releasing")

DEFAULT_SAMPLE_RATE = 48000
MIN_SAMPLE_RATE = 1000
MAX_SAMPLE_RATE = 192000
MAX_LOOKAHEAD_MS = 200
MAX_BLOCK_SAMPLES = 1 << 20
MAX_TIMING_MS = 2000


class GateError(ValueError):
    """Raised when a gate configuration or block is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class NoiseGateController:
    """Sample accurate noise gate for one logical stream."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sample_rate = DEFAULT_SAMPLE_RATE
        self._threshold_open_db = 0.0
        self._threshold_close_db = 0.0
        self._attack_ms = 0.0
        self._hold_ms = 0.0
        self._release_ms = 0.0
        self._lookahead_ms = 0.0
        self._state = "closed"
        self._gain = 0.0
        self._history: list[str] = ["closed"]
        self._hold_elapsed = 0
        self._blocks = 0
        self._samples = 0

    def configure(self, *, threshold_open_db: float, threshold_close_db: float,
                  attack_ms: float, hold_ms: float, release_ms: float,
                  lookahead_ms: float = 0.0) -> None:
        """Set thresholds (dBFS) and timing (milliseconds)."""
        raise NotImplementedError

    def process(self, block):
        """Process one block and return (processed_block, state)."""
        raise NotImplementedError

    def state(self) -> str:
        """State reached at the end of the last processed block."""
        raise NotImplementedError

    def gain(self) -> float:
        """Current gain in the range 0.0 .. 1.0."""
        raise NotImplementedError

    def reset(self) -> None:
        """Return to closed with zero gain and empty counters."""
        raise NotImplementedError

    def set_sample_rate(self, rate: int) -> None:
        """Set the sample rate used to convert milliseconds to samples."""
        raise NotImplementedError

    def latency_samples(self) -> int:
        """Look-ahead delay expressed in samples."""
        raise NotImplementedError

    def stats(self) -> dict:
        """Counter snapshot for this controller."""
        raise NotImplementedError

    def state_history(self) -> list[str]:
        """Visited states in order, without consecutive duplicates."""
        raise NotImplementedError

    def max_block(self) -> int:
        """Hard cap on the number of samples accepted per call."""
        raise NotImplementedError

    def threshold_gap(self) -> float:
        """Distance between the open and the close threshold in dB."""
        raise NotImplementedError
