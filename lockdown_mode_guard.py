"""Kernel lockdown level guard: one-way escalation with feature gating.

The guard tracks the host lockdown level, decides whether a sensitive kernel
feature may be used at the current level and keeps an audit trail for every
decision.
"""

from __future__ import annotations

import threading

LEVEL_NONE = "none"
LEVEL_INTEGRITY = "integrity"
LEVEL_CONFIDENTIALITY = "confidentiality"
LEVELS = (LEVEL_NONE, LEVEL_INTEGRITY, LEVEL_CONFIDENTIALITY)

FEATURES = (
    "bpf",
    "debugfs",
    "dev_mem",
    "hibernate",
    "ioport",
    "kexec",
    "kprobe",
    "module_load",
    "perf_event",
    "tracefs",
    "vfs_read",
)


class LockdownError(ValueError):
    """Raised when a lockdown request is refused."""

    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


def rank_of(level):
    """Return 0 for none, 1 for integrity, 2 for confidentiality."""

    raise NotImplementedError


class LockdownModeGuard:
    """Hold the host lockdown level and gate sensitive kernel features."""

    def __init__(self, *, max_audit_entries=64):
        self.max_audit_entries = max_audit_entries
        self._lock = threading.RLock()

    def set_level(self, level, reason):
        raise NotImplementedError

    def level(self):
        raise NotImplementedError

    def feature_allowed(self, feature):
        raise NotImplementedError

    def features_for(self, level):
        raise NotImplementedError

    def reconcile(self, boot_param, config):
        raise NotImplementedError

    def conflicts(self):
        raise NotImplementedError

    def audit_log(self):
        raise NotImplementedError

    def snapshot(self):
        raise NotImplementedError

    def restore(self, state):
        raise NotImplementedError

    def stats(self):
        raise NotImplementedError
