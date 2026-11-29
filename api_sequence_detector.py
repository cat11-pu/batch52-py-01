"""Process API-call sequence detection with sliding n-gram rule matching."""

from __future__ import annotations

import bisect
import threading
from dataclasses import dataclass


class SequenceError(ValueError):
    """Raised when a sequence-detector operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


_SNAPSHOT_VERSION = 1
_SNAPSHOT_KEYS = frozenset({"version", "rules", "windows", "ledger", "stats"})
_STATS_KEYS = ("events", "stale", "duplicates", "hits")


@dataclass(frozen=True)
class Event:
    """One interface call reported by a process."""

    pid: int
    ts: int
    event_id: str
    op: str
    target: str = "*"


@dataclass(frozen=True)
class Rule:
    """An ordered n-gram of interface operations."""

    rule_id: str
    pattern: tuple[str, ...]


@dataclass(frozen=True)
class Hit:
    """One rule hit with the evidence events in pattern order."""

    pid: int
    rule_id: str
    evidence: tuple[str, ...]
    first_ts: int


class ApiSequenceDetector:
    """Keep per-process windows and match ordered rules over them."""

    def __init__(self, *, max_events_per_pid: int = 64, max_rule_len: int = 8,
                 max_stale_skew: int = 1000) -> None:
        self.max_events_per_pid = max_events_per_pid
        self.max_rule_len = max_rule_len
        self.max_stale_skew = max_stale_skew
        self._lock = threading.RLock()
        self._rules: list[Rule] = []
        self._rule_ids: set[str] = set()
        self._windows: dict[int, list[Event]] = {}
        self._ledger: dict[int, set[str]] = {}
        self._hits: list[Hit] = []
        self._hit_keys: set[tuple[int, str, int]] = set()
        self._stats: dict[str, int] = {key: 0 for key in _STATS_KEYS}

    @staticmethod
    def _element_matches(pattern_element: str, op: str) -> bool:
        if pattern_element == "*":
            return True
        if pattern_element.endswith("*"):
            return op.startswith(pattern_element[:-1])
        return pattern_element == op

    @staticmethod
    def _validate_pattern(pattern) -> tuple[str, ...]:
        try:
            items = tuple(pattern)
        except TypeError:
            raise SequenceError("SEQ_RULE_INVALID", {"pattern": pattern})
        if not items:
            raise SequenceError("SEQ_RULE_INVALID", {"pattern": pattern})
        for item in items:
            if not isinstance(item, str) or not item:
                raise SequenceError("SEQ_RULE_INVALID", {"element": item})
        return items

    def add_rule(self, rule: Rule) -> int:
        pattern = self._validate_pattern(getattr(rule, "pattern", None))
        if len(pattern) > self.max_rule_len:
            raise SequenceError(
                "SEQ_RULE_TOO_LONG",
                {"rule_id": getattr(rule, "rule_id", None), "length": len(pattern)},
            )
        rule_id = getattr(rule, "rule_id", None)
        if not isinstance(rule_id, str) or not rule_id:
            raise SequenceError("SEQ_RULE_INVALID", {"rule_id": rule_id})
        with self._lock:
            if rule_id in self._rule_ids:
                raise SequenceError("SEQ_RULE_DUPLICATE", {"rule_id": rule_id})
            index = len(self._rules)
            self._rules.append(Rule(rule_id=rule_id, pattern=pattern))
            self._rule_ids.add(rule_id)
            return index

    def rules(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(rule.rule_id for rule in self._rules)

    def feed(self, event: Event) -> tuple[Hit, ...]:
        with self._lock:
            window = self._windows.setdefault(event.pid, [])
            ledger = self._ledger.setdefault(event.pid, set())
            if event.event_id in ledger:
                self._stats["duplicates"] += 1
                return ()
            if window and event.ts < window[0].ts - self.max_stale_skew:
                self._stats["stale"] += 1
                return ()
            index = bisect.bisect_right([item.ts for item in window], event.ts)
            window.insert(index, event)
            ledger.add(event.event_id)
            overflow = len(window) - self.max_events_per_pid
            if overflow > 0:
                del window[:overflow]
            self._stats["events"] += 1
            fresh: list[Hit] = []
            for rule in self._rules:
                for hit in self._match_window(rule, event.pid, window):
                    key = (hit.pid, hit.rule_id, hit.first_ts)
                    if key in self._hit_keys:
                        continue
                    self._hit_keys.add(key)
                    self._hits.append(hit)
                    fresh.append(hit)
            self._stats["hits"] += len(fresh)
            return tuple(fresh)

    def _match_window(self, rule: Rule, pid: int, window) -> list[Hit]:
        size = len(rule.pattern)
        hits: list[Hit] = []
        for start in range(len(window) - size + 1):
            segment = window[start:start + size]
            if all(
                self._element_matches(element, segment[offset].op)
                for offset, element in enumerate(rule.pattern)
            ):
                hits.append(Hit(
                    pid=pid,
                    rule_id=rule.rule_id,
                    evidence=tuple(item.event_id for item in segment),
                    first_ts=segment[0].ts,
                ))
        return hits

    def window(self, pid: int) -> tuple[Event, ...]:
        with self._lock:
            return tuple(self._windows.get(pid, ()))

    def match(self, rule: Rule, events) -> bool:
        items = tuple(events)
        pattern = tuple(rule.pattern)
        if not pattern or len(pattern) > len(items):
            return False
        if any(item.pid != items[0].pid for item in items):
            return False
        size = len(pattern)
        for start in range(len(items) - size + 1):
            if all(
                self._element_matches(element, items[start + offset].op)
                for offset, element in enumerate(pattern)
            ):
                return True
        return False

    def flush(self, pid: int) -> tuple[Hit, ...]:
        # Ending a batch must keep the window tail so chains spanning batch
        # boundaries can still be assembled and matched on later feeds.
        with self._lock:
            return ()

    def hits(self, pid: int | None = None) -> tuple[Hit, ...]:
        with self._lock:
            if pid is None:
                return tuple(self._hits)
            return tuple(hit for hit in self._hits if hit.pid == pid)

    def retire(self, pid: int) -> int:
        with self._lock:
            window = self._windows.pop(pid, [])
            self._ledger.pop(pid, None)
            kept = [hit for hit in self._hits if hit.pid != pid]
            if len(kept) != len(self._hits):
                self._hits = kept
                self._hit_keys = {
                    (hit.pid, hit.rule_id, hit.first_ts) for hit in kept
                }
            return len(window)

    def stats(self) -> dict:
        with self._lock:
            return {**self._stats, "rules": len(self._rules)}

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": _SNAPSHOT_VERSION,
                "rules": [
                    {"rule_id": rule.rule_id, "pattern": list(rule.pattern)}
                    for rule in self._rules
                ],
                "windows": {
                    str(pid): [
                        {
                            "pid": event.pid,
                            "ts": event.ts,
                            "event_id": event.event_id,
                            "op": event.op,
                            "target": event.target,
                        }
                        for event in window
                    ]
                    for pid, window in self._windows.items()
                },
                "ledger": {
                    "events": {
                        str(pid): sorted(ids)
                        for pid, ids in self._ledger.items()
                    },
                    "hits": [
                        {
                            "pid": hit.pid,
                            "rule_id": hit.rule_id,
                            "evidence": list(hit.evidence),
                            "first_ts": hit.first_ts,
                        }
                        for hit in self._hits
                    ],
                },
                "stats": dict(self._stats),
            }

    def restore(self, state: dict) -> None:
        parsed = self._parse_snapshot(state)
        with self._lock:
            (self._rules, self._rule_ids, self._windows, self._ledger,
             self._hits, self._hit_keys, self._stats) = parsed

    def _parse_snapshot(self, state):
        def invalid(detail):
            raise SequenceError("SEQ_SNAPSHOT_INVALID", detail)

        if not isinstance(state, dict) or set(state) != _SNAPSHOT_KEYS:
            invalid({"reason": "keys", "state": type(state).__name__})
        version = state["version"]
        if not isinstance(version, int) or isinstance(version, bool) \
                or version != _SNAPSHOT_VERSION:
            invalid({"reason": "version", "version": version})

        raw_rules = state["rules"]
        if not isinstance(raw_rules, list):
            invalid({"reason": "rules"})
        rules: list[Rule] = []
        rule_ids: set[str] = set()
        for entry in raw_rules:
            if not isinstance(entry, dict):
                invalid({"reason": "rule", "entry": entry})
            rule_id = entry.get("rule_id")
            pattern = entry.get("pattern")
            if not isinstance(rule_id, str) or not rule_id:
                invalid({"reason": "rule_id", "entry": entry})
            if not isinstance(pattern, (list, tuple)) or not pattern:
                invalid({"reason": "pattern", "entry": entry})
            if len(pattern) > self.max_rule_len:
                invalid({"reason": "pattern_too_long", "rule_id": rule_id})
            if any(not isinstance(item, str) or not item for item in pattern):
                invalid({"reason": "pattern", "entry": entry})
            if rule_id in rule_ids:
                invalid({"reason": "rule_duplicate", "rule_id": rule_id})
            rule_ids.add(rule_id)
            rules.append(Rule(rule_id=rule_id, pattern=tuple(pattern)))

        raw_windows = state["windows"]
        if not isinstance(raw_windows, dict):
            invalid({"reason": "windows"})
        windows: dict[int, list[Event]] = {}
        for raw_pid, raw_events in raw_windows.items():
            pid = self._parse_pid(raw_pid, invalid)
            if not isinstance(raw_events, list):
                invalid({"reason": "window", "pid": pid})
            if len(raw_events) > self.max_events_per_pid:
                invalid({"reason": "window_overflow", "pid": pid})
            events: list[Event] = []
            seen_ids: set[str] = set()
            last_ts: int | None = None
            for raw_event in raw_events:
                event = self._parse_event(raw_event, pid, invalid)
                if event.event_id in seen_ids:
                    invalid({"reason": "window_duplicate", "pid": pid})
                if last_ts is not None and event.ts < last_ts:
                    invalid({"reason": "window_order", "pid": pid})
                seen_ids.add(event.event_id)
                last_ts = event.ts
                events.append(event)
            windows[pid] = events

        raw_ledger = state["ledger"]
        if not isinstance(raw_ledger, dict) \
                or set(raw_ledger) != {"events", "hits"}:
            invalid({"reason": "ledger"})
        raw_seen = raw_ledger["events"]
        if not isinstance(raw_seen, dict):
            invalid({"reason": "ledger_events"})
        ledger: dict[int, set[str]] = {}
        for raw_pid, raw_ids in raw_seen.items():
            pid = self._parse_pid(raw_pid, invalid)
            if not isinstance(raw_ids, list) or any(
                    not isinstance(item, str) or not item for item in raw_ids):
                invalid({"reason": "ledger_events", "pid": pid})
            ledger[pid] = set(raw_ids)
        raw_hits = raw_ledger["hits"]
        if not isinstance(raw_hits, list):
            invalid({"reason": "ledger_hits"})
        hits: list[Hit] = []
        hit_keys: set[tuple[int, str, int]] = set()
        for raw_hit in raw_hits:
            if not isinstance(raw_hit, dict):
                invalid({"reason": "ledger_hit", "entry": raw_hit})
            pid = raw_hit.get("pid")
            rule_id = raw_hit.get("rule_id")
            evidence = raw_hit.get("evidence")
            first_ts = raw_hit.get("first_ts")
            if not isinstance(pid, int) or isinstance(pid, bool):
                invalid({"reason": "ledger_hit", "entry": raw_hit})
            if not isinstance(rule_id, str) or not rule_id:
                invalid({"reason": "ledger_hit", "entry": raw_hit})
            if not isinstance(evidence, (list, tuple)) or any(
                    not isinstance(item, str) for item in evidence):
                invalid({"reason": "ledger_hit", "entry": raw_hit})
            if not isinstance(first_ts, int) or isinstance(first_ts, bool):
                invalid({"reason": "ledger_hit", "entry": raw_hit})
            hit = Hit(pid=pid, rule_id=rule_id,
                      evidence=tuple(evidence), first_ts=first_ts)
            hits.append(hit)
            hit_keys.add((hit.pid, hit.rule_id, hit.first_ts))

        raw_stats = state["stats"]
        if not isinstance(raw_stats, dict) or any(
                key not in raw_stats
                or not isinstance(raw_stats[key], int)
                or isinstance(raw_stats[key], bool)
                or raw_stats[key] < 0
                for key in _STATS_KEYS):
            invalid({"reason": "stats"})
        stats = {key: raw_stats[key] for key in _STATS_KEYS}

        return rules, rule_ids, windows, ledger, hits, hit_keys, stats

    @staticmethod
    def _parse_pid(raw_pid, invalid) -> int:
        if isinstance(raw_pid, bool):
            invalid({"reason": "pid", "pid": raw_pid})
        if isinstance(raw_pid, int):
            return raw_pid
        if isinstance(raw_pid, str):
            try:
                return int(raw_pid)
            except ValueError:
                pass
        invalid({"reason": "pid", "pid": raw_pid})

    @staticmethod
    def _parse_event(raw_event, pid: int, invalid) -> Event:
        if not isinstance(raw_event, dict):
            invalid({"reason": "event", "pid": pid})
        event_pid = raw_event.get("pid")
        ts = raw_event.get("ts")
        event_id = raw_event.get("event_id")
        op = raw_event.get("op")
        target = raw_event.get("target", "*")
        if event_pid != pid:
            invalid({"reason": "event_pid", "pid": pid})
        if not isinstance(ts, int) or isinstance(ts, bool):
            invalid({"reason": "event_ts", "pid": pid})
        if not isinstance(event_id, str) or not event_id:
            invalid({"reason": "event_id", "pid": pid})
        if not isinstance(op, str) or not op:
            invalid({"reason": "event_op", "pid": pid})
        if not isinstance(target, str) or not target:
            invalid({"reason": "event_target", "pid": pid})
        return Event(pid=pid, ts=ts, event_id=event_id, op=op, target=target)
