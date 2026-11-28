"""System request key trigger guard.

Every trigger character is classified into one of five categories (sync,
remount, terminate, dump, reboot).  A single master switch arms the whole
mechanism, each category keeps its own enable bit, rate window and ticket
requirement, and every attempt is written to an audit ledger before anything
is executed.
"""

from __future__ import annotations

import numbers
import threading
import time
from dataclasses import dataclass

STATE_VERSION = 1

CATEGORY_SYNC = "sync"
CATEGORY_REMOUNT = "remount"
CATEGORY_TERMINATE = "terminate"
CATEGORY_DUMP = "dump"
CATEGORY_REBOOT = "reboot"

CATEGORIES = (
    CATEGORY_SYNC,
    CATEGORY_REMOUNT,
    CATEGORY_TERMINATE,
    CATEGORY_DUMP,
    CATEGORY_REBOOT,
)

URGENT_CATEGORIES = frozenset({CATEGORY_TERMINATE, CATEGORY_REBOOT})

CHAR_CATEGORY = {
    "s": CATEGORY_SYNC,
    "u": CATEGORY_REMOUNT,
    "e": CATEGORY_TERMINATE,
    "i": CATEGORY_TERMINATE,
    "c": CATEGORY_DUMP,
    "m": CATEGORY_DUMP,
    "t": CATEGORY_DUMP,
    "w": CATEGORY_DUMP,
    "l": CATEGORY_DUMP,
    "b": CATEGORY_REBOOT,
    "o": CATEGORY_REBOOT,
}

CODE_ACCEPTED = "SYSREQ_ACCEPTED"
CODE_EMERGENCY_OFF = "SYSREQ_EMERGENCY_OFF"
CODE_CATEGORY_DISABLED = "SYSREQ_CATEGORY_DISABLED"
CODE_TICKET_REQUIRED = "SYSREQ_TICKET_REQUIRED"
CODE_RATE_LIMITED = "SYSREQ_RATE_LIMITED"
CODE_AUDIT_UNAVAILABLE = "SYSREQ_AUDIT_UNAVAILABLE"
CODE_UNKNOWN_CHAR = "SYSREQ_UNKNOWN_CHAR"
CODE_INVALID_REQUEST = "SYSREQ_INVALID_REQUEST"
CODE_UNKNOWN_CATEGORY = "SYSREQ_UNKNOWN_CATEGORY"
CODE_SNAPSHOT_INVALID = "SYSREQ_SNAPSHOT_INVALID"


