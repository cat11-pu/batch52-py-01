"""Kernel lockdown level guard: one-way escalation with feature gating.

The guard tracks the host lockdown level, decides whether a sensitive kernel
feature may be used at the current level and keeps an audit trail for every
decision.
"""

from __future__ import annotations

from collections import deque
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

# Features taken away when integrity protection is engaged.
_INTEGRITY_DENIED = frozenset(("kexec", "hibernate", "dev_mem", "ioport"))

# Debugging and tracing interfaces additionally closed under confidentiality.
_CONFIDENTIALITY_DENIED = frozenset(
    ("debugfs", "perf_event", "tracefs", "kprobe")
)

_DENIED_BY_LEVEL = {
    LEVEL_NONE: frozenset(),
    LEVEL_INTEGRITY: _INTEGRITY_DENIED,
    LEVEL_CONFIDENTIALITY: _INTEGRITY_DENIED | _CONFIDENTIALITY_DENIED,
}

_RANK = {
    LEVEL_NONE: 0,
    LEVEL_INTEGRITY: 1,
    LEVEL_CONFIDENTIALITY: 2,
}


class LockdownError(ValueError):
    """Raised when a lockdown request is refused."""

    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


def rank_of(level):
    """Return 0 for none, 1 for integrity, 2 for confidentiality."""

    if not isinstance(level, str) or level not in _RANK:
        raise LockdownError(
            "LOCKDOWN_LEVEL_INVALID",
            "unknown lockdown level: %r" % (level,),
        )
    return _RANK[level]


def _valid_reason(reason):
    return isinstance(reason, str) and bool(reason.strip())


