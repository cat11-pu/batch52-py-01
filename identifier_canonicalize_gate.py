"""Login identifier canonicalisation gate.

Turns a login identifier (email or username) into the single key a tenant
stores, handling compatibility folding, case, IDN, alias policies, invisible
format characters and mixed-script look-alikes. Registration and login share
the same key derivation, and the audit view keeps raw input next to the key.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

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

    def canonical_key(self, identifier, *, kind: str = "email") -> str:
        raise NotImplementedError

    def normalize_email(self, email: str) -> tuple[str, str]:
        raise NotImplementedError

    def to_ascii_domain(self, domain: str) -> str:
        raise NotImplementedError

    def classify_scripts(self, text: str) -> frozenset[str]:
        raise NotImplementedError

    def reject_reason(self, identifier, *, kind: str = "email") -> str | None:
        raise NotImplementedError

    def register_identifier(self, *, tenant: str, identifier: str,
                            kind: str = "email", now=None) -> Registration:
        raise NotImplementedError

    def lookup_identifier(self, *, tenant: str,
                          canonical_key: str) -> Registration | None:
        raise NotImplementedError

    def bind_login(self, *, tenant: str, identifier: str,
                   kind: str = "email", now=None) -> Registration:
        raise NotImplementedError

    def release_identifier(self, *, tenant: str, canonical_key: str) -> int:
        raise NotImplementedError

    def bump_policy(self, *, changes: dict, now=None) -> int:
        raise NotImplementedError

    def audit_map(self, tenant: str) -> list[dict]:
        raise NotImplementedError

    def records_for_tenant(self, tenant: str) -> list[str]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
