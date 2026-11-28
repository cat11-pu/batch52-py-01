"""QR login handoff: one-time desktop tickets, single scanning phone, strict expiry."""

from __future__ import annotations

import copy
import secrets
import threading
import time
import uuid
from dataclasses import dataclass

LIVE_STATES = ("pending", "scanned")
ACTIVE_STATES = ("pending", "scanned", "confirmed")
TERMINAL_STATES = ("cancelled", "rejected", "expired", "consumed")
ALL_STATES = ACTIVE_STATES + TERMINAL_STATES
STAT_KEYS = (
    "requested",
    "scanned",
    "confirmed",
    "cancelled",
    "rejected",
    "expired",
    "delivered",
)
SNAPSHOT_VERSION = 1


class QrLoginError(ValueError):
    """Raised when a handoff step is not allowed in the ticket's current state."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class QrTicket:
    ticket_id: str
    device_fingerprint: str
    created_at: int
    expires_at: int
    state: str


@dataclass(frozen=True)
class QrStatus:
    ticket_id: str
    state: str
    code: str
    session_ticket: str | None

    @property
    def reason(self) -> str | None:
        return getattr(self, "_reason", None)


@dataclass
class _Ticket:
    ticket_id: str
    device_fingerprint: str
    created_at: int
    expires_at: int
    state: str = "pending"
    phone_fingerprint: str | None = None
    identity: str | None = None
    reason: str | None = None
    session_ticket: str | None = None
    delivered: bool = False


class QrLoginHandoffGuard:
    """Carry an authenticated phone identity across to a desktop session."""

    def __init__(self, *, ttl: int = 90, max_pending_per_device: int = 3, clock=None) -> None:
        self.ttl = int(ttl)
        self.max_pending_per_device = int(max_pending_per_device)
        self._clock = clock
        self._lock = threading.RLock()
        self._tickets: dict[str, _Ticket] = {}
        self._stats = {key: 0 for key in STAT_KEYS}

    def request_ticket(self, device_fingerprint: str, now=None) -> QrTicket:
        if not self._valid_fingerprint(device_fingerprint):
            raise QrLoginError("invalid_request")

        with self._lock:
            current = self._now(now)
            self._purge_locked(current)

            pending = sum(
                1
                for ticket in self._tickets.values()
                if ticket.device_fingerprint == device_fingerprint
                and ticket.state in ACTIVE_STATES
            )
            if pending >= self.max_pending_per_device:
                raise QrLoginError("too_many_pending")

            ticket_id = self._new_ticket_id()
            ticket = _Ticket(
                ticket_id=ticket_id,
                device_fingerprint=device_fingerprint,
                created_at=current,
                expires_at=current + self.ttl,
            )
            self._tickets[ticket_id] = ticket
            self._stats["requested"] += 1
            return self._public_ticket(ticket)

    def scan(self, ticket_id: str, phone_fingerprint: str, now=None) -> str:
        if not self._valid_fingerprint(phone_fingerprint):
            raise QrLoginError("invalid_request")

        with self._lock:
            ticket = self._lookup(ticket_id)
            if self._expire_if_due(ticket, self._now(now)):
                raise QrLoginError("expired")

            if ticket.state == "pending":
                ticket.state = "scanned"
                ticket.phone_fingerprint = phone_fingerprint
                self._stats["scanned"] += 1
                return "scanned"
            if ticket.state in ("scanned", "confirmed"):
                raise QrLoginError("already_scanned")
            if ticket.state == "consumed":
                raise QrLoginError("already_consumed")
            raise QrLoginError(ticket.state)

    def confirm(self, ticket_id: str, phone_fingerprint: str, identity: str,
                now=None) -> QrStatus:
        if not self._valid_fingerprint(phone_fingerprint):
            raise QrLoginError("invalid_request")

        with self._lock:
            ticket = self._lookup(ticket_id)
            if self._expire_if_due(ticket, self._now(now)):
                raise QrLoginError("expired")

            if ticket.state == "pending":
                raise QrLoginError("not_scanned")
            if ticket.state == "scanned":
                if ticket.phone_fingerprint != phone_fingerprint:
                    raise QrLoginError("wrong_device")
                ticket.state = "confirmed"
                ticket.identity = identity
                self._stats["confirmed"] += 1
                return self._status(ticket, code="ok")
            if ticket.state in ("confirmed", "consumed"):
                raise QrLoginError("already_confirmed")
            raise QrLoginError(ticket.state)

    def reject(self, ticket_id: str, phone_fingerprint: str, reason: str = "user_rejected",
               now=None) -> QrStatus:
        if not self._valid_fingerprint(phone_fingerprint):
            raise QrLoginError("invalid_request")

        with self._lock:
            ticket = self._lookup(ticket_id)
            if self._expire_if_due(ticket, self._now(now)):
                raise QrLoginError("expired")

            if ticket.state == "pending":
                raise QrLoginError("not_scanned")
            if ticket.state == "scanned":
                if ticket.phone_fingerprint != phone_fingerprint:
                    raise QrLoginError("wrong_device")
                ticket.state = "rejected"
                ticket.reason = reason
                ticket.identity = None
                ticket.session_ticket = None
                ticket.delivered = False
                self._stats["rejected"] += 1
                return self._status(ticket, code=reason, reason=reason)
            if ticket.state == "rejected":
                return self._status(ticket, code=ticket.reason or "rejected",
                                   reason=ticket.reason)
            if ticket.state in ("confirmed", "consumed"):
                raise QrLoginError("already_confirmed")
            raise QrLoginError(ticket.state)

    def cancel(self, ticket_id: str, now=None) -> QrStatus:
        with self._lock:
            ticket = self._lookup(ticket_id)
            if self._expire_if_due(ticket, self._now(now)):
                return self._status(ticket)

            if ticket.state in ACTIVE_STATES:
                ticket.state = "cancelled"
                ticket.identity = None
                ticket.session_ticket = None
                ticket.delivered = False
                self._stats["cancelled"] += 1
                return self._status(ticket)
            if ticket.state == "cancelled":
                return self._status(ticket)
            if ticket.state == "consumed":
                return self._status(ticket, code="already_consumed")
            return self._status(ticket)

    def poll(self, ticket_id: str, device_fingerprint: str, now=None) -> QrStatus:
        with self._lock:
            ticket = self._lookup(ticket_id)
            if ticket.device_fingerprint != device_fingerprint:
                raise QrLoginError("wrong_device")

            if self._expire_if_due(ticket, self._now(now)):
                return self._status(ticket)

            if ticket.state == "confirmed":
                session_ticket = secrets.token_urlsafe(24)
                ticket.session_ticket = session_ticket
                ticket.delivered = True
                ticket.state = "consumed"
                self._stats["delivered"] += 1
                return self._status(ticket, state="confirmed", code="ok",
                                    session_ticket=session_ticket)
            if ticket.state == "consumed":
                return self._status(ticket, code="already_consumed")
            if ticket.state == "rejected":
                return self._status(ticket, reason=ticket.reason)
            return self._status(ticket)

    def state_of(self, ticket_id: str) -> str:
        with self._lock:
            return self._lookup(ticket_id).state

    def purge_expired(self, now=None) -> int:
        with self._lock:
            return self._purge_locked(self._now(now))

    def snapshot(self) -> dict:
        with self._lock:
            tickets = {
                ticket_id: {
                    "ticket_id": ticket.ticket_id,
                    "device_fingerprint": ticket.device_fingerprint,
                    "created_at": ticket.created_at,
                    "expires_at": ticket.expires_at,
                    "state": ticket.state,
                    "phone_fingerprint": ticket.phone_fingerprint,
                    "identity": ticket.identity,
                    "reason": ticket.reason,
                    "session_ticket": ticket.session_ticket,
                    "delivered": ticket.delivered,
                }
                for ticket_id, ticket in self._tickets.items()
            }
            return {
                "version": SNAPSHOT_VERSION,
                "tickets": copy.deepcopy(tickets),
                "stats": copy.deepcopy(self._stats),
            }

    def restore(self, state: dict) -> None:
        if not isinstance(state, dict):
            raise QrLoginError("snapshot_invalid")

        raw_tickets = state.get("tickets")
        raw_stats = state.get("stats")
        if (
            state.get("version") != SNAPSHOT_VERSION
            or not isinstance(raw_tickets, dict)
            or not isinstance(raw_stats, dict)
            or any(key not in raw_stats for key in STAT_KEYS)
        ):
            raise QrLoginError("snapshot_invalid")

        data = copy.deepcopy(raw_tickets)

        tickets: dict[str, _Ticket] = {}
        try:
            for key, item in data.items():
                if not isinstance(item, dict):
                    raise ValueError
                ticket_id = item.get("ticket_id", key)
                device_fingerprint = item["device_fingerprint"]
                created_at = int(item["created_at"])
                expires_at = int(item["expires_at"])
                ticket_state = item.get("state", "pending")
                if (
                    not isinstance(ticket_id, str)
                    or not ticket_id
                    or not self._valid_fingerprint(device_fingerprint)
                    or ticket_state not in ALL_STATES
                ):
                    raise ValueError
                tickets[ticket_id] = _Ticket(
                    ticket_id=ticket_id,
                    device_fingerprint=device_fingerprint,
                    created_at=created_at,
                    expires_at=expires_at,
                    state=ticket_state,
                    phone_fingerprint=item.get("phone_fingerprint"),
                    identity=item.get("identity"),
                    reason=item.get("reason"),
                    session_ticket=item.get("session_ticket"),
                    delivered=bool(item.get("delivered", False)),
                )

            stats = {key: int(raw_stats.get(key, 0)) for key in STAT_KEYS}
        except (KeyError, TypeError, ValueError):
            raise QrLoginError("snapshot_invalid") from None

        with self._lock:
            self._tickets = tickets
            self._stats = stats

    def stats(self) -> dict:
        with self._lock:
            return {key: self._stats[key] for key in STAT_KEYS}

    def _now(self, now) -> int:
        if now is None:
            return _epoch(self._clock)
        return int(now)

    @staticmethod
    def _valid_fingerprint(fingerprint) -> bool:
        return isinstance(fingerprint, str) and bool(fingerprint.strip())

    def _new_ticket_id(self) -> str:
        while True:
            ticket_id = uuid.uuid4().hex
            if ticket_id not in self._tickets:
                return ticket_id

    def _lookup(self, ticket_id: str) -> _Ticket:
        ticket = self._tickets.get(ticket_id)
        if ticket is None:
            raise QrLoginError("unknown_ticket")
        return ticket

    def _expire_if_due(self, ticket: _Ticket, now: int) -> bool:
        if ticket.state in ACTIVE_STATES and now >= ticket.expires_at:
            self._mark_expired(ticket)
            return True
        return False

    def _purge_locked(self, now: int) -> int:
        expired = 0
        for ticket in self._tickets.values():
            if ticket.state in ACTIVE_STATES and now >= ticket.expires_at:
                self._mark_expired(ticket)
                expired += 1
        return expired

    def _mark_expired(self, ticket: _Ticket) -> None:
        ticket.state = "expired"
        ticket.phone_fingerprint = None
        ticket.identity = None
        ticket.reason = None
        ticket.session_ticket = None
        ticket.delivered = False
        self._stats["expired"] += 1

    @staticmethod
    def _public_ticket(ticket: _Ticket) -> QrTicket:
        return QrTicket(
            ticket_id=ticket.ticket_id,
            device_fingerprint=ticket.device_fingerprint,
            created_at=ticket.created_at,
            expires_at=ticket.expires_at,
            state=ticket.state,
        )

    @staticmethod
    def _status(ticket: _Ticket, *, state: str | None = None, code: str | None = None,
                session_ticket: str | None = None, reason: str | None = None) -> QrStatus:
        effective_state = state or ticket.state
        status = QrStatus(
            ticket_id=ticket.ticket_id,
            state=effective_state,
            code=code or effective_state,
            session_ticket=session_ticket,
        )
        if reason is not None:
            object.__setattr__(status, "_reason", reason)
        return status


def _epoch(clock) -> int:
    if clock is None:
        return int(time.time())
    return int(clock())
