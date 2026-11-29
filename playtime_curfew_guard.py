"""Minor playtime guard: daily budget, cross-midnight curfew and instance grace."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone


INVALID = "PLAYTIME_INVALID"
DENIED = "PLAYTIME_DENIED"
SNAPSHOT_INVALID = "PLAYTIME_SNAPSHOT_INVALID"
SNAPSHOT_VERSION = 1
STAT_KEYS = (
    "heartbeats",
    "seconds_counted",
    "duplicate_events",
    "admitted",
    "denied_curfew",
    "denied_budget",
)


class PlaytimeError(ValueError):
    """Raised when a playtime operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Admission:
    allowed: bool
    reason: str
    remaining_seconds: int
    curfew_active: bool


@dataclass(frozen=True)
class Session:
    session_id: str
    account_id: str
    character_id: str
    started_at: str
    budget_at_start: int


@dataclass(frozen=True)
class AccountStatus:
    account_id: str
    day_key: str
    played_seconds: int
    remaining_seconds: int


@dataclass
class _AccountState:
    day_key: str
    played_seconds: int = 0
    event_ids: set[str] = field(default_factory=set)
    exhausted_at: datetime | None = None


@dataclass
class _SessionState:
    session_id: str
    account_id: str
    character_id: str
    started_at: str
    started_at_local: datetime
    budget_at_start: int
    ended: bool = False
    overflow_seconds: int = 0


@dataclass(frozen=True)
class _MaintenanceWindow:
    start_local: datetime
    end_local: datetime
    start_text: str
    end_text: str


