"""Gear insurance policies: premium pricing, loss claims and review routing.

A policy fixes the insured value at the time it is taken out. Claims must land
inside the policy window, carry evidence, and are settled once per policy;
losses caused by self damage or an account transfer never pay out directly but
go through an operator review.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace

CAUSE_MONSTER = "monster"
CAUSE_PVP = "pvp"
CAUSE_SELF_INFLICTED = "self_inflicted"
CAUSE_TRANSFER = "transfer"
CLAIM_CAUSES = (CAUSE_MONSTER, CAUSE_PVP, CAUSE_SELF_INFLICTED, CAUSE_TRANSFER)

POLICY_ACTIVE = "active"
POLICY_CANCELLED = "cancelled"
POLICY_EXPIRED = "expired"

CLAIM_APPROVED = "approved"
CLAIM_REVIEW = "review"
CLAIM_DENIED = "denied"

SNAPSHOT_VERSION = 1
SECONDS_PER_DAY = 86_400
SECONDS_PER_MONTH = 30 * SECONDS_PER_DAY

_POLICY_STATUSES = (POLICY_ACTIVE, POLICY_CANCELLED, POLICY_EXPIRED)
_CLAIM_STATUSES = (CLAIM_APPROVED, CLAIM_REVIEW, CLAIM_DENIED)
_STAT_KEYS = (
    "insured",
    "cancelled",
    "claims",
    "approved",
    "review",
    "denied",
    "policies_expired",
    "restores",
)


class GearError(ValueError):
    """Raised when an insurance operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Policy:
    policy_id: str
    account: str
    gear_id: str
    insured_value: int
    premium: int
    starts_at: int
    expires_at: int
    status: str


@dataclass(frozen=True)
class ClaimRecord:
    claim_id: str
    account: str
    gear_id: str
    policy_id: str
    cause: str
    status: str
    payout: int
    filed_at: int
    lost_at: int


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_text(value: object) -> bool:
    return isinstance(value, str) and value != ""


def _invalid(detail: object = None) -> GearError:
    return GearError("GEAR_INVALID_REQUEST", detail)


