"""Privilege ticket guard: policy versions, tty or parent binding, failure cooldown, snapshots."""

from __future__ import annotations

import dataclasses
import re
import time
import threading
from dataclasses import dataclass

SNAPSHOT_VERSION = 1
KEY_PREFIXES = ("tty", "ppid")
STATUSES = ("VALID", "NO_TICKET", "EXPIRED", "HOST_MISMATCH", "COOLDOWN",
            "POLICY_CHANGED")


class SudoTimestampError(ValueError):
    """Raised when a ticket request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Ticket:
    user: str
    key: str
    host: str
    policy_version: int
    issued_at: int
    expires_at: int


@dataclass(frozen=True)
class TicketVerdict:
    status: str
    ticket: Ticket | None
    remaining: int


@dataclass(frozen=True)
class FailureState:
    user: str
    key: str
    count: int
    locked_until: int | None


class SudoTimestampGuard:
    """Own privilege tickets, policy versions, failure cooldown and snapshots."""

    _NAME_RE = re.compile(r"[A-Za-z0-9._\-]{1,64}\Z")
    _KEY_RE = re.compile(r"(?:tty|ppid):\S{1,64}\Z")

    def __init__(self, *, ttl: int = 300, max_failures: int = 3,
                 cooldown: int = 60, clock=None) -> None:
        self.ttl = ttl
        self.max_failures = max_failures
        self.cooldown = cooldown
        self._clock = clock
        self._lock = threading.RLock()
        self._tickets: dict[str, dict[str, Ticket]] = {}
        self._failures: dict[str, dict[str, FailureState]] = {}
        self._policy_version = 1
        self._counters = {
            "issued": 0,
            "checked": 0,
            "expired": 0,
            "failures": 0,
            "restores": 0,
        }

    # -- validation helpers -------------------------------------------------

    @classmethod
    def _valid_name(cls, value: object) -> bool:
        return isinstance(value, str) and cls._NAME_RE.fullmatch(value) is not None

    @classmethod
    def _valid_key(cls, value: object) -> bool:
        return isinstance(value, str) and cls._KEY_RE.fullmatch(value) is not None

    @staticmethod
    def _valid_positive_int(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value > 0

    def _now(self, now: int | None) -> int:
        if now is not None:
            return now
        if self._clock is not None:
            return self._clock()
        return int(time.time())

    def _failure(self, user: str, key: str) -> FailureState:
        return self._failures.get(user, {}).get(
            key, FailureState(user=user, key=key, count=0, locked_until=None))

    def _drop_ticket(self, user: str, key: str) -> None:
        bucket = self._tickets.get(user)
        if bucket is not None and key in bucket:
            del bucket[key]
            if not bucket:
                del self._tickets[user]

    # -- tickets ------------------------------------------------------------

    def issue_ticket(self, user: str, *, key: str, host: str,
                     ttl: int | None = None, now: int | None = None) -> Ticket:
        if not self._valid_name(user):
            raise SudoTimestampError("SUDO_USER_INVALID", user)
        if not self._valid_key(key):
            raise SudoTimestampError("SUDO_KEY_INVALID", key)
        if not self._valid_name(host):
            raise SudoTimestampError("SUDO_HOST_INVALID", host)
        effective_ttl = self.ttl if ttl is None else ttl
        if not self._valid_positive_int(effective_ttl):
            raise SudoTimestampError("SUDO_TTL_INVALID", effective_ttl)

        with self._lock:
            stamp = self._now(now)
            ticket = Ticket(
                user=user,
                key=key,
                host=host,
                policy_version=self._policy_version,
                issued_at=stamp,
                expires_at=stamp + effective_ttl,
            )
            self._tickets.setdefault(user, {})[key] = ticket
            self._counters["issued"] += 1
            return ticket

    def check_ticket(self, user: str, key: str, *, host: str,
                     now: int | None = None) -> TicketVerdict:
        with self._lock:
            stamp = self._now(now)
            ticket = self._tickets.get(user, {}).get(key)
            if ticket is None:
                return TicketVerdict(status="NO_TICKET", ticket=None, remaining=0)

            if stamp >= ticket.expires_at:
                self._drop_ticket(user, key)
                self._counters["expired"] += 1
                return TicketVerdict(status="EXPIRED", ticket=None, remaining=0)

            if ticket.host != host:
                self._drop_ticket(user, key)
                return TicketVerdict(status="HOST_MISMATCH", ticket=None,
                                     remaining=0)

            failure = self._failure(user, key)
            if failure.locked_until is not None:
                if stamp < failure.locked_until:
                    return TicketVerdict(status="COOLDOWN", ticket=None,
                                         remaining=0)
                del self._failures[user][key]
                if not self._failures[user]:
                    del self._failures[user]

            if ticket.policy_version != self._policy_version:
                self._drop_ticket(user, key)
                return TicketVerdict(status="POLICY_CHANGED", ticket=None,
                                     remaining=0)

            self._counters["checked"] += 1
            return TicketVerdict(
                status="VALID",
                ticket=ticket,
                remaining=ticket.expires_at - stamp,
            )

    def clear_key(self, user: str, key: str) -> bool:
        with self._lock:
            bucket = self._tickets.get(user)
            if bucket is None or key not in bucket:
                return False
            del bucket[key]
            if not bucket:
                del self._tickets[user]
            return True

    def clear_user(self, user: str) -> int:
        with self._lock:
            bucket = self._tickets.pop(user, None)
            if not bucket:
                return 0
            return len(bucket)

    def bump_policy_version(self) -> int:
        with self._lock:
            self._policy_version += 1
            return self._policy_version

    def policy_version(self) -> int:
        with self._lock:
            return self._policy_version

    def record_failure(self, user: str, key: str, *, host: str,
                       now: int | None = None) -> FailureState:
        with self._lock:
            stamp = self._now(now)
            self._counters["failures"] += 1
            current = self._failure(user, key)

            if current.locked_until is not None:
                if stamp < current.locked_until:
                    return current
                current = FailureState(user=user, key=key, count=0,
                                       locked_until=None)

            count = min(current.count + 1, self.max_failures)
            locked_until = stamp + self.cooldown if count >= self.max_failures else None
            updated = FailureState(user=user, key=key, count=count,
                                   locked_until=locked_until)
            self._failures.setdefault(user, {})[key] = updated
            return updated

    def failure_state(self, user: str, key: str) -> FailureState:
        with self._lock:
            return self._failure(user, key)

    def reset_failures(self, user: str, key: str) -> FailureState:
        with self._lock:
            cleared = FailureState(user=user, key=key, count=0,
                                   locked_until=None)
            bucket = self._failures.get(user)
            if bucket is not None:
                bucket.pop(key, None)
                if not bucket:
                    del self._failures[user]
            return cleared

    def tickets(self, user: str) -> tuple[Ticket, ...]:
        with self._lock:
            bucket = self._tickets.get(user)
            if not bucket:
                return ()
            return tuple(bucket[key] for key in sorted(bucket))

    def snapshot(self) -> dict:
        with self._lock:
            tickets = {
                user: {key: dataclasses.asdict(ticket)
                       for key, ticket in sorted(bucket.items())}
                for user, bucket in sorted(self._tickets.items())
            }
            failures = {
                user: {key: dataclasses.asdict(state)
                       for key, state in sorted(bucket.items())}
                for user, bucket in sorted(self._failures.items())
            }
            return {
                "version": SNAPSHOT_VERSION,
                "policy_version": self._policy_version,
                "tickets": tickets,
                "failures": failures,
                "stats": self.stats(),
            }

    def restore(self, state: dict) -> None:
        if not isinstance(state, dict):
            raise SudoTimestampError("SUDO_SNAPSHOT_INVALID", state)

        required = {"version", "policy_version", "tickets", "failures", "stats"}
        if set(state.keys()) != required:
            raise SudoTimestampError("SUDO_SNAPSHOT_INVALID", "missing fields")

        version = state["version"]
        if not isinstance(version, int) or isinstance(version, bool) \
                or version != SNAPSHOT_VERSION:
            raise SudoTimestampError("SUDO_SNAPSHOT_INVALID", "bad version")

        policy_version = state["policy_version"]
        if not isinstance(policy_version, int) or isinstance(policy_version, bool) \
                or policy_version < 1:
            raise SudoTimestampError("SUDO_SNAPSHOT_INVALID", "bad policy version")

        raw_tickets = state["tickets"]
        raw_failures = state["failures"]
        raw_stats = state["stats"]
        if not isinstance(raw_tickets, dict) or not isinstance(raw_failures, dict) \
                or not isinstance(raw_stats, dict):
            raise SudoTimestampError("SUDO_SNAPSHOT_INVALID", "bad container type")

        restored_tickets: dict[str, dict[str, Ticket]] = {}
        for user, bucket in raw_tickets.items():
            if not self._valid_name(user) or not isinstance(bucket, dict):
                raise SudoTimestampError("SUDO_SNAPSHOT_INVALID", "bad ticket map")
            for key, entry in bucket.items():
                if not self._valid_key(key) or not isinstance(entry, dict):
                    raise SudoTimestampError("SUDO_SNAPSHOT_INVALID", "bad ticket")
                ticket_user = entry.get("user")
                ticket_key = entry.get("key")
                host = entry.get("host")
                ticket_version = entry.get("policy_version")
                issued_at = entry.get("issued_at")
                expires_at = entry.get("expires_at")
                if ticket_user != user or ticket_key != key \
                        or not self._valid_name(ticket_user) \
                        or not self._valid_key(ticket_key) \
                        or not self._valid_name(host) \
                        or not isinstance(ticket_version, int) \
                        or isinstance(ticket_version, bool) or ticket_version < 1 \
                        or not isinstance(issued_at, int) or isinstance(issued_at, bool) \
                        or not isinstance(expires_at, int) or isinstance(expires_at, bool) \
                        or expires_at <= issued_at:
                    raise SudoTimestampError("SUDO_SNAPSHOT_INVALID", "bad ticket")
                restored_tickets.setdefault(user, {})[key] = Ticket(
                    user=ticket_user, key=ticket_key, host=host,
                    policy_version=ticket_version, issued_at=issued_at,
                    expires_at=expires_at)

        restored_failures: dict[str, dict[str, FailureState]] = {}
        for user, bucket in raw_failures.items():
            if not self._valid_name(user) or not isinstance(bucket, dict):
                raise SudoTimestampError("SUDO_SNAPSHOT_INVALID", "bad failure map")
            for key, entry in bucket.items():
                if not self._valid_key(key) or not isinstance(entry, dict):
                    raise SudoTimestampError("SUDO_SNAPSHOT_INVALID", "bad failure")
                failure_user = entry.get("user")
                failure_key = entry.get("key")
                count = entry.get("count")
                locked_until = entry.get("locked_until")
                if failure_user != user or failure_key != key \
                        or not self._valid_name(failure_user) \
                        or not self._valid_key(failure_key) \
                        or not isinstance(count, int) or isinstance(count, bool) \
                        or count < 0 \
                        or not (locked_until is None
                                or (isinstance(locked_until, int)
                                    and not isinstance(locked_until, bool))):
                    raise SudoTimestampError("SUDO_SNAPSHOT_INVALID", "bad failure")
                restored_failures.setdefault(user, {})[key] = FailureState(
                    user=failure_user, key=failure_key, count=count,
                    locked_until=locked_until)

        stat_keys = {"tickets", "issued", "checked", "expired",
                     "failures", "restores"}
        if set(raw_stats.keys()) != stat_keys or \
                any(not isinstance(raw_stats[name], int)
                    or isinstance(raw_stats[name], bool)
                    for name in stat_keys):
            raise SudoTimestampError("SUDO_SNAPSHOT_INVALID", "bad stats")

        with self._lock:
            self._policy_version = policy_version
            self._tickets = restored_tickets
            self._failures = restored_failures
            self._counters = {name: raw_stats[name] for name in
                              ("issued", "checked", "expired", "failures",
                               "restores")}
            self._counters["restores"] += 1

    def stats(self) -> dict:
        with self._lock:
            return {
                "tickets": sum(len(bucket) for bucket in self._tickets.values()),
                "issued": self._counters["issued"],
                "checked": self._counters["checked"],
                "expired": self._counters["expired"],
                "failures": self._counters["failures"],
                "restores": self._counters["restores"],
            }
