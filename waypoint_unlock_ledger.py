"""Waypoint unlock ledger: discovery, account binding, teleport cooldown and combat lock."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class WaypointError(ValueError):
    """Raised when a waypoint operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Waypoint:
    node_id: str
    map_id: str
    neighbors: tuple
    cost: int


@dataclass(frozen=True)
class UnlockRecord:
    node_id: str
    account_id: str
    character_id: str
    activated_at: float
    cost: int


@dataclass(frozen=True)
class TeleportResult:
    account_id: str
    character_id: str
    from_node: str
    to_node: str
    arrived_at: float
    cooldown_until: float
    path: tuple


class WaypointUnlockLedger:
    """Track waypoint discovery, account-wide unlocks and teleport bookkeeping."""

    def __init__(self, *, cooldown_seconds: float = 30.0,
                 combat_grace_seconds: float = 5.0, clock=None) -> None:
        self.cooldown_seconds = cooldown_seconds
        self.combat_grace_seconds = combat_grace_seconds
        self._clock = clock
        self._lock = threading.RLock()
        self._waypoints: dict = {}
        self._unlocked: dict = {}
        self._discovered: dict = {}
        self._funds: dict = {}
        self._cooldowns: dict = {}
        self._combat: dict = {}
        self._combat_end: dict = {}
        self._stats = {
            "registered": 0,
            "discovered": 0,
            "activations": 0,
            "teleports": 0,
            "combat_blocks": 0,
            "cooldown_blocks": 0,
            "restores": 0,
        }

    def register_waypoint(self, *, node_id: str, map_id: str,
                          neighbors=(), cost: int = 0) -> Waypoint:
        raise NotImplementedError

    def discover(self, *, account_id: str, character_id: str,
                 node_id: str, now: float) -> None:
        raise NotImplementedError

    def activate(self, *, account_id: str, character_id: str,
                 node_id: str, now: float) -> UnlockRecord:
        raise NotImplementedError

    def is_unlocked(self, account_id: str, node_id: str) -> bool:
        raise NotImplementedError

    def discovered(self, account_id: str) -> tuple:
        raise NotImplementedError

    def unlocked(self, account_id: str) -> tuple:
        raise NotImplementedError

    def credit(self, *, account_id: str, amount: int) -> int:
        raise NotImplementedError

    def funds(self, account_id: str) -> int:
        raise NotImplementedError

    def enter_combat(self, *, account_id: str, character_id: str,
                     now: float) -> None:
        raise NotImplementedError

    def leave_combat(self, *, account_id: str, character_id: str,
                     now: float) -> None:
        raise NotImplementedError

    def teleport(self, *, account_id: str, character_id: str, from_node: str,
                 to_node: str, now: float, client_now: float | None = None) -> TeleportResult:
        raise NotImplementedError

    def cooldown_remaining(self, *, account_id: str, character_id: str,
                           now: float) -> float:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
