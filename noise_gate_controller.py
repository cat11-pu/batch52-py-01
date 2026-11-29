"""Sample accurate noise gate with hysteresis, hold timing and look-ahead.

The controller keeps a small state machine (closed, attacking, open, holding,
releasing), ramps gain per sample and returns the processed block together with
the state reached at the end of the block.  Detection is the loudest channel of
the current sample, so channels of one block are gated together.
"""

from __future__ import annotations

import math
import numbers
import threading
from collections import deque

STATES = ("closed", "attacking", "open", "holding", "releasing")

DEFAULT_SAMPLE_RATE = 48000
MIN_SAMPLE_RATE = 1000
MAX_SAMPLE_RATE = 192000
MIN_THRESHOLD_DB = -120.0
MAX_THRESHOLD_DB = 0.0
MAX_LOOKAHEAD_MS = 200.0
MAX_BLOCK_SAMPLES = 1 << 20
MAX_TIMING_MS = 2000.0


class GateError(ValueError):
    """Raised when a gate configuration or block is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def _finite_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _is_channel(value: object) -> bool:
    if isinstance(value, (str, bytes, bytearray)):
        return False
    return hasattr(value, "__len__") and hasattr(value, "__getitem__")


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

        self._open_amplitude = 1.0
        self._close_amplitude = 1.0
        self._attack_step = 1.0
        self._release_step = 1.0
        self._hold_samples = 0
        self._lookahead_samples = 0

        self._state = "closed"
        self._gain = 0.0
        self._history: list[str] = ["closed"]
        self._hold_remaining = 0
        self._delay: deque[object] = deque()

        self._blocks = 0
        self._samples = 0

    def _recompute_derived(self) -> None:
        """Convert millisecond settings to sample-domain values once."""
        self._open_amplitude = 10.0 ** (self._threshold_open_db / 20.0)
        self._close_amplitude = 10.0 ** (self._threshold_close_db / 20.0)

        rate = float(self._sample_rate)
        attack_span = self._attack_ms * rate / 1000.0
        release_span = self._release_ms * rate / 1000.0
        self._attack_step = 1.0 if attack_span <= 0.0 else 1.0 / attack_span
        self._release_step = 1.0 if release_span <= 0.0 else 1.0 / release_span

        hold_samples = int(math.floor(self._hold_ms * rate / 1000.0 + 0.5))
        lookahead_samples = int(math.floor(
            self._lookahead_ms * rate / 1000.0 + 0.5
        ))
        self._hold_samples = hold_samples

        if lookahead_samples != self._lookahead_samples:
            self._lookahead_samples = lookahead_samples
            self._delay = deque([None] * lookahead_samples)

    def _set_state(self, state: str) -> None:
        if state == self._state:
            return
        self._state = state
        if self._history[-1] != state:
            self._history.append(state)

    def _attack(self) -> float:
        if self._attack_step >= 1.0:
            self._gain = 1.0
            self._set_state("open")
            return self._gain

        self._set_state("attacking")
        self._gain = min(1.0, self._gain + self._attack_step)
        if self._gain >= 1.0:
            self._gain = 1.0
            self._set_state("open")
        return self._gain

    def _release(self) -> float:
        if self._release_step >= 1.0:
            self._gain = 0.0
            self._set_state("closed")
            return self._gain

        self._set_state("releasing")
        self._gain = max(0.0, self._gain - self._release_step)
        if self._gain <= 0.0:
            self._gain = 0.0
            self._set_state("closed")
        return self._gain

    def _advance(self, level: float) -> float:
        """Advance the detector and gain state by one input sample."""
        above_open = level >= self._open_amplitude
        above_close = level >= self._close_amplitude
        state = self._state

        if state == "closed":
            if above_open:
                self._hold_remaining = 0
                self._attack()
            else:
                self._gain = 0.0
            return self._gain

        if state == "attacking":
            # The attack ramp is sample-counted and completes even if the
            # triggering transient is shorter than the attack time.
            self._attack()
            return self._gain

        if state == "open":
            if above_close:
                self._gain = 1.0
                self._hold_remaining = 0
                return self._gain

            if self._hold_samples <= 0:
                self._release()
            else:
                self._set_state("holding")
                self._hold_remaining = self._hold_samples - 1
            return self._gain

        if state == "holding":
            if above_close:
                self._hold_remaining = 0
                self._gain = 1.0
                self._set_state("open")
                return self._gain

            if self._hold_remaining > 0:
                self._hold_remaining -= 1
                return self._gain

            self._release()
            return self._gain

        if state == "releasing":
            if above_close:
                self._hold_remaining = 0
                self._attack()
                return self._gain

            self._release()
            return self._gain

        # Defensive fallback; _state is private and only set above.
        self._gain = 0.0
        self._set_state("closed")
        return self._gain

    def _normalise_block(self, block):
        """Return (data, mono, frame_count) without changing gate state."""
        if not hasattr(block, "__len__"):
            try:
                block = list(block)
            except TypeError as exc:
                raise GateError("GATE_EMPTY_BLOCK", block) from exc

        length = len(block)
        if length == 0:
            raise GateError("GATE_EMPTY_BLOCK", length)

        first = block[0]
        if _is_channel(first):
            try:
                channels = [list(channel) for channel in block]
            except TypeError as exc:
                raise GateError("GATE_BAD_BLOCK", "channels must be sequences") from exc

            if not channels or any(len(channel) == 0 for channel in channels):
                if channels and all(len(channel) == 0 for channel in channels):
                    raise GateError("GATE_EMPTY_BLOCK", 0)
                raise GateError("GATE_BAD_BLOCK", "empty channel")

            frame_count = len(channels[0])
            if any(len(channel) != frame_count for channel in channels):
                raise GateError("GATE_BAD_BLOCK", "channel lengths differ")
            if frame_count > MAX_BLOCK_SAMPLES:
                raise GateError("GATE_BLOCK_TOO_LARGE", frame_count)
            return channels, False, frame_count

        try:
            samples = list(block)
        except TypeError as exc:
            raise GateError("GATE_BAD_BLOCK", "block must be a sequence") from exc

        frame_count = len(samples)
        if frame_count == 0:
            raise GateError("GATE_EMPTY_BLOCK", 0)
        if frame_count > MAX_BLOCK_SAMPLES:
            raise GateError("GATE_BLOCK_TOO_LARGE", frame_count)
        return samples, True, frame_count

    @staticmethod
    def _sample(value: object) -> float:
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise GateError("GATE_BAD_BLOCK", "samples must be numeric") from exc

    def _process_mono(self, samples: list) -> list[float]:
        output: list[float] = []
        for raw in samples:
            sample = self._sample(raw)
            gain = self._advance(abs(sample))
            self._delay.append(sample)
            delayed = self._delay.popleft()
            output.append(0.0 if delayed is None else delayed * gain)
        return output

    def _process_channels(self, channels: list[list]) -> list[list[float]]:
        channel_count = len(channels)
        data = [[self._sample(value) for value in channel] for channel in channels]
        output: list[list[float]] = [[] for _ in range(channel_count)]

        for frame_index in range(len(data[0])):
            frame = tuple(channel[frame_index] for channel in data)
            level = max(abs(value) for value in frame)
            gain = self._advance(level)
            self._delay.append(frame)
            delayed = self._delay.popleft()

            if delayed is None:
                for channel_output in output:
                    channel_output.append(0.0)
            else:
                for index, value in enumerate(delayed):
                    output[index].append(value * gain)
        return output

    def configure(self, *, threshold_open_db: float, threshold_close_db: float,
                  attack_ms: float, hold_ms: float, release_ms: float,
                  lookahead_ms: float = 0.0) -> None:
        """Set thresholds (dBFS) and timing (milliseconds)."""
        open_db = _finite_float(threshold_open_db)
        close_db = _finite_float(threshold_close_db)
        if (open_db is None or close_db is None
                or open_db < MIN_THRESHOLD_DB or open_db > MAX_THRESHOLD_DB
                or close_db < MIN_THRESHOLD_DB or close_db > MAX_THRESHOLD_DB
                or open_db <= close_db):
            raise GateError("GATE_BAD_THRESHOLDS", {
                "open": threshold_open_db,
                "close": threshold_close_db,
            })

        attack = _finite_float(attack_ms)
        hold = _finite_float(hold_ms)
        release = _finite_float(release_ms)
        if (attack is None or hold is None or release is None
                or attack < 0.0 or attack > MAX_TIMING_MS
                or hold < 0.0 or hold > MAX_TIMING_MS
                or release < 0.0 or release > MAX_TIMING_MS):
            raise GateError("GATE_BAD_TIMING", {
                "attack_ms": attack_ms,
                "hold_ms": hold_ms,
                "release_ms": release_ms,
            })

        lookahead = _finite_float(lookahead_ms)
        if (lookahead is None or lookahead < 0.0
                or lookahead > MAX_LOOKAHEAD_MS):
            raise GateError("GATE_LOOKAHEAD_TOO_LONG", lookahead_ms)

        with self._lock:
            self._threshold_open_db = open_db
            self._threshold_close_db = close_db
            self._attack_ms = attack
            self._hold_ms = hold
            self._release_ms = release
            self._lookahead_ms = lookahead
            self._recompute_derived()

    def process(self, block):
        """Process one block and return (processed_block, state)."""
        with self._lock:
            data, mono, frame_count = self._normalise_block(block)

            if mono:
                output = self._process_mono(data)
            else:
                output = self._process_channels(data)

            self._blocks += 1
            self._samples += frame_count
            return output, self._state

    def state(self) -> str:
        """State reached at the end of the last processed block."""
        with self._lock:
            return self._state

    def gain(self) -> float:
        """Current gain in the range 0.0 .. 1.0."""
        with self._lock:
            return self._gain

    def reset(self) -> None:
        """Return to closed with zero gain and empty counters."""
        with self._lock:
            self._state = "closed"
            self._gain = 0.0
            self._history = ["closed"]
            self._hold_remaining = 0
            self._delay = deque([None] * self._lookahead_samples)
            self._blocks = 0
            self._samples = 0

    def set_sample_rate(self, rate: int) -> None:
        """Set the sample rate used to convert milliseconds to samples."""
        if (not isinstance(rate, numbers.Real) or isinstance(rate, bool)):
            raise GateError("GATE_BAD_RATE", rate)
        try:
            numeric = float(rate)
        except (TypeError, ValueError) as exc:
            raise GateError("GATE_BAD_RATE", rate) from exc
        if (not math.isfinite(numeric) or not numeric.is_integer()
                or numeric < MIN_SAMPLE_RATE or numeric > MAX_SAMPLE_RATE):
            raise GateError("GATE_BAD_RATE", rate)

        with self._lock:
            self._sample_rate = int(numeric)
            self._recompute_derived()

    def latency_samples(self) -> int:
        """Look-ahead delay expressed in samples."""
        with self._lock:
            return self._lookahead_samples

    def stats(self) -> dict:
        """Counter snapshot for this controller."""
        with self._lock:
            return {"blocks": self._blocks, "samples": self._samples}

    def state_history(self) -> list[str]:
        """Visited states in order, without consecutive duplicates."""
        with self._lock:
            return list(self._history)

    def max_block(self) -> int:
        """Hard cap on the number of samples accepted per call."""
        return MAX_BLOCK_SAMPLES

    def threshold_gap(self) -> float:
        """Distance between the open and the close threshold in dB."""
        with self._lock:
            return self._threshold_open_db - self._threshold_close_db
