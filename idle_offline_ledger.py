"""Idle-mode offline reward ledger: clamped duration, warehouse cap and mail fallback.

The ledger keeps one heartbeat per account, settles the offline span from
server time, and stores the pending balance per settlement session so that a
replayed claim can be answered without touching the warehouse twice. Anything
that does not fit into the warehouse is booked as a make-up mail instead of
being dropped.
"""

from __future__ import annotations

import dataclasses
import copy
import threading
from dataclasses import dataclass


class IdleError(ValueError):
    """Raised when an idle reward operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class OfflineSettlement:
    account: str
    session_id: str
    minutes: int
    gold: int
    material: int
    total_gold: int
    total_material: int


@dataclass(frozen=True)
class ClaimRecord:
    account: str
    session_id: str
    gold_stored: int
    material_stored: int
    gold_mailed: int
    material_mailed: int
    applied: bool


@dataclass(frozen=True)
class MailRecord:
    account: str
    mail_id: str
    gold: int
    material: int
    reason: str


class IdleOfflineLedger:
    """Settle offline income, store it under a hard warehouse cap, claim by session."""

    def __init__(self, *, gold_per_minute: int = 10, material_per_minute: int = 2,
                 max_offline_minutes: int = 720, warehouse_capacity: int = 5000,
                 clock=None) -> None:
        self.gold_per_minute = gold_per_minute
        self.material_per_minute = material_per_minute
        self.max_offline_minutes = max_offline_minutes
        self.warehouse_capacity = warehouse_capacity
        self._clock = clock
        self._lock = threading.RLock()

        # account -> {last_heartbeat, warehouse_gold, warehouse_material,
        #             total_gold, total_material, mails}
        self._accounts: dict[str, dict] = {}
        # session_id -> settlement payload (one session per account)
        self._sessions: dict[str, dict] = {}
        # session_id -> truth ClaimRecord produced by the first applied claim
        self._ledger: dict[str, ClaimRecord] = {}
        self._mail_seq = 0
        self._stats = {
            "heartbeats": 0,
            "settlements": 0,
            "settlement_replays": 0,
            "claims": 0,
            "claim_replays": 0,
            "mails_issued": 0,
            "restores": 0,
        }

    @staticmethod
    def _require_text(value: object) -> str:
        if not isinstance(value, str) or not value.strip():
            raise IdleError("IDLE_INVALID_REQUEST", {"value": value})
        return value

    def _state_of(self, account: str) -> dict:
        state = self._accounts.get(account)
        if state is None:
            state = {
                "last_heartbeat": 0,
                "last_login_session": None,
                "warehouse_gold": 0,
                "warehouse_material": 0,
                "total_gold": 0,
                "total_material": 0,
                "mails": [],
            }
            self._accounts[account] = state
        return state

    @staticmethod
    def _replay(record: ClaimRecord) -> ClaimRecord:
        return ClaimRecord(
            account=record.account,
            session_id=record.session_id,
            gold_stored=record.gold_stored,
            material_stored=record.material_stored,
            gold_mailed=record.gold_mailed,
            material_mailed=record.material_mailed,
            applied=False,
        )

    def heartbeat(self, account: str, *, now: int) -> int:
        self._require_text(account)
        with self._lock:
            state = self._state_of(account)
            previous = state["last_heartbeat"]
            state["last_heartbeat"] = now
            self._stats["heartbeats"] += 1
            return previous

    def login(self, account: str, character: str, *, now: int,
              reported_minutes: int | None = None) -> OfflineSettlement:
        self._require_text(account)
        self._require_text(character)
        with self._lock:
            state = self._state_of(account)
            # Session id derives from the account-level heartbeat mark taken
            # before settlement, so a second character logging in against the
            # same mark replays the first character's settlement instead of
            # double booking the same offline span.
            return self._settle_locked(
                account,
                "login:%s:%s" % (account, state["last_heartbeat"]),
                now,
                reported_minutes,
            )

    def settle_offline(self, account: str, session_id: str, *, now: int,
                       reported_minutes: int | None = None) -> OfflineSettlement:
        self._require_text(account)
        self._require_text(session_id)
        with self._lock:
            return self._settle_locked(account, session_id, now, reported_minutes)

    def _settle_locked(self, account: str, session_id: str, now: int,
                       reported_minutes: int | None) -> OfflineSettlement:
        state = self._state_of(account)
        mark = state["last_heartbeat"]
        is_login_session = session_id.startswith("login:%s:" % account)
        # Server time only: negative deltas (clock rollback) clamp to zero and
        # the client-reported duration is never consulted.
        delta = max(0, now - mark)
        minutes = min(delta // 60, self.max_offline_minutes)
        # A login covering no new offline time (a second character logging in
        # right after the first, or a clock rollback) replays the account's
        # previous login settlement, so one account is never settled twice for
        # the same offline span.
        if is_login_session and minutes == 0 and state["last_login_session"] is not None:
            session_id = state["last_login_session"]

        existing = self._sessions.get(session_id)
        if existing is not None:
            self._stats["settlement_replays"] += 1
            return OfflineSettlement(
                account=existing["account"],
                session_id=existing["session_id"],
                minutes=existing["minutes"],
                gold=existing["gold"],
                material=existing["material"],
                total_gold=existing["total_gold"],
                total_material=existing["total_material"],
            )

        gold = minutes * self.gold_per_minute
        material = minutes * self.material_per_minute

        state["last_heartbeat"] = now
        state["total_gold"] += gold
        state["total_material"] += material

        settlement = OfflineSettlement(
            account=account,
            session_id=session_id,
            minutes=minutes,
            gold=gold,
            material=material,
            total_gold=state["total_gold"],
            total_material=state["total_material"],
        )
        self._sessions[session_id] = {
            "account": account,
            "session_id": session_id,
            "minutes": minutes,
            "gold": gold,
            "material": material,
            "total_gold": state["total_gold"],
            "total_material": state["total_material"],
            "claimed": False,
        }
        if is_login_session:
            state["last_login_session"] = session_id
        self._stats["settlements"] += 1
        return settlement

    def claim(self, account: str, session_id: str) -> ClaimRecord:
        self._require_text(account)
        self._require_text(session_id)
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                raise IdleError(
                    "IDLE_UNKNOWN_SESSION",
                    {"account": account, "session_id": session_id},
                )

            truth = self._ledger.get(session_id)
            if truth is not None:
                self._stats["claim_replays"] += 1
                return self._replay(truth)

            state = self._state_of(account)
            pending_gold = session["gold"]
            pending_material = session["material"]

            # Capacity is denominated in gold only; materials never displace
            # gold and are always fully stored.
            room = max(0, self.warehouse_capacity - state["warehouse_gold"])
            gold_stored = min(pending_gold, room)
            gold_mailed = pending_gold - gold_stored
            material_stored = pending_material
            material_mailed = 0

            state["warehouse_gold"] += gold_stored
            state["warehouse_material"] += material_stored
            # Every pending coin is accounted for: stored when it fits,
            # otherwise preserved as a traceable make-up mail, so nothing is
            # left dangling and a replay cannot move anything twice.
            session["gold"] = 0
            session["material"] = 0
            session["claimed"] = True

            if gold_mailed or material_mailed:
                self._mail_seq += 1
                mail = MailRecord(
                    account=account,
                    mail_id="mail-%d" % self._mail_seq,
                    gold=gold_mailed,
                    material=material_mailed,
                    reason="warehouse_capacity",
                )
                state["mails"].append(mail)
                self._stats["mails_issued"] += 1

            record = ClaimRecord(
                account=account,
                session_id=session_id,
                gold_stored=gold_stored,
                material_stored=material_stored,
                gold_mailed=gold_mailed,
                material_mailed=material_mailed,
                applied=True,
            )
            self._ledger[session_id] = record
            self._stats["claims"] += 1
            return record

    def pending(self, account: str) -> dict:
        self._require_text(account)
        with self._lock:
            gold = 0
            material = 0
            for session in self._sessions.values():
                if session["account"] == account:
                    gold += session["gold"]
                    material += session["material"]
            return {"gold": gold, "material": material}

    def mailbox(self, account: str) -> list[MailRecord]:
        self._require_text(account)
        with self._lock:
            state = self._accounts.get(account)
            if state is None:
                return []
            return list(state["mails"])

    def capacity_remaining(self, account: str) -> int:
        self._require_text(account)
        with self._lock:
            state = self._accounts.get(account)
            stored = state["warehouse_gold"] if state is not None else 0
            return max(0, self.warehouse_capacity - stored)

    def account_view(self, account: str) -> dict:
        self._require_text(account)
        with self._lock:
            state = self._accounts.get(account)
            pending = self.pending(account)
            return {
                "warehouse_gold": state["warehouse_gold"] if state else 0,
                "warehouse_material": state["warehouse_material"] if state else 0,
                "pending_gold": pending["gold"],
                "pending_material": pending["material"],
            }

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": 1,
                "accounts": copy.deepcopy(self._accounts),
                "sessions": copy.deepcopy(self._sessions),
                "ledger": {
                    session_id: dataclasses.asdict(record)
                    for session_id, record in self._ledger.items()
                },
                "stats": copy.deepcopy(self._stats),
            }

    def restore(self, state: dict) -> None:
        self._validate_snapshot(state)
        candidate = copy.deepcopy(state)
        with self._lock:
            live_stats = self._stats
            self._accounts = candidate["accounts"]
            self._sessions = candidate["sessions"]
            self._ledger = {
                session_id: ClaimRecord(**payload)
                for session_id, payload in candidate["ledger"].items()
            }
            self._stats = candidate["stats"]
            self._mail_seq = len([
                mail
                for account_state in self._accounts.values()
                for mail in account_state["mails"]
            ])
            # Restore count tracks process lifetime: keep the live counter
            # instead of whatever number happened to be baked into the state.
            self._stats["restores"] = live_stats["restores"] + 1

    def _validate_snapshot(self, state: object) -> None:
        required = {"version", "accounts", "sessions", "ledger", "stats"}
        if not isinstance(state, dict) or not required.issubset(state):
            raise IdleError("IDLE_SNAPSHOT_INVALID", {"reason": "missing_keys"})
        if not isinstance(state["version"], int):
            raise IdleError("IDLE_SNAPSHOT_INVALID", {"reason": "bad_version"})
        if not isinstance(state["accounts"], dict):
            raise IdleError("IDLE_SNAPSHOT_INVALID", {"reason": "bad_accounts"})
        if not isinstance(state["sessions"], dict):
            raise IdleError("IDLE_SNAPSHOT_INVALID", {"reason": "bad_sessions"})
        if not isinstance(state["ledger"], dict):
            raise IdleError("IDLE_SNAPSHOT_INVALID", {"reason": "bad_ledger"})
        if not isinstance(state["stats"], dict):
            raise IdleError("IDLE_SNAPSHOT_INVALID", {"reason": "bad_stats"})

        account_fields = {
            "last_heartbeat", "last_login_session", "warehouse_gold", "warehouse_material",
            "total_gold", "total_material", "mails",
        }
        for account, account_state in state["accounts"].items():
            if not isinstance(account, str) or not isinstance(account_state, dict):
                raise IdleError(
                    "IDLE_SNAPSHOT_INVALID", {"reason": "bad_account", "account": account}
                )
            if not account_fields.issubset(account_state):
                raise IdleError(
                    "IDLE_SNAPSHOT_INVALID",
                    {"reason": "bad_account_fields", "account": account},
                )
            if not isinstance(account_state["mails"], list):
                raise IdleError(
                    "IDLE_SNAPSHOT_INVALID",
                    {"reason": "bad_mails", "account": account},
                )

        session_fields = {
            "account", "session_id", "minutes", "gold", "material",
            "total_gold", "total_material", "claimed",
        }
        for session_id, session in state["sessions"].items():
            if not isinstance(session_id, str) or not isinstance(session, dict):
                raise IdleError(
                    "IDLE_SNAPSHOT_INVALID", {"reason": "bad_session", "session_id": session_id}
                )
            if not session_fields.issubset(session):
                raise IdleError(
                    "IDLE_SNAPSHOT_INVALID",
                    {"reason": "bad_session_fields", "session_id": session_id},
                )

        claim_fields = {
            "account", "session_id", "gold_stored", "material_stored",
            "gold_mailed", "material_mailed", "applied",
        }
        for session_id, payload in state["ledger"].items():
            if not isinstance(session_id, str) or not isinstance(payload, dict):
                raise IdleError(
                    "IDLE_SNAPSHOT_INVALID", {"reason": "bad_claim", "session_id": session_id}
                )
            if not claim_fields.issubset(payload):
                raise IdleError(
                    "IDLE_SNAPSHOT_INVALID",
                    {"reason": "bad_claim_fields", "session_id": session_id},
                )

        for key in self._STAT_KEYS:
            if key not in state["stats"]:
                raise IdleError(
                    "IDLE_SNAPSHOT_INVALID", {"reason": "bad_stats_fields", "key": key}
                )

    _STAT_KEYS = frozenset({
        "heartbeats",
        "settlements",
        "settlement_replays",
        "claims",
        "claim_replays",
        "mails_issued",
        "restores",
    })

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
