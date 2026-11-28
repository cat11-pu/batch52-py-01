"""DANE TLSA verification guard: DNSSEC-gated records, usage/selector semantics, rotation."""

from __future__ import annotations

import threading
from dataclasses import dataclass

USAGE_PKIX_TA = 0
USAGE_PKIX_EE = 1
USAGE_DANE_TA = 2
USAGE_DANE_EE = 3

SELECTOR_FULL_CERT = 0
SELECTOR_SPKI = 1

MATCHING_EXACT = 0
MATCHING_SHA256 = 1
MATCHING_SHA512 = 2

DNSSEC_SECURE = "secure"
DNSSEC_INSECURE = "insecure"
DNSSEC_BOGUS = "bogus"

STATUS_MATCHED = "matched"
STATUS_REJECTED = "rejected"
STATUS_FALLBACK = "fallback"

SNAPSHOT_VERSION = 1


class DaneError(ValueError):
    """Raised when a TLSA record or a verification request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class TlsaRecord:
    usage: int
    selector: int
    matching: int
    data: str


@dataclass(frozen=True)
class DaneResult:
    status: str
    host: str
    port: int
    matched_index: int
    reason: str
    fallback_pkix: bool
    matched_data: str


def parse_record(text: str) -> TlsaRecord:
    """Parse a TLSA record from '<usage> <selector> <matching> <hex>' text."""
    raise NotImplementedError


def validate_record(record: TlsaRecord) -> TlsaRecord:
    """Return a normalized record or raise DaneError when field values are invalid."""
    raise NotImplementedError


class DaneTlsaGuard:
    """Verify peer certificates against TLSA records published under DNSSEC."""

    def __init__(self, *, max_pins: int = 128) -> None:
        self.max_pins = max_pins
        self._lock = threading.RLock()

    def query_name(self, host: str, port: int, transport: str = "tcp") -> str:
        raise NotImplementedError

    def verify(self, *, host: str, port: int, transport: str = "tcp",
               records=(), chain=(), dnssec_status: str = DNSSEC_SECURE) -> DaneResult:
        raise NotImplementedError

    def match_record(self, record: TlsaRecord, chain) -> bool:
        raise NotImplementedError

    def pinned(self, host: str, port: int) -> str | None:
        raise NotImplementedError

    def clear_pin(self, host: str, port: int) -> bool:
        raise NotImplementedError

    def pin_count(self) -> int:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
