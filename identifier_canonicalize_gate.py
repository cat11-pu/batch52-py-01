"""Login identifier canonicalisation gate.

Turns a login identifier (email or username) into the single key a tenant
stores, handling compatibility folding, case, IDN, alias policies, invisible
format characters and mixed-script look-alikes. Registration and login share
the same key derivation, and the audit view keeps raw input next to the key.
"""

from __future__ import annotations

import threading
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

STATE_VERSION = 1
MAX_IDENTIFIER_LENGTH = 254
IDENTIFIER_KINDS = ("email", "username")
POLICY_KEYS = ("lowercase", "fold_plus_alias", "fold_dots", "strip_format_chars")
DEFAULT_POLICY = {
    "lowercase": True,
    "fold_plus_alias": True,
    "fold_dots": True,
    "strip_format_chars": True,
}
CONFUSABLE_SCRIPTS = ("LATIN", "CYRILLIC", "GREEK")
REGISTRATION_FIELDS = ("tenant", "kind", "raw", "canonical_key",
                       "policy_version", "created_at")
STAT_KEYS = ("registered", "conflicts", "logins", "released", "policy_bumps")
SNAPSHOT_KEYS = ("version", "registrations", "policy", "policy_version", "stats")


class IdentifierError(ValueError):
    """Refused identifier operation."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Registration:
    tenant: str
    kind: str
    raw: str
    canonical_key: str
    policy_version: int
    created_at: str


class IdentifierCanonicalizer:
    """Policy-driven canonical keys plus the tenant registration index."""

    def __init__(self, *, policy=None, max_per_tenant: int = 100,
                 clock=None) -> None:
        merged = dict(DEFAULT_POLICY)
        if policy is not None:
            merged.update(dict(policy))
        self.policy = merged
        self.max_per_tenant = max_per_tenant
        self._clock = clock
        self._lock = threading.RLock()
        self._policy_version = 1
        self._records: dict[str, dict[str, Registration]] = {}
        self._stats = {key: 0 for key in STAT_KEYS}

    # -- normalisation helpers ------------------------------------------

    def _normalize_text(self, text: str) -> str:
        policy = self.policy
        text = unicodedata.normalize("NFKC", text)
        text = text.strip()
        if policy["strip_format_chars"]:
            text = "".join(
                ch for ch in text if unicodedata.category(ch) != "Cf"
            )
        if policy["lowercase"]:
            text = text.casefold()
        return text

    def _fold_local_part(self, local: str) -> str:
        policy = self.policy
        if policy["fold_plus_alias"]:
            local = local.split("+", 1)[0]
        if policy["fold_dots"]:
            local = local.replace(".", "")
        return local

    def _check_mixed_scripts(self, text: str) -> None:
        scripts = self.classify_scripts(text)
        confusable = scripts & frozenset(CONFUSABLE_SCRIPTS)
        if len(confusable) > 1:
            raise IdentifierError("IDENTIFIER_MIXED_SCRIPT",
                                  sorted(confusable))

    @staticmethod
    def _invalid(detail: object = None) -> IdentifierError:
        return IdentifierError("IDENTIFIER_INVALID", detail)

    def _timestamp(self, now):
        if now is not None:
            return now
        if self._clock is not None:
            return self._clock()
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _require_tenant(tenant) -> None:
        if not isinstance(tenant, str) or not tenant.strip():
            raise IdentifierError("IDENTIFIER_INVALID", "tenant")

    # -- canonicalisation ------------------------------------------------

    def canonical_key(self, identifier, *, kind: str = "email") -> str:
        if kind not in IDENTIFIER_KINDS:
            raise self._invalid(("kind", kind))
        if not isinstance(identifier, str):
            raise self._invalid(("type", type(identifier).__name__))
        if kind == "email":
            local, domain = self.normalize_email(identifier)
            key = local + "@" + domain
        else:
            key = self._normalize_text(identifier)
            if not key:
                raise self._invalid("empty")
            self._check_mixed_scripts(key)
        if len(key) > MAX_IDENTIFIER_LENGTH:
            raise IdentifierError("IDENTIFIER_TOO_LONG", len(key))
        return key

    def normalize_email(self, email: str) -> tuple[str, str]:
        if not isinstance(email, str):
            raise self._invalid(("type", type(email).__name__))
        text = self._normalize_text(email)
        if not text or text.count("@") != 1:
            raise self._invalid("shape")
        if any(ch.isspace() for ch in text):
            raise self._invalid("whitespace")
        local, domain = text.split("@")
        local = self._fold_local_part(local)
        if not local:
            raise self._invalid("local")
        ascii_domain = self.to_ascii_domain(domain)
        self._check_mixed_scripts(local)
        self._check_mixed_scripts(domain)
        return local, ascii_domain

    def to_ascii_domain(self, domain: str) -> str:
        if not isinstance(domain, str):
            raise self._invalid(("type", type(domain).__name__))
        text = unicodedata.normalize("NFKC", domain).strip()
        if self.policy["strip_format_chars"]:
            text = "".join(
                ch for ch in text if unicodedata.category(ch) != "Cf"
            )
        text = text.casefold()
        if not text:
            raise self._invalid("domain")
        labels = []
        for label in text.split("."):
            if not label:
                raise self._invalid("domain-label")
            try:
                encoded = label.encode("idna").decode("ascii")
            except (UnicodeError, ValueError):
                raise self._invalid(("domain-label", label)) from None
            if not encoded:
                raise self._invalid("domain-label")
            labels.append(encoded)
        return ".".join(labels)

    def classify_scripts(self, text: str) -> frozenset[str]:
        scripts = set()
        for ch in text:
            if not unicodedata.category(ch).startswith("L"):
                continue
            name = unicodedata.name(ch, "")
            if name:
                scripts.add(name.split(" ", 1)[0])
        return frozenset(scripts)

    def reject_reason(self, identifier, *, kind: str = "email") -> str | None:
        try:
            self.canonical_key(identifier, kind=kind)
        except IdentifierError as exc:
            return exc.code
        return None

    # -- registration index ----------------------------------------------

    def register_identifier(self, *, tenant: str, identifier: str,
                            kind: str = "email", now=None) -> Registration:
        with self._lock:
            self._require_tenant(tenant)
            key = self.canonical_key(identifier, kind=kind)
            tenant_map = self._records.setdefault(tenant, {})
            if key in tenant_map:
                self._stats["conflicts"] += 1
                raise IdentifierError("IDENTIFIER_TAKEN", key)
            if len(tenant_map) >= self.max_per_tenant:
                raise IdentifierError("IDENTIFIER_CAPACITY_EXCEEDED", tenant)
            record = Registration(
                tenant=tenant,
                kind=kind,
                raw=identifier,
                canonical_key=key,
                policy_version=self._policy_version,
                created_at=self._timestamp(now),
            )
            tenant_map[key] = record
            self._stats["registered"] += 1
            return record

    def lookup_identifier(self, *, tenant: str,
                          canonical_key: str) -> Registration | None:
        with self._lock:
            return self._records.get(tenant, {}).get(canonical_key)

    def bind_login(self, *, tenant: str, identifier: str,
                   kind: str = "email", now=None) -> Registration:
        with self._lock:
            self._require_tenant(tenant)
            key = self.canonical_key(identifier, kind=kind)
            record = self._records.get(tenant, {}).get(key)
            if record is None:
                raise IdentifierError("IDENTIFIER_UNKNOWN", key)
            self._stats["logins"] += 1
            return record

    def release_identifier(self, *, tenant: str, canonical_key: str) -> int:
        with self._lock:
            tenant_map = self._records.get(tenant)
            if not tenant_map or canonical_key not in tenant_map:
                return 0
            del tenant_map[canonical_key]
            self._stats["released"] += 1
            return 1

    def bump_policy(self, *, changes: dict, now=None) -> int:
        with self._lock:
            if not isinstance(changes, dict) or not changes:
                raise IdentifierError("IDENTIFIER_POLICY_INVALID", changes)
            for name, value in changes.items():
                if name not in POLICY_KEYS or not isinstance(value, bool):
                    raise IdentifierError("IDENTIFIER_POLICY_INVALID",
                                          (name, value))
            self.policy.update(changes)
            self._policy_version += 1
            self._stats["policy_bumps"] += 1
            return self._policy_version

    def audit_map(self, tenant: str) -> list[dict]:
        with self._lock:
            records = self._records.get(tenant, {})
            return [asdict(records[key]) for key in sorted(records)]

    def records_for_tenant(self, tenant: str) -> list[str]:
        with self._lock:
            return sorted(self._records.get(tenant, {}))

    # -- persistence ------------------------------------------------------

    def snapshot(self) -> dict:
        with self._lock:
            registrations = [
                asdict(record)
                for tenant in sorted(self._records)
                for key in sorted(self._records[tenant])
                for record in (self._records[tenant][key],)
            ]
            return {
                "version": STATE_VERSION,
                "registrations": registrations,
                "policy": dict(self.policy),
                "policy_version": self._policy_version,
                "stats": dict(self._stats),
            }

    def restore(self, state: dict) -> None:
        records, policy, policy_version, stats = self._parse_snapshot(state)
        with self._lock:
            self._records = records
            self.policy = policy
            self._policy_version = policy_version
            self._stats = stats

    @staticmethod
    def _parse_snapshot(state):
        invalid = IdentifierError("IDENTIFIER_SNAPSHOT_INVALID")
        if not isinstance(state, dict):
            raise invalid
        if state.get("version") != STATE_VERSION:
            raise invalid
        if any(key not in state for key in SNAPSHOT_KEYS):
            raise invalid
        registrations = state["registrations"]
        policy = state["policy"]
        policy_version = state["policy_version"]
        stats = state["stats"]
        if not isinstance(registrations, list):
            raise invalid
        if not isinstance(policy, dict) or any(
            name not in POLICY_KEYS or not isinstance(value, bool)
            for name, value in policy.items()
        ):
            raise invalid
        if (not isinstance(policy_version, int)
                or isinstance(policy_version, bool) or policy_version < 1):
            raise invalid
        if not isinstance(stats, dict) or any(
            key not in stats or not isinstance(stats[key], int)
            or isinstance(stats[key], bool) or stats[key] < 0
            for key in STAT_KEYS
        ):
            raise invalid
        records: dict[str, dict[str, Registration]] = {}
        for entry in registrations:
            if not isinstance(entry, dict) or any(
                field not in entry for field in REGISTRATION_FIELDS
            ):
                raise invalid
            record = Registration(**{field: entry[field]
                                     for field in REGISTRATION_FIELDS})
            if (not isinstance(record.tenant, str)
                    or record.kind not in IDENTIFIER_KINDS
                    or not isinstance(record.raw, str)
                    or not isinstance(record.canonical_key, str)
                    or not isinstance(record.policy_version, int)
                    or not isinstance(record.created_at, str)):
                raise invalid
            records.setdefault(record.tenant, {})[
                record.canonical_key] = record
        merged_policy = dict(DEFAULT_POLICY)
        merged_policy.update(policy)
        restored_stats = {key: stats[key] for key in STAT_KEYS}
        return records, merged_policy, policy_version, restored_stats

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
