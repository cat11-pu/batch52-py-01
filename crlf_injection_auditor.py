"""Response header and log line audit: single decode, bare CR/LF, folding, finding ledger."""

from __future__ import annotations

import threading
from dataclasses import dataclass

CODE_ORDER = (
    "CRLF_PAIR",
    "CRLF_BARE_CR",
    "CRLF_BARE_LF",
    "CRLF_NUL_BYTE",
    "CRLF_UNICODE_SEPARATOR",
    "CRLF_ZERO_WIDTH",
)

UNICODE_SEPARATORS = ("\u2028", "\u2029", "\u0085")
ZERO_WIDTH = ("\u200b", "\ufeff", "\u200e", "\u200f")

SINKS = ("header", "log")

FINGERPRINT_LENGTH = 16


class CrlfError(ValueError):
    """Raised when an audit request cannot be served."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ScanResult:
    ok: bool
    codes: tuple
    decoded: str
    sink: str


@dataclass(frozen=True)
class Finding:
    source: str
    sink: str
    fingerprint: str
    code: str
    count: int


class CrlfInjectionAuditor:
    """Audit values before they are written into response headers or log lines."""

    def __init__(self, *, max_length: int = 4096, max_findings: int = 512,
                 clock=None) -> None:
        self.max_length = max_length
        self.max_findings = max_findings
        self._clock = clock
        self._lock = threading.RLock()

    def decode_once(self, value: str) -> str:
        raise NotImplementedError

    def scan(self, value: str, sink: str, source: str = "default") -> ScanResult:
        raise NotImplementedError

    def sanitize_header(self, value: str) -> str:
        raise NotImplementedError

    def header_fingerprint(self, value: str) -> str:
        raise NotImplementedError

    def finding_list(self) -> list[Finding]:
        raise NotImplementedError

    def scan_batch(self, items) -> list:
        raise NotImplementedError

    def is_folded_continuation(self, line: str) -> bool:
        raise NotImplementedError

    def fold_lines(self, lines) -> str:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
