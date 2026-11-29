"""Spectral denoise planner: noise estimate, floored per-bin gains, overlap-add."""

from __future__ import annotations

import math
import threading
from numbers import Real

DEFAULT_SMOOTHING = 0.6

_MIN_FFT_SIZE = 64
_MAX_FFT_SIZE = 4096
_MAX_BLOCK_LENGTH = 1 << 20
_SNAPSHOT_VERSION = 1


class SpectralDenoiseError(ValueError):
    """Raised when the denoise planner refuses a configuration or a block."""

    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value):
    if not isinstance(value, Real) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


def _is_power_of_two(value):
    return value > 0 and (value & (value - 1)) == 0


def hann_window(size):
    """Return the periodic Hann window of length ``size`` as a tuple."""
    if not _is_int(size) or size < 0:
        raise SpectralDenoiseError("SD_INVALID_CONFIG", "invalid window size")
    if size == 0:
        return ()
    return tuple(
        0.5 - 0.5 * math.cos(2.0 * math.pi * index / size)
        for index in range(size)
    )


def _fft_plan(size):
    bits = size.bit_length() - 1
    bit_reversed = [0] * size
    for index in range(size):
        value = index
        reversed_index = 0
        for _ in range(bits):
            reversed_index = (reversed_index << 1) | (value & 1)
            value >>= 1
        bit_reversed[index] = reversed_index

    forward_stages = []
    inverse_stages = []
    length = 2
    while length <= size:
        half = length // 2
        angle = -2.0 * math.pi / length
        stage = [
            complex(math.cos(angle * index), math.sin(angle * index))
            for index in range(half)
        ]
        forward_stages.append(stage)
        inverse_stages.append([value.conjugate() for value in stage])
        length <<= 1
    return bit_reversed, forward_stages, inverse_stages


def _fft(values, plan, inverse=False):
    size = len(values)
    work = [complex(value) for value in values]
    bit_reversed, forward_stages, inverse_stages = plan

    for index in range(size):
        target = bit_reversed[index]
        if index < target:
            work[index], work[target] = work[target], work[index]

    stages = inverse_stages if inverse else forward_stages
    length = 2
    for roots in stages:
        half = length // 2
        for start in range(0, size, length):
            for offset in range(half):
                even = work[start + offset]
                odd = work[start + offset + half] * roots[offset]
                work[start + offset] = even + odd
                work[start + offset + half] = even - odd
        length <<= 1

    if inverse:
        scale = 1.0 / size
        return [
            complex(value.real * scale, value.imag * scale) for value in work
        ]
    return work


def _validate_config(fft_size, hop, over_subtraction, gain_floor_db):
    if not _is_int(fft_size):
        raise SpectralDenoiseError("SD_INVALID_CONFIG", "fft_size must be an integer")
    if (
        fft_size < _MIN_FFT_SIZE
        or fft_size > _MAX_FFT_SIZE
        or not _is_power_of_two(fft_size)
    ):
        raise SpectralDenoiseError(
            "SD_INVALID_CONFIG",
            "fft_size must be a power of two between 64 and 4096",
        )
    if not _is_int(hop) or hop <= 0:
        raise SpectralDenoiseError("SD_INVALID_CONFIG", "hop must be a positive integer")
    if fft_size % hop != 0:
        raise SpectralDenoiseError("SD_INVALID_CONFIG", "hop must divide fft_size")
    ratio = fft_size // hop
    if ratio < 2 or ratio > 8:
        raise SpectralDenoiseError(
            "SD_INVALID_CONFIG", "fft_size / hop must be between 2 and 8"
        )
    if not _is_number(over_subtraction) or over_subtraction <= 0:
        raise SpectralDenoiseError(
            "SD_INVALID_CONFIG", "over_subtraction must be greater than zero"
        )
    if not _is_number(gain_floor_db) or not -120.0 <= gain_floor_db <= 0.0:
        raise SpectralDenoiseError(
            "SD_INVALID_CONFIG", "gain_floor_db must be between -120 and 0"
        )
    return (
        fft_size,
        hop,
        float(over_subtraction),
        float(gain_floor_db),
    )


