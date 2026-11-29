"""SSO email domain ownership registry.

Maps an email domain to the tenant that proved control of it over DNS TXT, so
login requests for that domain can be routed to the right IdP. Covers challenge
issuance, one-shot verification, contention, grace review and release.
"""

from __future__ import annotations

import re
import secrets
import threading
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone

STATE_UNVERIFIED = "unverified"
STATE_VERIFIED = "verified"
STATE_GRACE = "grace"
STATE_RELEASED = "released"

CHALLENGE_PREFIX = "gsb-verify-"
CHALLENGE_TTL_SECONDS = 900
REVIEW_INTERVAL_SECONDS = 2592000
DEFAULT_GRACE_SECONDS = 604800
DEFAULT_ATTEMPT_LIMIT = 5
DEFAULT_COOLDOWN_SECONDS = 3600
DEFAULT_MAX_DOMAINS_PER_TENANT = 50
STATE_VERSION = 1

_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_ACTIVE_STATES = (STATE_VERIFIED, STATE_GRACE)
_STAT_KEYS = ("challenges_issued", "verified", "contested", "mismatched",
              "released", "renewed", "grace_entered", "resolved")


def _normalize_domain(domain: object) -> str:
    """Lowercase, strip trailing dot, reject non-ASCII and illegal labels.

    Non-ASCII (Unicode) spellings are refused, so a name can only ever be
    registered under its ASCII/punycode spelling and the two can never
    diverge into separate ownership entries.
    """
    if not isinstance(domain, str):
        raise DomainOwnershipError("DOMAIN_INVALID")
    candidate = domain.strip().lower().rstrip(".")
    if not candidate or len(candidate) > 253:
        raise DomainOwnershipError("DOMAIN_INVALID")
    try:
        candidate.encode("ascii")
    except UnicodeEncodeError:
        raise DomainOwnershipError("DOMAIN_INVALID")
    for label in candidate.split("."):
        if not _LABEL_RE.match(label):
            raise DomainOwnershipError("DOMAIN_INVALID")
    return candidate


