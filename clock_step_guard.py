"""Clock step guard: wall/monotonic cross-check, reanchor segments, cert windows."""

from __future__ import annotations

import math
import threading

SOURCES = ("manual", "ntp", "snapshot")
READING_FIELDS = ("boot_id", "monotonic", "wall")
STAT_FIELDS = ("accepted", "rejected", "reanchors", "stamps")
SNAPSHOT_FIELDS = ("baseline", "trusted", "segment", "seq", "stats")


class ClockError(ValueError):
    """Raised when a clock reading is not trusted."""

    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


class ClockStepGuard:
    """Keep wall clock and monotonic clock in step and gate audit timestamps."""

    def __init__(self, *, clock=None, max_step_seconds=5.0):
        self._clock = clock
        self.max_step_seconds = max_step_seconds
        self._lock = threading.Lock()
        self._baseline = None
        self._trusted = True
        self._segment = 1
        self._seq = 0
        self._stats = {field: 0 for field in STAT_FIELDS}

    @staticmethod
    def _is_real_number(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    @classmethod
    def _validate_reading(cls, reading):
        """Return an independent copy of a well-formed reading or raise ClockError."""
        if not isinstance(reading, dict):
            raise ClockError("CLOCK_READING_INVALID", "reading must be a dict")
        for field in READING_FIELDS:
            if field not in reading:
                raise ClockError(
                    "CLOCK_READING_INVALID", "missing field: {0}".format(field)
                )
        wall = reading["wall"]
        monotonic = reading["monotonic"]
        if not cls._is_real_number(wall) or not math.isfinite(wall):
            raise ClockError(
                "CLOCK_READING_INVALID", "wall must be a finite number"
            )
        if not cls._is_real_number(monotonic) or not math.isfinite(monotonic):
            raise ClockError(
                "CLOCK_READING_INVALID", "monotonic must be a finite number"
            )
        return {
            "wall": wall,
            "monotonic": monotonic,
            "boot_id": reading["boot_id"],
        }

    def _read_source_locked(self):
        """Call the injected clock source. Caller must hold self._lock."""
        try:
            raw = self._clock()
        except ClockError:
            raise
        except Exception as exc:
            raise ClockError(
                "CLOCK_READING_INVALID", "clock source failed: {0}".format(exc)
            )
        return self._validate_reading(raw)

    @classmethod
    def _validate_snapshot(cls, state):
        """Validate a snapshot without touching any live guard state."""
        if not isinstance(state, dict) or set(state) != set(SNAPSHOT_FIELDS):
            raise ClockError(
                "CLOCK_SNAPSHOT_INVALID",
                "snapshot must contain exactly: {0}".format(", ".join(SNAPSHOT_FIELDS)),
            )
        try:
            baseline = cls._validate_reading(state["baseline"])
        except ClockError as exc:
            if exc.code != "CLOCK_READING_INVALID":
                raise
            raise ClockError(
                "CLOCK_SNAPSHOT_INVALID",
                "invalid baseline: {0}".format(exc.detail),
            )
        if not isinstance(state["trusted"], bool):
            raise ClockError("CLOCK_SNAPSHOT_INVALID", "trusted must be a bool")
        segment = state["segment"]
        if not isinstance(segment, int) or isinstance(segment, bool) or segment < 1:
            raise ClockError(
                "CLOCK_SNAPSHOT_INVALID", "segment must be a positive int"
            )
        seq = state["seq"]
        if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
            raise ClockError(
                "CLOCK_SNAPSHOT_INVALID", "seq must be a non-negative int"
            )
        stats = state["stats"]
        if not isinstance(stats, dict) or set(stats) != set(STAT_FIELDS):
            raise ClockError(
                "CLOCK_SNAPSHOT_INVALID",
                "stats must contain exactly: {0}".format(", ".join(STAT_FIELDS)),
            )
        for field in STAT_FIELDS:
            value = stats[field]
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ClockError(
                    "CLOCK_SNAPSHOT_INVALID",
                    "stats.{0} must be a non-negative int".format(field),
                )
        return baseline, state["trusted"], segment, seq, dict(stats)

    def read_clock(self):
        with self._lock:
            if self._clock is None:
                raise ClockError(
                    "CLOCK_SOURCE_MISSING", "no clock source was injected"
                )
            reading = self._read_source_locked()
            if self._baseline is None:
                self._baseline = dict(reading)
            return dict(reading)

    def check_step(self, prev, cur):
        prev_reading = self._validate_reading(prev)
        cur_reading = self._validate_reading(cur)
        wall_delta = cur_reading["wall"] - prev_reading["wall"]
        monotonic_delta = (
            cur_reading["monotonic"] - prev_reading["monotonic"]
        )
        if cur_reading["boot_id"] != prev_reading["boot_id"]:
            reason = "snapshot"
        elif monotonic_delta < 0:
            reason = "rollback"
        elif abs(wall_delta - monotonic_delta) > self.max_step_seconds:
            reason = "step"
        else:
            reason = "ok"
        accepted = reason == "ok"
        with self._lock:
            if accepted:
                self._baseline = dict(cur_reading)
                self._stats["accepted"] += 1
            else:
                self._trusted = False
                self._stats["rejected"] += 1
            return {
                "accepted": accepted,
                "reason": reason,
                "wall_delta": wall_delta,
                "monotonic_delta": monotonic_delta,
            }

    def reanchor(self, source):
        if source not in SOURCES:
            raise ClockError(
                "CLOCK_SOURCE_INVALID", "unknown reanchor source: {0!r}".format(source)
            )
        with self._lock:
            if self._clock is None:
                raise ClockError(
                    "CLOCK_SOURCE_MISSING", "no clock source was injected"
                )
            reading = self._read_source_locked()
            self._baseline = dict(reading)
            self._trusted = True
            self._segment += 1
            self._stats["reanchors"] += 1
            return self._segment

    def audit_stamp(self):
        with self._lock:
            if not self._trusted:
                raise ClockError(
                    "CLOCK_NOT_TRUSTED",
                    "clock is not trusted; reanchor is required",
                )
            if self._baseline is None:
                raise ClockError(
                    "CLOCK_SOURCE_MISSING",
                    "no baseline reading has been established",
                )
            self._seq += 1
            self._stats["stamps"] += 1
            return {
                "wall": self._baseline["wall"],
                "segment": self._segment,
                "seq": self._seq,
            }

    def cert_valid(self, not_before, not_after):
        if not (
            self._is_real_number(not_before)
            and self._is_real_number(not_after)
        ):
            raise ClockError(
                "CLOCK_RANGE_INVALID", "validity bounds must be real numbers"
            )
        with self._lock:
            if not self._trusted:
                raise ClockError(
                    "CLOCK_NOT_TRUSTED",
                    "clock is not trusted; reanchor is required",
                )
            if not_before > not_after:
                raise ClockError(
                    "CLOCK_RANGE_INVALID",
                    "not_before ({0}) is later than not_after ({1})".format(
                        not_before, not_after
                    ),
                )
            if self._baseline is None:
                raise ClockError(
                    "CLOCK_SOURCE_MISSING",
                    "no baseline reading has been established",
                )
            wall = self._baseline["wall"]
            return not_before <= wall <= not_after

    def trusted(self):
        with self._lock:
            return self._trusted

    def baseline(self):
        with self._lock:
            if self._baseline is None:
                return None
            return dict(self._baseline)

    def sources(self):
        return SOURCES

    def snapshot(self):
        with self._lock:
            return {
                "baseline": dict(self._baseline)
                if self._baseline is not None
                else None,
                "trusted": self._trusted,
                "segment": self._segment,
                "seq": self._seq,
                "stats": dict(self._stats),
            }

    def restore(self, state):
        baseline, trusted, segment, seq, stats = self._validate_snapshot(state)
        with self._lock:
            if (
                self._baseline is not None
                and baseline["wall"] < self._baseline["wall"]
            ):
                raise ClockError(
                    "CLOCK_BASELINE_REGRESSION",
                    "restored baseline wall {0} is earlier than confirmed {1}".format(
                        baseline["wall"], self._baseline["wall"]
                    ),
                )
            if segment < self._segment:
                raise ClockError(
                    "CLOCK_BASELINE_REGRESSION",
                    "segment would move {0} -> {1}".format(
                        self._segment, segment
                    ),
                )
            if seq < self._seq:
                raise ClockError(
                    "CLOCK_BASELINE_REGRESSION",
                    "seq would move {0} -> {1}".format(self._seq, seq),
                )
            for field in STAT_FIELDS:
                if stats[field] < self._stats[field]:
                    raise ClockError(
                        "CLOCK_BASELINE_REGRESSION",
                        "stats.{0} would move {1} -> {2}".format(
                            field, self._stats[field], stats[field]
                        ),
                    )
            self._baseline = dict(baseline)
            self._trusted = trusted
            self._segment = segment
            self._seq = seq
            self._stats = dict(stats)

    def stats(self):
        with self._lock:
            return dict(self._stats)
