"""Treasure map dig: fragment composition, seeded coordinates and daily dig limits."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class TreasureError(ValueError):
    """Raised when a treasure map operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Fragment:
    fragment_id: str
    map_id: str
    owner: str
    tier: int
    bound_until: str | None


@dataclass(frozen=True)
class MapState:
    map_id: str
    owner: str
    tier: int
    coordinate: tuple[int, int]
    status: str
    claimed: bool
    first_claim: bool


@dataclass(frozen=True)
class DigSession:
    map_id: str
    character: str
    status: str
    started_at: str
    ready_at: str


@dataclass(frozen=True)
class DigResult:
    map_id: str
    character: str
    items: tuple[str, ...]
    luck: int
    tier: int


class TreasureMapDig:
    """Compose fragments into seeded maps, claim coordinates and run timed digs."""

    FRAGMENTS_PER_MAP = 4

    def __init__(self, *, server_seed: int = 90210, dig_seconds: int = 300,
                 daily_limit: int = 3, bind_cooldown_seconds: int = 3600,
                 max_maps: int = 32, shovels: int = 10) -> None:
        self.server_seed = server_seed
        self.dig_seconds = dig_seconds
        self.daily_limit = daily_limit
        self.bind_cooldown_seconds = bind_cooldown_seconds
        self.max_maps = max_maps
        self.shovels = shovels
        self._lock = threading.RLock()

    def grant_fragment(self, *, fragment_id: str, map_id: str, owner: str,
                       tier: int, now: str) -> Fragment:
        raise NotImplementedError

    def trade_fragment(self, *, fragment_id: str, from_owner: str,
                       to_owner: str, now: str) -> Fragment:
        raise NotImplementedError

    def fragments_for(self, map_id: str, owner: str) -> tuple[str, ...]:
        raise NotImplementedError

    def compose(self, map_id: str, owner: str, now: str) -> MapState:
        raise NotImplementedError

    def coordinate_for(self, map_id: str) -> tuple[int, int]:
        raise NotImplementedError

    def map_state(self, map_id: str) -> MapState:
        raise NotImplementedError

    def bind_account(self, character: str, account: str) -> None:
        raise NotImplementedError

    def set_luck(self, character: str, luck: int) -> None:
        raise NotImplementedError

    def loot_for(self, tier: int, luck: int) -> tuple[str, ...]:
        raise NotImplementedError

    def start_dig(self, *, map_id: str, character: str, now: str) -> DigSession:
        raise NotImplementedError

    def finish_dig(self, *, map_id: str, now: str) -> DigResult:
        raise NotImplementedError

    def interrupt(self, *, map_id: str, now: str) -> DigSession:
        raise NotImplementedError

    def daily_remaining(self, account: str, now: str) -> int:
        raise NotImplementedError

    def shovels_left(self) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