def _parse_ts(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


class DomainOwnershipError(ValueError):
    """Refused domain ownership operation."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class VerificationChallenge:
    challenge_id: str
    tenant: str
    domain: str
    expected_value: str
    issued_at: str
    expires_at: str
    consumed: bool


@dataclass(frozen=True)
class OwnershipRecord:
    domain: str
    tenant: str
    state: str
    verified_at: str | None
    review_due_at: str | None
    grace_until: str | None
    released_at: str | None


class DomainOwnershipRegistry:
    """Ownership epochs per domain plus the routing view and contention state."""

    def __init__(self, *, attempt_limit: int = DEFAULT_ATTEMPT_LIMIT,
                 cooldown_seconds: int = DEFAULT_COOLDOWN_SECONDS,
                 grace_seconds: int = DEFAULT_GRACE_SECONDS,
                 review_interval_seconds: int = REVIEW_INTERVAL_SECONDS,
                 max_domains_per_tenant: int = DEFAULT_MAX_DOMAINS_PER_TENANT,
                 clock=None) -> None:
        self.attempt_limit = attempt_limit
        self.cooldown_seconds = cooldown_seconds
        self.grace_seconds = grace_seconds
        self.review_interval_seconds = review_interval_seconds
        self.max_domains_per_tenant = max_domains_per_tenant
        self._clock = clock
        self._lock = threading.RLock()
        self._history: dict[str, list[OwnershipRecord]] = {}
        self._challenges: dict[str, VerificationChallenge] = {}
        self._challenge_seq = 0
        self._failures: dict[str, int] = {}
        self._cooldowns: dict[str, str] = {}
        self._contentions: dict[str, list[dict]] = {}
        self._stats = {key: 0 for key in _STAT_KEYS}

    # ------------------------------------------------------------------
    # internal helpers (must be called with the lock held)
    # ------------------------------------------------------------------

    def _now(self, now=None) -> datetime:
        if now is None:
            if self._clock is not None:
                now = self._clock()
            else:
                return datetime.now(timezone.utc)
        if isinstance(now, datetime):
            return now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        return _parse_ts(now)

    def _current_record(self, domain: str) -> OwnershipRecord | None:
        rows = self._history.get(domain)
        return rows[-1] if rows else None

    def _active_record(self, domain: str) -> OwnershipRecord | None:
        record = self._current_record(domain)
        if record is not None and record.state in _ACTIVE_STATES:
            return record
        return None

    def _tenant_domain_count(self, tenant: str) -> int:
        return sum(
            1 for rows in self._history.values()
            if rows and rows[-1].state in _ACTIVE_STATES and rows[-1].tenant == tenant
        )

    def _refresh_cooldown(self, domain: str, now: datetime) -> None:
        until = self._cooldowns.get(domain)
        if until is not None and _parse_ts(until) <= now:
            del self._cooldowns[domain]
            self._failures[domain] = 0

    def _is_cooling(self, domain: str, now: datetime) -> bool:
        self._refresh_cooldown(domain, now)
        return domain in self._cooldowns

    def _register_failure(self, domain: str, now: datetime) -> None:
        self._failures[domain] = self._failures.get(domain, 0) + 1
        self._stats["mismatched"] += 1
        if self._failures[domain] >= self.attempt_limit:
            until = now + timedelta(seconds=self.cooldown_seconds)
            self._cooldowns[domain] = until.isoformat()
            raise DomainOwnershipError("DOMAIN_COOLDOWN")
        raise DomainOwnershipError("DOMAIN_TXT_MISMATCH")

    # ------------------------------------------------------------------
    # challenge issuance and verification
    # ------------------------------------------------------------------

    def start_verification(self, *, tenant: str, domain: str, now=None) -> VerificationChallenge:
        with self._lock:
            name = _normalize_domain(domain)
            moment = self._now(now)
            if self._is_cooling(name, moment):
                raise DomainOwnershipError("DOMAIN_COOLDOWN")
            current = self._active_record(name)
            if (current is None or current.tenant != tenant) and \
                    self._tenant_domain_count(tenant) >= self.max_domains_per_tenant:
                raise DomainOwnershipError("DOMAIN_CAPACITY_EXCEEDED")
            self._challenge_seq += 1
            challenge = VerificationChallenge(
                challenge_id="ch-%06d" % self._challenge_seq,
                tenant=tenant,
                domain=name,
                expected_value=CHALLENGE_PREFIX + secrets.token_hex(12),
                issued_at=moment.isoformat(),
                expires_at=(moment + timedelta(seconds=CHALLENGE_TTL_SECONDS)).isoformat(),
                consumed=False,
            )
            self._challenges[challenge.challenge_id] = challenge
            self._stats["challenges_issued"] += 1
            return challenge

    def verify_domain(self, *, tenant: str, domain: str, challenge_id: str,
                      txt_records, now=None) -> OwnershipRecord:
        with self._lock:
            name = _normalize_domain(domain)
            moment = self._now(now)
            if self._is_cooling(name, moment):
                raise DomainOwnershipError("DOMAIN_COOLDOWN")
            challenge = self._challenges.get(challenge_id)
            if challenge is None or challenge.tenant != tenant or challenge.domain != name:
                raise DomainOwnershipError("DOMAIN_CHALLENGE_UNKNOWN")
            if challenge.consumed:
                raise DomainOwnershipError("DOMAIN_CHALLENGE_CONSUMED")
            if moment > _parse_ts(challenge.expires_at):
                raise DomainOwnershipError("DOMAIN_CHALLENGE_EXPIRED")
            records = txt_records or []
            if not any(isinstance(row, str) and row == challenge.expected_value
                       for row in records):
                self._register_failure(name, moment)
            current = self._active_record(name)
            if current is not None and current.tenant != tenant:
                self._challenges[challenge_id] = replace(challenge, consumed=True)
                self._contentions.setdefault(name, []).append({
                    "tenant": tenant,
                    "challenge_id": challenge_id,
                    "submitted_at": moment.isoformat(),
                })
                self._stats["contested"] += 1
                raise DomainOwnershipError("DOMAIN_CONTESTED")
            self._challenges[challenge_id] = replace(challenge, consumed=True)
            record = OwnershipRecord(
                domain=name,
                tenant=tenant,
                state=STATE_VERIFIED,
                verified_at=moment.isoformat(),
                review_due_at=(moment + timedelta(
                    seconds=self.review_interval_seconds)).isoformat(),
                grace_until=None,
                released_at=None,
            )
            self._history.setdefault(name, []).append(record)
            self._failures[name] = 0
            self._cooldowns.pop(name, None)
            self._stats["verified"] += 1
            return record

    def ownership_for(self, domain: str) -> str | None:
        with self._lock:
            name = _normalize_domain(domain)
            record = self._active_record(name)
            return record.tenant if record is not None else None

    def history_for(self, domain: str) -> list[OwnershipRecord]:
        with self._lock:
            name = _normalize_domain(domain)
            return list(self._history.get(name, []))

    def release_domain(self, *, tenant: str, domain: str, now=None) -> int:
        with self._lock:
            name = _normalize_domain(domain)
            moment = self._now(now)
            record = self._active_record(name)
            if record is None or record.tenant != tenant:
                raise DomainOwnershipError("DOMAIN_NOT_OWNER")
            released = replace(record, state=STATE_RELEASED,
                               released_at=moment.isoformat())
            self._history[name][-1] = released
            self._stats["released"] += 1
            return 1

    def renew_domain(self, *, tenant: str, domain: str, now=None) -> OwnershipRecord:
        with self._lock:
            name = _normalize_domain(domain)
            moment = self._now(now)
            record = self._active_record(name)
            if record is None or record.tenant != tenant:
                raise DomainOwnershipError("DOMAIN_NOT_OWNER")
            renewed = replace(
                record,
                state=STATE_VERIFIED,
                review_due_at=(moment + timedelta(
                    seconds=self.review_interval_seconds)).isoformat(),
                grace_until=None,
            )
            self._history[name][-1] = renewed
            self._stats["renewed"] += 1
            return renewed

    def mark_record_missing(self, *, domain: str, now=None) -> OwnershipRecord:
        with self._lock:
            name = _normalize_domain(domain)
            moment = self._now(now)
            record = self._active_record(name)
            if record is None:
                raise DomainOwnershipError("DOMAIN_NOT_OWNER")
            if record.state == STATE_GRACE:
                return record
            grace = replace(
                record,
                state=STATE_GRACE,
                grace_until=(moment + timedelta(seconds=self.grace_seconds)).isoformat(),
            )
            self._history[name][-1] = grace
            self._stats["grace_entered"] += 1
            return grace

    def resolve_contention(self, *, domain: str, now=None) -> dict:
        with self._lock:
            name = _normalize_domain(domain)
            moment = self._now(now)
            contenders = [entry["tenant"] for entry in self._contentions.get(name, [])]
            record = self._active_record(name)
            result = {
                "domain": name,
                "tenant": record.tenant if record is not None else None,
                "contenders": contenders,
                "resolved": False,
            }
            if not contenders:
                return result
            if record is not None:
                grace_expired = (
                    record.state == STATE_GRACE
                    and record.grace_until is not None
                    and moment > _parse_ts(record.grace_until)
                )
                if not grace_expired:
                    return result
                released = replace(record, state=STATE_RELEASED,
                                   released_at=moment.isoformat())
                self._history[name][-1] = released
            self._contentions[name] = []
            self._stats["resolved"] += 1
            result["resolved"] = True
            result["tenant"] = None
            return result

    def domain_state(self, domain: str) -> dict:
        with self._lock:
            name = _normalize_domain(domain)
            record = self._current_record(name)
            active = record if record is not None and record.state in _ACTIVE_STATES else None
            return {
                "domain": name,
                "state": record.state if record is not None else STATE_UNVERIFIED,
                "tenant": active.tenant if active is not None else None,
                "verified_at": record.verified_at if record is not None else None,
                "review_due_at": active.review_due_at if active is not None else None,
                "grace_until": active.grace_until if active is not None else None,
                "attempt_failures": self._failures.get(name, 0),
                "cooling_down_until": self._cooldowns.get(name),
            }

    def records_for_tenant(self, tenant: str) -> list[str]:
        with self._lock:
            return sorted(
                name for name, rows in self._history.items()
                if rows and rows[-1].state in _ACTIVE_STATES
                and rows[-1].tenant == tenant
            )

    def is_cooling_down(self, domain: str, now=None) -> bool:
        with self._lock:
            name = _normalize_domain(domain)
            return self._is_cooling(name, self._now(now))

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": STATE_VERSION,
                "records": {
                    "history": {name: [asdict(row) for row in rows]
                                for name, rows in self._history.items()},
                    "contentions": deepcopy(self._contentions),
                },
                "challenges": {
                    "seq": self._challenge_seq,
                    "items": {cid: asdict(ch)
                              for cid, ch in self._challenges.items()},
                },
                "failures": deepcopy(self._failures),
                "cooldowns": deepcopy(self._cooldowns),
                "stats": deepcopy(self._stats),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                if not isinstance(state, dict) or state.get("version") != STATE_VERSION:
                    raise ValueError
                records = state["records"]
                challenges = state["challenges"]
                failures = state["failures"]
                cooldowns = state["cooldowns"]
                stats = state["stats"]
                history = {
                    str(name): [OwnershipRecord(**row) for row in rows]
                    for name, rows in records["history"].items()
                }
                contentions = {
                    str(name): [dict(entry) for entry in entries]
                    for name, entries in records.get("contentions", {}).items()
                }
                items = {
                    str(cid): VerificationChallenge(**row)
                    for cid, row in challenges["items"].items()
                }
                seq = int(challenges["seq"])
                new_failures = {str(name): int(count)
                                for name, count in failures.items()}
                new_cooldowns = {str(name): str(until)
                                 for name, until in cooldowns.items()}
                new_stats = {key: int(stats.get(key, 0)) for key in _STAT_KEYS}
            except (KeyError, TypeError, ValueError, AttributeError):
                raise DomainOwnershipError("DOMAIN_SNAPSHOT_INVALID")
            self._history = history
            self._contentions = contentions
            self._challenges = items
            self._challenge_seq = seq
            self._failures = new_failures
            self._cooldowns = new_cooldowns
            self._stats = new_stats

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
