"""DMARC and SPF alignment evaluation for inbound mail."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class DmarcError(ValueError):
    """Raised when an evaluation request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class SpfRecord:
    mechanisms: tuple[str, ...]
    all_qualifier: str
    redirect: str | None


@dataclass(frozen=True)
class SpfResult:
    domain: str
    ip: str
    verdict: str
    matched: str | None
    reason: str


@dataclass(frozen=True)
class AlignmentResult:
    from_domain: str
    auth_domain: str
    mode: str
    verdict: str
    reason: str


@dataclass(frozen=True)
class DmarcRecord:
    policy: str
    subdomain_policy: str | None
    pct: int
    rua: tuple[str, ...]


@dataclass(frozen=True)
class Evaluation:
    from_domain: str
    verdict: str
    reason: str
    spf: SpfResult
    dkim: AlignmentResult | None
    policy: str
    disposition: str
    report_key: str


class DmarcAlignmentEvaluator:
    """Evaluate SPF expansion and DMARC alignment for a message."""

    def __init__(self, *, max_lookups: int = 10, max_depth: int = 8) -> None:
        self.max_lookups = max_lookups
        self.max_depth = max_depth
        self._lock = threading.RLock()

    def publish(self, domain: str, *, spf: str | None = None,
                dmarc: str | None = None) -> None:
        raise NotImplementedError

    def record_for(self, domain: str) -> DmarcRecord | None:
        raise NotImplementedError

    def parse_spf(self, record: str) -> SpfRecord:
        raise NotImplementedError

    def expand_spf(self, domain: str, ip: str) -> SpfResult:
        raise NotImplementedError

    def check_alignment(self, from_domain: str, auth_domain: str,
                        mode: str) -> AlignmentResult:
        raise NotImplementedError

    def evaluate(self, message: dict) -> Evaluation:
        raise NotImplementedError

    def report_key(self, message: dict) -> str:
        raise NotImplementedError

    def pending_reports(self) -> tuple[str, ...]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
