"""Marriage bond ledger: proposals, consent windows, cooling-off and asset splits."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class MarriageError(ValueError):
    """Raised when a marriage operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Character:
    name: str
    online: bool
    rings: int
    registered_at: str


@dataclass(frozen=True)
class Proposal:
    proposal_id: str
    proposer: str
    target: str
    status: str
    created_at: str
    expires_at: str


@dataclass(frozen=True)
class Bond:
    pair_id: str
    partner_a: str
    partner_b: str
    status: str
    married_at: str
    cooling_ends_at: str | None
    dissolve_requester: str | None


@dataclass(frozen=True)
class SplitResult:
    pair_id: str
    status: str
    shares: tuple[tuple[str, int], ...]


class MarriageBondLedger:
    """Track proposals, bonds, shared assets, cooling-off and remarriage cooldown."""

    def __init__(self, *, proposal_window_seconds: int = 300,
                 cooling_seconds: int = 604800, cooldown_seconds: int = 86400,
                 anniversary_gift: int = 100, max_pairs: int = 32,
                 max_assets: int = 16) -> None:
        self.proposal_window_seconds = proposal_window_seconds
        self.cooling_seconds = cooling_seconds
        self.cooldown_seconds = cooldown_seconds
        self.anniversary_gift = anniversary_gift
        self.max_pairs = max_pairs
        self.max_assets = max_assets
        self._lock = threading.RLock()

    def register_character(self, character: str, now: str) -> Character:
        raise NotImplementedError

    def set_online(self, character: str, online: bool, now: str) -> Character:
        raise NotImplementedError

    def grant_ring(self, character: str, count: int = 1) -> int:
        raise NotImplementedError

    def rings(self, character: str) -> int:
        raise NotImplementedError

    def propose(self, *, proposal_id: str, proposer: str, target: str,
                now: str) -> Proposal:
        raise NotImplementedError

    def accept_proposal(self, *, proposal_id: str, accepter: str,
                        now: str) -> Bond:
        raise NotImplementedError

    def proposal(self, proposal_id: str) -> Proposal:
        raise NotImplementedError

    def bond(self, pair_id: str) -> Bond:
        raise NotImplementedError

    def bond_of(self, character: str):
        raise NotImplementedError

    def add_shared_asset(self, *, pair_id: str, asset: str, amount: int) -> int:
        raise NotImplementedError

    def assets(self, pair_id: str) -> tuple[tuple[str, int], ...]:
        raise NotImplementedError

    def home_access(self, pair_id: str) -> tuple[str, ...]:
        raise NotImplementedError

    def anniversary(self, *, pair_id: str, now: str) -> int:
        raise NotImplementedError

    def dissolve(self, *, pair_id: str, requested_by: str, now: str) -> Bond:
        raise NotImplementedError

    def revoke_dissolution(self, *, pair_id: str, now: str) -> Bond:
        raise NotImplementedError

    def finalize_dissolution(self, *, pair_id: str, now: str) -> SplitResult:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
