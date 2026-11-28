"""Mobile number rebind quarantine.

Runs the rebind work order through request, old-number confirmation, new-number
verification and a quarantine window, keeping the number occupancy index and
login-factor decisions consistent for the account security module.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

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


class NumberRebindQuarantine:
    """Rebind work orders plus the number occupancy and login-factor views."""

    def __init__(self, *, quarantine_seconds: int = DEFAULT_QUARANTINE_SECONDS,
                 high_risk_seconds: int = DEFAULT_HIGH_RISK_SECONDS,
                 max_code_attempts: int = DEFAULT_MAX_CODE_ATTEMPTS,
                 max_pending_total: int = DEFAULT_MAX_PENDING_TOTAL,
                 clock=None) -> None:
        self.quarantine_seconds = quarantine_seconds
        self.high_risk_seconds = high_risk_seconds
        self.max_code_attempts = max_code_attempts
        self.max_pending_total = max_pending_total
        self._clock = clock
        self._lock = threading.RLock()

    def provision_number(self, *, account: str, number: str, now=None) -> None:
        raise NotImplementedError

    def request_rebind(self, *, account: str, old_number: str, new_number: str,
                       old_code: str, new_code: str, now=None) -> RebindTicket:
        raise NotImplementedError

    def confirm_old_number(self, *, ticket_id: str, code: str,
                           now=None) -> RebindTicket:
        raise NotImplementedError

    def verify_new_number(self, *, ticket_id: str, code: str,
                          now=None) -> RebindTicket:
        raise NotImplementedError

    def cancel_rebind(self, *, ticket_id: str, reason: str,
                      now=None) -> RebindTicket:
        raise NotImplementedError

    def ticket_status(self, ticket_id: str) -> RebindTicket:
        raise NotImplementedError

    def check_login_factor(self, number: str, now=None) -> FactorDecision:
        raise NotImplementedError

    def active_number(self, account: str, now=None) -> str:
        raise NotImplementedError

    def number_available(self, number: str, now=None) -> bool:
        raise NotImplementedError

    def apply_due_rebinds(self, now=None) -> int:
        raise NotImplementedError

    def records_for_account(self, account: str) -> list[RebindTicket]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
