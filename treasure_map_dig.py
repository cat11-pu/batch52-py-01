"""Treasure map dig: fragment composition, seeded coordinates and daily dig limits."""

from __future__ import annotations

import copy
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timedelta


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
    STAT_KEYS = ("granted", "traded", "composed", "dug", "interrupted",
                 "contested")

    def __init__(self, *, server_seed: int = 90210, dig_seconds: int = 300,
                 daily_limit: int = 3, bind_cooldown_seconds: int = 3600,
                 max_maps: int = 32, shovels: int = 10) -> None:
        self.server_seed = server_seed
        self.dig_seconds = dig_seconds
        self.daily_limit = daily_limit
        self.bind_cooldown_seconds = bind_cooldown_seconds
        self.max_maps = max_maps
        self.shovels = shovels
        self._shovel_capacity = shovels
        self._lock = threading.RLock()
        self._fragments: dict[str, Fragment] = {}
        self._maps: dict[str, MapState] = {}
        self._coordinate_owners: dict[tuple[int, int], str] = {}
        self._sessions: dict[str, dict] = {}
        self._accounts: dict[str, str] = {}
        self._luck: dict[str, int] = {}
        self._daily: dict[str, dict[str, int]] = {}
        self._stats: dict[str, int] = {key: 0 for key in self.STAT_KEYS}
        self._shovels = shovels

    @staticmethod
    def _require_text(value: object, field: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise TreasureError("DIG_INVALID", field)
        return value

    @staticmethod
    def _require_tier(value: object) -> int:
        if (not isinstance(value, int) or isinstance(value, bool)
                or not 1 <= value <= 3):
            raise TreasureError("DIG_INVALID", "tier")
        return value

    @staticmethod
    def _require_luck(value: object) -> int:
        if (not isinstance(value, int) or isinstance(value, bool)
                or value < 0):
            raise TreasureError("DIG_INVALID", "luck")
        return value

    @staticmethod
    def _parse_time(value: object) -> datetime:
        if not isinstance(value, str):
            raise TreasureError("DIG_INVALID", "time")
        text = value.strip()
        if not text:
            raise TreasureError("DIG_INVALID", "time")
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except (TypeError, ValueError, OverflowError) as exc:
            raise TreasureError("DIG_INVALID", "time") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise TreasureError("DIG_INVALID", "time")
        return parsed

    @staticmethod
    def _format_time(value: datetime) -> str:
        return value.isoformat()

    @staticmethod
    def _day_key(value: datetime) -> str:
        return value.date().isoformat()

    def _coordinate(self, map_id: str) -> tuple[int, int]:
        checksum = sum(ord(character) for character in map_id)
        remainder = (self.server_seed * 31 + checksum * 7) % 25
        return remainder % 5, remainder // 5

    def grant_fragment(self, *, fragment_id: str, map_id: str, owner: str,
                       tier: int, now: str) -> Fragment:
        with self._lock:
            self._require_text(fragment_id, "fragment_id")
            self._require_text(map_id, "map_id")
            self._require_text(owner, "owner")
            self._require_tier(tier)
            self._parse_time(now)
            if fragment_id in self._fragments:
                raise TreasureError("DIG_DUPLICATE", fragment_id)
            fragment = Fragment(fragment_id=fragment_id, map_id=map_id,
                                owner=owner, tier=tier, bound_until=None)
            self._fragments[fragment_id] = fragment
            self._stats["granted"] += 1
            return fragment

    def trade_fragment(self, *, fragment_id: str, from_owner: str,
                       to_owner: str, now: str) -> Fragment:
        with self._lock:
            self._require_text(fragment_id, "fragment_id")
            self._require_text(from_owner, "from_owner")
            self._require_text(to_owner, "to_owner")
            now_dt = self._parse_time(now)
            fragment = self._fragments.get(fragment_id)
            if fragment is None:
                raise TreasureError("DIG_UNKNOWN", fragment_id)
            if fragment.owner != from_owner:
                raise TreasureError("DIG_INVALID", "from_owner")
            if fragment.bound_until is not None:
                if now_dt < self._parse_time(fragment.bound_until):
                    raise TreasureError("DIG_BOUND", fragment_id)
            bound_until = self._format_time(
                now_dt + timedelta(seconds=self.bind_cooldown_seconds)
            )
            moved = Fragment(fragment_id=fragment.fragment_id,
                             map_id=fragment.map_id, owner=to_owner,
                             tier=fragment.tier, bound_until=bound_until)
            self._fragments[fragment_id] = moved
            self._stats["traded"] += 1
            return moved

    def fragments_for(self, map_id: str, owner: str) -> tuple[str, ...]:
        with self._lock:
            fragment_ids = [
                fragment.fragment_id
                for fragment in self._fragments.values()
                if fragment.map_id == map_id and fragment.owner == owner
            ]
            return tuple(sorted(fragment_ids))

    def compose(self, map_id: str, owner: str, now: str) -> MapState:
        with self._lock:
            self._require_text(map_id, "map_id")
            self._require_text(owner, "owner")
            now_dt = self._parse_time(now)
            if map_id in self._maps:
                raise TreasureError("DIG_DUPLICATE", map_id)
            if len(self._maps) >= self.max_maps:
                raise TreasureError("DIG_MAP_LIMIT", self.max_maps)

            by_tier: dict[int, list[str]] = {1: [], 2: [], 3: []}
            for fragment in self._fragments.values():
                if fragment.map_id != map_id or fragment.owner != owner:
                    continue
                if fragment.bound_until is not None:
                    if self._parse_time(fragment.bound_until) > now_dt:
                        continue
                by_tier[fragment.tier].append(fragment.fragment_id)

            if sum(len(ids) for ids in by_tier.values()) < self.FRAGMENTS_PER_MAP:
                raise TreasureError("DIG_FRAGMENT_INSUFFICIENT", map_id)

            selected_tier = next(
                (tier for tier in (1, 2, 3)
                 if len(by_tier[tier]) >= self.FRAGMENTS_PER_MAP),
                None,
            )
            if selected_tier is None:
                raise TreasureError("DIG_MIXED_TIER", map_id)

            selected_ids = sorted(by_tier[selected_tier])[:self.FRAGMENTS_PER_MAP]
            for fragment_id in selected_ids:
                del self._fragments[fragment_id]

            coordinate = self._coordinate(map_id)
            if coordinate in self._coordinate_owners:
                state = MapState(map_id=map_id, owner=owner,
                                 tier=selected_tier, coordinate=coordinate,
                                 status="contested", claimed=False,
                                 first_claim=False)
                self._stats["contested"] += 1
            else:
                self._coordinate_owners[coordinate] = map_id
                state = MapState(map_id=map_id, owner=owner,
                                 tier=selected_tier, coordinate=coordinate,
                                 status="ready", claimed=True,
                                 first_claim=True)
            self._maps[map_id] = state
            self._stats["composed"] += 1
            return state

    def coordinate_for(self, map_id: str) -> tuple[int, int]:
        with self._lock:
            self._require_text(map_id, "map_id")
            return self._coordinate(map_id)

    def map_state(self, map_id: str) -> MapState:
        with self._lock:
            state = self._maps.get(map_id)
            if state is None:
                raise TreasureError("DIG_UNKNOWN", map_id)
            return state

    def bind_account(self, character: str, account: str) -> None:
        with self._lock:
            self._require_text(character, "character")
            self._require_text(account, "account")
            self._accounts[character] = account

    def set_luck(self, character: str, luck: int) -> None:
        with self._lock:
            self._require_text(character, "character")
            self._luck[character] = self._require_luck(luck)

    def loot_for(self, tier: int, luck: int) -> tuple[str, ...]:
        with self._lock:
            self._require_tier(tier)
            self._require_luck(luck)
            if tier == 1:
                return ("gold",)
            items = {"gem", "gold"}
            if tier == 3 or luck >= 5:
                items.add("relic")
            return tuple(sorted(items))

    def start_dig(self, *, map_id: str, character: str, now: str) -> DigSession:
        with self._lock:
            self._require_text(character, "character")
            now_dt = self._parse_time(now)
            state = self._maps.get(map_id)
            if state is None:
                raise TreasureError("DIG_NOT_READY", map_id)
            if state.status == "contested":
                raise TreasureError("DIG_CONTESTED", map_id)
            if state.status == "digging":
                raise TreasureError("DIG_BUSY", map_id)
            if state.status != "ready":
                raise TreasureError("DIG_NOT_READY", map_id)
            if self._shovels <= 0:
                raise TreasureError("DIG_NO_SHOVEL", None)

            account = self._accounts.get(character, character)
            day = self._day_key(now_dt)
            used = self._daily.get(account, {}).get(day, 0)
            if used >= self.daily_limit:
                raise TreasureError("DIG_DAILY_LIMIT", account)

            started_at = self._format_time(now_dt)
            ready_at = self._format_time(
                now_dt + timedelta(seconds=self.dig_seconds)
            )
            session = DigSession(map_id=map_id, character=character,
                                 status="digging", started_at=started_at,
                                 ready_at=ready_at)
            self._shovels -= 1
            self.shovels = self._shovels
            self._daily.setdefault(account, {})[day] = used + 1
            self._maps[map_id] = replace(state, status="digging")
            self._sessions[map_id] = {
                "session": session,
                "account": account,
                "day": day,
            }
            return session

    def finish_dig(self, *, map_id: str, now: str) -> DigResult:
        with self._lock:
            state = self._maps.get(map_id)
            session_info = self._sessions.get(map_id)
            if (state is None or state.status != "digging"
                    or session_info is None):
                raise TreasureError("DIG_NOT_DIGGING", map_id)
            now_dt = self._parse_time(now)
            session = session_info["session"]
            if now_dt < self._parse_time(session.ready_at):
                raise TreasureError("DIG_NOT_READY", map_id)

            luck = self._luck.get(session.character, 0)
            items = self.loot_for(state.tier, luck)
            self._maps[map_id] = replace(state, status="dug")
            del self._sessions[map_id]
            self._stats["dug"] += 1
            return DigResult(map_id=map_id, character=session.character,
                             items=items, luck=luck, tier=state.tier)

    def interrupt(self, *, map_id: str, now: str) -> DigSession:
        with self._lock:
            state = self._maps.get(map_id)
            session_info = self._sessions.get(map_id)
            if (state is None or state.status != "digging"
                    or session_info is None):
                raise TreasureError("DIG_NOT_DIGGING", map_id)
            self._parse_time(now)

            session = session_info["session"]
            account = session_info["account"]
            day = session_info["day"]
            used = self._daily.get(account, {}).get(day, 0)
            if used > 0:
                if used == 1:
                    del self._daily[account][day]
                else:
                    self._daily[account][day] = used - 1
            self._shovels = min(self._shovel_capacity, self._shovels + 1)
            self.shovels = self._shovels
            self._maps[map_id] = replace(state, status="ready")
            del self._sessions[map_id]
            self._stats["interrupted"] += 1
            return replace(session, status="cancelled")

    def daily_remaining(self, account: str, now: str) -> int:
        with self._lock:
            account = self._require_text(account, "account")
            account = self._accounts.get(account, account)
            now_dt = self._parse_time(now)
            day = self._day_key(now_dt)
            used = self._daily.get(account, {}).get(day, 0)
            return max(0, self.daily_limit - used)

    def shovels_left(self) -> int:
        with self._lock:
            return self._shovels

    def snapshot(self) -> dict:
        with self._lock:
            fragments = [
                {
                    "fragment_id": fragment.fragment_id,
                    "map_id": fragment.map_id,
                    "owner": fragment.owner,
                    "tier": fragment.tier,
                    "bound_until": fragment.bound_until,
                }
                for fragment in sorted(self._fragments.values(),
                                       key=lambda item: item.fragment_id)
            ]
            maps = {}
            for map_id, state in self._maps.items():
                entry = {
                    "map_id": state.map_id,
                    "owner": state.owner,
                    "tier": state.tier,
                    "coordinate": [state.coordinate[0], state.coordinate[1]],
                    "status": state.status,
                    "claimed": state.claimed,
                    "first_claim": state.first_claim,
                    "session": None,
                }
                session_info = self._sessions.get(map_id)
                if session_info is not None:
                    session = session_info["session"]
                    entry["session"] = {
                        "map_id": session.map_id,
                        "character": session.character,
                        "status": session.status,
                        "started_at": session.started_at,
                        "ready_at": session.ready_at,
                        "account": session_info["account"],
                        "day": session_info["day"],
                    }
                maps[map_id] = entry
            state = {
                "version": 1,
                "fragments": fragments,
                "maps": maps,
                "accounts": dict(self._accounts),
                "luck": dict(self._luck),
                "daily": {
                    account: dict(days)
                    for account, days in self._daily.items()
                },
                "shovels": self._shovels,
                "stats": dict(self._stats),
            }
            return copy.deepcopy(state)

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                parsed = self._parse_snapshot(state)
            except TreasureError:
                raise TreasureError("DIG_SNAPSHOT_INVALID", None) from None
            except Exception:
                raise TreasureError("DIG_SNAPSHOT_INVALID", None) from None

            (fragments, maps, coordinate_owners, sessions, accounts, luck,
             daily, shovels, stats) = parsed
            self._fragments = fragments
            self._maps = maps
            self._coordinate_owners = coordinate_owners
            self._sessions = sessions
            self._accounts = accounts
            self._luck = luck
            self._daily = daily
            self._shovels = shovels
            self.shovels = shovels
            self._stats = stats

    def _parse_snapshot(self, state: object) -> tuple:
        required = {"version", "fragments", "maps", "accounts", "luck",
                    "daily", "shovels", "stats"}
        if not isinstance(state, dict) or not required.issubset(state):
            raise TreasureError("DIG_SNAPSHOT_INVALID", None)
        if (not isinstance(state["version"], int)
                or isinstance(state["version"], bool)
                or state["version"] != 1):
            raise TreasureError("DIG_SNAPSHOT_INVALID", None)

        raw_fragments = state["fragments"]
        if not isinstance(raw_fragments, list):
            raise TreasureError("DIG_SNAPSHOT_INVALID", None)
        fragments: dict[str, Fragment] = {}
        for item in raw_fragments:
            if not isinstance(item, dict):
                raise TreasureError("DIG_SNAPSHOT_INVALID", None)
            fragment_id = self._require_text(item.get("fragment_id"),
                                             "fragment_id")
            map_id = self._require_text(item.get("map_id"), "map_id")
            owner = self._require_text(item.get("owner"), "owner")
            tier = self._require_tier(item.get("tier"))
            bound_until = item.get("bound_until")
            if bound_until is not None:
                self._require_text(bound_until, "bound_until")
                self._parse_time(bound_until)
            if fragment_id in fragments:
                raise TreasureError("DIG_SNAPSHOT_INVALID", None)
            fragments[fragment_id] = Fragment(
                fragment_id=fragment_id, map_id=map_id, owner=owner,
                tier=tier, bound_until=bound_until,
            )

        raw_maps = state["maps"]
        if not isinstance(raw_maps, dict):
            raise TreasureError("DIG_SNAPSHOT_INVALID", None)
        if len(raw_maps) > self.max_maps:
            raise TreasureError("DIG_SNAPSHOT_INVALID", None)
        maps: dict[str, MapState] = {}
        sessions: dict[str, dict] = {}
        coordinate_owners: dict[tuple[int, int], str] = {}
        for map_id, item in raw_maps.items():
            if not isinstance(map_id, str) or not map_id.strip():
                raise TreasureError("DIG_SNAPSHOT_INVALID", None)
            if not isinstance(item, dict):
                raise TreasureError("DIG_SNAPSHOT_INVALID", None)
            stored_id = item.get("map_id", map_id)
            if stored_id != map_id:
                raise TreasureError("DIG_SNAPSHOT_INVALID", None)
            owner = self._require_text(item.get("owner"), "owner")
            tier = self._require_tier(item.get("tier"))
            raw_coordinate = item.get("coordinate")
            if (not isinstance(raw_coordinate, (list, tuple))
                    or len(raw_coordinate) != 2):
                raise TreasureError("DIG_SNAPSHOT_INVALID", None)
            x_coord, y_coord = raw_coordinate
            if (not isinstance(x_coord, int)
                    or isinstance(x_coord, bool)
                    or not isinstance(y_coord, int)
                    or isinstance(y_coord, bool)):
                raise TreasureError("DIG_SNAPSHOT_INVALID", None)
            coordinate = (x_coord, y_coord)
            status = item.get("status")
            if status not in {"ready", "digging", "dug", "contested"}:
                raise TreasureError("DIG_SNAPSHOT_INVALID", None)
            claimed = item.get("claimed")
            first_claim = item.get("first_claim")
            if type(claimed) is not bool or type(first_claim) is not bool:
                raise TreasureError("DIG_SNAPSHOT_INVALID", None)
            if status == "contested" and (claimed or first_claim):
                raise TreasureError("DIG_SNAPSHOT_INVALID", None)

            state_value = MapState(
                map_id=map_id, owner=owner, tier=tier,
                coordinate=coordinate, status=status, claimed=claimed,
                first_claim=first_claim,
            )
            maps[map_id] = state_value
            if claimed:
                if coordinate in coordinate_owners:
                    raise TreasureError("DIG_SNAPSHOT_INVALID", None)
                coordinate_owners[coordinate] = map_id

            raw_session = item.get("session")
            if status == "digging":
                if not isinstance(raw_session, dict):
                    raise TreasureError("DIG_SNAPSHOT_INVALID", None)
                if raw_session.get("map_id", map_id) != map_id:
                    raise TreasureError("DIG_SNAPSHOT_INVALID", None)
                character = self._require_text(
                    raw_session.get("character"), "character"
                )
                if raw_session.get("status") != "digging":
                    raise TreasureError("DIG_SNAPSHOT_INVALID", None)
                started_at = self._require_text(
                    raw_session.get("started_at"), "started_at"
                )
                ready_at = self._require_text(
                    raw_session.get("ready_at"), "ready_at"
                )
                if self._parse_time(ready_at) < self._parse_time(started_at):
                    raise TreasureError("DIG_SNAPSHOT_INVALID", None)
                account = self._require_text(
                    raw_session.get("account"), "account"
                )
                day = self._require_text(raw_session.get("day"), "day")
                session = DigSession(
                    map_id=map_id, character=character, status="digging",
                    started_at=started_at, ready_at=ready_at,
                )
                sessions[map_id] = {
                    "session": session,
                    "account": account,
                    "day": day,
                }
            elif raw_session is not None:
                raise TreasureError("DIG_SNAPSHOT_INVALID", None)

        raw_accounts = state["accounts"]
        if not isinstance(raw_accounts, dict):
            raise TreasureError("DIG_SNAPSHOT_INVALID", None)
        accounts: dict[str, str] = {}
        for character, account in raw_accounts.items():
            accounts[self._require_text(character, "character")] = (
                self._require_text(account, "account")
            )

        raw_luck = state["luck"]
        if not isinstance(raw_luck, dict):
            raise TreasureError("DIG_SNAPSHOT_INVALID", None)
        luck: dict[str, int] = {}
        for character, value in raw_luck.items():
            luck[self._require_text(character, "character")] = (
                self._require_luck(value)
            )

        raw_daily = state["daily"]
        if not isinstance(raw_daily, dict):
            raise TreasureError("DIG_SNAPSHOT_INVALID", None)
        daily: dict[str, dict[str, int]] = {}
        for account, raw_days in raw_daily.items():
            account = self._require_text(account, "account")
            if not isinstance(raw_days, dict):
                raise TreasureError("DIG_SNAPSHOT_INVALID", None)
            days: dict[str, int] = {}
            for day, count in raw_days.items():
                day = self._require_text(day, "day")
                if (not isinstance(count, int) or isinstance(count, bool)
                        or count < 0 or count > self.daily_limit):
                    raise TreasureError("DIG_SNAPSHOT_INVALID", None)
                days[day] = count
            daily[account] = days

        raw_shovels = state["shovels"]
        if (not isinstance(raw_shovels, int)
                or isinstance(raw_shovels, bool)
                or raw_shovels < 0
                or raw_shovels > self._shovel_capacity):
            raise TreasureError("DIG_SNAPSHOT_INVALID", None)

        raw_stats = state["stats"]
        if not isinstance(raw_stats, dict):
            raise TreasureError("DIG_SNAPSHOT_INVALID", None)
        if not set(self.STAT_KEYS).issubset(raw_stats):
            raise TreasureError("DIG_SNAPSHOT_INVALID", None)
        stats: dict[str, int] = {}
        for key in self.STAT_KEYS:
            value = raw_stats[key]
            if (not isinstance(value, int) or isinstance(value, bool)
                    or value < 0):
                raise TreasureError("DIG_SNAPSHOT_INVALID", None)
            stats[key] = value

        return (fragments, maps, coordinate_owners, sessions, accounts, luck,
                daily, raw_shovels, stats)

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
