"""Gem inlay ledger: color matched sockets, unsocket loss, same-color resonance."""

from __future__ import annotations

from dataclasses import dataclass


class SocketError(ValueError):
    """Raised when an inlay operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class SocketState:
    socket_id: str
    color: str
    gem_id: str | None
    gem_level: int


@dataclass(frozen=True)
class ResonanceState:
    active: bool
    color: str | None
    count: int
    bonus: int


@dataclass(frozen=True)
class UnsocketResult:
    socket_id: str
    gem_id: str
    success: bool
    destroyed: bool
    roll: int
    rate: int


class GemInlayLedger:
    """Equipment sockets, gem bag and resonance bookkeeping."""

    def __init__(self, *, resonance_threshold: int = 3,
                 bonus_per_gem: int = 4) -> None:
        self.resonance_threshold = resonance_threshold
        self.bonus_per_gem = bonus_per_gem
        self._equipment = {}
        self._bag = {}
        self._owners = {}
        self._bound = set()
        self._destroyed = {}

    def add_socket(self, equipment_id: str, socket_id: str, color: str) -> SocketState:
        raise NotImplementedError

    def bag_add(self, player_id: str, gem_id: str, color: str,
                level: int = 1) -> int:
        raise NotImplementedError

    def socket(self, equipment_id: str, socket_id: str, gem_id: str, *,
               player_id: str) -> SocketState:
        raise NotImplementedError

    def unsocket(self, equipment_id: str, socket_id: str, *,
                 roll: int | None = None) -> UnsocketResult:
        raise NotImplementedError

    def sockets_of(self, equipment_id: str) -> tuple:
        raise NotImplementedError

    def resonance(self, equipment_id: str) -> ResonanceState:
        raise NotImplementedError

    def bag_count(self, player_id: str, gem_id: str) -> int:
        raise NotImplementedError

    def bound(self, gem_id: str) -> bool:
        raise NotImplementedError

    def destroyed_gems(self, player_id: str) -> tuple:
        raise NotImplementedError

    def inventory_summary(self, player_id: str) -> dict:
        raise NotImplementedError

    def socket_color_matches(self, equipment_id: str, socket_id: str,
                             gem_color: str) -> bool:
        raise NotImplementedError

    def unsocket_rate(self, gem_level: int) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
