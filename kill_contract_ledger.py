"""Kill contract ledger: escrowed bounties, stacked caps and team claim splits."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class KillContractError(ValueError):
    """Raised when a contract operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Contract:
    contract_id: str
    issuer: str
    target_id: str
    amount: int
    created_at: str
    expires_at: str
    status: str


@dataclass(frozen=True)
class ClaimResult:
    contract_id: str
    target_id: str
    total: int
    shares: tuple[tuple[str, int], ...]
    claimed_at: str


class KillContractLedger:
    """Track bounty contracts, escrow balances and team claim settlements."""

    def __init__(self, *, cap_per_target: int = 1000,
                 claim_window_seconds: int = 600,
                 min_last_hit_share: int = 10,
                 max_open: int = 256) -> None:
        self.cap_per_target = cap_per_target
        self.claim_window_seconds = claim_window_seconds
        self.min_last_hit_share = min_last_hit_share
        self.max_open = max_open
        self._lock = threading.RLock()

    def publish(self, *, contract_id: str, issuer: str, target_id: str,
                amount: int, now: str) -> Contract:
        raise NotImplementedError

    def claim(self, *, contract_id: str, killer_id: str, team, evidence,
              now: str) -> ClaimResult:
        raise NotImplementedError

    def revoke(self, *, contract_id: str, issuer: str, now: str) -> int:
        raise NotImplementedError

    def expire_due(self, now: str) -> int:
        raise NotImplementedError

    def contract(self, contract_id: str) -> Contract:
        raise NotImplementedError

    def open_contracts(self, target_id: str) -> tuple[Contract, ...]:
        raise NotImplementedError

    def total_bounty(self, target_id: str) -> int:
        raise NotImplementedError

    def escrow_balance(self, issuer: str) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
