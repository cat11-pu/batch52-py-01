"""Adaptive capture buffer governor driven by device callback health."""

from __future__ import annotations

import math
import threading
from collections.abc import Sequence
from fractions import Fraction

WARN_LADDER_CLIPPED = "ladder-clipped"
WARN_TARGET_ABOVE_CAP = "target-above-cap"

MAX_LADDER_LENGTH = 64
MAX_SAMPLE_RATE = 384000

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
        if not _is_positive_int(sample_rate) or sample_rate > MAX_SAMPLE_RATE:
            raise AudioBufferError(
                "BUF_INVALID_CONFIG",
                f"sample_rate must be an integer from 1 to {MAX_SAMPLE_RATE}",
            )

        self._sample_rate = sample_rate
        self._lock = threading.RLock()
        self._configured = False
        self._ladder = ()
        self._allowed = ()
        self._target_ms = 0
        self._max_ms = 0
        self._dwell_callbacks = 0
        self._tier = 0
        self._initial_tier = 0
        self._dwell = 0
        self._degraded = False
        self._warnings = ()
        self._counters = {key: 0 for key in STATS_KEYS}

    def configure(self, ladder, target_ms, max_ms, dwell_callbacks):
        """Install the allowed buffer ladder and the latency budget."""
        with self._lock:
            raw_ladder = _validate_ladder(ladder)
            target = _validate_positive_number(target_ms, "target_ms")
            cap = _validate_positive_number(max_ms, "max_ms")
            dwell = _validate_positive_int(
                dwell_callbacks, "dwell_callbacks"
            )

            allowed = tuple(
                frames for frames in raw_ladder
                if _fits_latency(frames, cap, self._sample_rate)
            )
            if not allowed:
                raise AudioBufferError(
                    "BUF_LATENCY_UNREACHABLE",
                    "no ladder tier fits under max_ms",
                )

            warnings = []
            if len(allowed) != len(raw_ladder):
                warnings.append(WARN_LADDER_CLIPPED)

            if target > cap:
                target = cap
                warnings.append(WARN_TARGET_ABOVE_CAP)

            initial_tier = _first_tier_at_or_above(
                allowed, target, self._sample_rate
            )

            self._configured = True
            self._ladder = raw_ladder
            self._allowed = allowed
            self._target_ms = target
            self._max_ms = cap
            self._dwell_callbacks = dwell
            self._tier = initial_tier
            self._initial_tier = initial_tier
            self._dwell = 0
            self._degraded = False
            self._warnings = tuple(warnings)

    def allowed_ladder(self):
        """Return the buffer sizes that fit under the latency cap, ascending."""
        with self._lock:
            return self._allowed

    def current_frames(self):
        """Return the number of frames the device is currently holding."""
        with self._lock:
            if not self._configured:
                return 0
            return self._allowed[self._tier]

    def latency_ms(self):
        """Return the buffering latency of the current tier in milliseconds."""
        with self._lock:
            if not self._configured:
                return 0.0
            return _frames_to_ms(self._allowed[self._tier], self._sample_rate)

    def on_callback(self, underrun):
        """Feed one device callback result and return the next buffer size."""
        with self._lock:
            if not self._configured:
                raise AudioBufferError(
                    "BUF_NOT_CONFIGURED",
                    "configure() must be called before on_callback()",
                )
            if type(underrun) is not bool:
                raise AudioBufferError(
                    "BUF_CALLBACK_INVALID",
                    "underrun must be a bool",
                )

            self._counters["callbacks"] += 1

            if underrun:
                self._counters["underruns"] += 1
                self._dwell = 0

                if self._degraded:
                    self._counters["degraded_events"] += 1

                if self._tier < len(self._allowed) - 1:
                    self._tier += 1
                    self._counters["escalations"] += 1
                elif not self._degraded:
                    self._degraded = True
                    self._counters["degraded_events"] += 1
            else:
                self._dwell += 1
                if self._tier > 0 and self._dwell >= self._dwell_callbacks:
                    self._tier -= 1
                    self._dwell = 0
                    self._counters["deescalations"] += 1

            return self._allowed[self._tier]

    def is_degraded(self):
        """Report whether the governor has given up on the latency budget."""
        with self._lock:
            return self._degraded

    def status(self):
        """Return tier, frames, latency, dwell progress and the degraded flag."""
        with self._lock:
            if not self._configured:
                return {
                    "tier": 0,
                    "frames": 0,
                    "latency_ms": 0.0,
                    "dwell": 0,
                    "dwell_target": 0,
                    "degraded": False,
                }
            return {
                "tier": self._tier,
                "frames": self._allowed[self._tier],
                "latency_ms": _frames_to_ms(
                    self._allowed[self._tier], self._sample_rate
                ),
                "dwell": self._dwell,
                "dwell_target": self._dwell_callbacks,
                "degraded": self._degraded,
            }

    def warnings(self):
        """Return the advisories raised by the last configuration."""
        with self._lock:
            return list(self._warnings)

    def reset(self):
        """Return to the initial tier and zero every counter."""
        with self._lock:
            self._tier = self._initial_tier if self._configured else 0
            self._dwell = 0
            self._degraded = False
            self._counters = {key: 0 for key in STATS_KEYS}

    def stats(self):
        """Return the five monotonic counters."""
        with self._lock:
            return dict(self._counters)

    def snapshot(self):
        """Return a detached snapshot of configuration and runtime state."""
        with self._lock:
            return {
                "version": 1,
                "configured": self._configured,
                "sample_rate": self._sample_rate,
                "ladder": list(self._allowed),
                "target_ms": self._target_ms,
                "max_ms": self._max_ms,
                "dwell_callbacks": self._dwell_callbacks,
                "tier": self._tier,
                "frames": (
                    self._allowed[self._tier] if self._configured else 0
                ),
                "dwell": self._dwell,
                "degraded": self._degraded,
                "warnings": list(self._warnings),
                "counters": dict(self._counters),
            }

    def restore(self, state):
        """Rebuild the governor from a snapshot produced by snapshot()."""
        with self._lock:
            restored = _parse_snapshot(state)
            initial_tier = (
                _first_tier_at_or_above(
                    restored["ladder"],
                    restored["target_ms"],
                    restored["sample_rate"],
                )
                if restored["configured"] else 0
            )

            self._sample_rate = restored["sample_rate"]
            self._configured = restored["configured"]
            self._ladder = restored["ladder"]
            self._allowed = restored["ladder"]
            self._target_ms = restored["target_ms"]
            self._max_ms = restored["max_ms"]
            self._dwell_callbacks = restored["dwell_callbacks"]
            self._tier = restored["tier"]
            self._initial_tier = initial_tier
            self._dwell = restored["dwell"]
            self._degraded = restored["degraded"]
            self._warnings = restored["warnings"]
            self._counters = restored["counters"]


