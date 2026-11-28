"""Audit Python sources for cryptographic misuse and resolve project wrappers."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class CryptoAuditError(ValueError):
    """Raised when an audit request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class CryptoFinding:
    file: str
    line: int
    rule: str
    symbol: str
    evidence: str


@dataclass(frozen=True)
class AuditOutcome:
    module: str
    findings: tuple[CryptoFinding, ...]
    verdict: str
    cached: bool


class CryptoMisuseAuditor:
    """Grade cryptographic calls, following one layer of project wrappers."""

    def __init__(self, *, max_wrapper_depth: int = 1, max_findings: int = 64,
                 wrapper_index=None, cache_size: int = 64) -> None:
        self.max_wrapper_depth = max_wrapper_depth
        self.max_findings = max_findings
        self.wrapper_index = dict(wrapper_index or {})
        self.cache_size = cache_size
        self._lock = threading.RLock()

    def audit_module(self, tree, *, filename: str = "<module>") -> AuditOutcome:
        raise NotImplementedError

    def audit_source(self, source, *, filename: str = "<module>") -> AuditOutcome:
        raise NotImplementedError

    def audit_file(self, path) -> AuditOutcome:
        raise NotImplementedError

    def resolve_wrapper(self, call):
        raise NotImplementedError

    def judge_impl(self, impl) -> str:
        raise NotImplementedError

    def findings(self) -> tuple[CryptoFinding, ...]:
        raise NotImplementedError

    def verdict(self) -> str:
        raise NotImplementedError

    def rules(self) -> tuple[str, ...]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def reset(self) -> None:
        raise NotImplementedError
