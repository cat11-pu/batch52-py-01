"""SD-JWT verifiable credential presentation verifier.

Accepts a holder-submitted SD-JWT plus selected disclosures, recomputes the
digests against the issuer's _sd list, checks the key-binding JWT against the
holder key and the verifier identity, and consults the status list bit for the
credential. Issuer keys and status lists are cached and invalidated by kid and
status-list version.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

STATE_VERSION = 1
SUPPORTED_SD_ALG = "sha-256"
DEFAULT_MAX_CLOCK_SKEW = 120
DEFAULT_MAX_STATUS_BITMAP = 4096


class SdJwtError(ValueError):
    """Refused SD-JWT presentation."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class PresentationResult:
    issuer: str
    holder: str | None
    claims: dict
    disclosed: tuple[str, ...]
    status: str


@dataclass(frozen=True)
class StatusList:
    issuer: str
    version: int
    bits: tuple[int, ...]


class SdJwtVcVerifier:
    """Presentation verifier with key and status-list caches."""

    def __init__(self, *, key_resolver, signature_checker,
                 verifier_id: str = "gsb-verifier",
                 max_clock_skew: int = DEFAULT_MAX_CLOCK_SKEW,
                 require_kb: bool = True,
                 max_status_bitmap: int = DEFAULT_MAX_STATUS_BITMAP,
                 clock=None) -> None:
        self.key_resolver = key_resolver
        self.signature_checker = signature_checker
        self.verifier_id = verifier_id
        self.max_clock_skew = max_clock_skew
        self.require_kb = require_kb
        self.max_status_bitmap = max_status_bitmap
        self._clock = clock
        self._lock = threading.RLock()

    def parse_sd_jwt(self, token: str) -> dict:
        raise NotImplementedError

    def resolve_disclosures(self, parsed: dict) -> dict:
        raise NotImplementedError

    def verify_presentation(self, *, token: str, kb_jwt: str | None = None,
                            audience: str | None = None,
                            nonce: str | None = None,
                            now=None) -> PresentationResult:
        raise NotImplementedError

    def verify_kb_jwt(self, *, kb_jwt: str, presentation: str,
                      audience: str, nonce: str, now=None) -> dict:
        raise NotImplementedError

    def check_status(self, *, issuer: str, index: int, now=None) -> str:
        raise NotImplementedError

    def register_status_list(self, *, issuer: str, version: int, bits,
                             now=None) -> StatusList:
        raise NotImplementedError

    def mark_nonce_used(self, nonce: str, now=None) -> bool:
        raise NotImplementedError

    def nonce_used(self, nonce: str) -> bool:
        raise NotImplementedError

    def cache_issuer_key(self, *, issuer: str, kid: str, key_material,
                         now=None) -> None:
        raise NotImplementedError

    def invalidate_key(self, *, issuer: str, kid: str) -> int:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
