"""Side channel mitigation posture guard.

Parses vulnerability mitigation status entries, derives the mitigation set a
CPU model requires and reports whether the host is actually compliant.
"""

from __future__ import annotations

import threading

STATES = ("mitigated", "not_affected", "unknown", "vulnerable")
SMT_SENSITIVE = ("l1tf", "mds")
MAX_STATUS_ENTRIES = 4096


class MitigationError(ValueError):
    """Raised when a mitigation query is refused."""

    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


class SideChannelMitigationGuard:
    """Turn mitigation status entries into a compliance verdict."""

    def __init__(self, *, max_status_entries=MAX_STATUS_ENTRIES):
        self.max_status_entries = max_status_entries
        self._lock = threading.RLock()

    def normalize_state(self, text):
        raise NotImplementedError

    def parse_status(self, text):
        raise NotImplementedError

    def required_for(self, cpu_model):
        raise NotImplementedError

    def smt_sensitive(self):
        raise NotImplementedError

    def evaluate(self, entries, *, cpu_model=None, microcode=None):
        raise NotImplementedError

    def record_baseline(self, cpu_model, microcode, entries):
        raise NotImplementedError

    def baseline(self):
        raise NotImplementedError

    def drift(self, baseline):
        raise NotImplementedError

    def snapshot(self):
        raise NotImplementedError

    def restore(self, state):
        raise NotImplementedError

    def stats(self):
        raise NotImplementedError