def _is_positive_int(value):
    return type(value) is int and value > 0


def _validate_positive_int(value, name):
    if not _is_positive_int(value):
        raise AudioBufferError(
            "BUF_INVALID_CONFIG",
            f"{name} must be a positive integer",
        )
    return value


def _validate_positive_number(value, name):
    if type(value) is int:
        valid = value > 0
    elif type(value) is float:
        valid = math.isfinite(value) and value > 0
    else:
        valid = False
    if not valid:
        raise AudioBufferError(
            "BUF_INVALID_CONFIG",
            f"{name} must be a positive finite number",
        )
    return value


def _validate_ladder(ladder):
    if (isinstance(ladder, (str, bytes, bytearray))
            or not isinstance(ladder, Sequence)):
        raise AudioBufferError(
            "BUF_INVALID_CONFIG",
            "ladder must be a non-empty sequence of positive integers",
        )

    try:
        values = tuple(ladder)
    except Exception as exc:
        raise AudioBufferError(
            "BUF_INVALID_CONFIG",
            "ladder must be a non-empty sequence of positive integers",
        ) from exc

    if not values or len(values) > MAX_LADDER_LENGTH:
        raise AudioBufferError(
            "BUF_INVALID_CONFIG",
            f"ladder length must be between 1 and {MAX_LADDER_LENGTH}",
        )

    previous = 0
    for value in values:
        if not _is_positive_int(value) or value <= previous:
            raise AudioBufferError(
                "BUF_INVALID_CONFIG",
                "ladder must contain strictly increasing positive integers",
            )
        previous = value
    return values


def _to_fraction(value):
    if type(value) is int:
        return Fraction(value, 1)
    return Fraction.from_float(value)


def _frames_to_ms(frames, sample_rate):
    return float(Fraction(frames * 1000, sample_rate))


def _fits_latency(frames, max_ms, sample_rate):
    return (
        Fraction(frames * 1000, sample_rate)
        <= _to_fraction(max_ms)
    )


