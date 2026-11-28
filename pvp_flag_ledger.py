"""PvP flag ledger: combat flags, dishonor penalties and sanctuary protection."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class PvpError(ValueError):
    """Raised when a PvP operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class FlagState:
    player_id: str
    flagged: bool
    expires_at: str | None
    source: str | None


@dataclass(frozen=True)
class AttackResult:
    attacker_id: str
    victim_id: str
    flag_expires_at: str
    dishonor_added: int
    reason: str


@dataclass(frozen=True)
class SanctuaryResult:
    player_id: str
    cleared_flag: bool
    revoked_dishonor: int


class PvpFlagLedger:
    """Track combat flags, team propagation, dishonor records and honor scores."""

    def __init__(self, *, flag_seconds: int = 60, dishonor_per_attack: int = 5,
                 dishonor_threshold: int = 20, honor_start: int = 100,
                 max_players: int = 512) -> None:
        self.flag_seconds = flag_seconds
        self.dishonor_per_attack = dishonor_per_attack
        self.dishonor_threshold = dishonor_threshold
        self.honor_start = honor_start
        self.max_players = max_players
        self._lock = threading.RLock()

    def register_player(self, *, player_id: str, faction: str) -> None:
        raise NotImplementedError

    def join_team(self, *, player_id: str, team_id: str) -> None:
        raise NotImplementedError

    def leave_team(self, player_id: str) -> str | None:
        raise NotImplementedError

    def attack(self, *, attacker_id: str, victim_id: str, now: str) -> AttackResult:
        raise NotImplementedError

    def flag_state(self, player_id: str, now: str) -> FlagState:
        raise NotImplementedError

    def enter_sanctuary(self, *, player_id: str, now: str) -> SanctuaryResult:
        raise NotImplementedError

    def leave_sanctuary(self, player_id: str, now: str) -> None:
        raise NotImplementedError

    def settle_dishonor(self, *, player_id: str, now: str) -> int:
        raise NotImplementedError

    def honor_score(self, player_id: str) -> int:
        raise NotImplementedError

    def pending_dishonor(self, player_id: str) -> tuple[int, ...]:
        raise NotImplementedError

    def dishonor_rank(self, player_id: str) -> str:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
