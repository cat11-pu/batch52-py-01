"""QR login handoff: one-time desktop tickets, single scanning phone, strict expiry."""

from __future__ import annotations

import time
from dataclasses import dataclass

LIVE_STATES = ("pending", "scanned")
TERMINAL_STATES = ("cancelled", "rejected", "expired", "consumed")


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


class QrLoginHandoffGuard:
    """Carry an authenticated phone identity across to a desktop session."""

    def __init__(self, *, ttl: int = 90, max_pending_per_device: int = 3, clock=None) -> None:
        self.ttl = int(ttl)
        self.max_pending_per_device = int(max_pending_per_device)
        self._clock = clock

    def request_ticket(self, device_fingerprint: str, now=None) -> QrTicket:
        raise NotImplementedError

    def scan(self, ticket_id: str, phone_fingerprint: str, now=None) -> str:
        raise NotImplementedError

    def confirm(self, ticket_id: str, phone_fingerprint: str, identity: str,
                now=None) -> QrStatus:
        raise NotImplementedError

    def reject(self, ticket_id: str, phone_fingerprint: str, reason: str = "user_rejected",
               now=None) -> QrStatus:
        raise NotImplementedError

    def cancel(self, ticket_id: str, now=None) -> QrStatus:
        raise NotImplementedError

    def poll(self, ticket_id: str, device_fingerprint: str, now=None) -> QrStatus:
        raise NotImplementedError

    def state_of(self, ticket_id: str) -> str:
        raise NotImplementedError

    def purge_expired(self, now=None) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError


def _epoch(clock) -> int:
    if clock is None:
        return int(time.time())
    return int(clock())
