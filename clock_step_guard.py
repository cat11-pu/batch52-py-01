"""Clock step guard: wall/monotonic cross-check, reanchor segments, cert windows."""

from __future__ import annotations

import threading

SOURCES = ("manual", "ntp", "snapshot")
READING_FIELDS = ("boot_id", "monotonic", "wall")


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
        self._lock = threading.RLock()

    def read_clock(self):
        raise NotImplementedError

    def check_step(self, prev, cur):
        raise NotImplementedError

    def reanchor(self, source):
        raise NotImplementedError

    def audit_stamp(self):
        raise NotImplementedError

    def cert_valid(self, not_before, not_after):
        raise NotImplementedError

    def trusted(self):
        raise NotImplementedError

    def baseline(self):
        raise NotImplementedError

    def sources(self):
        raise NotImplementedError

    def snapshot(self):
        raise NotImplementedError

    def restore(self, state):
        raise NotImplementedError

    def stats(self):
        raise NotImplementedError
