"""Mobile number rebind quarantine.

Runs the rebind work order through request, old-number confirmation, new-number
verification and a quarantine window, keeping the number occupancy index and
login-factor decisions consistent for the account security module.
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

STATE_REQUESTED = "requested"
STATE_OLD_CONFIRMED = "old_confirmed"
STATE_NEW_VERIFIED = "new_verified"
STATE_QUARANTINE = "quarantine"
STATE_EFFECTIVE = "effective"
STATE_CANCELLED = "cancelled"

DEFAULT_QUARANTINE_SECONDS = 86400
DEFAULT_HIGH_RISK_SECONDS = 259200
DEFAULT_MAX_CODE_ATTEMPTS = 5
DEFAULT_MAX_PENDING_TOTAL = 100
STATE_VERSION = 1

_OPEN_STATES = frozenset({
    STATE_REQUESTED,
    STATE_OLD_CONFIRMED,
    STATE_NEW_VERIFIED,
    STATE_QUARANTINE,
})
_ALL_STATES = _OPEN_STATES | {STATE_EFFECTIVE, STATE_CANCELLED}
_RISK_LEVELS = frozenset({"standard", "high"})
_STAT_KEYS = frozenset({
    "requested",
    "confirmed",
    "verified",
    "effective",
    "cancelled",
    "code_failures",
})
_SNAPSHOT_KEYS = frozenset({"version", "tickets", "active", "holds", "stats"})
_TICKET_SNAPSHOT_KEYS = frozenset({
    "ticket_id",
    "account",
    "old_number",
    "new_number",
    "state",
    "risk_level",
    "created_at",
    "effective_at",
    "cancelled_reason",
    "old_code_hash",
    "new_code_hash",
    "quarantine_seconds",
    "attempts",
})

_NUMBER_RE = re.compile(r"^\+?[1-9][0-9]{7,14}$")
_CODE_RE = re.compile(r"^[0-9]{6}$")
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_TICKET_ID_RE = re.compile(r"^rb-([0-9]+)$")
_CODE_HASH_DOMAIN = b"gsb-number-rebind-quarantine-v1:"

_SINGLE_DIGIT_COUNTRY_CODES = frozenset({"1", "7"})
_TWO_DIGIT_COUNTRY_CODES = frozenset({
    "20", "27", "30", "31", "32", "33", "34", "36", "39", "40", "41",
    "43", "44", "45", "46", "47", "48", "49", "51", "52", "53", "54",
    "55", "56", "57", "58", "60", "61", "62", "63", "64", "65", "66",
    "81", "82", "84", "86", "90", "91", "92", "93", "94", "95", "98",
})


class NumberRebindError(ValueError):
    """Refused rebind operation."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class RebindTicket:
    ticket_id: str
    account: str
    old_number: str
    new_number: str
    state: str
    risk_level: str
    created_at: str
    effective_at: str | None
    cancelled_reason: str | None


@dataclass(frozen=True)
class FactorDecision:
    number: str
    usable: bool
    role: str
    reason: str
    account: str | None


@dataclass
class _TicketRecord:
    ticket_id: str
    account: str
    old_number: str
    new_number: str
    state: str
    risk_level: str
    created_at: str
    effective_at: str | None
    cancelled_reason: str | None
    old_code_hash: str
    new_code_hash: str
    quarantine_seconds: int
    attempts: int = 0

    def public(self) -> RebindTicket:
        return RebindTicket(
            ticket_id=self.ticket_id,
            account=self.account,
            old_number=self.old_number,
            new_number=self.new_number,
            state=self.state,
            risk_level=self.risk_level,
            created_at=self.created_at,
            effective_at=self.effective_at,
            cancelled_reason=self.cancelled_reason,
        )


def _fail(code: str, detail: object = None) -> None:
    raise NumberRebindError(code, detail)


def _normalize_number(number: object) -> str:
    if not isinstance(number, str):
        _fail("NUMBER_INVALID")
    if _NUMBER_RE.fullmatch(number) is None:
        _fail("NUMBER_INVALID")
    digits = number[1:] if number.startswith("+") else number
    if digits.startswith("86") and len(digits) < 13:
        _fail("NUMBER_INVALID")
    return "+" + digits


def _validate_code_shape(code: object) -> None:
    if not isinstance(code, str) or _CODE_RE.fullmatch(code) is None:
        _fail("NUMBER_INVALID")


