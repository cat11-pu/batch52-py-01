"""DNS64 AAAA synthesis guard with DNSSEC awareness and NAT64 prefix transition."""

from __future__ import annotations

import threading
from dataclasses import dataclass

DNSSEC_SECURE = "secure"
DNSSEC_INSECURE = "insecure"
DNSSEC_BOGUS = "bogus"

STATUS_SYNTHESIZED = "synthesized"
STATUS_NODATA = "nodata"
STATUS_EXCLUDED = "excluded"
STATUS_BOGUS = "bogus"

SNAPSHOT_VERSION = 1


class Nat64Error(ValueError):
    """Raised when a synthesis request or a configuration change is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class SynthesisResult:
    name: str
    status: str
    answers: tuple[str, ...]
    prefix: str
    ttl: int
    reason: str
    cached: bool


class Nat64SynthesisGuard:
    """Decide when a DNS64 resolver may synthesize AAAA answers and from which prefix."""

    def __init__(self, *, prefixes: tuple[str, ...] = ("64:ff9b::/96",),
                 transition_prefixes: tuple[str, ...] = (),
                 excluded_suffixes: tuple[str, ...] = (),
                 ttl_cap: int = 600) -> None:
        self.prefixes = tuple(prefixes)
        self.transition_prefixes = tuple(transition_prefixes)
        self.excluded_suffixes = tuple(excluded_suffixes)
        self.ttl_cap = ttl_cap
        self._lock = threading.RLock()

    def configure(self, *, prefixes=None, transition_prefixes=None) -> None:
        raise NotImplementedError

    def add_exclusion(self, suffix: str) -> int:
        raise NotImplementedError

    def is_excluded(self, name: str) -> bool:
        raise NotImplementedError

    def prefix_for_new_connections(self) -> str:
        raise NotImplementedError

    def prefixes_for_resolution(self) -> tuple[str, ...]:
        raise NotImplementedError

    def synthesize(self, name: str, a_records, dnssec_status: str = DNSSEC_INSECURE,
                   ttl: int = 300, now: float = 0.0) -> SynthesisResult:
        raise NotImplementedError

    def synthesize_many(self, requests, now: float = 0.0) -> list[SynthesisResult]:
        raise NotImplementedError

    def cache_entries(self) -> int:
        raise NotImplementedError

    def purge_expired(self, now: float) -> int:
        raise NotImplementedError

    def reset_counters(self) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
