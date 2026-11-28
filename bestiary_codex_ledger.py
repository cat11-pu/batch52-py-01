"""Bestiary codex ledger: species tiers, team kills and account-level bookkeeping."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class CodexError(ValueError):
    """Raised when a codex operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class SpeciesDef:
    species_id: str
    region: str
    capturable: bool


@dataclass(frozen=True)
class Participant:
    account_id: str
    character_id: str
    engage_at: str
    damage: int


@dataclass(frozen=True)
class CodexEntry:
    species_id: str
    tier: int
    kills: int
    captures: int
    first_seen_at: str


@dataclass(frozen=True)
class KillResult:
    entry: CodexEntry
    first_kill: bool
    first_kill_holder: str | None
    participants: tuple[str, ...]


@dataclass(frozen=True)
class RegionProgress:
    region: str
    qualified: int
    required: int


@dataclass(frozen=True)
class RegionReward:
    region: str
    amount: int
    claimed_at: str


class BestiaryCodexLedger:
    """Track species sightings, kills, captures and region completion rewards."""

    def __init__(self, *, season_id: str = "S1", region_targets=None,
                 max_species: int = 4096) -> None:
        self.season_id = season_id
        self.region_targets = dict(region_targets or {"r1": 2, "r2": 3})
        self.max_species = max_species
        self._lock = threading.RLock()

    def register_species(self, *, species_id: str, region: str,
                         capturable: bool = True) -> SpeciesDef:
        raise NotImplementedError

    def sighting(self, *, account_id: str, character_id: str, species_id: str,
                 now: str, season: str | None = None) -> CodexEntry:
        raise NotImplementedError

    def kill(self, *, account_id: str, character_id: str, species_id: str,
             engage_at: str, damage: int, team=(), now: str,
             season: str | None = None) -> KillResult:
        raise NotImplementedError

    def capture(self, *, account_id: str, character_id: str, species_id: str,
                now: str, season: str | None = None) -> CodexEntry:
        raise NotImplementedError

    def entry(self, account_id: str, species_id: str,
              season: str | None = None) -> CodexEntry | None:
        raise NotImplementedError

    def codex(self, account_id: str,
              season: str | None = None) -> tuple[CodexEntry, ...]:
        raise NotImplementedError

    def region_progress(self, account_id: str, region: str) -> RegionProgress:
        raise NotImplementedError

    def claim_region(self, *, account_id: str, region: str,
                     now: str) -> RegionReward:
        raise NotImplementedError

    def first_kill_holder(self, species_id: str) -> str | None:
        raise NotImplementedError

    def resolve_first_kill(self, participants) -> str | None:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