def _first_tier_at_or_above(ladder, target_ms, sample_rate):
    target = _to_fraction(target_ms)
    for index, frames in enumerate(ladder):
        if Fraction(frames * 1000, sample_rate) >= target:
            return index
    return len(ladder) - 1


def _snapshot_invalid(detail):
    raise AudioBufferError("BUF_SNAPSHOT_INVALID", detail)


def _parse_snapshot(state):
    if type(state) is not dict:
        _snapshot_invalid("snapshot must be a dict")

    required = {
        "version",
        "configured",
        "sample_rate",
        "ladder",
        "target_ms",
        "max_ms",
        "dwell_callbacks",
        "tier",
        "frames",
        "dwell",
        "degraded",
        "warnings",
        "counters",
    }
    if not required.issubset(state):
        _snapshot_invalid("snapshot is missing required fields")
    if type(state["version"]) is not int or state["version"] != 1:
        _snapshot_invalid("unsupported snapshot version")

    configured = state["configured"]
    sample_rate = state["sample_rate"]
    target_ms = state["target_ms"]
    max_ms = state["max_ms"]
    dwell_callbacks = state["dwell_callbacks"]
    tier = state["tier"]
    frames = state["frames"]
    dwell = state["dwell"]
    degraded = state["degraded"]
    warnings = state["warnings"]
    counters = state["counters"]

    if type(configured) is not bool:
        _snapshot_invalid("configured must be a bool")
    if not _is_positive_int(sample_rate) or sample_rate > MAX_SAMPLE_RATE:
        _snapshot_invalid("sample_rate is invalid")
    if type(degraded) is not bool:
        _snapshot_invalid("degraded must be a bool")
    if (type(tier) is not int or type(frames) is not int
            or type(dwell) is not int):
        _snapshot_invalid("tier, frames and dwell must be integers")
    if tier < 0 or frames < 0 or dwell < 0:
        _snapshot_invalid("tier, frames and dwell must not be negative")

    if not configured:
        raw_ladder = state["ladder"]
        if (not isinstance(raw_ladder, Sequence)
                or isinstance(raw_ladder, (str, bytes, bytearray))
                or len(raw_ladder) != 0
                or type(target_ms) is not int or target_ms != 0
                or type(max_ms) is not int or max_ms != 0
                or type(dwell_callbacks) is not int or dwell_callbacks != 0
                or tier != 0 or frames != 0 or dwell != 0 or degraded):
            _snapshot_invalid("unconfigured snapshot has runtime state")
        ladder = ()
    else:
        try:
            ladder = _validate_ladder(state["ladder"])
        except AudioBufferError as exc:
            _snapshot_invalid(exc.detail or "ladder is invalid")

        valid_target = (
            type(target_ms) is int
            or (type(target_ms) is float and math.isfinite(target_ms))
        ) and target_ms > 0
        valid_cap = (
            type(max_ms) is int
            or (type(max_ms) is float and math.isfinite(max_ms))
        ) and max_ms > 0
        if (not valid_target or not valid_cap
                or not _is_positive_int(dwell_callbacks)
                or target_ms > max_ms
                or any(not _fits_latency(item, max_ms, sample_rate)
                       for item in ladder)):
            _snapshot_invalid("configured snapshot fields are invalid")
        if tier >= len(ladder) or frames != ladder[tier]:
            _snapshot_invalid("tier and frames are inconsistent")

    if (type(warnings) not in (list, tuple)
            or any(type(item) is not str for item in warnings)
            or len(set(warnings)) != len(warnings)
            or any(item not in (WARN_LADDER_CLIPPED, WARN_TARGET_ABOVE_CAP)
                   for item in warnings)):
        _snapshot_invalid("warnings are invalid")
    if not configured and warnings:
        _snapshot_invalid("unconfigured snapshot has warnings")

    if type(counters) is not dict or set(counters) != set(STATS_KEYS):
        _snapshot_invalid("counters are invalid")
    for key in STATS_KEYS:
        value = counters[key]
        if type(value) is not int or value < 0:
            _snapshot_invalid(f"counter {key} is invalid")
    if not configured and any(counters.values()):
        _snapshot_invalid("unconfigured snapshot has runtime counters")

    return {
        "configured": configured,
        "sample_rate": sample_rate,
        "ladder": ladder,
        "target_ms": target_ms,
        "max_ms": max_ms,
        "dwell_callbacks": dwell_callbacks,
        "tier": tier,
        "dwell": dwell,
        "degraded": degraded,
        "warnings": tuple(warnings),
        "counters": dict(counters),
    }