def _validate_channels(channels):
    if not _is_int(channels) or channels <= 0:
        raise SpectralDenoiseError(
            "SD_INVALID_CONFIG", "channels must be a positive integer"
        )
    return channels


def _validate_smoothing(smoothing):
    if not _is_number(smoothing) or not 0.0 <= smoothing <= 1.0:
        raise SpectralDenoiseError(
            "SD_INVALID_CONFIG", "smoothing must be between zero and one"
        )
    return float(smoothing)


class SpectralDenoisePlanner:
    """Plan one denoise pass over a multi channel PCM stream."""

    def __init__(self, *, channels=2, smoothing=DEFAULT_SMOOTHING):
        self._channels = _validate_channels(channels)
        self._smoothing = _validate_smoothing(smoothing)
        self._lock = threading.RLock()
        self._fft_size = 0
        self._hop = 0
        self._over_subtraction = 0.0
        self._gain_floor_db = 0.0
        self._gain_floor = 1.0
        self._bypass = False
        self._profile = None
        self._consumed = 0
        self._counters = {"blocks": 0, "samples": 0, "bypassed": 0}
        self._window = ()
        self._window_squared = ()
        self._window_squares = 0.0
        self._fft_plan = None

    def _install_geometry(self, fft_size, hop, over_subtraction, gain_floor_db):
        window = hann_window(fft_size)
        window_squared = tuple(value * value for value in window)
        self._fft_size = fft_size
        self._hop = hop
        self._over_subtraction = over_subtraction
        self._gain_floor_db = gain_floor_db
        self._gain_floor = 10.0 ** (gain_floor_db / 20.0)
        self._window = window
        self._window_squared = window_squared
        self._window_squares = sum(window_squared)
        self._fft_plan = _fft_plan(fft_size)
        self._profile = None
        self._consumed = 0

    def configure(self, fft_size, hop, over_subtraction=2.0, gain_floor_db=-18.0):
        """Install the STFT geometry and the subtraction depth."""
        geometry = _validate_config(
            fft_size, hop, over_subtraction, gain_floor_db
        )
        with self._lock:
            self._install_geometry(*geometry)

    def config(self):
        """Return the active geometry and tuning values."""
        with self._lock:
            return {
                "fft_size": self._fft_size,
                "hop": self._hop,
                "over_subtraction": self._over_subtraction,
                "gain_floor_db": self._gain_floor_db,
                "channels": self._channels,
                "smoothing": self._smoothing,
            }

    @staticmethod
    def _validate_frame_batch(quiet_frames, channels, fft_size):
        if not isinstance(quiet_frames, list) or not quiet_frames:
            raise SpectralDenoiseError(
                "SD_INVALID_NOISE", "quiet_frames must be a non-empty list"
            )
        for frame in quiet_frames:
            if not isinstance(frame, list) or len(frame) != channels:
                raise SpectralDenoiseError(
                    "SD_INVALID_NOISE", "each frame must contain one row per channel"
                )
            for row in frame:
                if not isinstance(row, list) or len(row) != fft_size:
                    raise SpectralDenoiseError(
                        "SD_INVALID_NOISE",
                        "each noise row must match fft_size",
                    )
                if not all(_is_number(value) for value in row):
                    raise SpectralDenoiseError(
                        "SD_INVALID_NOISE", "noise samples must be numeric"
                    )

    def estimate_noise(self, quiet_frames):
        """Average the magnitude spectrum of the supplied quiet frames."""
        with self._lock:
            if self._fft_size == 0:
                raise SpectralDenoiseError(
                    "SD_INVALID_CONFIG", "planner is not configured"
                )
            channels = self._channels
            fft_size = self._fft_size
            self._validate_frame_batch(quiet_frames, channels, fft_size)

            window = self._window
            plan = self._fft_plan
            bins = fft_size // 2 + 1
            totals = [[0.0] * bins for _ in range(channels)]

            for frame in quiet_frames:
                for channel in range(channels):
                    row = frame[channel]
                    windowed = [
                        float(row[index]) * window[index]
                        for index in range(fft_size)
                    ]
                    spectrum = _fft(windowed, plan)
                    target = totals[channel]
                    for index in range(bins):
                        target[index] += abs(spectrum[index])

            frame_count = len(quiet_frames)
            averages = [
                [value / frame_count for value in row] for row in totals
            ]

            if self._profile is None:
                self._profile = averages
            else:
                alpha = self._smoothing
                fresh = 1.0 - alpha
                self._profile = [
                    [
                        alpha * old + fresh * new
                        for old, new in zip(old_row, new_row)
                    ]
                    for old_row, new_row in zip(self._profile, averages)
                ]

    def noise_profile(self, channel):
        """Return the estimated noise magnitude per bin for one channel."""
        with self._lock:
            if self._profile is None:
                raise SpectralDenoiseError(
                    "SD_NOISE_PROFILE", "no noise estimate is available"
                )
            if (
                not _is_int(channel)
                or channel < 0
                or channel >= self._channels
            ):
                raise SpectralDenoiseError(
                    "SD_INVALID_CHANNEL", "channel is out of range"
                )
            return list(self._profile[channel])

    def _validate_block(self, block):
        channels = self._channels
        fft_size = self._fft_size
        if not isinstance(block, list) or len(block) != channels:
            raise SpectralDenoiseError(
                "SD_INVALID_BLOCK", "block must contain one row per channel"
            )

        length = None
        for row in block:
            if not isinstance(row, list):
                raise SpectralDenoiseError(
                    "SD_INVALID_BLOCK", "each channel row must be a list"
                )
            if length is None:
                length = len(row)
            elif len(row) != length:
                raise SpectralDenoiseError(
                    "SD_INVALID_BLOCK", "all channel rows must have equal length"
                )

        if length is None or length < fft_size or length > _MAX_BLOCK_LENGTH:
            raise SpectralDenoiseError(
                "SD_INVALID_BLOCK", "invalid block length"
            )

        for row in block:
            if not all(_is_number(value) for value in row):
                raise SpectralDenoiseError(
                    "SD_INVALID_BLOCK", "block samples must be numeric"
                )
        return length

    def _process_frame(self, row, start, length, profile, output):
        fft_size = self._fft_size
        window = self._window
        plan = self._fft_plan
        floor = self._gain_floor
        over_subtraction = self._over_subtraction
        half = fft_size // 2

        windowed = [0.0] * fft_size
        source_start = max(0, start)
        source_stop = min(length, start + fft_size)
        for index in range(source_start, source_stop):
            windowed[index - start] = float(row[index]) * window[index - start]

        spectrum = _fft(windowed, plan)
        for index in range(half + 1):
            magnitude = abs(spectrum[index])
            if magnitude > 0.0:
                gain = 1.0 - over_subtraction * profile[index] / magnitude
                if gain < floor:
                    gain = floor
                elif gain > 1.0:
                    gain = 1.0
            else:
                gain = floor
            spectrum[index] *= gain
            if index != 0 and index != half:
                spectrum[fft_size - index] *= gain

        frame = _fft(spectrum, plan, inverse=True)
        for index in range(fft_size):
            target = start + index
            if 0 <= target < length:
                output[target] += frame[index].real * window[index]

    def _denoise_block(self, block, length):
        channels = self._channels
        fft_size = self._fft_size
        hop = self._hop
        window = self._window
        window_squared = self._window_squared
        output = [[0.0] * length for _ in range(channels)]
        normalization = [0.0] * length

        first_start = -((fft_size - 1) // hop) * hop
        last_start = ((length - 1) // hop) * hop
        starts = range(first_start, last_start + 1, hop)
        for start in starts:
            source_start = max(0, start)
            source_stop = min(length, start + fft_size)
            for target in range(source_start, source_stop):
                normalization[target] += window_squared[target - start]

        for channel in range(channels):
            row = block[channel]
            if not any(value != 0 for value in row):
                continue
            profile = self._profile[channel]
            target = output[channel]
            for start in starts:
                self._process_frame(row, start, length, profile, target)

        for channel in range(channels):
            row = output[channel]
            for index in range(length):
                weight = normalization[index]
                row[index] = 0.0 if weight == 0.0 else row[index] / weight
        return output

    def process(self, block):
        """Denoise one block of per-channel samples and return the same shape."""
        with self._lock:
            length = self._validate_block(block)
            bypass = self._bypass
            if not bypass and self._profile is None:
                raise SpectralDenoiseError(
                    "SD_NOISE_PROFILE", "no noise estimate is available"
                )

            if bypass:
                output = [list(row) for row in block]
                self._counters["bypassed"] += 1
            else:
                output = self._denoise_block(block, length)

            self._counters["blocks"] += 1
            self._counters["samples"] += length
            self._consumed += length
            return output

    def set_bypass(self, enabled):
        """Turn the sample-identical bypass path on or off."""
        if not isinstance(enabled, bool):
            raise SpectralDenoiseError(
                "SD_INVALID_REQUEST", "bypass must be a boolean"
            )
        with self._lock:
            self._bypass = enabled

    def is_bypass(self):
        """Report whether the bypass path is active."""
        with self._lock:
            return self._bypass

    def frame_count(self):
        """Return how many hop frames have been advanced so far."""
        with self._lock:
            if self._hop <= 0:
                return 0
            return self._consumed // self._hop

    def reset(self):
        """Drop the noise estimate, the sample carry and the counters."""
        with self._lock:
            self._profile = None
            self._consumed = 0
            self._counters = {"blocks": 0, "samples": 0, "bypassed": 0}

    def stats(self):
        """Return the block, sample and bypassed-block counters."""
        with self._lock:
            return dict(self._counters)

    def snapshot(self):
        """Return a detached snapshot of geometry, profile and counters."""
        with self._lock:
            profile = (
                None
                if self._profile is None
                else [list(row) for row in self._profile]
            )
            return {
                "version": _SNAPSHOT_VERSION,
                "config": self.config(),
                "profile": profile,
                "bypass": self._bypass,
                "consumed": self._consumed,
                "counters": dict(self._counters),
            }

    @staticmethod
    def _validate_snapshot(state):
        if not isinstance(state, dict):
            raise SpectralDenoiseError(
                "SD_SNAPSHOT_INVALID", "snapshot must be a dictionary"
            )
        required = {
            "version",
            "config",
            "profile",
            "bypass",
            "consumed",
            "counters",
        }
        if not required.issubset(state):
            raise SpectralDenoiseError(
                "SD_SNAPSHOT_INVALID", "snapshot is missing fields"
            )
        if not _is_int(state["version"]) or state["version"] != _SNAPSHOT_VERSION:
            raise SpectralDenoiseError(
                "SD_SNAPSHOT_INVALID", "unsupported snapshot version"
            )

        config = state["config"]
        if not isinstance(config, dict):
            raise SpectralDenoiseError(
                "SD_SNAPSHOT_INVALID", "config must be a dictionary"
            )
        config_fields = {
            "fft_size",
            "hop",
            "over_subtraction",
            "gain_floor_db",
            "channels",
            "smoothing",
        }
        if not config_fields.issubset(config):
            raise SpectralDenoiseError(
                "SD_SNAPSHOT_INVALID", "config is incomplete"
            )

        try:
            fft_size = config["fft_size"]
            hop = config["hop"]
            over_subtraction = config["over_subtraction"]
            gain_floor_db = config["gain_floor_db"]
            if (
                _is_int(fft_size)
                and _is_int(hop)
                and fft_size == 0
                and hop == 0
            ):
                if (
                    not _is_number(over_subtraction)
                    or float(over_subtraction) != 0.0
                    or not _is_number(gain_floor_db)
                    or float(gain_floor_db) != 0.0
                ):
                    raise SpectralDenoiseError(
                        "SD_SNAPSHOT_INVALID",
                        "unconfigured geometry has tuning values",
                    )
                geometry = None
            else:
                geometry = _validate_config(
                    fft_size, hop, over_subtraction, gain_floor_db
                )
            channels = _validate_channels(config["channels"])
            smoothing = _validate_smoothing(config["smoothing"])
        except SpectralDenoiseError as exc:
            raise SpectralDenoiseError("SD_SNAPSHOT_INVALID", exc.detail) from None

        profile = state["profile"]
        bins = None if geometry is None else geometry[0] // 2 + 1
        if profile is not None:
            if bins is None:
                raise SpectralDenoiseError(
                    "SD_SNAPSHOT_INVALID",
                    "an unconfigured planner cannot have a profile",
                )
            if not isinstance(profile, list) or len(profile) != channels:
                raise SpectralDenoiseError(
                    "SD_SNAPSHOT_INVALID", "profile shape is invalid"
                )
            checked_profile = []
            for row in profile:
                if not isinstance(row, list) or len(row) != bins:
                    raise SpectralDenoiseError(
                        "SD_SNAPSHOT_INVALID", "profile shape is invalid"
                    )
                checked_row = []
                for value in row:
                    if not _is_number(value) or value < 0.0:
                        raise SpectralDenoiseError(
                            "SD_SNAPSHOT_INVALID", "profile values are invalid"
                        )
                    checked_row.append(float(value))
                checked_profile.append(checked_row)
            profile = checked_profile

        bypass = state["bypass"]
        if not isinstance(bypass, bool):
            raise SpectralDenoiseError(
                "SD_SNAPSHOT_INVALID", "bypass must be a boolean"
            )

        consumed = state["consumed"]
        if not _is_int(consumed) or consumed < 0:
            raise SpectralDenoiseError(
                "SD_SNAPSHOT_INVALID", "consumed sample count is invalid"
            )

        counters = state["counters"]
        if not isinstance(counters, dict):
            raise SpectralDenoiseError(
                "SD_SNAPSHOT_INVALID", "counters must be a dictionary"
            )
        counter_fields = {"blocks", "samples", "bypassed"}
        if not counter_fields.issubset(counters):
            raise SpectralDenoiseError(
                "SD_SNAPSHOT_INVALID", "counters are incomplete"
            )
        checked_counters = {}
        for name in counter_fields:
            value = counters[name]
            if not _is_int(value) or value < 0:
                raise SpectralDenoiseError(
                    "SD_SNAPSHOT_INVALID", "counter values are invalid"
                )
            checked_counters[name] = value
        if checked_counters["bypassed"] > checked_counters["blocks"]:
            raise SpectralDenoiseError(
                "SD_SNAPSHOT_INVALID", "bypassed counter exceeds block counter"
            )

        return (
            geometry,
            channels,
            smoothing,
            profile,
            bypass,
            consumed,
            checked_counters,
        )

    def restore(self, state):
        """Rebuild the planner from a snapshot produced by snapshot()."""
        with self._lock:
            (
                geometry,
                channels,
                smoothing,
                profile,
                bypass,
                consumed,
                counters,
            ) = self._validate_snapshot(state)

            self._channels = channels
            self._smoothing = smoothing
            if geometry is None:
                self._fft_size = 0
                self._hop = 0
                self._over_subtraction = 0.0
                self._gain_floor_db = 0.0
                self._gain_floor = 1.0
                self._window = ()
                self._window_squared = ()
                self._window_squares = 0.0
                self._fft_plan = None
                self._profile = None
            else:
                self._install_geometry(*geometry)
                self._profile = profile
            self._bypass = bypass
            self._consumed = consumed
            self._counters = counters
