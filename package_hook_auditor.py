"""Static audit of package install hooks.

Install hook scripts are parsed and walked for process execution, dynamic
evaluation, network download and writes outside the install tree. Findings are
weighted by control-flow reachability and cached by content hash.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass


class HookAuditError(ValueError):
    """Raised when an audit operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Finding:
    rule: str
    lineno: int
    target: str
    weight: int
    reachability: float
    score: int


@dataclass(frozen=True)
class BranchNode:
    lineno: int
    kind: str
    reachability: float


@dataclass(frozen=True)
class AuditReport:
    path: str
    digest: str
    findings: tuple[Finding, ...]
    score: int
    verdict: str
    truncated: bool
    reason: str
    cached: bool


class PackageHookAuditor:
    """Audit install-time hook sources and score reachable dangerous calls."""

    def __init__(self, *, max_file_bytes: int = 524288,
                 max_statements: int = 4000, max_scan_seconds: float = 5.0,
                 include_imports: bool = True) -> None:
        self.max_file_bytes = max_file_bytes
        self.max_statements = max_statements
        self.max_scan_seconds = max_scan_seconds
        self.include_imports = include_imports
        self._lock = threading.RLock()

    def audit_file(self, path: str) -> AuditReport:
        raise NotImplementedError

    def audit_package(self, path: str) -> AuditReport:
        raise NotImplementedError

    def walk_branches(self, node) -> list[BranchNode]:
        raise NotImplementedError

    def score(self, call_chain) -> int:
        raise NotImplementedError

    def verdict(self) -> str:
        raise NotImplementedError

    def report(self, path: str | None = None) -> AuditReport | None:
        raise NotImplementedError

    def findings(self, path: str | None = None) -> list[Finding]:
        raise NotImplementedError

    def rules(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