class PlaytimeCurfewGuard:
    """Track per-account playtime budgets, curfew windows and instance sessions."""

    def __init__(self, *, daily_budget_seconds: int = 3600,
                 curfew_start: str = "22:00", curfew_end: str = "08:00",
                 tz_offset_minutes: int = 480, grace_seconds: int = 600,
                 max_accounts: int = 10000) -> None:
        if not _is_int(daily_budget_seconds) or daily_budget_seconds < 0:
            raise PlaytimeError(INVALID, "daily_budget_seconds")
        if not _is_int(grace_seconds) or grace_seconds < 0:
            raise PlaytimeError(INVALID, "grace_seconds")
        if not _is_int(max_accounts) or max_accounts < 0:
            raise PlaytimeError(INVALID, "max_accounts")
        if not _is_int(tz_offset_minutes) or not (
                -24 * 60 < tz_offset_minutes < 24 * 60):
            raise PlaytimeError(INVALID, "tz_offset_minutes")

        curfew_start_seconds = _parse_clock(curfew_start, "curfew_start")
        curfew_end_seconds = _parse_clock(curfew_end, "curfew_end")

        self.daily_budget_seconds = daily_budget_seconds
        self.curfew_start = curfew_start
        self.curfew_end = curfew_end
        self.tz_offset_minutes = tz_offset_minutes
        self.grace_seconds = grace_seconds
        self.max_accounts = max_accounts
        self._curfew_start_seconds = curfew_start_seconds
        self._curfew_end_seconds = curfew_end_seconds
        self._tz = timezone(timedelta(minutes=tz_offset_minutes))
        self._lock = threading.RLock()
        self._accounts: dict[str, _AccountState] = {}
        self._sessions: dict[str, _SessionState] = {}
        self._maintenance: list[_MaintenanceWindow] = []
        self._stats = {key: 0 for key in STAT_KEYS}

    def day_key(self, now: str) -> str:
        return self._parse_local(now).date().isoformat()

    def heartbeat(self, account_id: str, character_id: str, seconds: int,
                  event_id: str, now: str) -> int:
        _require_text(account_id, "account_id")
        _require_text(character_id, "character_id")
        _require_text(event_id, "event_id")
        if not _is_int(seconds) or seconds <= 0:
            raise PlaytimeError(INVALID, "seconds")

        now_local = self._parse_local(now)
        day = now_local.date().isoformat()

        with self._lock:
            account = self._accounts.get(account_id)
            if account is None:
                account = self._create_account(account_id, day)
            else:
                self._roll_day(account, day)

            if event_id in account.event_ids:
                self._stats["duplicate_events"] += 1
                return account.played_seconds

            count_start = max(
                now_local - timedelta(seconds=seconds),
                datetime.combine(now_local.date(), time.min),
            )
            elapsed = max(0.0, (now_local - count_start).total_seconds())
            elapsed -= self._maintenance_overlap(count_start, now_local)
            counted = max(0, int(elapsed))

            previous = account.played_seconds
            account.played_seconds += counted
            account.event_ids.add(event_id)
            self._stats["heartbeats"] += 1
            self._stats["seconds_counted"] += counted

            if (account.exhausted_at is None
                    and previous < self.daily_budget_seconds
                    <= account.played_seconds):
                needed = self.daily_budget_seconds - previous
                account.exhausted_at = count_start + timedelta(seconds=needed)

            return account.played_seconds

    def daily_remaining(self, account_id: str, now: str) -> int:
        _require_text(account_id, "account_id")
        now_local = self._parse_local(now)
        day = now_local.date().isoformat()
        with self._lock:
            account = self._accounts.get(account_id)
            if account is None:
                return self.daily_budget_seconds
            self._roll_day(account, day)
            return max(0, self.daily_budget_seconds - account.played_seconds)

    def in_curfew(self, now: str) -> bool:
        return self._curfew_active(self._parse_local(now))

    def admit(self, account_id: str, now: str) -> Admission:
        _require_text(account_id, "account_id")
        now_local = self._parse_local(now)
        day = now_local.date().isoformat()
        with self._lock:
            account = self._accounts.get(account_id)
            if account is None:
                account = self._create_account(account_id, day)
            else:
                self._roll_day(account, day)

            remaining = max(
                0, self.daily_budget_seconds - account.played_seconds)
            if self._curfew_active(now_local):
                self._stats["denied_curfew"] += 1
                return Admission(False, "curfew", remaining, True)
            if remaining <= 0:
                if account.exhausted_at is None:
                    account.exhausted_at = now_local
                self._stats["denied_budget"] += 1
                return Admission(False, "budget_exhausted", 0, False)
            self._stats["admitted"] += 1
            return Admission(True, "ok", remaining, False)

    def begin_session(self, account_id: str, character_id: str,
                      instance_id: str, now: str) -> Session:
        _require_text(account_id, "account_id")
        _require_text(character_id, "character_id")
        _require_text(instance_id, "instance_id")
        self._parse_local(now)

        with self._lock:
            if instance_id in self._sessions:
                raise PlaytimeError(INVALID, "duplicate_session")

            admission = self.admit(account_id=account_id, now=now)
            if not admission.allowed:
                raise PlaytimeError(DENIED, admission.reason)

            session = _SessionState(
                session_id=instance_id,
                account_id=account_id,
                character_id=character_id,
                started_at=now,
                started_at_local=self._parse_local(now),
                budget_at_start=admission.remaining_seconds,
            )
            self._sessions[instance_id] = session
            return Session(
                session_id=session.session_id,
                account_id=session.account_id,
                character_id=session.character_id,
                started_at=session.started_at,
                budget_at_start=session.budget_at_start,
            )

    def end_session(self, session_id: str, now: str) -> int:
        _require_text(session_id, "session_id")
        now_local = self._parse_local(now)
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                raise PlaytimeError(INVALID, "unknown_session")
            if session.ended:
                return session.overflow_seconds
            if now_local < session.started_at_local:
                raise PlaytimeError(INVALID, "now_before_session_start")

            elapsed = int(
                (now_local - session.started_at_local).total_seconds())
            session.overflow_seconds = max(
                0, elapsed - session.budget_at_start)
            session.ended = True
            return session.overflow_seconds

    def session_allowed(self, session_id: str, now: str) -> bool:
        _require_text(session_id, "session_id")
        now_local = self._parse_local(now)
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                raise PlaytimeError(INVALID, "unknown_session")
            if session.ended:
                return False
            if now_local < session.started_at_local:
                raise PlaytimeError(INVALID, "now_before_session_start")

            account = self._accounts.get(session.account_id)
            if account is not None:
                self._roll_day(
                    account, now_local.date().isoformat())
                if (session.started_at_local.date()
                        != now_local.date()):
                    return True

            exhausted_at = None
            if account is not None and account.exhausted_at is not None:
                exhausted_at = account.exhausted_at
            if exhausted_at is None:
                exhausted_at = session.started_at_local + timedelta(
                    seconds=session.budget_at_start)

            grace_end = exhausted_at + timedelta(seconds=self.grace_seconds)
            return now_local < grace_end

    def account_status(self, account_id: str, now: str) -> AccountStatus:
        _require_text(account_id, "account_id")
        now_local = self._parse_local(now)
        day = now_local.date().isoformat()
        with self._lock:
            account = self._accounts.get(account_id)
            if account is None:
                return AccountStatus(
                    account_id, day, 0, self.daily_budget_seconds)
            self._roll_day(account, day)
            remaining = max(
                0, self.daily_budget_seconds - account.played_seconds)
            return AccountStatus(
                account_id, account.day_key, account.played_seconds, remaining)

    def register_maintenance(self, start: str, end: str) -> int:
        start_local = self._parse_local(start)
        end_local = self._parse_local(end)
        if start_local >= end_local:
            raise PlaytimeError(INVALID, "maintenance_window")

        with self._lock:
            self._maintenance.append(_MaintenanceWindow(
                start_local, end_local, start, end))
            self._maintenance = self._merge_windows(self._maintenance)
            return len(self._maintenance)

    def maintenance_windows(self) -> tuple[tuple[str, str], ...]:
        with self._lock:
            return tuple(
                (window.start_text, window.end_text)
                for window in self._maintenance
            )

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": SNAPSHOT_VERSION,
                "accounts": {
                    account_id: {
                        "day_key": account.day_key,
                        "played_seconds": account.played_seconds,
                        "event_ids": sorted(account.event_ids),
                        "exhausted_at": (
                            None if account.exhausted_at is None
                            else self._format_local(account.exhausted_at)
                        ),
                    }
                    for account_id, account in self._accounts.items()
                },
                "sessions": {
                    session_id: {
                        "session_id": session.session_id,
                        "account_id": session.account_id,
                        "character_id": session.character_id,
                        "instance_id": session.session_id,
                        "started_at": session.started_at,
                        "budget_at_start": session.budget_at_start,
                        "ended": session.ended,
                        "overflow_seconds": session.overflow_seconds,
                    }
                    for session_id, session in self._sessions.items()
                },
                "maintenance": [
                    [window.start_text, window.end_text]
                    for window in self._maintenance
                ],
                "stats": dict(self._stats),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            accounts, sessions, maintenance, stats = self._validate_state(state)
            self._accounts = accounts
            self._sessions = sessions
            self._maintenance = maintenance
            self._stats = stats

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def _parse_local(self, value: str) -> datetime:
        if not isinstance(value, str) or not value:
            raise PlaytimeError(INVALID, "timestamp")
        try:
            parsed = datetime.fromisoformat(value)
        except (TypeError, ValueError) as exc:
            raise PlaytimeError(INVALID, "timestamp") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise PlaytimeError(INVALID, "timestamp_offset")
        return parsed.astimezone(self._tz).replace(tzinfo=None)

    def _format_local(self, value: datetime) -> str:
        return value.replace(tzinfo=self._tz).isoformat()

    def _curfew_active(self, now_local: datetime) -> bool:
        second_of_day = (
            now_local.hour * 3600
            + now_local.minute * 60
            + now_local.second
            + now_local.microsecond / 1_000_000
        )
        start = self._curfew_start_seconds
        end = self._curfew_end_seconds
        if start < end:
            return start <= second_of_day < end
        if start > end:
            return second_of_day >= start or second_of_day < end
        return False

    def _create_account(self, account_id: str, day: str) -> _AccountState:
        if len(self._accounts) >= self.max_accounts:
            raise PlaytimeError(DENIED, "account_limit")
        account = _AccountState(day_key=day)
        self._accounts[account_id] = account
        return account

    def _roll_day(self, account: _AccountState, day: str) -> None:
        if account.day_key != day:
            account.day_key = day
            account.played_seconds = 0
            account.exhausted_at = None

    def _maintenance_overlap(
            self, start: datetime, end: datetime) -> float:
        total = 0.0
        for window in self._maintenance:
            if window.end_local <= start:
                continue
            if window.start_local >= end:
                break
            overlap_start = max(start, window.start_local)
            overlap_end = min(end, window.end_local)
            if overlap_end > overlap_start:
                total += (overlap_end - overlap_start).total_seconds()
        return total

    @staticmethod
    def _merge_windows(
            windows: list[_MaintenanceWindow]) -> list[_MaintenanceWindow]:
        merged: list[_MaintenanceWindow] = []
        for window in sorted(
                windows, key=lambda item: (item.start_local, item.end_local)):
            if not merged or window.start_local > merged[-1].end_local:
                merged.append(window)
                continue
            previous = merged[-1]
            if window.end_local > previous.end_local:
                merged[-1] = _MaintenanceWindow(
                    previous.start_local,
                    window.end_local,
                    previous.start_text,
                    window.end_text,
                )
        return merged

    def _validate_state(self, state: dict):
        if not isinstance(state, dict):
            raise PlaytimeError(SNAPSHOT_INVALID, "state")
        if set(state) != {
                "version", "accounts", "sessions", "maintenance", "stats"}:
            raise PlaytimeError(SNAPSHOT_INVALID, "keys")
        if (not _is_int(state["version"])
                or state["version"] != SNAPSHOT_VERSION):
            raise PlaytimeError(SNAPSHOT_INVALID, "version")
        if not isinstance(state["accounts"], dict):
            raise PlaytimeError(SNAPSHOT_INVALID, "accounts")
        if not isinstance(state["sessions"], dict):
            raise PlaytimeError(SNAPSHOT_INVALID, "sessions")
        if not isinstance(state["maintenance"], list):
            raise PlaytimeError(SNAPSHOT_INVALID, "maintenance")
        if not isinstance(state["stats"], dict):
            raise PlaytimeError(SNAPSHOT_INVALID, "stats")

        try:
            accounts = self._validate_accounts(state["accounts"])
            sessions = self._validate_sessions(
                state["sessions"], accounts)
            maintenance = self._validate_maintenance(state["maintenance"])
            stats = self._validate_stats(state["stats"])
        except PlaytimeError as exc:
            if exc.code == SNAPSHOT_INVALID:
                raise
            raise PlaytimeError(SNAPSHOT_INVALID, "state") from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise PlaytimeError(SNAPSHOT_INVALID, "state") from exc
        return accounts, sessions, maintenance, stats

    def _validate_accounts(self, raw_accounts: dict) -> dict:
        accounts: dict[str, _AccountState] = {}
        for account_id, raw in raw_accounts.items():
            if not isinstance(account_id, str) or not account_id:
                raise PlaytimeError(SNAPSHOT_INVALID, "account_id")
            if not isinstance(raw, dict):
                raise PlaytimeError(SNAPSHOT_INVALID, "account")
            required = {
                "day_key", "played_seconds", "event_ids", "exhausted_at"}
            if not required.issubset(raw):
                raise PlaytimeError(SNAPSHOT_INVALID, "account_fields")
            day_key = raw["day_key"]
            if not isinstance(day_key, str):
                raise PlaytimeError(SNAPSHOT_INVALID, "day_key")
            date.fromisoformat(day_key)
            played = raw["played_seconds"]
            if not _is_int(played) or played < 0:
                raise PlaytimeError(SNAPSHOT_INVALID, "played_seconds")
            event_ids = raw["event_ids"]
            if not isinstance(event_ids, (list, tuple, set)):
                raise PlaytimeError(SNAPSHOT_INVALID, "event_ids")
            events = set()
            for event_id in event_ids:
                if not isinstance(event_id, str) or not event_id:
                    raise PlaytimeError(SNAPSHOT_INVALID, "event_id")
                events.add(event_id)
            exhausted_raw = raw["exhausted_at"]
            exhausted_at = None
            if exhausted_raw is not None:
                if not isinstance(exhausted_raw, str):
                    raise PlaytimeError(
                        SNAPSHOT_INVALID, "exhausted_at")
                exhausted_at = self._parse_local(exhausted_raw)
            accounts[account_id] = _AccountState(
                day_key=day_key,
                played_seconds=played,
                event_ids=events,
                exhausted_at=exhausted_at,
            )
        return accounts

    def _validate_sessions(
            self, raw_sessions: dict, accounts: dict) -> dict:
        sessions: dict[str, _SessionState] = {}
        for session_id, raw in raw_sessions.items():
            if not isinstance(session_id, str) or not session_id:
                raise PlaytimeError(SNAPSHOT_INVALID, "session_id")
            if not isinstance(raw, dict):
                raise PlaytimeError(SNAPSHOT_INVALID, "session")
            required = {
                "account_id", "character_id", "started_at",
                "budget_at_start", "ended", "overflow_seconds",
            }
            if not required.issubset(raw):
                raise PlaytimeError(SNAPSHOT_INVALID, "session_fields")
            account_id = raw["account_id"]
            character_id = raw["character_id"]
            started_at = raw["started_at"]
            if (not isinstance(account_id, str) or not account_id
                    or account_id not in accounts):
                raise PlaytimeError(SNAPSHOT_INVALID, "session_account")
            if not isinstance(character_id, str) or not character_id:
                raise PlaytimeError(
                    SNAPSHOT_INVALID, "session_character")
            if not isinstance(started_at, str) or not started_at:
                raise PlaytimeError(
                    SNAPSHOT_INVALID, "session_started_at")
            started_local = self._parse_local(started_at)
            budget_at_start = raw["budget_at_start"]
            if not _is_int(budget_at_start) or budget_at_start < 0:
                raise PlaytimeError(
                    SNAPSHOT_INVALID, "budget_at_start")
            ended = raw["ended"]
            if not isinstance(ended, bool):
                raise PlaytimeError(SNAPSHOT_INVALID, "ended")
            overflow = raw["overflow_seconds"]
            if not _is_int(overflow) or overflow < 0:
                raise PlaytimeError(
                    SNAPSHOT_INVALID, "overflow_seconds")
            sessions[session_id] = _SessionState(
                session_id=session_id,
                account_id=account_id,
                character_id=character_id,
                started_at=started_at,
                started_at_local=started_local,
                budget_at_start=budget_at_start,
                ended=ended,
                overflow_seconds=overflow,
            )
        return sessions

    def _validate_maintenance(
            self, raw_windows: list) -> list[_MaintenanceWindow]:
        windows: list[_MaintenanceWindow] = []
        for raw in raw_windows:
            if (not isinstance(raw, (list, tuple))
                    or len(raw) != 2):
                raise PlaytimeError(SNAPSHOT_INVALID, "maintenance_entry")
            start_text, end_text = raw
            if (not isinstance(start_text, str) or not start_text
                    or not isinstance(end_text, str) or not end_text):
                raise PlaytimeError(SNAPSHOT_INVALID, "maintenance_text")
            start_local = self._parse_local(start_text)
            end_local = self._parse_local(end_text)
            if start_local >= end_local:
                raise PlaytimeError(SNAPSHOT_INVALID, "maintenance_window")
            windows.append(_MaintenanceWindow(
                start_local, end_local, start_text, end_text))
        return self._merge_windows(windows)

    @staticmethod
    def _validate_stats(raw_stats: dict) -> dict:
        if set(raw_stats) != set(STAT_KEYS):
            raise PlaytimeError(SNAPSHOT_INVALID, "stats_keys")
        stats = {}
        for key in STAT_KEYS:
            value = raw_stats[key]
            if not _is_int(value) or value < 0:
                raise PlaytimeError(SNAPSHOT_INVALID, key)
            stats[key] = value
        return stats


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_text(value: object, field_name: str) -> None:
    if not isinstance(value, str) or not value:
        raise PlaytimeError(INVALID, field_name)


def _parse_clock(value: object, field_name: str) -> int:
    if not isinstance(value, str):
        raise PlaytimeError(INVALID, field_name)
    parts = value.split(":")
    if len(parts) not in (2, 3):
        raise PlaytimeError(INVALID, field_name)
    try:
        hour, minute = int(parts[0]), int(parts[1])
        second = int(parts[2]) if len(parts) == 3 else 0
    except ValueError as exc:
        raise PlaytimeError(INVALID, field_name) from exc
    if not (0 <= hour < 24 and 0 <= minute < 60 and 0 <= second < 60):
        raise PlaytimeError(INVALID, field_name)
    return hour * 3600 + minute * 60 + second
