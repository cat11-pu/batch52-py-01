"""SQL statement assembly audit: template normalization, fingerprint clustering, idempotent findings."""

from __future__ import annotations

import threading
from dataclasses import dataclass

SQL_KEYWORDS = ("SELECT", "INSERT", "UPDATE", "DELETE", "WITH", "REPLACE")

PLACEHOLDER = "?"

FINGERPRINT_LENGTH = 16


class SqlAuditError(ValueError):
    """Raised when an audit request cannot be served."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    template: str
    fingerprint: str
    kind: str


class SqlConcatAuditor:
    """Collect SQL assembly sites, normalize them into templates and cluster by fingerprint."""

    def __init__(self, *, max_findings: int = 1000,
                 max_template_len: int = 8192, clock=None) -> None:
        self.max_findings = max_findings
        self.max_template_len = max_template_len
        self._clock = clock
        self._lock = threading.RLock()

    def scan_file(self, path: str, text: str) -> list[Finding]:
        raise NotImplementedError

    def scan_many(self, files: dict) -> dict:
        raise NotImplementedError

    def normalize_template(self, raw: str) -> str:
        raise NotImplementedError

    def template_fingerprint(self, template: str) -> str:
        raise NotImplementedError

    def placeholder_count(self, template: str) -> int:
        raise NotImplementedError

    def allow_template(self, template: str) -> None:
        raise NotImplementedError

    def is_whitelisted(self, template: str) -> bool:
        raise NotImplementedError

    def findings(self) -> list[Finding]:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