def _hash_code(code: str) -> str:
    return hashlib.sha256(_CODE_HASH_DOMAIN + code.encode("ascii")).hexdigest()


def _country_code(number: str) -> str:
    digits = number[1:]
    if digits[:1] in _SINGLE_DIGIT_COUNTRY_CODES:
        return digits[:1]
    if digits[:2] in _TWO_DIGIT_COUNTRY_CODES:
        return digits[:2]
    return digits[:3]


def _parse_time(value: object) -> datetime:
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        result = datetime.fromtimestamp(value, timezone.utc)
    elif isinstance(value, str):
        text = value[:-1] + "+00:00" if value.endswith("Z") else value
        try:
            result = datetime.fromisoformat(text)
        except ValueError:
            _fail("NUMBER_INVALID")
    else:
        _fail("NUMBER_INVALID")
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result


def _format_time(value: datetime) -> str:
    return value.isoformat()


class NumberRebindQuarantine:
    """Rebind work orders plus the number occupancy and login-factor views."""

    def __init__(self, *, quarantine_seconds: int = DEFAULT_QUARANTINE_SECONDS,
                 high_risk_seconds: int = DEFAULT_HIGH_RISK_SECONDS,
                 max_code_attempts: int = DEFAULT_MAX_CODE_ATTEMPTS,
                 max_pending_total: int = DEFAULT_MAX_PENDING_TOTAL,
                 clock: Callable[[], object] | None = None) -> None:
        self.quarantine_seconds = quarantine_seconds
        self.high_risk_seconds = high_risk_seconds
        self.max_code_attempts = max_code_attempts
        self.max_pending_total = max_pending_total
        self._clock = clock
        self._lock = threading.RLock()
        self._tickets: dict[str, _TicketRecord] = {}
        self._active: dict[str, str] = {}
        self._active_numbers: dict[str, str] = {}
        self._holds: dict[str, str] = {}
        self._next_sequence = 1
        self._stats = {key: 0 for key in _STAT_KEYS}

    def _server_time(self, now: object = None) -> datetime:
        if self._clock is not None:
            return _parse_time(self._clock())
        if now is None:
            return datetime.now(timezone.utc)
        return _parse_time(now)

    def _get_ticket_locked(self, ticket_id: object) -> _TicketRecord:
        if not isinstance(ticket_id, str) or ticket_id not in self._tickets:
            _fail("REBIND_NOT_FOUND")
        return self._tickets[ticket_id]

    def _find_open_for_account_locked(self, account: str) -> _TicketRecord | None:
        for record in self._tickets.values():
            if record.account == account and record.state in _OPEN_STATES:
                return record
        return None

    def _open_ticket_count_locked(self) -> int:
        return sum(1 for record in self._tickets.values()
                   if record.state in _OPEN_STATES)

    def _alloc_ticket_id_locked(self) -> str:
        while True:
            ticket_id = f"rb-{self._next_sequence:04d}"
            self._next_sequence += 1
            if ticket_id not in self._tickets:
                return ticket_id

    def _release_hold_locked(self, record: _TicketRecord) -> None:
        if self._holds.get(record.new_number) == record.ticket_id:
            del self._holds[record.new_number]

    def _cancel_locked(self, record: _TicketRecord, reason: str) -> None:
        if record.state == STATE_CANCELLED:
            return
        self._release_hold_locked(record)
        record.state = STATE_CANCELLED
        record.cancelled_reason = reason
        self._stats["cancelled"] += 1

    def _consume_code_locked(self, record: _TicketRecord, expected_hash: str,
                             code: object) -> None:
        valid_shape = isinstance(code, str) and _CODE_RE.fullmatch(code) is not None
        if valid_shape and hmac.compare_digest(_hash_code(code), expected_hash):
            return
        record.attempts += 1
        self._stats["code_failures"] += 1
        if record.attempts >= self.max_code_attempts:
            self._cancel_locked(record, "attempts_exceeded")
            _fail("REBIND_ATTEMPTS_EXCEEDED", {"ticket_id": record.ticket_id})
        _fail("REBIND_CODE_INVALID", {"ticket_id": record.ticket_id})

    def _is_due_locked(self, record: _TicketRecord, now: datetime) -> bool:
        return (
            record.state == STATE_QUARANTINE
            and record.effective_at is not None
            and _parse_time(record.effective_at) <= now
        )

    def _make_effective_locked(self, record: _TicketRecord) -> bool:
        if record.state != STATE_QUARANTINE:
            return False

        account = record.account
        new_number = record.new_number
        owner = self._active_numbers.get(new_number)
        if owner is not None and owner != account:
            _fail("NUMBER_OCCUPIED", {"ticket_id": record.ticket_id})

        self._release_hold_locked(record)
        previous = self._active.get(account)
        if previous is not None and self._active_numbers.get(previous) == account:
            del self._active_numbers[previous]
        self._active[account] = new_number
        self._active_numbers[new_number] = account
        record.state = STATE_EFFECTIVE
        self._stats["effective"] += 1
        return True

    def _apply_due_locked(self, now: datetime) -> int:
        applied = 0
        for record in tuple(self._tickets.values()):
            if self._is_due_locked(record, now):
                if self._make_effective_locked(record):
                    applied += 1
        return applied

    def provision_number(self, *, account: str, number: str, now=None) -> None:
        with self._lock:
            current_time = self._server_time(now)
            self._apply_due_locked(current_time)
            if not isinstance(account, str) or not account:
                _fail("ACCOUNT_INVALID")
            normalized = _normalize_number(number)
            owner = self._active_numbers.get(normalized)
            if owner is not None and owner != account:
                _fail("NUMBER_OCCUPIED")
            if normalized in self._holds:
                _fail("NUMBER_OCCUPIED")
            if self._find_open_for_account_locked(account) is not None:
                if self._active.get(account) != normalized:
                    _fail("REBIND_ALREADY_PENDING")
            previous = self._active.get(account)
            if previous == normalized:
                return
            if previous is not None and self._active_numbers.get(previous) == account:
                del self._active_numbers[previous]
            self._active[account] = normalized
            self._active_numbers[normalized] = account

    def request_rebind(self, *, account: str, old_number: str, new_number: str,
                       old_code: str, new_code: str, now=None) -> RebindTicket:
        with self._lock:
            current_time = self._server_time(now)
            self._apply_due_locked(current_time)
            if not isinstance(account, str) or not account:
                _fail("ACCOUNT_INVALID")
            old = _normalize_number(old_number)
            new = _normalize_number(new_number)
            _validate_code_shape(old_code)
            _validate_code_shape(new_code)
            if old == new:
                _fail("NUMBER_INVALID")
            if self._active.get(account) != old:
                _fail("NUMBER_NOT_OWNED")
            if self._find_open_for_account_locked(account) is not None:
                _fail("REBIND_ALREADY_PENDING")
            if new in self._active_numbers or new in self._holds:
                _fail("NUMBER_OCCUPIED")
            if self._open_ticket_count_locked() >= self.max_pending_total:
                _fail("REBIND_CAPACITY_EXCEEDED")

            risk_level = "high" if _country_code(old) != _country_code(new) else "standard"
            seconds = (self.high_risk_seconds if risk_level == "high"
                       else self.quarantine_seconds)
            ticket_id = self._alloc_ticket_id_locked()
            record = _TicketRecord(
                ticket_id=ticket_id,
                account=account,
                old_number=old,
                new_number=new,
                state=STATE_REQUESTED,
                risk_level=risk_level,
                created_at=_format_time(current_time),
                effective_at=None,
                cancelled_reason=None,
                old_code_hash=_hash_code(old_code),
                new_code_hash=_hash_code(new_code),
                quarantine_seconds=seconds,
            )
            self._tickets[ticket_id] = record
            self._holds[new] = ticket_id
            self._stats["requested"] += 1
            return record.public()

    def confirm_old_number(self, *, ticket_id: str, code: str,
                           now=None) -> RebindTicket:
        with self._lock:
            current_time = self._server_time(now)
            self._apply_due_locked(current_time)
            record = self._get_ticket_locked(ticket_id)
            if record.state == STATE_REQUESTED:
                self._consume_code_locked(record, record.old_code_hash, code)
                record.state = STATE_OLD_CONFIRMED
                self._stats["confirmed"] += 1
                return record.public()
            if record.state in {
                STATE_OLD_CONFIRMED,
                STATE_NEW_VERIFIED,
                STATE_QUARANTINE,
                STATE_EFFECTIVE,
            }:
                return record.public()
            _fail("REBIND_STATE_INVALID", {"ticket_id": record.ticket_id})

    def verify_new_number(self, *, ticket_id: str, code: str,
                          now=None) -> RebindTicket:
        with self._lock:
            current_time = self._server_time(now)
            self._apply_due_locked(current_time)
            record = self._get_ticket_locked(ticket_id)
            if record.state == STATE_OLD_CONFIRMED:
                self._consume_code_locked(record, record.new_code_hash, code)
                record.state = STATE_QUARANTINE
                record.effective_at = _format_time(
                    current_time + timedelta(seconds=record.quarantine_seconds)
                )
                self._stats["verified"] += 1
                return record.public()
            if record.state in {
                STATE_NEW_VERIFIED,
                STATE_QUARANTINE,
                STATE_EFFECTIVE,
            }:
                return record.public()
            _fail("REBIND_STATE_INVALID", {"ticket_id": record.ticket_id})

    def cancel_rebind(self, *, ticket_id: str, reason: str,
                      now=None) -> RebindTicket:
        with self._lock:
            current_time = self._server_time(now)
            self._apply_due_locked(current_time)
            record = self._get_ticket_locked(ticket_id)
            if record.state not in _OPEN_STATES:
                _fail("REBIND_STATE_INVALID", {"ticket_id": record.ticket_id})
            if not isinstance(reason, str) or not reason:
                _fail("REBIND_STATE_INVALID", {"ticket_id": record.ticket_id})
            self._cancel_locked(record, reason)
            return record.public()

    def ticket_status(self, ticket_id: str) -> RebindTicket:
        with self._lock:
            return self._get_ticket_locked(ticket_id).public()

    def check_login_factor(self, number: str, now=None) -> FactorDecision:
        with self._lock:
            current_time = self._server_time(now)
            normalized = _normalize_number(number)

            for record in self._tickets.values():
                if self._is_due_locked(record, current_time):
                    if record.new_number == normalized:
                        return FactorDecision(
                            number=normalized,
                            usable=True,
                            role="login",
                            reason="active_number",
                            account=record.account,
                        )
                    if record.old_number == normalized:
                        return FactorDecision(
                            number=normalized,
                            usable=False,
                            role="none",
                            reason="rebind_effective",
                            account=None,
                        )

            owner = self._active_numbers.get(normalized)
            if owner is not None:
                return FactorDecision(
                    number=normalized,
                    usable=True,
                    role="login",
                    reason="active_number",
                    account=owner,
                )
            if normalized in self._holds:
                return FactorDecision(
                    number=normalized,
                    usable=False,
                    role="none",
                    reason="quarantine_hold",
                    account=None,
                )
            for record in reversed(tuple(self._tickets.values())):
                if record.state == STATE_EFFECTIVE and record.old_number == normalized:
                    return FactorDecision(
                        number=normalized,
                        usable=False,
                        role="none",
                        reason="rebind_effective",
                        account=None,
                    )
            return FactorDecision(
                number=normalized,
                usable=False,
                role="none",
                reason="not_bound",
                account=None,
            )

    def active_number(self, account: str, now=None) -> str:
        with self._lock:
            current_time = self._server_time(now)
            for record in self._tickets.values():
                if (record.account == account
                        and self._is_due_locked(record, current_time)):
                    return record.new_number
            number = self._active.get(account)
            if number is None:
                _fail("ACCOUNT_NOT_FOUND", {"account": account})
            return number

    def number_available(self, number: str, now=None) -> bool:
        with self._lock:
            current_time = self._server_time(now)
            normalized = _normalize_number(number)
            owner = self._active_numbers.get(normalized)
            if owner is not None:
                for record in self._tickets.values():
                    if (record.account == owner
                            and record.new_number != normalized
                            and self._is_due_locked(record, current_time)):
                        return True
                return False
            if normalized in self._holds:
                return False
            return True

    def apply_due_rebinds(self, now=None) -> int:
        with self._lock:
            current_time = self._server_time(now)
            return self._apply_due_locked(current_time)

    def records_for_account(self, account: str) -> list[RebindTicket]:
        with self._lock:
            return [record.public() for record in self._tickets.values()
                    if record.account == account]

    def snapshot(self) -> dict:
        with self._lock:
            tickets = [
                {
                    "ticket_id": record.ticket_id,
                    "account": record.account,
                    "old_number": record.old_number,
                    "new_number": record.new_number,
                    "state": record.state,
                    "risk_level": record.risk_level,
                    "created_at": record.created_at,
                    "effective_at": record.effective_at,
                    "cancelled_reason": record.cancelled_reason,
                    "old_code_hash": record.old_code_hash,
                    "new_code_hash": record.new_code_hash,
                    "quarantine_seconds": record.quarantine_seconds,
                    "attempts": record.attempts,
                }
                for record in self._tickets.values()
            ]
            return copy.deepcopy({
                "version": STATE_VERSION,
                "tickets": tickets,
                "active": dict(self._active),
                "holds": dict(self._holds),
                "stats": dict(self._stats),
            })

    @staticmethod
    def _parse_snapshot_hash(value: object) -> str:
        if not isinstance(value, str) or _HASH_RE.fullmatch(value) is None:
            _fail("NUMBER_SNAPSHOT_INVALID")
        return value

    @staticmethod
    def _parse_snapshot_time(value: object) -> str:
        if not isinstance(value, str):
            _fail("NUMBER_SNAPSHOT_INVALID")
        try:
            return _format_time(_parse_time(value))
        except NumberRebindError:
            _fail("NUMBER_SNAPSHOT_INVALID")

    @staticmethod
    def _parse_snapshot_number(value: object) -> str:
        try:
            return _normalize_number(value)
        except NumberRebindError:
            _fail("NUMBER_SNAPSHOT_INVALID")

    def _parse_snapshot_locked(self, state: object) -> tuple[
            dict[str, _TicketRecord], dict[str, str], dict[str, str],
            dict[str, int], int]:
        if not isinstance(state, dict) or set(state) != _SNAPSHOT_KEYS:
            _fail("NUMBER_SNAPSHOT_INVALID")
        version = state.get("version")
        if type(version) is not int or version != STATE_VERSION:
            _fail("NUMBER_SNAPSHOT_INVALID")

        raw_tickets = state.get("tickets")
        raw_active = state.get("active")
        raw_holds = state.get("holds")
        raw_stats = state.get("stats")
        if (not isinstance(raw_tickets, list)
                or not isinstance(raw_active, dict)
                or not isinstance(raw_holds, dict)
                or not isinstance(raw_stats, dict)):
            _fail("NUMBER_SNAPSHOT_INVALID")
        if set(raw_stats) != _STAT_KEYS:
            _fail("NUMBER_SNAPSHOT_INVALID")

        stats: dict[str, int] = {}
        for key in _STAT_KEYS:
            value = raw_stats.get(key)
            if (not isinstance(value, int) or isinstance(value, bool)
                    or value < 0):
                _fail("NUMBER_SNAPSHOT_INVALID")
            stats[key] = value

        active: dict[str, str] = {}
        active_numbers: dict[str, str] = {}
        for account, number in raw_active.items():
            if not isinstance(account, str) or not account:
                _fail("NUMBER_SNAPSHOT_INVALID")
            normalized = self._parse_snapshot_number(number)
            if normalized in active_numbers:
                _fail("NUMBER_SNAPSHOT_INVALID")
            active[account] = normalized
            active_numbers[normalized] = account

        holds: dict[str, str] = {}
        for number, ticket_id in raw_holds.items():
            normalized = self._parse_snapshot_number(number)
            if (not isinstance(ticket_id, str)
                    or normalized in active_numbers
                    or normalized in holds):
                _fail("NUMBER_SNAPSHOT_INVALID")
            holds[normalized] = ticket_id

        tickets: dict[str, _TicketRecord] = {}
        open_accounts: set[str] = set()
        max_sequence = 0
        for raw in raw_tickets:
            if not isinstance(raw, dict) or set(raw) != _TICKET_SNAPSHOT_KEYS:
                _fail("NUMBER_SNAPSHOT_INVALID")
            ticket_id = raw.get("ticket_id")
            if not isinstance(ticket_id, str):
                _fail("NUMBER_SNAPSHOT_INVALID")
            match = _TICKET_ID_RE.fullmatch(ticket_id)
            if match is None or ticket_id in tickets:
                _fail("NUMBER_SNAPSHOT_INVALID")
            try:
                sequence = int(match.group(1))
            except (ValueError, OverflowError):
                _fail("NUMBER_SNAPSHOT_INVALID")
            if sequence <= 0:
                _fail("NUMBER_SNAPSHOT_INVALID")
            max_sequence = max(max_sequence, sequence)

            account = raw.get("account")
            if not isinstance(account, str) or not account:
                _fail("NUMBER_SNAPSHOT_INVALID")
            old_number = self._parse_snapshot_number(raw.get("old_number"))
            new_number = self._parse_snapshot_number(raw.get("new_number"))
            if old_number == new_number:
                _fail("NUMBER_SNAPSHOT_INVALID")

            ticket_state = raw.get("state")
            if ticket_state not in _ALL_STATES:
                _fail("NUMBER_SNAPSHOT_INVALID")
            risk_level = raw.get("risk_level")
            if risk_level not in _RISK_LEVELS:
                _fail("NUMBER_SNAPSHOT_INVALID")
            created_at = self._parse_snapshot_time(raw.get("created_at"))
            raw_effective_at = raw.get("effective_at")
            effective_at = (
                None if raw_effective_at is None
                else self._parse_snapshot_time(raw_effective_at)
            )
            cancelled_reason = raw.get("cancelled_reason")
            if ticket_state == STATE_CANCELLED:
                if not isinstance(cancelled_reason, str) or not cancelled_reason:
                    _fail("NUMBER_SNAPSHOT_INVALID")
            elif cancelled_reason is not None:
                _fail("NUMBER_SNAPSHOT_INVALID")
            if ticket_state in {STATE_QUARANTINE, STATE_EFFECTIVE,
                                STATE_NEW_VERIFIED}:
                if effective_at is None:
                    _fail("NUMBER_SNAPSHOT_INVALID")
            elif ticket_state in {STATE_REQUESTED, STATE_OLD_CONFIRMED}:
                if effective_at is not None:
                    _fail("NUMBER_SNAPSHOT_INVALID")

            quarantine_seconds = raw.get("quarantine_seconds")
            if (not isinstance(quarantine_seconds, int)
                    or isinstance(quarantine_seconds, bool)
                    or quarantine_seconds <= 0):
                _fail("NUMBER_SNAPSHOT_INVALID")
            attempts = raw.get("attempts")
            if (not isinstance(attempts, int) or isinstance(attempts, bool)
                    or attempts < 0):
                _fail("NUMBER_SNAPSHOT_INVALID")
            old_code_hash = self._parse_snapshot_hash(raw.get("old_code_hash"))
            new_code_hash = self._parse_snapshot_hash(raw.get("new_code_hash"))

            record = _TicketRecord(
                ticket_id=ticket_id,
                account=account,
                old_number=old_number,
                new_number=new_number,
                state=ticket_state,
                risk_level=risk_level,
                created_at=created_at,
                effective_at=effective_at,
                cancelled_reason=cancelled_reason,
                old_code_hash=old_code_hash,
                new_code_hash=new_code_hash,
                quarantine_seconds=quarantine_seconds,
                attempts=attempts,
            )
            tickets[ticket_id] = record

            if ticket_state in _OPEN_STATES:
                if account in open_accounts:
                    _fail("NUMBER_SNAPSHOT_INVALID")
                open_accounts.add(account)
                if active.get(account) != old_number:
                    _fail("NUMBER_SNAPSHOT_INVALID")
                if holds.get(new_number) != ticket_id:
                    _fail("NUMBER_SNAPSHOT_INVALID")
            elif holds.get(new_number) == ticket_id:
                _fail("NUMBER_SNAPSHOT_INVALID")

        if len(open_accounts) > self.max_pending_total:
            _fail("NUMBER_SNAPSHOT_INVALID")
        for number, ticket_id in holds.items():
            record = tickets.get(ticket_id)
            if record is None or record.state not in _OPEN_STATES:
                _fail("NUMBER_SNAPSHOT_INVALID")
            if record.new_number != number:
                _fail("NUMBER_SNAPSHOT_INVALID")

        return tickets, active, holds, stats, max_sequence + 1

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                tickets, active, holds, stats, next_sequence = (
                    self._parse_snapshot_locked(state)
                )
            except NumberRebindError as exc:
                if exc.code == "NUMBER_SNAPSHOT_INVALID":
                    raise
                _fail("NUMBER_SNAPSHOT_INVALID")
            self._tickets = tickets
            self._active = active
            self._active_numbers = {
                number: account for account, number in active.items()
            }
            self._holds = holds
            self._stats = stats
            self._next_sequence = next_sequence

    def stats(self) -> dict:
        with self._lock:
            result = dict(self._stats)
            result["pending"] = self._open_ticket_count_locked()
            result["active"] = len(self._active)
            result["holds"] = len(self._holds)
            result["tickets"] = len(self._tickets)
            return result
