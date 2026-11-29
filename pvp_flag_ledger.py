"""PvP flag ledger: combat flags, dishonor penalties and sanctuary protection."""

from __future__ import annotations

import copy
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta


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


_STATS_KEYS = ("attacks", "flag_applied", "dishonor_recorded",
               "sanctuary_entries", "settled_points", "settled_count")
_SNAPSHOT_KEYS = frozenset({"version", "players", "flags", "teams",
                            "dishonor", "honor", "stats"})
_SNAPSHOT_VERSION = 1
_FLAG_SOURCES = ("self", "team")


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
        self._players: dict[str, str] = {}
        self._honor: dict[str, int] = {}
        self._pending: dict[str, list[int]] = {}
        self._flags: dict[str, list] = {}
        self._teams: dict[str, list[str]] = {}
        self._player_team: dict[str, str] = {}
        self._stats = {key: 0 for key in _STATS_KEYS}

    @staticmethod
    def _parse_time(now: object) -> datetime:
        if isinstance(now, str):
            try:
                moment = datetime.fromisoformat(now)
            except ValueError:
                raise PvpError("PVP_INVALID", f"bad timestamp: {now!r}") from None
        elif isinstance(now, datetime):
            moment = now
        else:
            raise PvpError("PVP_INVALID", f"bad timestamp: {now!r}")
        if moment.tzinfo is None:
            raise PvpError("PVP_INVALID", "timestamp must carry a timezone")
        return moment

    def _require_player(self, player_id: str) -> None:
        if player_id not in self._players:
            raise PvpError("PVP_UNKNOWN", player_id)

    def register_player(self, *, player_id: str, faction: str) -> None:
        with self._lock:
            if not isinstance(player_id, str) or not player_id.strip():
                raise PvpError("PVP_INVALID", "blank player id")
            if not isinstance(faction, str) or not faction.strip():
                raise PvpError("PVP_INVALID", "blank faction")
            if player_id in self._players:
                raise PvpError("PVP_DUPLICATE", player_id)
            if len(self._players) >= self.max_players:
                raise PvpError("PVP_FULL", self.max_players)
            self._players[player_id] = faction
            self._honor[player_id] = self.honor_start
            self._pending[player_id] = []

    def join_team(self, *, player_id: str, team_id: str) -> None:
        with self._lock:
            self._require_player(player_id)
            if not isinstance(team_id, str) or not team_id.strip():
                raise PvpError("PVP_INVALID", "blank team id")
            current = self._player_team.get(player_id)
            if current == team_id:
                return
            if current is not None:
                self.leave_team(player_id)
            self._teams.setdefault(team_id, []).append(player_id)
            self._player_team[player_id] = team_id

    def leave_team(self, player_id: str) -> str | None:
        with self._lock:
            self._require_player(player_id)
            team_id = self._player_team.pop(player_id, None)
            if team_id is None:
                return None
            members = self._teams.get(team_id)
            if members is not None and player_id in members:
                members.remove(player_id)
                if not members:
                    del self._teams[team_id]
            flag = self._flags.get(player_id)
            if flag is not None and flag[1] == "team":
                del self._flags[player_id]
            return team_id

    def attack(self, *, attacker_id: str, victim_id: str, now: str) -> AttackResult:
        with self._lock:
            moment = self._parse_time(now)
            self._require_player(attacker_id)
            self._require_player(victim_id)
            if self._players[attacker_id] == self._players[victim_id]:
                raise PvpError("PVP_INVALID", "same faction attack refused")
            expires = moment + timedelta(seconds=self.flag_seconds)
            self._flags[attacker_id] = [expires, "self"]
            team_id = self._player_team.get(attacker_id)
            if team_id is not None:
                for member in self._teams.get(team_id, ()):
                    if member == attacker_id:
                        continue
                    existing = self._flags.get(member)
                    if existing is not None and existing[0] >= expires:
                        continue
                    self._flags[member] = [expires, "team"]
            self._stats["attacks"] += 1
            self._stats["flag_applied"] += 1
            victim_flag = self._flags.get(victim_id)
            if victim_flag is not None and victim_flag[0] > moment:
                added = 0
                reason = "flagged_target"
            else:
                added = self.dishonor_per_attack
                reason = "unflagged_target"
                self._pending[attacker_id].append(added)
                self._stats["dishonor_recorded"] += added
            return AttackResult(attacker_id=attacker_id, victim_id=victim_id,
                                flag_expires_at=expires.isoformat(),
                                dishonor_added=added, reason=reason)

    def flag_state(self, player_id: str, now: str) -> FlagState:
        with self._lock:
            moment = self._parse_time(now)
            self._require_player(player_id)
            flag = self._flags.get(player_id)
            if flag is not None and flag[0] > moment:
                return FlagState(player_id=player_id, flagged=True,
                                 expires_at=flag[0].isoformat(), source=flag[1])
            return FlagState(player_id=player_id, flagged=False,
                             expires_at=None, source=None)

    def enter_sanctuary(self, *, player_id: str, now: str) -> SanctuaryResult:
        with self._lock:
            moment = self._parse_time(now)
            self._require_player(player_id)
            flag = self._flags.get(player_id)
            cleared = flag is not None and flag[0] > moment
            if flag is not None:
                del self._flags[player_id]
            revoked = sum(self._pending[player_id])
            self._pending[player_id] = []
            self._stats["sanctuary_entries"] += 1
            return SanctuaryResult(player_id=player_id, cleared_flag=cleared,
                                   revoked_dishonor=revoked)

    def leave_sanctuary(self, player_id: str, now: str) -> None:
        with self._lock:
            self._parse_time(now)
            self._require_player(player_id)

    def settle_dishonor(self, *, player_id: str, now: str) -> int:
        with self._lock:
            self._parse_time(now)
            self._require_player(player_id)
            records = self._pending[player_id]
            if not records:
                return 0
            total = sum(records)
            team_id = self._player_team.get(player_id)
            team_size = len(self._teams.get(team_id, ())) if team_id else 0
            share = total // max(1, team_size)
            self._honor[player_id] -= share
            self._pending[player_id] = []
            self._stats["settled_points"] += total
            self._stats["settled_count"] += len(records)
            return total

    def honor_score(self, player_id: str) -> int:
        with self._lock:
            self._require_player(player_id)
            return self._honor[player_id]

    def pending_dishonor(self, player_id: str) -> tuple[int, ...]:
        with self._lock:
            self._require_player(player_id)
            return tuple(self._pending[player_id])

    def dishonor_rank(self, player_id: str) -> str:
        with self._lock:
            self._require_player(player_id)
            total = (self.honor_start - self._honor[player_id]
                     + sum(self._pending[player_id]))
            if total <= 0:
                return "clean"
            if total < self.dishonor_threshold:
                return "marked"
            return "outlaw"

    def snapshot(self) -> dict:
        with self._lock:
            return copy.deepcopy({
                "version": _SNAPSHOT_VERSION,
                "players": {pid: faction for pid, faction in self._players.items()},
                "flags": {pid: {"expires_at": flag[0].isoformat(), "source": flag[1]}
                          for pid, flag in self._flags.items()},
                "teams": {tid: list(members)
                          for tid, members in self._teams.items()},
                "dishonor": {pid: list(records)
                             for pid, records in self._pending.items()},
                "honor": dict(self._honor),
                "stats": dict(self._stats),
            })

    def restore(self, state: dict) -> None:
        parsed = self._validate_snapshot(state)
        with self._lock:
            self._players = parsed["players"]
            self._flags = parsed["flags"]
            self._teams = parsed["teams"]
            self._player_team = parsed["player_team"]
            self._pending = parsed["dishonor"]
            self._honor = parsed["honor"]
            self._stats = parsed["stats"]

    @staticmethod
    def _validate_snapshot(state: object) -> dict:
        def invalid(detail: object = None) -> PvpError:
            return PvpError("PVP_SNAPSHOT_INVALID", detail)

        if not isinstance(state, dict) or set(state) != _SNAPSHOT_KEYS:
            raise invalid("snapshot keys mismatch")
        if state["version"] != _SNAPSHOT_VERSION:
            raise invalid("unsupported version")
        players, flags = state["players"], state["flags"]
        teams, dishonor = state["teams"], state["dishonor"]
        honor, stats = state["honor"], state["stats"]
        if not all(isinstance(part, dict)
                   for part in (players, flags, teams, dishonor, honor, stats)):
            raise invalid("sections must be mappings")
        if not all(isinstance(pid, str) and isinstance(faction, str)
                   for pid, faction in players.items()):
            raise invalid("players section malformed")

        new_flags: dict[str, list] = {}
        for pid, entry in flags.items():
            if pid not in players or not isinstance(entry, dict):
                raise invalid("flag entry malformed")
            if set(entry) != {"expires_at", "source"}:
                raise invalid("flag entry malformed")
            if entry["source"] not in _FLAG_SOURCES:
                raise invalid("flag source malformed")
            try:
                expires = datetime.fromisoformat(entry["expires_at"])
            except (TypeError, ValueError):
                raise invalid("flag expiry malformed") from None
            if expires.tzinfo is None:
                raise invalid("flag expiry must carry a timezone")
            new_flags[pid] = [expires, entry["source"]]

        new_teams: dict[str, list[str]] = {}
        player_team: dict[str, str] = {}
        for team_id, members in teams.items():
            if not isinstance(team_id, str) or not isinstance(members, list):
                raise invalid("teams section malformed")
            for member in members:
                if not isinstance(member, str) or member not in players:
                    raise invalid("team member unknown")
                if member in player_team:
                    raise invalid("player in multiple teams")
                player_team[member] = team_id
            new_teams[team_id] = list(members)

        if set(dishonor) != set(players) or set(honor) != set(players):
            raise invalid("dishonor/honor sections must cover every player")
        new_pending: dict[str, list[int]] = {}
        for pid, records in dishonor.items():
            if not isinstance(records, list) or not all(
                    isinstance(value, int) for value in records):
                raise invalid("dishonor records malformed")
            new_pending[pid] = list(records)
        if not all(isinstance(value, int) for value in honor.values()):
            raise invalid("honor section malformed")

        if set(stats) != set(_STATS_KEYS) or not all(
                isinstance(value, int) for value in stats.values()):
            raise invalid("stats section malformed")

        return {
            "players": dict(players),
            "flags": new_flags,
            "teams": new_teams,
            "player_team": player_team,
            "dishonor": new_pending,
            "honor": dict(honor),
            "stats": {key: stats[key] for key in _STATS_KEYS},
        }

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
