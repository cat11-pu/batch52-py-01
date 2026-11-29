"""Credential spray guard: windowed failure counting, locking and false-positive rollback."""

from __future__ import annotations

import copy
import threading
from collections import deque
from dataclasses import dataclass

LOCK_KINDS = ("source", "account")
_SCHEMA = 1
_STAT_KEYS = (
    "failures",
    "successes",
    "source_locks",
    "account_locks",
    "success_clears",
    "rollbacks",
)


class SprayGuardError(ValueError):
    """Raised when an input, a lock key or a snapshot is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class FailureOutcome:
    seq: int
    source: str
    account: str
    source_accounts: int
    account_sources: int
    source_lock_until: int | None
    account_lock_until: int | None


@dataclass(frozen=True)
class RollbackReport:
    account: str
    had_lock: bool
    removed_at: int | None


@dataclass(frozen=True)
class _FailureEvent:
    seq: int
    source: str
    account: str
    account_key: str
    at: int

    def public(self) -> dict:
        return {
            "seq": self.seq,
            "source": self.source,
            "account": self.account,
            "at": self.at,
        }


class CredentialSprayGuard:
    """Count failures per source and per account, then lock what looks like spraying."""

    def __init__(self, *, window_seconds: int = 600, source_threshold: int = 5,
                 account_threshold: int = 3, lock_seconds: int = 1800,
                 max_events: int = 5000) -> None:
        if not _is_int(window_seconds) or window_seconds < 1:
            raise ValueError("window_seconds must be positive")
        if not _is_int(source_threshold) or not _is_int(account_threshold):
            raise ValueError("thresholds must be positive integers")
        if source_threshold < 1 or account_threshold < 1:
            raise ValueError("thresholds must be positive")
        if not _is_int(lock_seconds) or lock_seconds < 1:
            raise ValueError("lock_seconds must be positive")
        if not _is_int(max_events) or max_events < 1:
            raise ValueError("max_events must be positive")
        self.window_seconds = window_seconds
        self.source_threshold = source_threshold
        self.account_threshold = account_threshold
        self.lock_seconds = lock_seconds
        self.max_events = max_events
        self._lock = threading.RLock()
        self._events: deque[_FailureEvent] = deque()
        self._evidence: dict[tuple[str, str], list[int]] = {}
        self._evidence_order: deque[tuple[tuple[str, str], int]] = deque()
        self._evidence_size = 0
        self._locks: dict[str, dict[str, int]] = {
            "source": {},
            "account": {},
        }
        self._next_seq = 1
        self._last_at = 0
        self._stats = {key: 0 for key in _STAT_KEYS}

    def record_failure(self, *, source: str, account: str,
                       at: int) -> FailureOutcome:
        source = _require_source(source)
        account = _require_account(account)
        at = _require_at(at)
        account_key = self.normalize_account(account)

        with self._lock:
            self._last_at = max(self._last_at, at)
            self._prune_expired_locks(at)

            seq = self._next_seq
            self._next_seq += 1
            self._stats["failures"] += 1
            event = _FailureEvent(seq, source, account, account_key, at)
            self._events.append(event)
            if len(self._events) > self.max_events:
                self._events.popleft()

            pair = (source, account_key)
            times = self._evidence.setdefault(pair, [])
            if at not in times:
                times.append(at)
                self._evidence_order.append((pair, at))
                self._evidence_size += 1
            self._trim_evidence()

            source_accounts, _ = self._source_counts(source, at)
            account_sources, _ = self._account_counts(account_key, at)

            source_lock_until = self._active_lock("source", source, at)
            if source_lock_until is None and source_accounts >= self.source_threshold:
                source_lock_until = at + self.lock_seconds
                self._locks["source"][source] = source_lock_until
                self._stats["source_locks"] += 1

            account_lock_until = self._active_lock("account", account_key, at)
            if account_lock_until is None and account_sources >= self.account_threshold:
                account_lock_until = at + self.lock_seconds
                self._locks["account"][account_key] = account_lock_until
                self._stats["account_locks"] += 1

            return FailureOutcome(
                seq=seq,
                source=source,
                account=account,
                source_accounts=source_accounts,
                account_sources=account_sources,
                source_lock_until=source_lock_until,
                account_lock_until=account_lock_until,
            )

    def record_success(self, *, source: str, account: str, at: int) -> int:
        _require_source(source)
        account = _require_account(account)
        at = _require_at(at)
        account_key = self.normalize_account(account)

        with self._lock:
            self._last_at = max(self._last_at, at)
            self._prune_expired_locks(at)
            self._stats["successes"] += 1
            lower = at - self.window_seconds
            cleared = 0

            for pair in list(self._evidence):
                if pair[1] != account_key:
                    continue
                times = self._evidence[pair]
                retained = [value for value in times
                            if not lower <= value <= at]
                removed = len(times) - len(retained)
                if removed:
                    cleared += 1
                    self._evidence_size -= removed
                    if retained:
                        self._evidence[pair] = retained
                    else:
                        del self._evidence[pair]

            self._stats["success_clears"] += cleared
            self._compact_evidence_order()
            return cleared

    def normalize_account(self, account: str) -> str:
        return self._account_key(account)

    def is_locked(self, kind: str, key: str, at: int) -> bool:
        _require_kind(kind)
        key = self._normalize_lock_key(kind, key)
        at = _require_at(at)
        with self._lock:
            self._last_at = max(self._last_at, at)
            return self._active_lock(kind, key, at) is not None

    def locked_accounts(self, at: int) -> tuple[str, ...]:
        at = _require_at(at)
        with self._lock:
            self._last_at = max(self._last_at, at)
            self._prune_expired_locks(at)
            return tuple(sorted(self._locks["account"]))

    def locked_sources(self, at: int) -> tuple[str, ...]:
        at = _require_at(at)
        with self._lock:
            self._last_at = max(self._last_at, at)
            self._prune_expired_locks(at)
            return tuple(sorted(self._locks["source"]))

    def unlock(self, kind: str, key: str) -> bool:
        _require_kind(kind)
        key = self._normalize_lock_key(kind, key)
        with self._lock:
            until = self._locks[kind].get(key)
            if until is None or until <= self._last_at:
                self._locks[kind].pop(key, None)
                return False
            del self._locks[kind][key]
            return True

    def rollback_lock(self, account: str, *, at: int,
                      reason: str) -> RollbackReport:
        account = _require_account(account)
        at = _require_at(at)
        account_key = self.normalize_account(account)
        with self._lock:
            self._last_at = max(self._last_at, at)
            until = self._locks["account"].get(account_key)
            if until is None or until <= at:
                self._locks["account"].pop(account_key, None)
                return RollbackReport(account_key, False, None)
            del self._locks["account"][account_key]
            self._stats["rollbacks"] += 1
            return RollbackReport(account_key, True, until)

    def account_summary(self, account: str, at: int) -> dict:
        account = _require_account(account)
        at = _require_at(at)
        account_key = self.normalize_account(account)
        with self._lock:
            self._last_at = max(self._last_at, at)
            self._prune_expired_locks(at)
            sources, failures = self._account_counts(account_key, at)
            return {
                "account": account_key,
                "distinct_sources": sources,
                "failures": failures,
                "locked_until": self._locks["account"].get(account_key),
            }

    def source_summary(self, source: str, at: int) -> dict:
        source = _require_source(source)
        at = _require_at(at)
        with self._lock:
            self._last_at = max(self._last_at, at)
            self._prune_expired_locks(at)
            accounts, failures = self._source_counts(source, at)
            return {
                "source": source,
                "distinct_accounts": accounts,
                "failures": failures,
                "locked_until": self._locks["source"].get(source),
            }

    def failure_events(self, *, account: str | None = None,
                       source: str | None = None) -> list[dict]:
        account_key = None
        if account is not None:
            account = _require_account(account)
            account_key = self.normalize_account(account)
        if source is not None:
            source = _require_source(source)

        with self._lock:
            events = []
            for event in self._events:
                if account_key is not None and event.account_key != account_key:
                    continue
                if source is not None and event.source != source:
                    continue
                events.append(event.public())
            return events

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def snapshot(self) -> dict:
        with self._lock:
            evidence = []
            for (source, account_key), times in sorted(self._evidence.items()):
                for at in sorted(times):
                    evidence.append({
                        "source": source,
                        "account": account_key,
                        "at": at,
                    })
            return copy.deepcopy({
                "schema": _SCHEMA,
                "events": [event.public() for event in self._events],
                "locks": {
                    "source": dict(self._locks["source"]),
                    "account": dict(self._locks["account"]),
                },
                "counters": {
                    "next_seq": self._next_seq,
                    "last_at": self._last_at,
                    "evidence": evidence,
                },
                "stats": dict(self._stats),
            })

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                restored = self._parse_snapshot(state)
            except Exception as exc:
                if isinstance(exc, SprayGuardError) and exc.code == "SNAPSHOT_INVALID":
                    raise
                raise SprayGuardError("SNAPSHOT_INVALID", str(exc)) from exc

            events, evidence, locks, counters, stats = restored
            self._events = events
            self._evidence = evidence
            self._evidence_order = deque(
                (pair, at)
                for pair, times in evidence.items()
                for at in times
            )
            self._evidence_size = len(self._evidence_order)
            self._locks = locks
            self._next_seq = counters["next_seq"]
            self._last_at = counters["last_at"]
            self._stats = stats

    def _account_key(self, account: str) -> str:
        account = _require_account(account)
        return " ".join(account.split()).lower()

    def _source_counts(self, source: str, at: int) -> tuple[int, int]:
        lower = at - self.window_seconds
        accounts = set()
        failures = 0
        for (event_source, account_key), times in self._evidence.items():
            if event_source != source:
                continue
            if any(lower <= value <= at for value in times):
                accounts.add(account_key)
                failures += 1
        return len(accounts), failures

    def _account_counts(self, account_key: str, at: int) -> tuple[int, int]:
        lower = at - self.window_seconds
        sources = set()
        failures = 0
        for (source, event_account), times in self._evidence.items():
            if event_account != account_key:
                continue
            if any(lower <= value <= at for value in times):
                sources.add(source)
                failures += 1
        return len(sources), failures

    def _normalize_lock_key(self, kind: str, key: str) -> str:
        if kind == "account":
            return self.normalize_account(key)
        return _require_source(key)

    def _active_lock(self, kind: str, key: str, at: int) -> int | None:
        until = self._locks[kind].get(key)
        if until is None:
            return None
        if at >= until:
            del self._locks[kind][key]
            return None
        return until

    def _prune_expired_locks(self, at: int) -> None:
        for locks in self._locks.values():
            for key, until in list(locks.items()):
                if at >= until:
                    del locks[key]

    def _trim_evidence(self) -> None:
        while self._evidence_size > self.max_events:
            while self._evidence_order:
                pair, at = self._evidence_order.popleft()
                times = self._evidence.get(pair)
                if times is None or at not in times:
                    continue
                times.remove(at)
                self._evidence_size -= 1
                if not times:
                    del self._evidence[pair]
                break
            else:
                self._evidence.clear()
                self._evidence_size = 0
                break
        self._compact_evidence_order()

    def _compact_evidence_order(self) -> None:
        if len(self._evidence_order) <= self.max_events:
            return
        self._evidence_order = deque(
            (pair, at)
            for pair, times in self._evidence.items()
            for at in times
        )

    def _parse_snapshot(self, state: object):
        if not isinstance(state, dict):
            raise SprayGuardError("SNAPSHOT_INVALID", "state must be a dict")
        if set(state) != {"schema", "events", "locks", "counters", "stats"}:
            raise SprayGuardError("SNAPSHOT_INVALID", "snapshot keys are invalid")
        if not _is_int(state["schema"]) or state["schema"] != _SCHEMA:
            raise SprayGuardError("SNAPSHOT_INVALID", "schema is invalid")

        raw_events = state["events"]
        if not isinstance(raw_events, list) or len(raw_events) > self.max_events:
            raise SprayGuardError("SNAPSHOT_INVALID", "events are invalid")
        events = deque()
        previous_seq = 0
        for item in raw_events:
            if not isinstance(item, dict) or set(item) != {
                    "seq", "source", "account", "at"}:
                raise SprayGuardError("SNAPSHOT_INVALID", "event is invalid")
            seq = item["seq"]
            source = _snapshot_source(item["source"])
            account = _snapshot_account(item["account"])
            at = _snapshot_at(item["at"])
            if not _is_int(seq) or seq < 1 or seq <= previous_seq:
                raise SprayGuardError("SNAPSHOT_INVALID", "event sequence is invalid")
            if previous_seq and seq != previous_seq + 1:
                raise SprayGuardError("SNAPSHOT_INVALID", "event sequence is invalid")
            previous_seq = seq
            events.append(_FailureEvent(
                seq, source, account, self.normalize_account(account), at))

        raw_locks = state["locks"]
        if not isinstance(raw_locks, dict) or set(raw_locks) != {"source", "account"}:
            raise SprayGuardError("SNAPSHOT_INVALID", "locks are invalid")
        locks: dict[str, dict[str, int]] = {"source": {}, "account": {}}
        for kind in LOCK_KINDS:
            values = raw_locks[kind]
            if not isinstance(values, dict):
                raise SprayGuardError("SNAPSHOT_INVALID", "lock map is invalid")
            for key, until in values.items():
                if kind == "source":
                    key = _snapshot_source(key)
                else:
                    key = self.normalize_account(_snapshot_account(key))
                if not _is_int(until) or until < 0:
                    raise SprayGuardError("SNAPSHOT_INVALID", "lock expiry is invalid")
                locks[kind][key] = until

        counters = state["counters"]
        if not isinstance(counters, dict) or set(counters) != {
                "next_seq", "last_at", "evidence"}:
            raise SprayGuardError("SNAPSHOT_INVALID", "counters are invalid")
        next_seq = counters["next_seq"]
        last_at = counters["last_at"]
        if not _is_int(next_seq) or next_seq < 1:
            raise SprayGuardError("SNAPSHOT_INVALID", "next_seq is invalid")
        if not _is_int(last_at) or last_at < 0:
            raise SprayGuardError("SNAPSHOT_INVALID", "last_at is invalid")
        if previous_seq >= next_seq:
            raise SprayGuardError("SNAPSHOT_INVALID", "next_seq is invalid")

        raw_evidence = counters["evidence"]
        if not isinstance(raw_evidence, list) or len(raw_evidence) > self.max_events:
            raise SprayGuardError("SNAPSHOT_INVALID", "evidence is invalid")
        evidence: dict[tuple[str, str], list[int]] = {}
        for item in raw_evidence:
            if not isinstance(item, dict) or set(item) != {
                    "source", "account", "at"}:
                raise SprayGuardError("SNAPSHOT_INVALID", "evidence is invalid")
            source = _snapshot_source(item["source"])
            account_key = self.normalize_account(
                _snapshot_account(item["account"]))
            at = _snapshot_at(item["at"])
            evidence.setdefault((source, account_key), []).append(at)

        raw_stats = state["stats"]
        if not isinstance(raw_stats, dict) or set(raw_stats) != set(_STAT_KEYS):
            raise SprayGuardError("SNAPSHOT_INVALID", "stats are invalid")
        stats = {}
        for key in _STAT_KEYS:
            value = raw_stats[key]
            if not _is_int(value) or value < 0:
                raise SprayGuardError("SNAPSHOT_INVALID", "stats are invalid")
            stats[key] = value

        failures = stats["failures"]
        if next_seq != failures + 1:
            raise SprayGuardError("SNAPSHOT_INVALID", "counters and stats disagree")
        if len(events) != min(failures, self.max_events):
            raise SprayGuardError("SNAPSHOT_INVALID", "event history is incomplete")
        if events:
            if events[0].seq != failures - len(events) + 1:
                raise SprayGuardError("SNAPSHOT_INVALID", "event history is incomplete")
            if previous_seq != failures:
                raise SprayGuardError("SNAPSHOT_INVALID", "event sequence is incomplete")
        if len(raw_evidence) > failures:
            raise SprayGuardError("SNAPSHOT_INVALID", "evidence exceeds failures")

        return events, evidence, locks, {
            "next_seq": next_seq,
            "last_at": last_at,
        }, stats


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_source(source: object) -> str:
    if not isinstance(source, str) or not source.strip():
        raise SprayGuardError("INPUT_INVALID", "source must be a non-empty string")
    return source


def _require_account(account: object) -> str:
    if not isinstance(account, str) or not account.strip():
        raise SprayGuardError("INPUT_INVALID", "account must be a non-empty string")
    return account


def _require_at(at: object) -> int:
    if not _is_int(at) or at < 0:
        raise SprayGuardError("INPUT_INVALID", "at must be a non-negative integer")
    return at


def _require_kind(kind: object) -> str:
    if kind not in LOCK_KINDS:
        raise SprayGuardError("KIND_INVALID", kind)
    return kind


def _snapshot_source(value: object) -> str:
    try:
        return _require_source(value)
    except SprayGuardError as exc:
        raise SprayGuardError("SNAPSHOT_INVALID", exc.detail) from exc


def _snapshot_account(value: object) -> str:
    try:
        return _require_account(value)
    except SprayGuardError as exc:
        raise SprayGuardError("SNAPSHOT_INVALID", exc.detail) from exc


def _snapshot_at(value: object) -> int:
    try:
        return _require_at(value)
    except SprayGuardError as exc:
        raise SprayGuardError("SNAPSHOT_INVALID", exc.detail) from exc
