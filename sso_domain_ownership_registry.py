"""SSO email domain ownership registry.

Maps an email domain to the tenant that proved control of it over DNS TXT, so
login requests for that domain can be routed to the right IdP. Covers challenge
issuance, one-shot verification, contention, grace review and release.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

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

    def start_verification(self, *, tenant: str, domain: str, now=None) -> VerificationChallenge:
        raise NotImplementedError

    def verify_domain(self, *, tenant: str, domain: str, challenge_id: str,
                      txt_records, now=None) -> OwnershipRecord:
        raise NotImplementedError

    def ownership_for(self, domain: str) -> str | None:
        raise NotImplementedError

    def history_for(self, domain: str) -> list[OwnershipRecord]:
        raise NotImplementedError

    def release_domain(self, *, tenant: str, domain: str, now=None) -> int:
        raise NotImplementedError

    def renew_domain(self, *, tenant: str, domain: str, now=None) -> OwnershipRecord:
        raise NotImplementedError

    def mark_record_missing(self, *, domain: str, now=None) -> OwnershipRecord:
        raise NotImplementedError

    def resolve_contention(self, *, domain: str, now=None) -> dict:
        raise NotImplementedError

    def domain_state(self, domain: str) -> dict:
        raise NotImplementedError

    def records_for_tenant(self, tenant: str) -> list[str]:
        raise NotImplementedError

    def is_cooling_down(self, domain: str, now=None) -> bool:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
