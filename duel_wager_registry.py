"""Duel wager registry: two-sided escrow, accept windows and disconnect forfeits."""

from __future__ import annotations

import copy
import threading
from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime, timedelta
from typing import Any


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


_STAT_KEYS = (
    "opened",
    "accepted",
    "settled",
    "expired",
    "forfeits",
    "draws",
    "fees_collected",
)
_SNAPSHOT_KEYS = {
    "version",
    "balances",
    "challenges",
    "settlements",
    "disconnects",
    "pauses",
    "stats",
}


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_identifier(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DuelError("DUEL_INVALID", f"{label} must be a non-empty string")
    return value


def _require_positive_int(value: object, label: str) -> int:
    if not _is_int(value) or value <= 0:
        raise DuelError("DUEL_INVALID", f"{label} must be a positive integer")
    return value


def _parse_time(value: object, label: str = "time") -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise DuelError("DUEL_INVALID", f"{label} must be an ISO timestamp")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except (TypeError, ValueError) as exc:
        raise DuelError("DUEL_INVALID", f"{label} must be an ISO timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise DuelError("DUEL_INVALID", f"{label} must include a timezone")
    return parsed


class DuelWagerRegistry:
    """Hold wager escrow for duels, honour accept windows and settle by duel_id."""

    def __init__(self, *, fee_bps: int = 500, accept_window_seconds: int = 120,
                 disconnect_grace_seconds: int = 60,
                 max_open_challenges: int = 32) -> None:
        if not _is_int(fee_bps) or fee_bps < 0:
            raise DuelError("DUEL_INVALID", "fee_bps must be non-negative")
        if not _is_int(accept_window_seconds) or accept_window_seconds < 0:
            raise DuelError(
                "DUEL_INVALID", "accept_window_seconds must be non-negative"
            )
        if not _is_int(disconnect_grace_seconds) or disconnect_grace_seconds < 0:
            raise DuelError(
                "DUEL_INVALID", "disconnect_grace_seconds must be non-negative"
            )
        if not _is_int(max_open_challenges) or max_open_challenges < 0:
            raise DuelError(
                "DUEL_INVALID", "max_open_challenges must be non-negative"
            )

        self.fee_bps = fee_bps
        self.accept_window_seconds = accept_window_seconds
        self.disconnect_grace_seconds = disconnect_grace_seconds
        self.max_open_challenges = max_open_challenges
        self._lock = threading.RLock()
        self._balances: dict[str, int] = {}
        self._challenges: dict[str, Challenge] = {}
        self._settlements: dict[str, Settlement] = {}
        self._disconnects: dict[str, dict[str, str]] = {}
        self._pauses: list[tuple[str, str]] = []
        self._stats: dict[str, int] = {key: 0 for key in _STAT_KEYS}

    def _balance_locked(self, player: str) -> int:
        return self._balances.get(player, 0)

    def _credit_locked(self, player: str, amount: int) -> int:
        new_balance = self._balance_locked(player) + amount
        self._balances[player] = new_balance
        return new_balance

    def _busy_locked(self, player: str, *, exclude: str | None = None) -> bool:
        for duel_id, challenge in self._challenges.items():
            if duel_id == exclude:
                continue
            if challenge.status not in {"open", "active"}:
                continue
            if player in {challenge.challenger, challenge.opponent}:
                return True
        return False

    def _open_count_locked(self) -> int:
        return sum(
            challenge.status == "open"
            for challenge in self._challenges.values()
        )

    def _expire_locked(self, challenge: Challenge) -> Challenge:
        self._credit_locked(
            challenge.challenger, challenge.escrow_challenger
        )
        expired = replace(challenge, status="expired")
        self._challenges[challenge.duel_id] = expired
        self._disconnects.pop(challenge.duel_id, None)
        self._stats["expired"] += 1
        return expired

    def _settle_for_winner_locked(
        self,
        challenge: Challenge,
        winner: str,
        *,
        forfeit: bool,
    ) -> Settlement:
        pot = challenge.escrow_challenger + challenge.escrow_opponent
        fee = self.fee_for(pot)
        payout = pot - fee
        self._credit_locked(winner, payout)
        self._challenges[challenge.duel_id] = replace(
            challenge, status="settled"
        )
        self._disconnects.pop(challenge.duel_id, None)
        self._stats["settled"] += 1
        self._stats["fees_collected"] += fee
        if forfeit:
            self._stats["forfeits"] += 1
        settlement = Settlement(
            duel_id=challenge.duel_id,
            status="settled",
            winner=winner,
            payout=payout,
            fee=fee,
            forfeit=forfeit,
        )
        self._settlements[challenge.duel_id] = settlement
        return settlement

    def _settle_draw_locked(self, challenge: Challenge) -> Settlement:
        self._credit_locked(
            challenge.challenger, challenge.escrow_challenger
        )
        self._credit_locked(
            challenge.opponent, challenge.escrow_opponent
        )
        self._challenges[challenge.duel_id] = replace(
            challenge, status="settled"
        )
        self._disconnects.pop(challenge.duel_id, None)
        self._stats["settled"] += 1
        self._stats["draws"] += 1
        settlement = Settlement(
            duel_id=challenge.duel_id,
            status="draw",
            winner="",
            payout=challenge.escrow_challenger + challenge.escrow_opponent,
            fee=0,
            forfeit=False,
        )
        self._settlements[challenge.duel_id] = settlement
        return settlement

    def _paused_seconds_locked(
        self, disconnected_at: datetime, now: datetime
    ) -> float:
        if now <= disconnected_at:
            return 0.0
        clipped: list[tuple[datetime, datetime]] = []
        for start_text, end_text in self._pauses:
            start = _parse_time(start_text, "pause start")
            end = _parse_time(end_text, "pause end")
            overlap_start = max(start, disconnected_at)
            overlap_end = min(end, now)
            if overlap_start < overlap_end:
                clipped.append((overlap_start, overlap_end))
        if not clipped:
            return 0.0

        clipped.sort()
        total = 0.0
        current_start, current_end = clipped[0]
        for start, end in clipped[1:]:
            if start <= current_end:
                current_end = max(current_end, end)
            else:
                total += (current_end - current_start).total_seconds()
                current_start, current_end = start, end
        total += (current_end - current_start).total_seconds()
        return total

    def credit(self, player: str, amount: int) -> int:
        player = _require_identifier(player, "player")
        amount = _require_positive_int(amount, "amount")
        with self._lock:
            return self._credit_locked(player, amount)

    def balance(self, player: str) -> int:
        player = _require_identifier(player, "player")
        with self._lock:
            return self._balance_locked(player)

    def fee_for(self, wager: int) -> int:
        wager = _require_positive_int(wager, "wager")
        return (wager * self.fee_bps + 9_999) // 10_000

    def open_challenge(self, *, duel_id: str, challenger: str, opponent: str,
                       wager: int, now: str) -> Challenge:
        duel_id = _require_identifier(duel_id, "duel_id")
        challenger = _require_identifier(challenger, "challenger")
        opponent = _require_identifier(opponent, "opponent")
        wager = _require_positive_int(wager, "wager")
        if challenger == opponent:
            raise DuelError("DUEL_INVALID", "players must be different")
        opened_at = _parse_time(now, "now")

        with self._lock:
            if duel_id in self._challenges:
                raise DuelError("DUEL_DUPLICATE", duel_id)
            if (
                self._busy_locked(challenger)
                or self._busy_locked(opponent)
            ):
                raise DuelError("DUEL_PLAYER_BUSY")
            if self._open_count_locked() >= self.max_open_challenges:
                raise DuelError("DUEL_CAPACITY")
            if self._balance_locked(challenger) < wager:
                raise DuelError("DUEL_INSUFFICIENT")

            self._balances[challenger] = (
                self._balance_locked(challenger) - wager
            )
            challenge = Challenge(
                duel_id=duel_id,
                challenger=challenger,
                opponent=opponent,
                wager=wager,
                status="open",
                opened_at=now.strip(),
                expires_at=(
                    opened_at + timedelta(seconds=self.accept_window_seconds)
                ).isoformat(),
                started_at=None,
                escrow_challenger=wager,
                escrow_opponent=0,
            )
            self._challenges[duel_id] = challenge
            self._stats["opened"] += 1
            return challenge

    def accept_challenge(self, *, duel_id: str, accepter: str,
                         now: str) -> Challenge:
        duel_id = _require_identifier(duel_id, "duel_id")
        accepter = _require_identifier(accepter, "accepter")
        accepted_at = _parse_time(now, "now")

        with self._lock:
            challenge = self._challenges.get(duel_id)
            if challenge is None:
                raise DuelError("DUEL_UNKNOWN", duel_id)
            if accepter != challenge.opponent:
                raise DuelError("DUEL_NOT_OPPONENT")
            if challenge.started_at is not None:
                raise DuelError("DUEL_ALREADY_ACCEPTED")
            if challenge.status != "open":
                raise DuelError("DUEL_NOT_OPEN")
            if accepted_at >= _parse_time(
                challenge.expires_at, "expires_at"
            ):
                self._expire_locked(challenge)
                raise DuelError("DUEL_EXPIRED")
            if self._busy_locked(accepter, exclude=duel_id):
                raise DuelError("DUEL_PLAYER_BUSY")
            if self._balance_locked(accepter) < challenge.wager:
                raise DuelError("DUEL_INSUFFICIENT")

            self._balances[accepter] = (
                self._balance_locked(accepter) - challenge.wager
            )
            active = replace(
                challenge,
                status="active",
                started_at=now.strip(),
                escrow_opponent=challenge.wager,
            )
            self._challenges[duel_id] = active
            self._stats["accepted"] += 1
            return active

    def settle(self, *, duel_id: str, winner: str, now: str) -> Settlement:
        duel_id = _require_identifier(duel_id, "duel_id")
        _parse_time(now, "now")

        with self._lock:
            previous = self._settlements.get(duel_id)
            if previous is not None:
                return replace(previous, duplicate=True)
            challenge = self._challenges.get(duel_id)
            if challenge is None:
                raise DuelError("DUEL_UNKNOWN", duel_id)
            if challenge.status != "active":
                raise DuelError("DUEL_NOT_ACTIVE")
            winner = _require_identifier(winner, "winner")
            if winner not in {challenge.challenger, challenge.opponent}:
                raise DuelError("DUEL_INVALID", "winner is not a participant")
            return self._settle_for_winner_locked(
                challenge, winner, forfeit=False
            )

    def expire(self, *, duel_id: str, now: str) -> Challenge:
        duel_id = _require_identifier(duel_id, "duel_id")
        expired_at = _parse_time(now, "now")

        with self._lock:
            challenge = self._challenges.get(duel_id)
            if challenge is None:
                raise DuelError("DUEL_UNKNOWN", duel_id)
            if challenge.status != "open":
                raise DuelError("DUEL_NOT_ACTIVE")
            if expired_at < _parse_time(
                challenge.expires_at, "expires_at"
            ):
                raise DuelError("DUEL_NOT_EXPIRED")
            return self._expire_locked(challenge)

    def mark_disconnect(self, *, duel_id: str, player: str, now: str) -> None:
        duel_id = _require_identifier(duel_id, "duel_id")
        player = _require_identifier(player, "player")
        _parse_time(now, "now")

        with self._lock:
            challenge = self._challenges.get(duel_id)
            if challenge is None:
                raise DuelError("DUEL_UNKNOWN", duel_id)
            if challenge.status != "active":
                raise DuelError("DUEL_NOT_ACTIVE")
            if player not in {challenge.challenger, challenge.opponent}:
                raise DuelError("DUEL_INVALID", "player is not a participant")
            by_player = self._disconnects.setdefault(duel_id, {})
            by_player.setdefault(player, now.strip())

    def mark_reconnect(self, *, duel_id: str, player: str, now: str) -> None:
        duel_id = _require_identifier(duel_id, "duel_id")
        player = _require_identifier(player, "player")
        _parse_time(now, "now")

        with self._lock:
            challenge = self._challenges.get(duel_id)
            if challenge is None:
                raise DuelError("DUEL_UNKNOWN", duel_id)
            if challenge.status != "active":
                raise DuelError("DUEL_NOT_ACTIVE")
            if player not in {challenge.challenger, challenge.opponent}:
                raise DuelError("DUEL_INVALID", "player is not a participant")
            by_player = self._disconnects.get(duel_id)
            if by_player is not None:
                by_player.pop(player, None)
                if not by_player:
                    self._disconnects.pop(duel_id, None)

    def check_forfeit(self, *, duel_id: str, now: str) -> Settlement:
        duel_id = _require_identifier(duel_id, "duel_id")
        checked_at = _parse_time(now, "now")

        with self._lock:
            previous = self._settlements.get(duel_id)
            if previous is not None:
                return replace(previous, duplicate=True)
            challenge = self._challenges.get(duel_id)
            if challenge is None:
                raise DuelError("DUEL_UNKNOWN", duel_id)
            if challenge.status != "active":
                raise DuelError("DUEL_NOT_ACTIVE")

            by_player = self._disconnects.get(duel_id, {})
            if not by_player:
                raise DuelError("DUEL_NO_FORFEIT")

            over_grace: list[str] = []
            for player, disconnected_text in by_player.items():
                disconnected_at = _parse_time(
                    disconnected_text, "disconnect time"
                )
                elapsed = (
                    checked_at - disconnected_at
                ).total_seconds() - self._paused_seconds_locked(
                    disconnected_at, checked_at
                )
                if elapsed > self.disconnect_grace_seconds:
                    over_grace.append(player)

            if not over_grace:
                raise DuelError("DUEL_NO_FORFEIT")
            if len(over_grace) >= 2:
                return self._settle_draw_locked(challenge)

            loser = over_grace[0]
            winner = (
                challenge.opponent
                if loser == challenge.challenger
                else challenge.challenger
            )
            return self._settle_for_winner_locked(
                challenge, winner, forfeit=True
            )

    def record_pause(self, *, start: str, end: str) -> None:
        start_at = _parse_time(start, "start")
        end_at = _parse_time(end, "end")
        if end_at < start_at:
            raise DuelError("DUEL_INVALID", "pause end precedes start")
        with self._lock:
            self._pauses.append((start.strip(), end.strip()))

    def challenge(self, duel_id: str) -> Challenge:
        duel_id = _require_identifier(duel_id, "duel_id")
        with self._lock:
            challenge = self._challenges.get(duel_id)
            if challenge is None:
                raise DuelError("DUEL_UNKNOWN", duel_id)
            return challenge

    def open_challenges(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(
                duel_id
                for duel_id, challenge in self._challenges.items()
                if challenge.status == "open"
            )

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "version": 1,
                "balances": copy.deepcopy(self._balances),
                "challenges": {
                    duel_id: asdict(challenge)
                    for duel_id, challenge in self._challenges.items()
                },
                "settlements": {
                    duel_id: asdict(settlement)
                    for duel_id, settlement in self._settlements.items()
                },
                "disconnects": copy.deepcopy(self._disconnects),
                "pauses": [
                    {"start": start, "end": end}
                    for start, end in self._pauses
                ],
                "stats": copy.deepcopy(self._stats),
            }

    @staticmethod
    def _snapshot_invalid(detail: object = None) -> None:
        raise DuelError("DUEL_SNAPSHOT_INVALID", detail)

    def _normalize_challenges(
        self, raw_challenges: object
    ) -> dict[str, Challenge]:
        if isinstance(raw_challenges, dict):
            entries = list(raw_challenges.items())
        elif isinstance(raw_challenges, list):
            entries = []
            for index, raw in enumerate(raw_challenges):
                if not isinstance(raw, dict):
                    self._snapshot_invalid(
                        f"challenges[{index}] must be an object"
                    )
                entries.append((raw.get("duel_id"), raw))
        else:
            self._snapshot_invalid("challenges must be a mapping or list")

        required = {field.name for field in fields(Challenge)}
        challenges: dict[str, Challenge] = {}
        for raw_key, raw in entries:
            if not isinstance(raw, dict):
                self._snapshot_invalid("challenge must be an object")
            if not required.issubset(raw):
                self._snapshot_invalid("challenge is missing fields")
            duel_id = _require_identifier(raw["duel_id"], "duel_id")
            if raw_key is not None and raw_key != duel_id:
                self._snapshot_invalid("challenge key does not match duel_id")
            if duel_id in challenges:
                self._snapshot_invalid("duplicate challenge id")
            challenger = _require_identifier(raw["challenger"], "challenger")
            opponent = _require_identifier(raw["opponent"], "opponent")
            if challenger == opponent:
                self._snapshot_invalid("challenge players must differ")
            wager = raw["wager"]
            escrow_challenger = raw["escrow_challenger"]
            escrow_opponent = raw["escrow_opponent"]
            if (
                not _is_int(wager)
                or wager <= 0
                or not _is_int(escrow_challenger)
                or escrow_challenger < 0
                or not _is_int(escrow_opponent)
                or escrow_opponent < 0
            ):
                self._snapshot_invalid("invalid challenge amounts")
            status = raw["status"]
            if not isinstance(status, str) or not status:
                self._snapshot_invalid("invalid challenge status")
            opened_at = raw["opened_at"]
            expires_at = raw["expires_at"]
            started_at = raw["started_at"]
            _parse_time(opened_at, "opened_at")
            _parse_time(expires_at, "expires_at")
            if started_at is not None:
                _parse_time(started_at, "started_at")
            challenges[duel_id] = Challenge(
                duel_id=duel_id,
                challenger=challenger,
                opponent=opponent,
                wager=wager,
                status=status,
                opened_at=opened_at,
                expires_at=expires_at,
                started_at=started_at,
                escrow_challenger=escrow_challenger,
                escrow_opponent=escrow_opponent,
            )
        return challenges

    def _normalize_settlements(
        self, raw_settlements: object
    ) -> dict[str, Settlement]:
        if isinstance(raw_settlements, dict):
            entries = list(raw_settlements.items())
        elif isinstance(raw_settlements, list):
            entries = []
            for index, raw in enumerate(raw_settlements):
                if not isinstance(raw, dict):
                    self._snapshot_invalid(
                        f"settlements[{index}] must be an object"
                    )
                entries.append((raw.get("duel_id"), raw))
        else:
            self._snapshot_invalid("settlements must be a mapping or list")

        required = {field.name for field in fields(Settlement)}
        settlements: dict[str, Settlement] = {}
        for raw_key, raw in entries:
            if not isinstance(raw, dict):
                self._snapshot_invalid("settlement must be an object")
            if not required.issubset(raw):
                self._snapshot_invalid("settlement is missing fields")
            duel_id = _require_identifier(raw["duel_id"], "duel_id")
            if raw_key is not None and raw_key != duel_id:
                self._snapshot_invalid("settlement key does not match duel_id")
            if duel_id in settlements:
                self._snapshot_invalid("duplicate settlement id")
            status = raw["status"]
            winner = raw["winner"]
            payout = raw["payout"]
            fee = raw["fee"]
            forfeit = raw["forfeit"]
            duplicate = raw["duplicate"]
            if not isinstance(status, str) or not status:
                self._snapshot_invalid("invalid settlement status")
            if not isinstance(winner, str):
                self._snapshot_invalid("invalid settlement winner")
            if (
                not _is_int(payout)
                or payout < 0
                or not _is_int(fee)
                or fee < 0
                or not isinstance(forfeit, bool)
                or not isinstance(duplicate, bool)
            ):
                self._snapshot_invalid("invalid settlement fields")
            settlements[duel_id] = Settlement(
                duel_id=duel_id,
                status=status,
                winner=winner,
                payout=payout,
                fee=fee,
                forfeit=forfeit,
                duplicate=duplicate,
            )
        return settlements

    def _normalize_snapshot(
        self, state: object
    ) -> tuple[
        dict[str, int],
        dict[str, Challenge],
        dict[str, Settlement],
        dict[str, dict[str, str]],
        list[tuple[str, str]],
        dict[str, int],
    ]:
        if not isinstance(state, dict):
            self._snapshot_invalid("snapshot must be an object")
        if not _SNAPSHOT_KEYS.issubset(state):
            self._snapshot_invalid("snapshot is missing fields")
        version = state["version"]
        if not _is_int(version) or version != 1:
            self._snapshot_invalid("unsupported snapshot version")

        raw_balances = state["balances"]
        if not isinstance(raw_balances, dict):
            self._snapshot_invalid("balances must be a mapping")
        balances: dict[str, int] = {}
        for player, amount in raw_balances.items():
            player = _require_identifier(player, "player")
            if not _is_int(amount) or amount < 0:
                self._snapshot_invalid("invalid balance")
            balances[player] = amount

        challenges = self._normalize_challenges(state["challenges"])
        settlements = self._normalize_settlements(state["settlements"])

        raw_disconnects = state["disconnects"]
        if not isinstance(raw_disconnects, dict):
            self._snapshot_invalid("disconnects must be a mapping")
        disconnects: dict[str, dict[str, str]] = {}
        for duel_id, raw_players in raw_disconnects.items():
            duel_id = _require_identifier(duel_id, "duel_id")
            if not isinstance(raw_players, dict):
                self._snapshot_invalid("disconnect players must be a mapping")
            players: dict[str, str] = {}
            for player, disconnected_at in raw_players.items():
                player = _require_identifier(player, "player")
                _parse_time(disconnected_at, "disconnect time")
                players[player] = disconnected_at
            disconnects[duel_id] = players

        raw_pauses = state["pauses"]
        if not isinstance(raw_pauses, list):
            self._snapshot_invalid("pauses must be a list")
        pauses: list[tuple[str, str]] = []
        for raw_pause in raw_pauses:
            if isinstance(raw_pause, dict):
                if "start" not in raw_pause or "end" not in raw_pause:
                    self._snapshot_invalid("pause is missing fields")
                start, end = raw_pause["start"], raw_pause["end"]
            elif isinstance(raw_pause, (list, tuple)) and len(raw_pause) == 2:
                start, end = raw_pause
            else:
                self._snapshot_invalid("invalid pause")
            start_at = _parse_time(start, "pause start")
            end_at = _parse_time(end, "pause end")
            if end_at < start_at:
                self._snapshot_invalid("pause end precedes start")
            pauses.append((start, end))

        raw_stats = state["stats"]
        if not isinstance(raw_stats, dict):
            self._snapshot_invalid("stats must be a mapping")
        if not set(_STAT_KEYS).issubset(raw_stats):
            self._snapshot_invalid("stats is missing fields")
        stats: dict[str, int] = {}
        for key in _STAT_KEYS:
            value = raw_stats[key]
            if not _is_int(value) or value < 0:
                self._snapshot_invalid(f"invalid stat {key}")
            stats[key] = value

        return (
            balances,
            challenges,
            settlements,
            disconnects,
            pauses,
            stats,
        )

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                normalized = self._normalize_snapshot(state)
            except DuelError as exc:
                if exc.code == "DUEL_SNAPSHOT_INVALID":
                    raise
                raise DuelError("DUEL_SNAPSHOT_INVALID", exc.detail) from exc
            except Exception as exc:
                raise DuelError("DUEL_SNAPSHOT_INVALID", str(exc)) from exc

            (
                self._balances,
                self._challenges,
                self._settlements,
                self._disconnects,
                self._pauses,
                self._stats,
            ) = normalized

    def stats(self) -> dict[str, int]:
        with self._lock:
            return copy.deepcopy(self._stats)