class SysrqError(ValueError):
    """Refused system request key operation."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class AuditRecord:
    seq: int
    subject: str
    char: str
    category: str | None
    accepted: bool
    code: str
    at: float


@dataclass(frozen=True)
class TriggerResult:
    accepted: bool
    executed: bool
    code: str
    char: str
    category: str | None
    audit_seq: int | None


class SysrqTriggerGuard:
    """Gate system request key triggers per character category."""

    def __init__(self, *, clock=None, audit_sink=None) -> None:
        self._clock = clock
        self._audit_sink = audit_sink
        self._lock = threading.RLock()
        self._emergency = False
        self._categories = {
            name: {
                "enabled": False,
                "min_interval": 0.0,
                "require_ticket": name not in URGENT_CATEGORIES,
                "last_trigger_at": None,
            }
            for name in CATEGORIES
        }
        self._audit = []
        self._stats = {
            "accepted": 0,
            "refused_emergency": 0,
            "refused_category": 0,
            "refused_ticket": 0,
            "refused_rate": 0,
            "refused_audit": 0,
        }

    @staticmethod
    def _check_subject(subject) -> str:
        if not isinstance(subject, str) or not subject.strip():
            raise SysrqError(CODE_INVALID_REQUEST, "subject must be a non-blank string")
        return subject

    @staticmethod
    def _check_now(now) -> float:
        if isinstance(now, bool) or not isinstance(now, numbers.Real):
            raise SysrqError(CODE_INVALID_REQUEST, "now must be a real number")
        return float(now)

    def _now(self, now) -> float:
        if now is not None:
            return self._check_now(now)
        if self._clock is not None:
            return self._check_now(self._clock())
        return time.time()

    def set_emergency_enabled(self, enabled: bool, *, subject: str,
                              now: float | None = None) -> bool:
        self._check_subject(subject)
        if not isinstance(enabled, bool):
            raise SysrqError(CODE_INVALID_REQUEST, "enabled must be a bool")
        if now is not None:
            self._check_now(now)
        with self._lock:
            self._emergency = enabled
            return self._emergency

    def emergency_enabled(self) -> bool:
        with self._lock:
            return self._emergency

    def configure_category(self, category: str, *, enabled: bool,
                           min_interval: float = 0.0,
                           require_ticket: bool | None = None,
                           subject: str, now: float | None = None) -> dict:
        self._check_subject(subject)
        if category not in self._categories:
            raise SysrqError(CODE_UNKNOWN_CATEGORY, category)
        if not isinstance(enabled, bool):
            raise SysrqError(CODE_INVALID_REQUEST, "enabled must be a bool")
        if (isinstance(min_interval, bool)
                or not isinstance(min_interval, numbers.Real)
                or min_interval < 0):
            raise SysrqError(CODE_INVALID_REQUEST,
                             "min_interval must be a non-negative number")
        if require_ticket is not None and not isinstance(require_ticket, bool):
            raise SysrqError(CODE_INVALID_REQUEST,
                             "require_ticket must be a bool or None")
        if now is not None:
            self._check_now(now)
        with self._lock:
            state = self._categories[category]
            state["enabled"] = enabled
            state["min_interval"] = float(min_interval)
            if require_ticket is not None:
                state["require_ticket"] = require_ticket
            return {
                "category": category,
                "enabled": state["enabled"],
                "min_interval": state["min_interval"],
                "require_ticket": state["require_ticket"],
            }

    def category_of(self, char: str) -> str:
        if not isinstance(char, str) or len(char) != 1:
            raise SysrqError(CODE_INVALID_REQUEST,
                             "char must be a single character string")
        category = CHAR_CATEGORY.get(char.lower())
        if category is None:
            raise SysrqError(CODE_UNKNOWN_CHAR, char)
        return category

    def trigger(self, char: str, *, subject: str, ticket: str | None = None,
                now: float | None = None) -> TriggerResult:
        self._check_subject(subject)
        category = self.category_of(char)
        if ticket is not None and not isinstance(ticket, str):
            raise SysrqError(CODE_INVALID_REQUEST, "ticket must be a string or None")
        at = self._now(now)
        with self._lock:
            state = self._categories[category]
            if not self._emergency:
                return self._refuse("refused_emergency", CODE_EMERGENCY_OFF,
                                    char, category, subject, at)
            if not state["enabled"]:
                return self._refuse("refused_category", CODE_CATEGORY_DISABLED,
                                    char, category, subject, at)
            if state["require_ticket"] and (ticket is None or not ticket.strip()):
                return self._refuse("refused_ticket", CODE_TICKET_REQUIRED,
                                    char, category, subject, at)
            last = state["last_trigger_at"]
            if last is not None and at < last + state["min_interval"]:
                return self._refuse("refused_rate", CODE_RATE_LIMITED,
                                    char, category, subject, at)
            record = self._append_audit(subject, char, category, True,
                                        CODE_ACCEPTED, at)
            if record is None:
                self._stats["refused_audit"] += 1
                return TriggerResult(False, False, CODE_AUDIT_UNAVAILABLE,
                                     char, category, None)
            state["last_trigger_at"] = at
            self._stats["accepted"] += 1
            return TriggerResult(True, True, CODE_ACCEPTED, char, category,
                                 record.seq)

    def _refuse(self, stat_key, code, char, category, subject, at):
        record = self._append_audit(subject, char, category, False, code, at)
        if record is None:
            self._stats["refused_audit"] += 1
            return TriggerResult(False, False, CODE_AUDIT_UNAVAILABLE,
                                 char, category, None)
        self._stats[stat_key] += 1
        return TriggerResult(False, False, code, char, category, record.seq)

    def _append_audit(self, subject, char, category, accepted, code, at):
        record = AuditRecord(len(self._audit) + 1, subject, char, category,
                             accepted, code, at)
        if self._audit_sink is not None:
            try:
                self._audit_sink(record)
            except Exception:
                return None
        self._audit.append(record)
        return record

    def rate_status(self, category: str, *,
                    now: float | None = None) -> dict:
        if now is not None:
            self._check_now(now)
        with self._lock:
            if category not in self._categories:
                raise SysrqError(CODE_UNKNOWN_CATEGORY, category)
            state = self._categories[category]
            last = state["last_trigger_at"]
            return {
                "category": category,
                "enabled": state["enabled"],
                "min_interval": state["min_interval"],
                "require_ticket": state["require_ticket"],
                "last_trigger_at": last,
                "next_allowed_at": (last + state["min_interval"]
                                    if last is not None else None),
            }

    def audit_records(self, *, limit: int | None = None) -> tuple:
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
                raise SysrqError(CODE_INVALID_REQUEST,
                                 "limit must be a positive int or None")
        with self._lock:
            rows = self._audit if limit is None else self._audit[-limit:]
            return tuple(rows)

    def set_audit_sink(self, sink) -> object:
        with self._lock:
            previous = self._audit_sink
            self._audit_sink = sink
            return previous

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": STATE_VERSION,
                "emergency": self._emergency,
                "categories": {
                    name: dict(state)
                    for name, state in self._categories.items()
                },
                "audit": [
                    {
                        "seq": row.seq,
                        "subject": row.subject,
                        "char": row.char,
                        "category": row.category,
                        "accepted": row.accepted,
                        "code": row.code,
                        "at": row.at,
                    }
                    for row in self._audit
                ],
                "stats": dict(self._stats),
            }

    def restore(self, state: dict) -> None:
        parsed = self._parse_snapshot(state)
        with self._lock:
            self._emergency = parsed["emergency"]
            self._categories = parsed["categories"]
            self._audit = parsed["audit"]
            self._stats = parsed["stats"]

    @staticmethod
    def _parse_snapshot(state):
        def invalid(detail):
            return SysrqError(CODE_SNAPSHOT_INVALID, detail)

        if not isinstance(state, dict):
            raise invalid("snapshot must be a dict")
        if state.get("version") != STATE_VERSION:
            raise invalid("unsupported version")
        emergency = state.get("emergency")
        if not isinstance(emergency, bool):
            raise invalid("emergency must be a bool")
        categories = state.get("categories")
        if not isinstance(categories, dict) or set(categories) != set(CATEGORIES):
            raise invalid("categories must cover every known category")
        parsed_categories = {}
        for name in CATEGORIES:
            entry = categories[name]
            if not isinstance(entry, dict):
                raise invalid("category entry must be a dict")
            enabled = entry.get("enabled")
            min_interval = entry.get("min_interval")
            require_ticket = entry.get("require_ticket")
            last_trigger_at = entry.get("last_trigger_at")
            if not isinstance(enabled, bool):
                raise invalid("enabled must be a bool")
            if (isinstance(min_interval, bool)
                    or not isinstance(min_interval, numbers.Real)
                    or min_interval < 0):
                raise invalid("min_interval must be a non-negative number")
            if not isinstance(require_ticket, bool):
                raise invalid("require_ticket must be a bool")
            if last_trigger_at is not None and (
                    isinstance(last_trigger_at, bool)
                    or not isinstance(last_trigger_at, numbers.Real)):
                raise invalid("last_trigger_at must be a number or None")
            parsed_categories[name] = {
                "enabled": enabled,
                "min_interval": float(min_interval),
                "require_ticket": require_ticket,
                "last_trigger_at": (None if last_trigger_at is None
                                    else float(last_trigger_at)),
            }
        audit = state.get("audit")
        if not isinstance(audit, list):
            raise invalid("audit must be a list")
        parsed_audit = []
        for position, row in enumerate(audit, start=1):
            if not isinstance(row, dict):
                raise invalid("audit row must be a dict")
            seq = row.get("seq")
            subject = row.get("subject")
            char = row.get("char")
            category = row.get("category")
            accepted = row.get("accepted")
            code = row.get("code")
            at = row.get("at")
            if isinstance(seq, bool) or not isinstance(seq, int) or seq != position:
                raise invalid("audit seq must be consecutive from 1")
            if not isinstance(subject, str) or not isinstance(char, str):
                raise invalid("audit subject/char must be strings")
            if category is not None and category not in CATEGORIES:
                raise invalid("audit category unknown")
            if not isinstance(accepted, bool) or not isinstance(code, str):
                raise invalid("audit accepted/code invalid")
            if isinstance(at, bool) or not isinstance(at, numbers.Real):
                raise invalid("audit timestamp must be a number")
            parsed_audit.append(AuditRecord(seq, subject, char, category,
                                            accepted, code, float(at)))
        stats = state.get("stats")
        if not isinstance(stats, dict) or set(stats) != {
                "accepted", "refused_emergency", "refused_category",
                "refused_ticket", "refused_rate", "refused_audit"}:
            raise invalid("stats keys mismatch")
        parsed_stats = {}
        for key, value in stats.items():
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise invalid("stats counters must be non-negative ints")
            parsed_stats[key] = value
        return {
            "emergency": emergency,
            "categories": parsed_categories,
            "audit": parsed_audit,
            "stats": parsed_stats,
        }

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
