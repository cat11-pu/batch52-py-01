"""X.509 attribute certificate role broker.

Keeps the certificates a CA issued for subjects, binds each certificate to a
holder key, expands nested roles and joins revocation-list state so bastion
hosts and gateways can decide authorisation from a role set.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

STATE_VERSION = 1
DEFAULT_MAX_DEPTH = 8
DEFAULT_MAX_CERTIFICATES = 1000
SHA256_HEX_LENGTH = 64


class AttributeCertError(ValueError):
    """Refused attribute certificate operation."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class CertRecord:
    issuer: str
    serial: str
    subject: str
    holder_spki_sha256: str
    not_before: str
    not_after: str
    roles: tuple[str, ...]
    revoked: bool


@dataclass(frozen=True)
class HolderBinding:
    issuer: str
    serial: str
    holder_spki_sha256: str
    role_count: int


class AttributeCertRoleBroker:
    """Registry of attribute certificates plus derived role and permission views."""

    def __init__(self, *, max_depth: int = DEFAULT_MAX_DEPTH,
                 max_certificates: int = DEFAULT_MAX_CERTIFICATES,
                 require_crl: bool = False, clock=None) -> None:
        self.max_depth = max_depth
        self.max_certificates = max_certificates
        self.require_crl = require_crl
        self._clock = clock
        self._lock = threading.RLock()

    def register_certificate(self, *, issuer: str, serial: str, subject: str,
                             holder_spki_sha256: str, not_before: str,
                             not_after: str, roles, now=None) -> CertRecord:
        raise NotImplementedError

    def bind_holder(self, *, issuer: str, serial: str,
                    holder_spki_sha256: str, now=None) -> HolderBinding:
        raise NotImplementedError

    def define_role(self, role: str, *, implies=(), permissions=()) -> None:
        raise NotImplementedError

    def expand_roles(self, roles, now=None) -> tuple[str, ...]:
        raise NotImplementedError

    def roles_for_subject(self, subject: str, now=None) -> tuple[str, ...]:
        raise NotImplementedError

    def permissions_for_subject(self, subject: str, now=None) -> tuple[str, ...]:
        raise NotImplementedError

    def revoke_certificate(self, *, issuer: str, serial: str, reason: str,
                           now=None) -> int:
        raise NotImplementedError

    def apply_crl(self, crl, now=None) -> int:
        raise NotImplementedError

    def is_revoked(self, issuer: str, serial: str, now=None) -> bool:
        raise NotImplementedError

    def import_certificates(self, rows, now=None) -> int:
        raise NotImplementedError

    def records_for_subject(self, subject: str) -> list[CertRecord]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
