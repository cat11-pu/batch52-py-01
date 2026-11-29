"""Marriage bond ledger: proposals, consent windows, cooling-off and asset splits."""

from __future__ import annotations

import calendar
import copy
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timedelta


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


_STATS_KEYS = (
    "registered",
    "proposals",
    "accepted",
    "expired",
    "dissolved",
    "revoked",
    "finalized",
    "gifts",
)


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
        self._characters: dict[str, Character] = {}
        self._proposals: dict[str, Proposal] = {}
        self._bonds: dict[str, Bond] = {}
        self._assets: dict[str, dict[str, int]] = {}
        self._cooldowns: dict[str, str] = {}
        self._anniversary_paid: dict[str, int] = {}
        self._next_pair_number = 1
        self._stats = {key: 0 for key in _STATS_KEYS}

    @staticmethod
    def _require_identifier(value: object, field: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise MarriageError("MARRIAGE_INVALID", field)
        return value

    @staticmethod
    def _require_positive_integer(value: object, field: str) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise MarriageError("MARRIAGE_INVALID", field)
        return value

    @staticmethod
    def _parse_time(value: object, field: str = "time") -> datetime:
        if not isinstance(value, str):
            raise MarriageError("MARRIAGE_INVALID", field)
        try:
            parsed = datetime.fromisoformat(value)
        except (TypeError, ValueError) as exc:
            raise MarriageError("MARRIAGE_INVALID", field) from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise MarriageError("MARRIAGE_INVALID", field)
        return parsed

    @staticmethod
    def _format_time(value: datetime) -> str:
        return value.isoformat()

    def _add_seconds(self, value: str, seconds: int) -> str:
        return self._format_time(
            self._parse_time(value) + timedelta(seconds=seconds)
        )

    def _character(self, name: str) -> Character:
        try:
            return self._characters[name]
        except KeyError as exc:
            raise MarriageError("MARRIAGE_UNKNOWN", name) from exc

    def _bond(self, pair_id: str) -> Bond:
        try:
            return self._bonds[pair_id]
        except KeyError as exc:
            raise MarriageError("MARRIAGE_UNKNOWN", pair_id) from exc

    def _active_bond_for(self, character: str) -> Bond | None:
        for bond in self._bonds.values():
            if bond.status in {"married", "cooling"} and character in (
                bond.partner_a,
                bond.partner_b,
            ):
                return bond
        return None

    def _in_cooldown(self, character: str, now: datetime) -> bool:
        until = self._cooldowns.get(character)
        if until is None:
            return False
        return now < self._parse_time(until, "cooldowns")

    def _next_pair_id(self) -> str:
        while True:
            pair_id = f"pair-{self._next_pair_number}"
            self._next_pair_number += 1
            if pair_id not in self._bonds:
                return pair_id

    def register_character(self, character: str, now: str) -> Character:
        with self._lock:
            name = self._require_identifier(character, "character")
            self._parse_time(now, "now")
            if name in self._characters:
                raise MarriageError("MARRIAGE_DUPLICATE", name)
            record = Character(
                name=name,
                online=False,
                rings=0,
                registered_at=now,
            )
            self._characters[name] = record
            self._stats["registered"] += 1
            return record

    def set_online(self, character: str, online: bool, now: str) -> Character:
        with self._lock:
            self._parse_time(now, "now")
            record = self._character(character)
            record = replace(record, online=bool(online))
            self._characters[character] = record
            return record

    def grant_ring(self, character: str, count: int = 1) -> int:
        with self._lock:
            amount = self._require_positive_integer(count, "count")
            record = self._character(character)
            record = replace(record, rings=record.rings + amount)
            self._characters[character] = record
            return record.rings

    def rings(self, character: str) -> int:
        with self._lock:
            return self._character(character).rings

    def propose(self, *, proposal_id: str, proposer: str, target: str,
                now: str) -> Proposal:
        with self._lock:
            proposal_id = self._require_identifier(proposal_id, "proposal_id")
            if proposal_id in self._proposals:
                raise MarriageError("MARRIAGE_DUPLICATE", proposal_id)

            proposer = self._require_identifier(proposer, "proposer")
            target = self._require_identifier(target, "target")
            if proposer == target:
                raise MarriageError("MARRIAGE_INVALID", "self proposal")

            proposer_record = self._character(proposer)
            self._character(target)
            now_dt = self._parse_time(now, "now")
            if not proposer_record.online:
                raise MarriageError("MARRIAGE_OFFLINE", proposer)
            if (self._active_bond_for(proposer) is not None
                    or self._active_bond_for(target) is not None):
                raise MarriageError("MARRIAGE_ALREADY_MARRIED")
            if (self._in_cooldown(proposer, now_dt)
                    or self._in_cooldown(target, now_dt)):
                raise MarriageError("MARRIAGE_COOLDOWN")

            proposal = Proposal(
                proposal_id=proposal_id,
                proposer=proposer,
                target=target,
                status="pending",
                created_at=now,
                expires_at=self._format_time(
                    now_dt + timedelta(seconds=self.proposal_window_seconds)
                ),
            )
            self._proposals[proposal_id] = proposal
            self._stats["proposals"] += 1
            return proposal

    def accept_proposal(self, *, proposal_id: str, accepter: str,
                        now: str) -> Bond:
        with self._lock:
            try:
                proposal = self._proposals[proposal_id]
            except KeyError as exc:
                raise MarriageError("MARRIAGE_UNKNOWN", proposal_id) from exc

            if accepter != proposal.target:
                raise MarriageError("MARRIAGE_NOT_TARGET", accepter)
            if proposal.status != "pending":
                raise MarriageError("MARRIAGE_PROPOSAL_CLOSED", proposal.status)

            now_dt = self._parse_time(now, "now")
            if now_dt >= self._parse_time(proposal.expires_at, "expires_at"):
                self._proposals[proposal_id] = replace(
                    proposal, status="expired"
                )
                self._stats["expired"] += 1
                raise MarriageError(
                    "MARRIAGE_PROPOSAL_EXPIRED", proposal_id
                )

            target = self._character(proposal.target)
            if not target.online:
                raise MarriageError("MARRIAGE_TARGET_OFFLINE", proposal.target)

            proposer = self._character(proposal.proposer)
            if not proposer.online:
                raise MarriageError(
                    "MARRIAGE_PROPOSER_OFFLINE", proposal.proposer
                )
            if (self._active_bond_for(proposal.proposer) is not None
                    or self._active_bond_for(proposal.target) is not None):
                raise MarriageError("MARRIAGE_ALREADY_MARRIED")
            if (self._in_cooldown(proposal.proposer, now_dt)
                    or self._in_cooldown(proposal.target, now_dt)):
                raise MarriageError("MARRIAGE_COOLDOWN")
            if proposer.rings < 1:
                raise MarriageError("MARRIAGE_NO_RING", proposal.proposer)
            if self._active_pair_count() >= self.max_pairs:
                raise MarriageError("MARRIAGE_INVALID", "pair limit")

            pair_id = self._next_pair_id()
            bond = Bond(
                pair_id=pair_id,
                partner_a=proposal.proposer,
                partner_b=proposal.target,
                status="married",
                married_at=now,
                cooling_ends_at=None,
                dissolve_requester=None,
            )
            self._characters[proposer.name] = replace(
                proposer, rings=proposer.rings - 1
            )
            self._proposals[proposal_id] = replace(
                proposal, status="accepted"
            )
            self._bonds[pair_id] = bond
            self._assets[pair_id] = {}
            self._stats["accepted"] += 1
            return bond

    def _active_pair_count(self) -> int:
        return sum(
            1 for bond in self._bonds.values()
            if bond.status in {"married", "cooling"}
        )

    def proposal(self, proposal_id: str) -> Proposal:
        with self._lock:
            try:
                return self._proposals[proposal_id]
            except KeyError as exc:
                raise MarriageError("MARRIAGE_UNKNOWN", proposal_id) from exc

    def bond(self, pair_id: str) -> Bond:
        with self._lock:
            return self._bond(pair_id)

    def bond_of(self, character: str) -> Bond | None:
        with self._lock:
            return self._active_bond_for(character)

    def add_shared_asset(self, *, pair_id: str, asset: str, amount: int) -> int:
        with self._lock:
            bond = self._bond(pair_id)
            asset = self._require_identifier(asset, "asset")
            amount = self._require_positive_integer(amount, "amount")
            if bond.status != "married":
                raise MarriageError("MARRIAGE_NOT_MARRIED", bond.status)

            pair_assets = self._assets.setdefault(pair_id, {})
            if asset not in pair_assets and len(pair_assets) >= self.max_assets:
                raise MarriageError("MARRIAGE_INVALID", "asset limit")
            pair_assets[asset] = pair_assets.get(asset, 0) + amount
            return pair_assets[asset]

    def assets(self, pair_id: str) -> tuple[tuple[str, int], ...]:
        with self._lock:
            self._bond(pair_id)
            return tuple(sorted(self._assets.get(pair_id, {}).items()))

    def home_access(self, pair_id: str) -> tuple[str, ...]:
        with self._lock:
            bond = self._bond(pair_id)
            if bond.status != "married":
                return ()
            return (bond.partner_a, bond.partner_b)

    @staticmethod
    def _anniversary_date(year: int, month: int, day: int):
        last_day = calendar.monthrange(year, month)[1]
        return datetime(year, month, min(day, last_day)).date()

    def anniversary(self, *, pair_id: str, now: str) -> int:
        with self._lock:
            bond = self._bond(pair_id)
            if bond.status != "married":
                raise MarriageError("MARRIAGE_NOT_MARRIED", bond.status)

            now_dt = self._parse_time(now, "now")
            married_dt = self._parse_time(bond.married_at, "married_at")
            first_year = married_dt.year + 1
            eligible_year = now_dt.year
            anniversary_today = self._anniversary_date(
                eligible_year, married_dt.month, married_dt.day
            )
            if now_dt.date() < anniversary_today:
                eligible_year -= 1
            if eligible_year < first_year:
                return 0

            last_paid = self._anniversary_paid.get(pair_id)
            if last_paid is not None and eligible_year <= last_paid:
                return 0

            self._anniversary_paid[pair_id] = eligible_year
            self._stats["gifts"] += 1
            return self.anniversary_gift

    def dissolve(self, *, pair_id: str, requested_by: str, now: str) -> Bond:
        with self._lock:
            bond = self._bond(pair_id)
            if bond.status == "cooling":
                raise MarriageError("MARRIAGE_ALREADY_COOLING", pair_id)
            if bond.status != "married":
                raise MarriageError("MARRIAGE_NOT_MARRIED", bond.status)
            if requested_by not in (bond.partner_a, bond.partner_b):
                raise MarriageError("MARRIAGE_INVALID", requested_by)

            updated = replace(
                bond,
                status="cooling",
                cooling_ends_at=self._add_seconds(now, self.cooling_seconds),
                dissolve_requester=requested_by,
            )
            self._bonds[pair_id] = updated
            self._stats["dissolved"] += 1
            return updated

    def revoke_dissolution(self, *, pair_id: str, now: str) -> Bond:
        with self._lock:
            bond = self._bond(pair_id)
            if bond.status != "cooling":
                raise MarriageError("MARRIAGE_NOT_COOLING", bond.status)

            now_dt = self._parse_time(now, "now")
            cooling_ends_at = self._parse_time(
                bond.cooling_ends_at, "cooling_ends_at"
            )
            if now_dt >= cooling_ends_at:
                raise MarriageError("MARRIAGE_TOO_LATE", pair_id)

            updated = replace(
                bond,
                status="married",
                cooling_ends_at=None,
                dissolve_requester=None,
            )
            self._bonds[pair_id] = updated
            self._stats["revoked"] += 1
            return updated

    def finalize_dissolution(self, *, pair_id: str, now: str) -> SplitResult:
        with self._lock:
            bond = self._bond(pair_id)
            if bond.status != "cooling":
                raise MarriageError("MARRIAGE_NOT_COOLING", bond.status)

            now_dt = self._parse_time(now, "now")
            cooling_ends_at = self._parse_time(
                bond.cooling_ends_at, "cooling_ends_at"
            )
            if now_dt < cooling_ends_at:
                raise MarriageError("MARRIAGE_COOLING", pair_id)

            requester = bond.dissolve_requester
            if requester not in (bond.partner_a, bond.partner_b):
                raise MarriageError("MARRIAGE_SNAPSHOT_INVALID", "requester")
            other = (
                bond.partner_b if requester == bond.partner_a
                else bond.partner_a
            )
            shares = {bond.partner_a: 0, bond.partner_b: 0}
            for _, amount in self._assets.get(pair_id, {}).items():
                if amount <= 0:
                    continue
                half, remainder = divmod(amount, 2)
                shares[requester] += half + remainder
                shares[other] += half

            self._bonds[pair_id] = replace(
                bond,
                status="dissolved",
                cooling_ends_at=None,
                dissolve_requester=None,
            )
            cooldown_ends_at = self._format_time(
                now_dt + timedelta(seconds=self.cooldown_seconds)
            )
            self._cooldowns[bond.partner_a] = cooldown_ends_at
            self._cooldowns[bond.partner_b] = cooldown_ends_at
            self._stats["finalized"] += 1
            return SplitResult(
                pair_id=pair_id,
                status="dissolved",
                shares=tuple(sorted(shares.items())),
            )

    def snapshot(self) -> dict:
        with self._lock:
            state = {
                "version": 1,
                "characters": {
                    name: {
                        "name": record.name,
                        "online": record.online,
                        "rings": record.rings,
                        "registered_at": record.registered_at,
                    }
                    for name, record in self._characters.items()
                },
                "proposals": {
                    proposal_id: {
                        "proposal_id": proposal.proposal_id,
                        "proposer": proposal.proposer,
                        "target": proposal.target,
                        "status": proposal.status,
                        "created_at": proposal.created_at,
                        "expires_at": proposal.expires_at,
                    }
                    for proposal_id, proposal in self._proposals.items()
                },
                "bonds": {
                    pair_id: {
                        "pair_id": bond.pair_id,
                        "partner_a": bond.partner_a,
                        "partner_b": bond.partner_b,
                        "status": bond.status,
                        "married_at": bond.married_at,
                        "cooling_ends_at": bond.cooling_ends_at,
                        "dissolve_requester": bond.dissolve_requester,
                        "last_gift_year": self._anniversary_paid.get(pair_id),
                    }
                    for pair_id, bond in self._bonds.items()
                },
                "assets": {
                    pair_id: dict(pair_assets)
                    for pair_id, pair_assets in self._assets.items()
                },
                "cooldowns": dict(self._cooldowns),
                "stats": dict(self._stats),
            }
            return copy.deepcopy(state)

    @staticmethod
    def _snapshot_invalid(detail: object) -> None:
        raise MarriageError("MARRIAGE_SNAPSHOT_INVALID", detail)

    def _parse_snapshot(self, state: object) -> tuple[
        dict[str, Character],
        dict[str, Proposal],
        dict[str, Bond],
        dict[str, dict[str, int]],
        dict[str, str],
        dict[str, int],
        dict[str, int],
    ]:
        if not isinstance(state, dict):
            self._snapshot_invalid("state")
        if state.get("version") != 1 or isinstance(state.get("version"), bool):
            self._snapshot_invalid("version")

        required = {
            "version", "characters", "proposals", "bonds",
            "assets", "cooldowns", "stats",
        }
        if not required.issubset(state):
            self._snapshot_invalid("fields")

        raw_characters = state["characters"]
        if not isinstance(raw_characters, dict):
            self._snapshot_invalid("characters")
        characters: dict[str, Character] = {}
        for name, raw in raw_characters.items():
            if not isinstance(name, str) or not isinstance(raw, dict):
                self._snapshot_invalid("character")
            try:
                record = Character(
                    name=raw["name"],
                    online=raw["online"],
                    rings=raw["rings"],
                    registered_at=raw["registered_at"],
                )
            except (KeyError, TypeError) as exc:
                raise MarriageError(
                    "MARRIAGE_SNAPSHOT_INVALID", "character"
                ) from exc
            if record.name != name or not isinstance(record.online, bool):
                self._snapshot_invalid("character")
            if (isinstance(record.rings, bool)
                    or not isinstance(record.rings, int)
                    or record.rings < 0):
                self._snapshot_invalid("character rings")
            try:
                self._parse_time(record.registered_at, "registered_at")
            except MarriageError as exc:
                raise MarriageError(
                    "MARRIAGE_SNAPSHOT_INVALID", exc.code
                ) from exc
            characters[name] = record

        raw_proposals = state["proposals"]
        if not isinstance(raw_proposals, dict):
            self._snapshot_invalid("proposals")
        proposals: dict[str, Proposal] = {}
        for proposal_id, raw in raw_proposals.items():
            if not isinstance(proposal_id, str) or not isinstance(raw, dict):
                self._snapshot_invalid("proposal")
            try:
                proposal = Proposal(
                    proposal_id=raw["proposal_id"],
                    proposer=raw["proposer"],
                    target=raw["target"],
                    status=raw["status"],
                    created_at=raw["created_at"],
                    expires_at=raw["expires_at"],
                )
            except (KeyError, TypeError) as exc:
                raise MarriageError(
                    "MARRIAGE_SNAPSHOT_INVALID", "proposal"
                ) from exc
            if proposal.proposal_id != proposal_id:
                self._snapshot_invalid("proposal id")
            if proposal.status not in {"pending", "accepted", "expired"}:
                self._snapshot_invalid("proposal status")
            try:
                self._parse_time(proposal.created_at, "created_at")
                self._parse_time(proposal.expires_at, "expires_at")
            except MarriageError as exc:
                raise MarriageError(
                    "MARRIAGE_SNAPSHOT_INVALID", exc.code
                ) from exc
            proposals[proposal_id] = proposal

        raw_bonds = state["bonds"]
        if not isinstance(raw_bonds, dict):
            self._snapshot_invalid("bonds")
        bonds: dict[str, Bond] = {}
        anniversary_paid: dict[str, int] = {}
        for pair_id, raw in raw_bonds.items():
            if not isinstance(pair_id, str) or not isinstance(raw, dict):
                self._snapshot_invalid("bond")
            try:
                bond = Bond(
                    pair_id=raw["pair_id"],
                    partner_a=raw["partner_a"],
                    partner_b=raw["partner_b"],
                    status=raw["status"],
                    married_at=raw["married_at"],
                    cooling_ends_at=raw["cooling_ends_at"],
                    dissolve_requester=raw["dissolve_requester"],
                )
            except (KeyError, TypeError) as exc:
                raise MarriageError(
                    "MARRIAGE_SNAPSHOT_INVALID", "bond"
                ) from exc
            if bond.pair_id != pair_id:
                self._snapshot_invalid("bond id")
            if bond.status not in {"married", "cooling", "dissolved"}:
                self._snapshot_invalid("bond status")
            try:
                self._parse_time(bond.married_at, "married_at")
                if bond.cooling_ends_at is not None:
                    self._parse_time(bond.cooling_ends_at, "cooling_ends_at")
            except MarriageError as exc:
                raise MarriageError(
                    "MARRIAGE_SNAPSHOT_INVALID", exc.code
                ) from exc
            if (bond.status in {"married", "dissolved"}
                    and (bond.cooling_ends_at is not None
                         or bond.dissolve_requester is not None)):
                self._snapshot_invalid("bond cooling fields")
            if bond.status == "cooling" and (
                bond.cooling_ends_at is None
                or bond.dissolve_requester not in (bond.partner_a, bond.partner_b)
            ):
                self._snapshot_invalid("bond cooling fields")
            last_gift_year = raw.get("last_gift_year")
            if last_gift_year is not None and (
                isinstance(last_gift_year, bool)
                or not isinstance(last_gift_year, int)
            ):
                self._snapshot_invalid("last gift year")
            if last_gift_year is not None:
                anniversary_paid[pair_id] = last_gift_year
            bonds[pair_id] = bond

        raw_assets = state["assets"]
        if not isinstance(raw_assets, dict):
            self._snapshot_invalid("assets")
        assets: dict[str, dict[str, int]] = {}
        for pair_id, raw_pair_assets in raw_assets.items():
            if not isinstance(pair_id, str) or not isinstance(raw_pair_assets, dict):
                self._snapshot_invalid("assets")
            pair_assets: dict[str, int] = {}
            for asset, amount in raw_pair_assets.items():
                if not isinstance(asset, str) or not asset.strip():
                    self._snapshot_invalid("asset")
                if (isinstance(amount, bool)
                        or not isinstance(amount, int)
                        or amount <= 0):
                    self._snapshot_invalid("asset amount")
                pair_assets[asset] = amount
            assets[pair_id] = pair_assets

        raw_cooldowns = state["cooldowns"]
        if not isinstance(raw_cooldowns, dict):
            self._snapshot_invalid("cooldowns")
        cooldowns: dict[str, str] = {}
        for character, until in raw_cooldowns.items():
            if not isinstance(character, str):
                self._snapshot_invalid("cooldowns")
            try:
                self._parse_time(until, "cooldowns")
            except MarriageError as exc:
                raise MarriageError(
                    "MARRIAGE_SNAPSHOT_INVALID", exc.code
                ) from exc
            cooldowns[character] = until

        raw_stats = state["stats"]
        if not isinstance(raw_stats, dict):
            self._snapshot_invalid("stats")
        stats: dict[str, int] = {}
        for key in _STATS_KEYS:
            value = raw_stats.get(key)
            if (isinstance(value, bool)
                    or not isinstance(value, int)
                    or value < 0):
                self._snapshot_invalid("stats")
            stats[key] = value

        return (
            characters,
            proposals,
            bonds,
            assets,
            cooldowns,
            stats,
            anniversary_paid,
        )

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                (
                    characters,
                    proposals,
                    bonds,
                    assets,
                    cooldowns,
                    stats,
                    anniversary_paid,
                ) = self._parse_snapshot(state)
            except MarriageError as exc:
                if exc.code == "MARRIAGE_SNAPSHOT_INVALID":
                    raise
                raise MarriageError(
                    "MARRIAGE_SNAPSHOT_INVALID", exc.code
                ) from exc
            except Exception as exc:
                raise MarriageError(
                    "MARRIAGE_SNAPSHOT_INVALID", type(exc).__name__
                ) from exc

            next_number = 1
            for pair_id in bonds:
                if pair_id.startswith("pair-"):
                    suffix = pair_id[5:]
                    if suffix.isdigit():
                        next_number = max(next_number, int(suffix) + 1)
            while f"pair-{next_number}" in bonds:
                next_number += 1

            self._characters = characters
            self._proposals = proposals
            self._bonds = bonds
            self._assets = assets
            self._cooldowns = cooldowns
            self._anniversary_paid = anniversary_paid
            self._stats = stats
            self._next_pair_number = next_number

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
