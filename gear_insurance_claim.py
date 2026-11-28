"""Gear insurance policies: premium pricing, loss claims and review routing.

A policy fixes the insured value at the time it is taken out. Claims must land
inside the policy window, carry evidence, and are settled once per policy;
losses caused by self damage or an account transfer never pay out directly but
go through an operator review.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

CAUSE_MONSTER = "monster"
CAUSE_PVP = "pvp"
CAUSE_SELF_INFLICTED = "self_inflicted"
CAUSE_TRANSFER = "transfer"
CLAIM_CAUSES = (CAUSE_MONSTER, CAUSE_PVP, CAUSE_SELF_INFLICTED, CAUSE_TRANSFER)

POLICY_ACTIVE = "active"
POLICY_CANCELLED = "cancelled"
POLICY_EXPIRED = "expired"

CLAIM_APPROVED = "approved"
CLAIM_REVIEW = "review"
CLAIM_DENIED = "denied"


class GearError(ValueError):
    """Raised when an insurance operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Policy:
    policy_id: str
    account: str
    gear_id: str
    insured_value: int
    premium: int
    starts_at: int
    expires_at: int
    status: str


@dataclass(frozen=True)
class ClaimRecord:
    claim_id: str
    account: str
    gear_id: str
    policy_id: str
    cause: str
    status: str
    payout: int
    filed_at: int


class GearInsuranceClaim:
    """Price, cancel, claim and review gear insurance policies."""

    def __init__(self, *, max_policies_per_account: int = 8,
                 max_term_days: int = 90, monthly_depreciation_bps: int = 500,
                 clock=None) -> None:
        self.max_policies_per_account = max_policies_per_account
        self.max_term_days = max_term_days
        self.monthly_depreciation_bps = monthly_depreciation_bps
        self._clock = clock
        self._lock = threading.RLock()

    def insure(self, account: str, gear_id: str, *, market_value: int,
               term_days: int, now: int) -> Policy:
        raise NotImplementedError

    def cancel(self, account: str, gear_id: str, *, now: int) -> int:
        raise NotImplementedError

    def claim(self, account: str, gear_id: str, *, lost_at: int, now: int,
              evidence: str, cause: str = CAUSE_MONSTER) -> ClaimRecord:
        raise NotImplementedError

    def review(self, claim_id: str, *, verdict: str) -> ClaimRecord:
        raise NotImplementedError

    def policy_view(self, account: str, gear_id: str) -> Policy:
        raise NotImplementedError

    def policies(self, account: str) -> list[Policy]:
        raise NotImplementedError

    def transfer(self, account_from: str, account_to: str, gear_id: str) -> None:
        raise NotImplementedError

    def expire_policies(self, now: int) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
