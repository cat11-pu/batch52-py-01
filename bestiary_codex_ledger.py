"""Bestiary codex ledger: species tiers, team kills and account-level bookkeeping."""

from __future__ import annotations

import copy
import re
import threading
from collections.abc import Mapping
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


@dataclass
class _EntryState:
    species_id: str
    tier: int
    kills: int
    captures: int
    first_seen_at: str

    def freeze(self) -> CodexEntry:
        return CodexEntry(
            species_id=self.species_id,
            tier=self.tier,
            kills=self.kills,
            captures=self.captures,
            first_seen_at=self.first_seen_at,
        )


_SPECIES_ID = re.compile(r"[a-z][a-z0-9_-]*\Z")
_STATS_KEYS = (
    "species_registered",
    "sightings",
    "kills_recorded",
    "captures",
    "first_kills_awarded",
    "regions_claimed",
)
_SNAPSHOT_KEYS = {
    "version",
    "species",
    "codex",
    "first_kills",
    "rewards",
    "stats",
}
_SNAPSHOT_VERSION = 1
_REWARD_AMOUNT = 500


class BestiaryCodexLedger:
    """Track species sightings, kills, captures and region completion rewards."""

    def __init__(self, *, season_id: str = "S1", region_targets=None,
                 max_species: int = 4096) -> None:
        self.season_id = season_id
        if region_targets is None:
            self.region_targets = {"r1": 2, "r2": 3}
        else:
            try:
                self.region_targets = dict(region_targets)
            except (TypeError, ValueError):
                raise CodexError("INVALID_ARGUMENT", region_targets) from None
        for region, required in self.region_targets.items():
            if (
                not isinstance(region, str)
                or not region
                or not isinstance(required, int)
                or isinstance(required, bool)
                or required < 0
            ):
                raise CodexError("INVALID_ARGUMENT", region_targets)
        if (
            not isinstance(max_species, int)
            or isinstance(max_species, bool)
            or max_species < 0
        ):
            raise CodexError("INVALID_ARGUMENT", max_species)
        self.max_species = max_species

        self._lock = threading.RLock()
        self._species: dict[str, SpeciesDef] = {}
        self._permanent: dict[str, dict[str, _EntryState]] = {}
        self._seasonal: dict[str, dict[str, dict[str, _EntryState]]] = {}
        self._first_kills: dict[str, str] = {}
        self._rewards: dict[str, dict[str, RegionReward]] = {}
        self._stats: dict[str, int] = {key: 0 for key in _STATS_KEYS}

    @staticmethod
    def _require_text(value: object, code: str) -> str:
        if not isinstance(value, str) or not value:
            raise CodexError(code, value)
        return value

    @staticmethod
    def _normalize_season(season: str | None) -> str | None:
        if season is None:
            return None
        if not isinstance(season, str) or not season:
            raise CodexError("SEASON_INVALID", season)
        return season

    def _species_def(self, species_id: object) -> SpeciesDef:
        if not isinstance(species_id, str) or not species_id:
            raise CodexError("SPECIES_INVALID", species_id)
        definition = self._species.get(species_id)
        if definition is None:
            raise CodexError("SPECIES_UNKNOWN", species_id)
        return definition

    def _account_map(
        self, season: str | None, *, create: bool
    ) -> dict[str, dict[str, _EntryState]]:
        if season is None:
            return self._permanent
        if create:
            return self._seasonal.setdefault(season, {})
        return self._seasonal.get(season, {})

    def _entry_state(
        self, account_id: str, species_id: str, season: str | None
    ) -> _EntryState | None:
        return self._account_map(season, create=False).get(account_id, {}).get(
            species_id
        )

    def _entry_in(
        self, accounts: dict[str, dict[str, _EntryState]], account_id: str,
        species_id: str, now: str, initial_tier: int
    ) -> _EntryState:
        entries = accounts.setdefault(account_id, {})
        entry = entries.get(species_id)
        if entry is None:
            entry = _EntryState(
                species_id=species_id,
                tier=initial_tier,
                kills=0,
                captures=0,
                first_seen_at=now,
            )
            entries[species_id] = entry
        return entry

    def _entries_for_update(
        self, account_id: str, species_id: str, now: str,
        season: str | None, initial_tier: int
    ) -> tuple[_EntryState, _EntryState | None]:
        permanent = self._entry_in(
            self._account_map(None, create=True),
            account_id,
            species_id,
            now,
            initial_tier,
        )
        seasonal = None
        if season is not None:
            seasonal = self._entry_in(
                self._account_map(season, create=True),
                account_id,
                species_id,
                now,
                initial_tier,
            )
        return permanent, seasonal

    @classmethod
    def _participant(cls, value: object) -> Participant:
        if isinstance(value, Participant):
            participant = value
        elif isinstance(value, Mapping):
            fields = ("account_id", "character_id", "engage_at", "damage")
            if not all(field in value for field in fields):
                raise CodexError("PARTICIPANT_INVALID", value)
            participant = Participant(
                account_id=value["account_id"],
                character_id=value["character_id"],
                engage_at=value["engage_at"],
                damage=value["damage"],
            )
        elif isinstance(value, (tuple, list)) and len(value) == 4:
            participant = Participant(*value)
        else:
            raise CodexError("PARTICIPANT_INVALID", value)
        cls._validate_participant(participant)
        return participant

    @classmethod
    def _participants(cls, team: object) -> list[Participant]:
        if team is None:
            return []
        if isinstance(team, (Participant, Mapping)):
            return [cls._participant(team)]
        try:
            values = list(team)
        except TypeError:
            raise CodexError("PARTICIPANT_INVALID", team) from None
        return [cls._participant(value) for value in values]

    @staticmethod
    def _validate_participant(participant: Participant) -> None:
        if (
            not isinstance(participant.account_id, str)
            or not participant.account_id
            or not isinstance(participant.character_id, str)
            or not participant.character_id
            or not isinstance(participant.engage_at, str)
            or not participant.engage_at
            or not isinstance(participant.damage, int)
            or isinstance(participant.damage, bool)
            or participant.damage < 0
        ):
            raise CodexError("PARTICIPANT_INVALID", participant)

    @staticmethod
    def _participant_order(participant: Participant) -> tuple[str, str]:
        return (participant.engage_at, participant.character_id)

    @staticmethod
    def _dedupe_participants(
        participants: list[Participant],
    ) -> list[Participant]:
        result: list[Participant] = []
        seen: set[tuple[str, str]] = set()
        for participant in participants:
            key = (participant.account_id, participant.character_id)
            if key not in seen:
                seen.add(key)
                result.append(participant)
        return result

    def register_species(self, *, species_id: str, region: str,
                         capturable: bool = True) -> SpeciesDef:
        with self._lock:
            if (
                not isinstance(species_id, str)
                or not _SPECIES_ID.fullmatch(species_id)
            ):
                raise CodexError("SPECIES_INVALID", species_id)
            if not isinstance(region, str) or region not in self.region_targets:
                raise CodexError("SPECIES_INVALID", region)
            if not isinstance(capturable, bool):
                raise CodexError("SPECIES_INVALID", capturable)
            if species_id in self._species:
                raise CodexError("SPECIES_DUPLICATE", species_id)
            if len(self._species) >= self.max_species:
                raise CodexError("SPECIES_LIMIT", self.max_species)

            definition = SpeciesDef(
                species_id=species_id,
                region=region,
                capturable=capturable,
            )
            self._species[species_id] = definition
            self._stats["species_registered"] += 1
            return definition

    def sighting(self, *, account_id: str, character_id: str, species_id: str,
                 now: str, season: str | None = None) -> CodexEntry:
        with self._lock:
            self._require_text(account_id, "ACCOUNT_INVALID")
            self._require_text(character_id, "CHARACTER_INVALID")
            self._require_text(now, "TIME_INVALID")
            self._species_def(species_id)
            season = self._normalize_season(season)

            permanent, seasonal = self._entries_for_update(
                account_id, species_id, now, season, initial_tier=1
            )
            permanent.tier = max(permanent.tier, 1)
            if seasonal is not None:
                seasonal.tier = max(seasonal.tier, 1)
            self._stats["sightings"] += 1
            return (seasonal if seasonal is not None else permanent).freeze()

    def kill(self, *, account_id: str, character_id: str, species_id: str,
             engage_at: str, damage: int, team=(), now: str,
             season: str | None = None) -> KillResult:
        with self._lock:
            self._require_text(account_id, "ACCOUNT_INVALID")
            self._require_text(character_id, "CHARACTER_INVALID")
            self._require_text(now, "TIME_INVALID")
            self._species_def(species_id)
            season = self._normalize_season(season)

            main = Participant(
                account_id=account_id,
                character_id=character_id,
                engage_at=engage_at,
                damage=damage,
            )
            self._validate_participant(main)
            participants = self._dedupe_participants(
                [main, *self._participants(team)]
            )

            awarded = species_id not in self._first_kills
            if awarded:
                winner = self.resolve_first_kill(participants)
                self._first_kills[species_id] = winner
                self._stats["first_kills_awarded"] += 1
            holder = self._first_kills[species_id]
            first_kill = awarded and holder == character_id

            credited_accounts: set[str] = set()
            credit_recipients = [main]
            credit_recipients.extend(
                participant
                for participant in participants
                if participant.character_id == holder
            )
            for participant in credit_recipients:
                if participant.account_id in credited_accounts:
                    continue
                credited_accounts.add(participant.account_id)
                permanent, seasonal = self._entries_for_update(
                    participant.account_id,
                    species_id,
                    now,
                    season,
                    initial_tier=2,
                )
                permanent.tier = max(permanent.tier, 2)
                permanent.kills += 1
                if seasonal is not None:
                    seasonal.tier = max(seasonal.tier, 2)
                    seasonal.kills += 1
                self._stats["kills_recorded"] += 1

            result = self._entry_state(account_id, species_id, season)
            return KillResult(
                entry=result.freeze(),
                first_kill=first_kill,
                first_kill_holder=holder,
                participants=tuple(
                    participant.character_id
                    for participant in sorted(
                        participants,
                        key=lambda item: (item.character_id, item.account_id),
                    )
                ),
            )

    def capture(self, *, account_id: str, character_id: str, species_id: str,
                now: str, season: str | None = None) -> CodexEntry:
        with self._lock:
            self._require_text(account_id, "ACCOUNT_INVALID")
            self._require_text(character_id, "CHARACTER_INVALID")
            self._require_text(now, "TIME_INVALID")
            definition = self._species_def(species_id)
            if not definition.capturable:
                raise CodexError("SPECIES_NOT_CAPTURABLE", species_id)
            season = self._normalize_season(season)

            permanent, seasonal = self._entries_for_update(
                account_id, species_id, now, season, initial_tier=3
            )
            permanent.tier = max(permanent.tier, 3)
            permanent.captures += 1
            if seasonal is not None:
                seasonal.tier = max(seasonal.tier, 3)
                seasonal.captures += 1
            self._stats["captures"] += 1
            return (seasonal if seasonal is not None else permanent).freeze()

    def entry(self, account_id: str, species_id: str,
              season: str | None = None) -> CodexEntry | None:
        with self._lock:
            self._require_text(account_id, "ACCOUNT_INVALID")
            if not isinstance(species_id, str) or not species_id:
                raise CodexError("SPECIES_INVALID", species_id)
            season = self._normalize_season(season)
            entry = self._entry_state(account_id, species_id, season)
            return None if entry is None else entry.freeze()

    def codex(self, account_id: str,
              season: str | None = None) -> tuple[CodexEntry, ...]:
        with self._lock:
            self._require_text(account_id, "ACCOUNT_INVALID")
            season = self._normalize_season(season)
            entries = self._account_map(season, create=False).get(account_id, {})
            return tuple(
                entries[species_id].freeze()
                for species_id in sorted(entries)
            )

    def region_progress(self, account_id: str, region: str) -> RegionProgress:
        with self._lock:
            self._require_text(account_id, "ACCOUNT_INVALID")
            if not isinstance(region, str) or region not in self.region_targets:
                raise CodexError("REGION_UNKNOWN", region)

            qualified = 0
            for species_id, entry in self._permanent.get(account_id, {}).items():
                definition = self._species.get(species_id)
                if (
                    definition is not None
                    and definition.region == region
                    and entry.tier >= 2
                ):
                    qualified += 1
            return RegionProgress(
                region=region,
                qualified=qualified,
                required=self.region_targets[region],
            )

    def claim_region(self, *, account_id: str, region: str,
                     now: str) -> RegionReward:
        with self._lock:
            self._require_text(account_id, "ACCOUNT_INVALID")
            self._require_text(now, "TIME_INVALID")
            if not isinstance(region, str) or region not in self.region_targets:
                raise CodexError("REGION_UNKNOWN", region)

            account_rewards = self._rewards.get(account_id, {})
            if region in account_rewards:
                raise CodexError("REGION_ALREADY_CLAIMED", region)

            progress = self.region_progress(account_id, region)
            if progress.qualified < progress.required:
                raise CodexError(
                    "REGION_INCOMPLETE",
                    {
                        "region": region,
                        "qualified": progress.qualified,
                        "required": progress.required,
                    },
                )

            reward = RegionReward(
                region=region,
                amount=_REWARD_AMOUNT,
                claimed_at=now,
            )
            self._rewards.setdefault(account_id, {})[region] = reward
            self._stats["regions_claimed"] += 1
            return reward

    def first_kill_holder(self, species_id: str) -> str | None:
        with self._lock:
            if not isinstance(species_id, str) or not species_id:
                raise CodexError("SPECIES_INVALID", species_id)
            return self._first_kills.get(species_id)

    def resolve_first_kill(self, participants) -> str | None:
        if participants is None:
            raise CodexError("PARTICIPANT_INVALID", participants)
        normalized = self._participants(participants)
        if not normalized:
            return None
        winner = min(normalized, key=self._participant_order)
        return winner.character_id

    @staticmethod
    def _snapshot_invalid(detail: object = None) -> None:
        raise CodexError("CODEX_SNAPSHOT_INVALID", detail)

    @classmethod
    def _snapshot_dict(
        cls, value: object, keys: set[str] | None = None,
        detail: object = None
    ) -> dict:
        if not isinstance(value, dict):
            cls._snapshot_invalid(detail if detail is not None else value)
        if keys is not None and set(value) != keys:
            cls._snapshot_invalid(detail if detail is not None else value)
        return value

    @classmethod
    def _snapshot_count(
        cls, value: object, detail: object = None
    ) -> int:
        if (
            not isinstance(value, int)
            or isinstance(value, bool)
            or value < 0
        ):
            cls._snapshot_invalid(detail if detail is not None else value)
        return value

    @classmethod
    def _parse_entry_snapshot(
        cls, value: object, species: dict[str, SpeciesDef]
    ) -> _EntryState:
        entry = cls._snapshot_dict(
            value,
            {
                "species_id",
                "tier",
                "kills",
                "captures",
                "first_seen_at",
            },
            value,
        )
        species_id = entry["species_id"]
        if not isinstance(species_id, str) or species_id not in species:
            cls._snapshot_invalid(value)
        tier = cls._snapshot_count(entry["tier"], value)
        kills = cls._snapshot_count(entry["kills"], value)
        captures = cls._snapshot_count(entry["captures"], value)
        first_seen_at = entry["first_seen_at"]
        if not isinstance(first_seen_at, str) or not first_seen_at:
            cls._snapshot_invalid(value)
        if tier < 1 or tier > 3 or kills > 0 and tier < 2:
            cls._snapshot_invalid(value)
        if captures > 0 and tier < 3:
            cls._snapshot_invalid(value)
        return _EntryState(
            species_id=species_id,
            tier=tier,
            kills=kills,
            captures=captures,
            first_seen_at=first_seen_at,
        )

    @classmethod
    def _parse_account_entries(
        cls, value: object, species: dict[str, SpeciesDef]
    ) -> dict[str, dict[str, _EntryState]]:
        accounts = cls._snapshot_dict(value, detail=value)
        parsed: dict[str, dict[str, _EntryState]] = {}
        for account_id, raw_entries in accounts.items():
            if not isinstance(account_id, str) or not account_id:
                cls._snapshot_invalid(account_id)
            entries = cls._snapshot_dict(raw_entries, detail=raw_entries)
            parsed_entries: dict[str, _EntryState] = {}
            for species_id, raw_entry in entries.items():
                if not isinstance(species_id, str) or not species_id:
                    cls._snapshot_invalid(species_id)
                entry = cls._parse_entry_snapshot(raw_entry, species)
                if entry.species_id != species_id:
                    cls._snapshot_invalid(raw_entry)
                parsed_entries[species_id] = entry
            parsed[account_id] = parsed_entries
        return parsed

    def _parse_snapshot(self, value: object) -> tuple:
        state = self._snapshot_dict(value, _SNAPSHOT_KEYS, value)
        if (
            not isinstance(state["version"], int)
            or isinstance(state["version"], bool)
            or state["version"] != _SNAPSHOT_VERSION
        ):
            self._snapshot_invalid(state["version"])

        raw_species = self._snapshot_dict(
            state["species"], detail=state["species"]
        )
        species: dict[str, SpeciesDef] = {}
        for species_id, raw_definition in raw_species.items():
            if (
                not isinstance(species_id, str)
                or not _SPECIES_ID.fullmatch(species_id)
            ):
                self._snapshot_invalid(species_id)
            definition = self._snapshot_dict(
                raw_definition,
                {"species_id", "region", "capturable"},
                raw_definition,
            )
            if definition["species_id"] != species_id:
                self._snapshot_invalid(raw_definition)
            region = definition["region"]
            if not isinstance(region, str) or not region:
                self._snapshot_invalid(raw_definition)
            capturable = definition["capturable"]
            if not isinstance(capturable, bool):
                self._snapshot_invalid(raw_definition)
            species[species_id] = SpeciesDef(
                species_id=species_id,
                region=region,
                capturable=capturable,
            )
        if len(species) > self.max_species:
            self._snapshot_invalid(state["species"])

        raw_codex = self._snapshot_dict(
            state["codex"], {"permanent", "seasonal"}, state["codex"]
        )
        permanent = self._parse_account_entries(raw_codex["permanent"], species)
        raw_seasonal = self._snapshot_dict(
            raw_codex["seasonal"], detail=raw_codex["seasonal"]
        )
        seasonal: dict[str, dict[str, dict[str, _EntryState]]] = {}
        for season, raw_accounts in raw_seasonal.items():
            if not isinstance(season, str) or not season:
                self._snapshot_invalid(season)
            seasonal[season] = self._parse_account_entries(
                raw_accounts, species
            )

        raw_first_kills = self._snapshot_dict(
            state["first_kills"], detail=state["first_kills"]
        )
        first_kills: dict[str, str] = {}
        for species_id, character_id in raw_first_kills.items():
            if species_id not in species:
                self._snapshot_invalid(species_id)
            if not isinstance(character_id, str) or not character_id:
                self._snapshot_invalid(character_id)
            first_kills[species_id] = character_id

        raw_rewards = self._snapshot_dict(
            state["rewards"], detail=state["rewards"]
        )
        rewards: dict[str, dict[str, RegionReward]] = {}
        for account_id, raw_account_rewards in raw_rewards.items():
            if not isinstance(account_id, str) or not account_id:
                self._snapshot_invalid(account_id)
            account_rewards = self._snapshot_dict(
                raw_account_rewards, detail=raw_account_rewards
            )
            parsed_rewards: dict[str, RegionReward] = {}
            for region, raw_reward in account_rewards.items():
                if not isinstance(region, str) or not region:
                    self._snapshot_invalid(region)
                reward = self._snapshot_dict(
                    raw_reward,
                    {"region", "amount", "claimed_at"},
                    raw_reward,
                )
                if reward["region"] != region:
                    self._snapshot_invalid(raw_reward)
                amount = self._snapshot_count(
                    reward["amount"], raw_reward
                )
                claimed_at = reward["claimed_at"]
                if not isinstance(claimed_at, str) or not claimed_at:
                    self._snapshot_invalid(raw_reward)
                parsed_rewards[region] = RegionReward(
                    region=region,
                    amount=amount,
                    claimed_at=claimed_at,
                )
            rewards[account_id] = parsed_rewards

        raw_stats = self._snapshot_dict(
            state["stats"], set(_STATS_KEYS), state["stats"]
        )
        stats = {
            key: self._snapshot_count(raw_stats[key], raw_stats)
            for key in _STATS_KEYS
        }
        if (
            stats["species_registered"] != len(species)
            or stats["first_kills_awarded"] != len(first_kills)
            or stats["regions_claimed"]
            != sum(len(account_rewards) for account_rewards in rewards.values())
            or stats["kills_recorded"]
            != sum(
                entry.kills
                for entries in permanent.values()
                for entry in entries.values()
            )
            or stats["captures"]
            != sum(
                entry.captures
                for entries in permanent.values()
                for entry in entries.values()
            )
        ):
            self._snapshot_invalid(state["stats"])

        return species, permanent, seasonal, first_kills, rewards, stats

    def snapshot(self) -> dict:
        with self._lock:
            species = {
                species_id: {
                    "species_id": definition.species_id,
                    "region": definition.region,
                    "capturable": definition.capturable,
                }
                for species_id, definition in sorted(self._species.items())
            }

            def export_entries(
                accounts: dict[str, dict[str, _EntryState]]
            ) -> dict:
                return {
                    account_id: {
                        species_id: {
                            "species_id": entry.species_id,
                            "tier": entry.tier,
                            "kills": entry.kills,
                            "captures": entry.captures,
                            "first_seen_at": entry.first_seen_at,
                        }
                        for species_id, entry in sorted(entries.items())
                    }
                    for account_id, entries in sorted(accounts.items())
                }

            state = {
                "version": _SNAPSHOT_VERSION,
                "species": species,
                "codex": {
                    "permanent": export_entries(self._permanent),
                    "seasonal": {
                        season: export_entries(accounts)
                        for season, accounts in sorted(self._seasonal.items())
                    },
                },
                "first_kills": dict(sorted(self._first_kills.items())),
                "rewards": {
                    account_id: {
                        region: {
                            "region": reward.region,
                            "amount": reward.amount,
                            "claimed_at": reward.claimed_at,
                        }
                        for region, reward in sorted(rewards.items())
                    }
                    for account_id, rewards in sorted(self._rewards.items())
                },
                "stats": {key: self._stats[key] for key in _STATS_KEYS},
            }
            return copy.deepcopy(state)

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                (
                    species,
                    permanent,
                    seasonal,
                    first_kills,
                    rewards,
                    stats,
                ) = self._parse_snapshot(state)
            except CodexError as exc:
                if exc.code == "CODEX_SNAPSHOT_INVALID":
                    raise
                raise CodexError(
                    "CODEX_SNAPSHOT_INVALID", exc.detail
                ) from None
            except Exception as exc:
                raise CodexError(
                    "CODEX_SNAPSHOT_INVALID", repr(exc)
                ) from None

            self._species = species
            self._permanent = permanent
            self._seasonal = seasonal
            self._first_kills = first_kills
            self._rewards = rewards
            self._stats = stats

    def stats(self) -> dict:
        with self._lock:
            return {key: self._stats[key] for key in _STATS_KEYS}
