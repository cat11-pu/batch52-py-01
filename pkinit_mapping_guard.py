"""Smart-card certificate to account mapping: strong SID rules before UPN fallback."""

from __future__ import annotations

import time
from dataclasses import dataclass

STRONG_KINDS = ("issuer_serial", "sha1", "sha256")
SMARTCARD_EKU = "1.3.6.1.4.1.311.20.2.2"


class PkinitError(ValueError):
    """Raised when a mapping rule or a restored snapshot is invalid."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Certificate:
    fingerprint: str
    tenant: str
    issuer: str
    serial: str
    san_upn: str | None
    public_key_sha1: str
    public_key_sha256: str
    not_before: int
    not_after: int
    ekus: tuple[str, ...] = ()


@dataclass(frozen=True)
class MappingRule:
    kind: str
    value: str
    account: str


@dataclass(frozen=True)
class MappingResult:
    account: str | None
    matched_by: str | None
    cached: bool
    code: str


class PkinitMappingGuard:
    """Resolve client certificates to exactly one directory account."""

    def __init__(self, *, cache_capacity: int = 128, clock=None) -> None:
        self.cache_capacity = int(cache_capacity)
        self._clock = clock

    def add_strong_mapping(self, tenant: str, kind: str, value: str, account: str) -> MappingRule:
        raise NotImplementedError

    def add_upn_mapping(self, tenant: str, upn: str, account: str) -> MappingRule:
        raise NotImplementedError

    def set_tenant_upn_fallback(self, tenant: str, enabled: bool) -> None:
        raise NotImplementedError

    def set_revocation_source(self, checker) -> None:
        raise NotImplementedError

    def map_certificate(self, cert: Certificate, now=None) -> MappingResult:
        raise NotImplementedError

    def directory_version(self) -> int:
        raise NotImplementedError

    def bump_directory_version(self) -> int:
        raise NotImplementedError

    def invalidate_cache(self) -> int:
        raise NotImplementedError

    def conflicts(self) -> list[dict]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError


def strong_value(cert: Certificate, kind: str) -> str:
    """Render the strong-mapping lookup key for one certificate and rule kind."""
    if kind == "issuer_serial":
        return "%s|%s" % (cert.issuer, cert.serial)
    if kind == "sha1":
        return cert.public_key_sha1
    if kind == "sha256":
        return cert.public_key_sha256
    raise PkinitError("invalid_request", kind)


def _epoch(clock) -> int:
    if clock is None:
        return int(time.time())
    return int(clock())
