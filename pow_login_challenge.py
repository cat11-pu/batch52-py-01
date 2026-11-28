"""Login proof-of-work gate: adaptive difficulty, single-use challenges, dual quota."""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
import uuid
from dataclasses import dataclass


class PowError(ValueError):
    """Raised when the gate refuses to issue a challenge."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def work_digest(challenge_id: str, salt: str, solution: str) -> int:
    """Return the 256-bit work value for a solution candidate."""
    material = "%s:%s:%s" % (challenge_id, salt, solution)
    return int(hashlib.sha256(material.encode("utf-8")).hexdigest(), 16)


def leading_zero_bits(value: int, width: int = 256) -> int:
    """Count the leading zero bits of an integer read as a big-endian value."""
    width = int(width)
    if width <= 0:
        return 0
    value = int(value)
    if value <= 0:
        return width if value == 0 else 0
    return max(0, width - value.bit_length())


@dataclass(frozen=True)
class Challenge:
    challenge_id: str
    account: str
    source: str
    difficulty: int
    salt: str
    issued_at: int
    expires_at: int


@dataclass(frozen=True)
class VerifyOutcome:
    accepted: bool
    code: str
    difficulty: int
    challenge_id: str


class ProofOfWorkLoginGate:
    """Issue, verify and account for login proof-of-work challenges."""

    _VERSION = 1
    _STAT_KEYS = ("issued", "accepted", "rejected", "purged", "failures")

    def __init__(
        self,
        *,
        base_difficulty: int = 4,
        max_difficulty: int = 20,
        challenge_ttl: int = 60,
        account_limit: int = 5,
        source_limit: int = 20,
        clock=None,
    ) -> None:
        self.base_difficulty = int(base_difficulty)
        self.max_difficulty = int(max_difficulty)
        self.challenge_ttl = int(challenge_ttl)
        self.account_limit = int(account_limit)
        self.source_limit = int(source_limit)
        self._clock = clock
        self._lock = threading.RLock()
        self._challenges: dict[str, Challenge] = {}
        self._consumed: dict[str, Challenge] = {}
        self._account_index: dict[str, set[str]] = {}
        self._source_index: dict[str, set[str]] = {}
        self._consecutive_failures = 0
        self._stats = {key: 0 for key in self._STAT_KEYS}

    def issue_challenge(self, account: str, source: str, now=None) -> Challenge:
        if not self._valid_identity(account) or not self._valid_identity(source):
            raise PowError("invalid_request")

        issued_at = self._now(now)
        with self._lock:
            if self._indexed_count(self._account_index.get(account), issued_at) >= self.account_limit:
                raise PowError("quota_account")
            if self._indexed_count(self._source_index.get(source), issued_at) >= self.source_limit:
                raise PowError("quota_source")

            challenge_id = self._new_challenge_id()
            challenge = Challenge(
                challenge_id=challenge_id,
                account=account,
                source=source,
                difficulty=self._difficulty_locked(),
                salt=secrets.token_hex(16),
                issued_at=issued_at,
                expires_at=issued_at + self.challenge_ttl,
            )
            self._challenges[challenge_id] = challenge
            self._account_index.setdefault(account, set()).add(challenge_id)
            self._source_index.setdefault(source, set()).add(challenge_id)
            self._stats["issued"] += 1
            return challenge

    def verify_solution(self, challenge_id: str, solution: str, now=None) -> VerifyOutcome:
        lookup_id = challenge_id if isinstance(challenge_id, str) else str(challenge_id)
        checked_at = self._now(now)

        with self._lock:
            consumed = self._consumed.get(lookup_id)
            if consumed is not None:
                self._stats["rejected"] += 1
                return VerifyOutcome(
                    accepted=False,
                    code="challenge_consumed",
                    difficulty=consumed.difficulty,
                    challenge_id=lookup_id,
                )

            challenge = self._challenges.get(lookup_id)
            if challenge is None:
                self._stats["rejected"] += 1
                return VerifyOutcome(
                    accepted=False,
                    code="challenge_unknown",
                    difficulty=self._difficulty_locked(),
                    challenge_id=lookup_id,
                )

            if checked_at >= challenge.expires_at:
                self._stats["rejected"] += 1
                return VerifyOutcome(
                    accepted=False,
                    code="challenge_expired",
                    difficulty=challenge.difficulty,
                    challenge_id=lookup_id,
                )

            if challenge.difficulty > 0:
                digest = work_digest(challenge.challenge_id, challenge.salt, solution)
                if leading_zero_bits(digest) < challenge.difficulty:
                    self._stats["rejected"] += 1
                    return VerifyOutcome(
                        accepted=False,
                        code="insufficient_work",
                        difficulty=challenge.difficulty,
                        challenge_id=lookup_id,
                    )

            self._remove_active_locked(challenge)
            self._consumed[lookup_id] = challenge
            self._stats["accepted"] += 1
            return VerifyOutcome(
                accepted=True,
                code="ok",
                difficulty=challenge.difficulty,
                challenge_id=lookup_id,
            )

    def record_failure(self) -> int:
        with self._lock:
            self._consecutive_failures += 1
            self._stats["failures"] += 1
            return self._difficulty_locked()

    def record_success(self) -> int:
        with self._lock:
            self._consecutive_failures = 0
            return self._difficulty_locked()

    def current_difficulty(self) -> int:
        with self._lock:
            return self._difficulty_locked()

    def quotas(self, account: str, source: str) -> dict:
        with self._lock:
            account_count = self._indexed_count(
                self._account_index.get(account) if isinstance(account, str) else None,
            )
            source_count = self._indexed_count(
                self._source_index.get(source) if isinstance(source, str) else None,
            )
            return {
                "account": account_count,
                "account_limit": self.account_limit,
                "source": source_count,
                "source_limit": self.source_limit,
            }

    def purge_expired(self, now=None) -> int:
        checked_at = self._now(now)
        with self._lock:
            expired = [
                challenge
                for challenge in self._challenges.values()
                if challenge.expires_at <= checked_at
            ]
            for challenge in expired:
                self._remove_active_locked(challenge)
            self._stats["purged"] += len(expired)
            return len(expired)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": self._VERSION,
                "challenges": {
                    challenge_id: self._challenge_payload(challenge)
                    for challenge_id, challenge in self._challenges.items()
                },
                "consumed": {
                    challenge_id: self._challenge_payload(challenge)
                    for challenge_id, challenge in self._consumed.items()
                },
                "counters": {
                    "consecutive_failures": self._consecutive_failures,
                },
                "stats": self.stats(),
            }

    def restore(self, state: dict) -> None:
        if not isinstance(state, dict):
            raise ValueError("invalid snapshot")
        if state.get("version") != self._VERSION:
            raise ValueError("unsupported snapshot version")

        raw_challenges = state.get("challenges", {})
        raw_consumed = state.get("consumed", {})
        if isinstance(raw_challenges, dict):
            challenge_items = raw_challenges.items()
        else:
            challenge_items = (
                (str(challenge.challenge_id), challenge)
                for challenge in raw_challenges
            )

        challenges: dict[str, Challenge] = {}
        for challenge_id, payload in challenge_items:
            challenge = self._challenge_from_payload(payload)
            challenges[challenge.challenge_id] = challenge

        consumed: dict[str, Challenge] = {}
        if isinstance(raw_consumed, dict):
            consumed_items = raw_consumed.items()
        else:
            consumed_items = ((str(challenge_id), None) for challenge_id in raw_consumed)
        for challenge_id, payload in consumed_items:
            if payload is None:
                continue
            challenge = self._challenge_from_payload(payload)
            consumed[challenge.challenge_id] = challenge

        for challenge_id in consumed:
            challenges.pop(challenge_id, None)

        account_index: dict[str, set[str]] = {}
        source_index: dict[str, set[str]] = {}
        for challenge_id, challenge in challenges.items():
            account_index.setdefault(challenge.account, set()).add(challenge_id)
            source_index.setdefault(challenge.source, set()).add(challenge_id)

        raw_counters = state.get("counters", {})
        consecutive_failures = int(raw_counters.get("consecutive_failures", 0))
        raw_stats = state.get("stats", {})
        stats = {
            key: int(raw_stats.get(key, 0))
            for key in self._STAT_KEYS
        }

        with self._lock:
            self._challenges = challenges
            self._consumed = consumed
            self._account_index = account_index
            self._source_index = source_index
            self._consecutive_failures = consecutive_failures
            self._stats = stats

    def stats(self) -> dict:
        with self._lock:
            result = {key: self._stats[key] for key in self._STAT_KEYS}
            result["difficulty"] = self._difficulty_locked()
            return result

    def _now(self, now) -> int:
        if now is not None:
            return int(now)
        return _epoch(self._clock)

    @staticmethod
    def _valid_identity(value: object) -> bool:
        return isinstance(value, str) and bool(value.strip())

    def _new_challenge_id(self) -> str:
        while True:
            challenge_id = uuid.uuid4().hex
            if challenge_id not in self._challenges and challenge_id not in self._consumed:
                return challenge_id

    def _difficulty_locked(self) -> int:
        difficulty = self.base_difficulty + self._consecutive_failures // 2
        return min(self.max_difficulty, difficulty)

    def _indexed_count(self, challenge_ids, now: int | None = None) -> int:
        if not challenge_ids:
            return 0
        return sum(
            1
            for challenge_id in challenge_ids
            if (
                (challenge := self._challenges.get(challenge_id)) is not None
                and challenge_id not in self._consumed
                and (now is None or challenge.expires_at > now)
            )
        )

    def _remove_active_locked(self, challenge: Challenge) -> None:
        self._challenges.pop(challenge.challenge_id, None)
        self._discard_index(self._account_index, challenge.account, challenge.challenge_id)
        self._discard_index(self._source_index, challenge.source, challenge.challenge_id)

    @staticmethod
    def _discard_index(index: dict[str, set[str]], key: str, challenge_id: str) -> None:
        challenge_ids = index.get(key)
        if challenge_ids is None:
            return
        challenge_ids.discard(challenge_id)
        if not challenge_ids:
            index.pop(key, None)

    @staticmethod
    def _challenge_payload(challenge: Challenge) -> dict:
        return {
            "challenge_id": challenge.challenge_id,
            "account": challenge.account,
            "source": challenge.source,
            "difficulty": challenge.difficulty,
            "salt": challenge.salt,
            "issued_at": challenge.issued_at,
            "expires_at": challenge.expires_at,
        }

    @staticmethod
    def _challenge_from_payload(payload) -> Challenge:
        if isinstance(payload, Challenge):
            return Challenge(
                challenge_id=payload.challenge_id,
                account=payload.account,
                source=payload.source,
                difficulty=payload.difficulty,
                salt=payload.salt,
                issued_at=payload.issued_at,
                expires_at=payload.expires_at,
            )
        return Challenge(
            challenge_id=str(payload["challenge_id"]),
            account=payload["account"],
            source=payload["source"],
            difficulty=int(payload["difficulty"]),
            salt=payload["salt"],
            issued_at=int(payload["issued_at"]),
            expires_at=int(payload["expires_at"]),
        )


def _epoch(clock) -> int:
    if clock is None:
        return int(time.time())
    return int(clock())