class LockdownModeGuard:
    """Hold the host lockdown level and gate sensitive kernel features."""

    def __init__(self, *, max_audit_entries=64):
        self.max_audit_entries = max_audit_entries
        self._lock = threading.Lock()
        self._level = LEVEL_NONE
        self._audit = deque(maxlen=max_audit_entries)
        self._conflicts = []
        self._stats = {"escalations": 0, "denials": 0, "conflicts": 0}

    def _append_audit(self, entry):
        self._audit.append(dict(entry))

    def _apply_level(self, new_level, reason):
        """Set the level unconditionally; caller validates inputs and holds the lock."""
        old_level = self._level
        if new_level == old_level:
            return new_level
        self._append_audit(
            {
                "event": "set_level",
                "from": old_level,
                "to": new_level,
                "reason": reason,
            }
        )
        self._level = new_level
        if _RANK[new_level] > _RANK[old_level]:
            self._stats["escalations"] += 1
        return new_level

    def set_level(self, level, reason):
        rank_of(level)
        if not _valid_reason(reason):
            raise LockdownError(
                "LOCKDOWN_REASON_REQUIRED",
                "set_level requires a non-empty reason string",
            )
        with self._lock:
            current_rank = _RANK[self._level]
            target_rank = _RANK[level]
            if target_rank == current_rank:
                return self._level
            if target_rank < current_rank:
                self._append_audit(
                    {
                        "event": "downgrade_refused",
                        "from": self._level,
                        "to": level,
                        "reason": reason,
                    }
                )
                raise LockdownError(
                    "LOCKDOWN_DOWNGRADE_REFUSED",
                    "lockdown level cannot be lowered from %r to %r"
                    % (self._level, level),
                )
            return self._apply_level(level, reason)

    def level(self):
        with self._lock:
            return self._level

    def feature_allowed(self, feature):
        if not isinstance(feature, str) or feature not in FEATURES:
            raise LockdownError(
                "LOCKDOWN_FEATURE_UNKNOWN",
                "unknown feature: %r" % (feature,),
            )
        with self._lock:
            allowed = feature not in _DENIED_BY_LEVEL[self._level]
            if not allowed and self._level != LEVEL_NONE:
                self._append_audit(
                    {
                        "event": "deny",
                        "feature": feature,
                        "level": self._level,
                    }
                )
                self._stats["denials"] += 1
            return allowed

    def features_for(self, level):
        rank_of(level)
        denied = _DENIED_BY_LEVEL[level]
        return tuple(sorted(feature for feature in FEATURES if feature not in denied))

    @staticmethod
    def _source_value(value):
        """Normalize one reconcile source; None / blank means absent."""
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            return None
        return value.strip()

    def reconcile(self, boot_param, config):
        boot_level = self._source_value(boot_param)
        config_level = self._source_value(config)
        if boot_level is not None:
            rank_of(boot_level)
        if config_level is not None:
            rank_of(config_level)
        if boot_level is None and config_level is None:
            raise LockdownError(
                "LOCKDOWN_LEVEL_INVALID",
                "reconcile requires at least one of boot parameter or config level",
            )
        with self._lock:
            if (
                boot_level is not None
                and config_level is not None
                and boot_level != config_level
            ):
                self._conflicts.append(
                    {"boot_param": boot_level, "config": config_level}
                )
                self._stats["conflicts"] += 1
            chosen = max(
                (
                    level
                    for level in (boot_level, config_level)
                    if level is not None
                ),
                key=rank_of,
            )
            reason = (
                "reconcile(boot_param=%r, config=%r)" % (boot_level, config_level)
            )
            return self._apply_level(chosen, reason)

    def conflicts(self):
        with self._lock:
            return tuple(dict(entry) for entry in self._conflicts)

    def audit_log(self):
        with self._lock:
            return [dict(entry) for entry in self._audit]

    def snapshot(self):
        with self._lock:
            return {
                "level": self._level,
                "audit": [dict(entry) for entry in self._audit],
                "conflicts": [dict(entry) for entry in self._conflicts],
                "stats": dict(self._stats),
            }

    def restore(self, state):
        if not isinstance(state, dict):
            raise LockdownError(
                "LOCKDOWN_SNAPSHOT_INVALID",
                "snapshot must be a mapping",
            )
        required = {"level", "audit", "conflicts", "stats"}
        if set(state) != required:
            raise LockdownError(
                "LOCKDOWN_SNAPSHOT_INVALID",
                "snapshot keys must be exactly %r" % (sorted(required),),
            )
        level = state["level"]
        if not isinstance(level, str) or level not in _RANK:
            raise LockdownError(
                "LOCKDOWN_SNAPSHOT_INVALID",
                "snapshot contains unknown level: %r" % (level,),
            )
        audit = state["audit"]
        if not isinstance(audit, list) or not all(
            isinstance(entry, dict) for entry in audit
        ):
            raise LockdownError(
                "LOCKDOWN_SNAPSHOT_INVALID",
                "snapshot audit must be a list of mappings",
            )
        conflicts = state["conflicts"]
        if not isinstance(conflicts, list) or not all(
            isinstance(entry, dict) for entry in conflicts
        ):
            raise LockdownError(
                "LOCKDOWN_SNAPSHOT_INVALID",
                "snapshot conflicts must be a list of mappings",
            )
        stats = state["stats"]
        if not isinstance(stats, dict) or set(stats) != {
            "escalations",
            "denials",
            "conflicts",
        } or not all(
            isinstance(value, int)
            and not isinstance(value, bool)
            and value >= 0
            for value in stats.values()
        ):
            raise LockdownError(
                "LOCKDOWN_SNAPSHOT_INVALID",
                "snapshot stats must hold non-negative integer counters",
            )
        with self._lock:
            if _RANK[level] < _RANK[self._level]:
                raise LockdownError(
                    "LOCKDOWN_SNAPSHOT_INVALID",
                    "restore would lower lockdown level from %r to %r"
                    % (self._level, level),
                )
            restored_audit = deque(
                (dict(entry) for entry in audit), maxlen=self.max_audit_entries
            )
            self._level = level
            self._audit = restored_audit
            self._conflicts = [dict(entry) for entry in conflicts]
            self._stats = dict(stats)
            return self._level

    def stats(self):
        with self._lock:
            return dict(self._stats)