class GearInsuranceClaim:
    """Price, cancel, claim and review gear insurance policies."""

    def __init__(self, *, max_policies_per_account: int = 8,
                 max_term_days: int = 90, monthly_depreciation_bps: int = 500,
                 clock=None) -> None:
        self.max_policies_per_account = max_policies_per_account
        self.max_term_days = max_term_days
        self.monthly_depreciation_bps = monthly_depreciation_bps
        self._clock = clock
        self._lock = threading.RLock()
        self._policies: dict[str, Policy] = {}
        self._claims: dict[str, ClaimRecord] = {}
        self._restores = 0

    @staticmethod
    def _require_account(account: object) -> None:
        if not _is_text(account):
            raise _invalid("account")

    @staticmethod
    def _require_gear(gear_id: object) -> None:
        if not _is_text(gear_id):
            raise _invalid("gear_id")

    @staticmethod
    def _require_time(value: object, field: str) -> None:
        if not _is_int(value):
            raise _invalid(field)

    def _policies_for(self, account: str, gear_id: str) -> list[Policy]:
        return [
            policy
            for policy in self._policies.values()
            if policy.account == account and policy.gear_id == gear_id
        ]

    def _latest_policy(self, account: str, gear_id: str) -> Policy | None:
        policies = self._policies_for(account, gear_id)
        return policies[-1] if policies else None

    def _active_gear_policies(self, gear_id: str,
                              now: int | None = None) -> list[Policy]:
        return [
            policy
            for policy in self._policies.values()
            if policy.gear_id == gear_id
            and policy.status == POLICY_ACTIVE
            and (now is None or policy.expires_at > now)
        ]

    def _payout_for(self, policy: Policy, lost_at: int) -> int:
        elapsed = max(0, lost_at - policy.starts_at)
        months = elapsed // SECONDS_PER_MONTH
        depreciation_bps = max(
            0,
            min(10_000, self.monthly_depreciation_bps * months),
        )
        depreciated = (
            policy.insured_value * (10_000 - depreciation_bps) // 10_000
        )
        return max(0, min(policy.insured_value, depreciated))

    def _replace_policy(self, policy: Policy, *, status: str) -> None:
        self._policies[policy.policy_id] = replace(policy, status=status)

    def _claim_id(self, account: str, gear_id: str) -> str:
        return f"{account}:{gear_id}"

    def insure(self, account: str, gear_id: str, *, market_value: int,
               term_days: int, now: int) -> Policy:
        self._require_account(account)
        self._require_gear(gear_id)
        if not _is_int(market_value) or market_value <= 0:
            raise _invalid("market_value")
        if (
            not _is_int(term_days)
            or term_days <= 0
            or term_days > self.max_term_days
        ):
            raise _invalid("term_days")
        self._require_time(now, "now")

        policy_id = f"{account}:{gear_id}:{now}"
        with self._lock:
            if policy_id in self._policies:
                raise GearError("GEAR_ALREADY_INSURED", policy_id)
            if self._active_gear_policies(gear_id, now):
                raise GearError("GEAR_ALREADY_INSURED", gear_id)

            active_count = sum(
                1
                for policy in self._policies.values()
                if policy.account == account
                and policy.status == POLICY_ACTIVE
                and policy.expires_at > now
            )
            if active_count >= self.max_policies_per_account:
                raise GearError("GEAR_POLICY_LIMIT", account)

            premium = max(1, market_value * term_days // 1000)
            policy = Policy(
                policy_id=policy_id,
                account=account,
                gear_id=gear_id,
                insured_value=market_value,
                premium=premium,
                starts_at=now,
                expires_at=now + term_days * SECONDS_PER_DAY,
                status=POLICY_ACTIVE,
            )
            self._policies[policy_id] = policy
            return policy

    def cancel(self, account: str, gear_id: str, *, now: int) -> int:
        self._require_account(account)
        self._require_gear(gear_id)
        self._require_time(now, "now")

        with self._lock:
            policy = self._latest_policy(account, gear_id)
            if (
                policy is None
                or policy.status != POLICY_ACTIVE
                or now >= policy.expires_at
            ):
                raise GearError("GEAR_NO_POLICY", f"{account}:{gear_id}")
            self._replace_policy(policy, status=POLICY_CANCELLED)
            return policy.premium

    def claim(self, account: str, gear_id: str, *, lost_at: int, now: int,
              evidence: str, cause: str = CAUSE_MONSTER) -> ClaimRecord:
        self._require_account(account)
        self._require_gear(gear_id)
        self._require_time(lost_at, "lost_at")
        self._require_time(now, "now")
        if not isinstance(evidence, str) or evidence == "":
            raise GearError("GEAR_EVIDENCE_MISSING")
        if cause not in CLAIM_CAUSES:
            raise _invalid("cause")

        claim_id = self._claim_id(account, gear_id)
        with self._lock:
            policy = self._latest_policy(account, gear_id)
            if policy is None:
                raise GearError("GEAR_NO_POLICY", f"{account}:{gear_id}")

            previous = self._claims.get(claim_id)
            if previous is not None:
                if previous.status == CLAIM_DENIED:
                    raise GearError("GEAR_CLAIM_DENIED", claim_id)
                raise GearError("GEAR_DUPLICATE_CLAIM", claim_id)

            if any(
                row.gear_id == gear_id
                and row.account != account
                and row.status in (CLAIM_APPROVED, CLAIM_REVIEW)
                for row in self._claims.values()
            ):
                raise GearError("GEAR_DUPLICATE_CLAIM", gear_id)

            if policy.status == POLICY_CANCELLED:
                raise GearError("GEAR_NO_POLICY", policy.policy_id)
            if policy.status == POLICY_EXPIRED or now > policy.expires_at:
                raise GearError("GEAR_POLICY_EXPIRED", policy.policy_id)
            if (
                lost_at < policy.starts_at
                or lost_at > policy.expires_at
            ):
                raise GearError("GEAR_LOST_OUTSIDE_POLICY", policy.policy_id)
            if now < policy.starts_at or now < lost_at:
                raise _invalid("now")

            review = cause in (CAUSE_SELF_INFLICTED, CAUSE_TRANSFER)
            record = ClaimRecord(
                claim_id=claim_id,
                account=account,
                gear_id=gear_id,
                policy_id=policy.policy_id,
                cause=cause,
                status=CLAIM_REVIEW if review else CLAIM_APPROVED,
                payout=0 if review else self._payout_for(policy, lost_at),
                filed_at=now,
                lost_at=lost_at,
            )
            self._claims[claim_id] = record
            return record

    def review(self, claim_id: str, *, verdict: str) -> ClaimRecord:
        if not _is_text(claim_id):
            raise GearError("GEAR_UNKNOWN_CLAIM", claim_id)

        with self._lock:
            claim = self._claims.get(claim_id)
            if claim is None:
                raise GearError("GEAR_UNKNOWN_CLAIM", claim_id)
            if claim.status != CLAIM_REVIEW:
                raise GearError("GEAR_CLAIM_NOT_REVIEWABLE", claim_id)
            if verdict not in ("approve", "deny"):
                raise _invalid("verdict")

            if verdict == "deny":
                settled = replace(
                    claim,
                    status=CLAIM_DENIED,
                    payout=0,
                )
            else:
                policy = self._policies.get(claim.policy_id)
                if policy is None:
                    raise GearError("GEAR_UNKNOWN_CLAIM", claim_id)
                settled = replace(
                    claim,
                    status=CLAIM_APPROVED,
                    payout=self._payout_for(policy, claim.lost_at),
                )
            self._claims[claim_id] = settled
            return settled

    def policy_view(self, account: str, gear_id: str) -> Policy:
        self._require_account(account)
        self._require_gear(gear_id)
        with self._lock:
            policy = self._latest_policy(account, gear_id)
            if policy is None:
                raise GearError("GEAR_NO_POLICY", f"{account}:{gear_id}")
            return policy

    def policies(self, account: str) -> list[Policy]:
        self._require_account(account)
        with self._lock:
            return [
                policy
                for policy in self._policies.values()
                if policy.account == account
            ]

    def transfer(self, account_from: str, account_to: str, gear_id: str) -> None:
        self._require_account(account_from)
        self._require_account(account_to)
        self._require_gear(gear_id)
        if account_from == account_to:
            raise _invalid("account_to")

        with self._lock:
            for policy in self._active_gear_policies(gear_id):
                if policy.account == account_from:
                    self._replace_policy(policy, status=POLICY_CANCELLED)

    def expire_policies(self, now: int) -> int:
        self._require_time(now, "now")
        expired = 0
        with self._lock:
            for policy in list(self._policies.values()):
                if (
                    policy.status == POLICY_ACTIVE
                    and now >= policy.expires_at
                ):
                    self._replace_policy(policy, status=POLICY_EXPIRED)
                    expired += 1
        return expired

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": SNAPSHOT_VERSION,
                "policies": [
                    {
                        "policy_id": policy.policy_id,
                        "account": policy.account,
                        "gear_id": policy.gear_id,
                        "insured_value": policy.insured_value,
                        "premium": policy.premium,
                        "starts_at": policy.starts_at,
                        "expires_at": policy.expires_at,
                        "status": policy.status,
                    }
                    for policy in self._policies.values()
                ],
                "claims": [
                    {
                        "claim_id": claim.claim_id,
                        "account": claim.account,
                        "gear_id": claim.gear_id,
                        "policy_id": claim.policy_id,
                        "cause": claim.cause,
                        "status": claim.status,
                        "payout": claim.payout,
                        "filed_at": claim.filed_at,
                        "lost_at": claim.lost_at,
                    }
                    for claim in self._claims.values()
                ],
                "stats": self._stats_locked(),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            policies, claims, restores = self._validate_snapshot(state)
            self._policies = policies
            self._claims = claims
            self._restores = restores + 1

    def stats(self) -> dict:
        with self._lock:
            return self._stats_locked()

    def _stats_locked(self) -> dict:
        policy_values = tuple(self._policies.values())
        claim_values = tuple(self._claims.values())
        return {
            "insured": len(policy_values),
            "cancelled": sum(
                policy.status == POLICY_CANCELLED
                for policy in policy_values
            ),
            "claims": len(claim_values),
            "approved": sum(
                claim.status == CLAIM_APPROVED for claim in claim_values
            ),
            "review": sum(
                claim.status == CLAIM_REVIEW for claim in claim_values
            ),
            "denied": sum(
                claim.status == CLAIM_DENIED for claim in claim_values
            ),
            "policies_expired": sum(
                policy.status == POLICY_EXPIRED for policy in policy_values
            ),
            "restores": self._restores,
        }

    def _validate_snapshot(
        self, state: object
    ) -> tuple[dict[str, Policy], dict[str, ClaimRecord], int]:
        if not isinstance(state, dict):
            raise GearError("GEAR_SNAPSHOT_INVALID", "state")
        if set(state) != {"version", "policies", "claims", "stats"}:
            raise GearError("GEAR_SNAPSHOT_INVALID", "keys")
        if (
            not _is_int(state["version"])
            or state["version"] != SNAPSHOT_VERSION
        ):
            raise GearError("GEAR_SNAPSHOT_INVALID", "version")

        raw_policies = state["policies"]
        raw_claims = state["claims"]
        raw_stats = state["stats"]
        if not isinstance(raw_policies, list):
            raise GearError("GEAR_SNAPSHOT_INVALID", "policies")
        if not isinstance(raw_claims, list):
            raise GearError("GEAR_SNAPSHOT_INVALID", "claims")
        if not isinstance(raw_stats, dict):
            raise GearError("GEAR_SNAPSHOT_INVALID", "stats")

        policies: dict[str, Policy] = {}
        active_gears: set[str] = set()
        policy_fields = {
            "policy_id",
            "account",
            "gear_id",
            "insured_value",
            "premium",
            "starts_at",
            "expires_at",
            "status",
        }
        for raw in raw_policies:
            if not isinstance(raw, dict) or set(raw) != policy_fields:
                raise GearError("GEAR_SNAPSHOT_INVALID", "policy")
            policy_id = raw["policy_id"]
            account = raw["account"]
            gear_id = raw["gear_id"]
            insured_value = raw["insured_value"]
            premium = raw["premium"]
            starts_at = raw["starts_at"]
            expires_at = raw["expires_at"]
            status = raw["status"]
            if (
                not _is_text(policy_id)
                or not _is_text(account)
                or not _is_text(gear_id)
                or not _is_int(insured_value)
                or insured_value <= 0
                or not _is_int(premium)
                or premium <= 0
                or not _is_int(starts_at)
                or not _is_int(expires_at)
                or expires_at <= starts_at
                or status not in _POLICY_STATUSES
                or policy_id != f"{account}:{gear_id}:{starts_at}"
                or policy_id in policies
            ):
                raise GearError("GEAR_SNAPSHOT_INVALID", "policy")
            if status == POLICY_ACTIVE:
                if gear_id in active_gears:
                    raise GearError("GEAR_SNAPSHOT_INVALID", "active gear")
                active_gears.add(gear_id)
            policies[policy_id] = Policy(
                policy_id=policy_id,
                account=account,
                gear_id=gear_id,
                insured_value=insured_value,
                premium=premium,
                starts_at=starts_at,
                expires_at=expires_at,
                status=status,
            )

        claims: dict[str, ClaimRecord] = {}
        claim_fields = {
            "claim_id",
            "account",
            "gear_id",
            "policy_id",
            "cause",
            "status",
            "payout",
            "filed_at",
            "lost_at",
        }
        claimed_policies: set[str] = set()
        for raw in raw_claims:
            if not isinstance(raw, dict) or set(raw) != claim_fields:
                raise GearError("GEAR_SNAPSHOT_INVALID", "claim")
            claim_id = raw["claim_id"]
            account = raw["account"]
            gear_id = raw["gear_id"]
            policy_id = raw["policy_id"]
            cause = raw["cause"]
            status = raw["status"]
            payout = raw["payout"]
            filed_at = raw["filed_at"]
            lost_at = raw["lost_at"]
            policy = policies.get(policy_id)
            if (
                not _is_text(claim_id)
                or not _is_text(account)
                or not _is_text(gear_id)
                or not _is_text(policy_id)
                or cause not in CLAIM_CAUSES
                or status not in _CLAIM_STATUSES
                or not _is_int(payout)
                or payout < 0
                or not _is_int(filed_at)
                or not _is_int(lost_at)
                or policy is None
                or policy.account != account
                or policy.gear_id != gear_id
                or claim_id != f"{account}:{gear_id}"
                or claim_id in claims
                or policy_id in claimed_policies
                or lost_at < policy.starts_at
                or lost_at > policy.expires_at
                or filed_at < policy.starts_at
                or filed_at < lost_at
                or filed_at > policy.expires_at
                or payout > policy.insured_value
                or (status in (CLAIM_REVIEW, CLAIM_DENIED) and payout != 0)
            ):
                raise GearError("GEAR_SNAPSHOT_INVALID", "claim")
            claims[claim_id] = ClaimRecord(
                claim_id=claim_id,
                account=account,
                gear_id=gear_id,
                policy_id=policy_id,
                cause=cause,
                status=status,
                payout=payout,
                filed_at=filed_at,
                lost_at=lost_at,
            )
            claimed_policies.add(policy_id)

        if set(raw_stats) != set(_STAT_KEYS):
            raise GearError("GEAR_SNAPSHOT_INVALID", "stats")
        for key in _STAT_KEYS:
            value = raw_stats[key]
            if not _is_int(value) or value < 0:
                raise GearError("GEAR_SNAPSHOT_INVALID", f"stats.{key}")

        return policies, claims, raw_stats["restores"]
