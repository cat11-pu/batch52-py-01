"""Duel wager registry: two-sided escrow, accept windows and disconnect forfeits."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class DuelError(ValueError):
    """Raised when a wager operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Challenge:
    duel_id: str
    challenger: str
    opponent: str
    wager: int
    status: str
    opened_at: str
    expires_at: str
    started_at: str | None
    escrow_challenger: int
    escrow_opponent: int


@dataclass(frozen=True)
class Settlement:
    duel_id: str
    status: str
    winner: str
    payout: int
    fee: int
    forfeit: bool
    duplicate: bool = False


class DuelWagerRegistry:
    """Hold wager escrow for duels, honour accept windows and settle by duel_id."""

    def __init__(self, *, fee_bps: int = 500, accept_window_seconds: int = 120,
                 disconnect_grace_seconds: int = 60,
                 max_open_challenges: int = 32) -> None:
        self.fee_bps = fee_bps
        self.accept_window_seconds = accept_window_seconds
        self.disconnect_grace_seconds = disconnect_grace_seconds
        self.max_open_challenges = max_open_challenges
        self._lock = threading.RLock()

    def credit(self, player: str, amount: int) -> int:
        raise NotImplementedError

    def balance(self, player: str) -> int:
        raise NotImplementedError

    def fee_for(self, wager: int) -> int:
        raise NotImplementedError

    def open_challenge(self, *, duel_id: str, challenger: str, opponent: str,
                       wager: int, now: str) -> Challenge:
        raise NotImplementedError

    def accept_challenge(self, *, duel_id: str, accepter: str,
                         now: str) -> Challenge:
        raise NotImplementedError

    def settle(self, *, duel_id: str, winner: str, now: str) -> Settlement:
        raise NotImplementedError

    def expire(self, *, duel_id: str, now: str) -> Challenge:
        raise NotImplementedError

    def mark_disconnect(self, *, duel_id: str, player: str, now: str) -> None:
        raise NotImplementedError

    def mark_reconnect(self, *, duel_id: str, player: str, now: str) -> None:
        raise NotImplementedError

    def check_forfeit(self, *, duel_id: str, now: str) -> Settlement:
        raise NotImplementedError

    def record_pause(self, *, start: str, end: str) -> None:
        raise NotImplementedError

    def challenge(self, duel_id: str) -> Challenge:
        raise NotImplementedError

    def open_challenges(self) -> tuple[str, ...]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
