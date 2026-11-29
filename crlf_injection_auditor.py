"""Response header and log line audit: single decode, bare CR/LF, folding, finding ledger."""

from __future__ import annotations

import copy
import hashlib
import re
import threading
from concurrent.futures import ThreadPoolExecutor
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

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_PERCENT_ESCAPE = re.compile(r"%[0-9a-fA-F]{2}")
_BARE_CR = re.compile(r"\r(?!\n)")
_BARE_LF = re.compile(r"(?<!\r)\n")
_WHITESPACE_RUN = re.compile(r"\s+")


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
        if not isinstance(max_length, int) or max_length <= 0:
            raise CrlfError("CRLF_CONFIG_INVALID", "max_length must be a positive int")
        if not isinstance(max_findings, int) or max_findings <= 0:
            raise CrlfError("CRLF_CONFIG_INVALID", "max_findings must be a positive int")
        self.max_length = max_length
        self.max_findings = max_findings
        self._clock = clock
        self._lock = threading.RLock()
        self._ledger: dict = {}
        self._scans = 0
        self._findings = 0
        self._suppressed = 0
        self._length_rejects = 0
        self._folded = 0

    def decode_once(self, value: str) -> str:
        if not isinstance(value, str):
            raise CrlfError("CRLF_VALUE_INVALID", "value must be a str")
        out = []
        index = 0
        end = len(value)
        while index < end:
            ch = value[index]
            if (
                ch == "%"
                and index + 2 < end
                and value[index + 1] in _HEX_DIGITS
                and value[index + 2] in _HEX_DIGITS
            ):
                out.append(chr(int(value[index + 1:index + 3], 16)))
                index += 3
            else:
                out.append(ch)
                index += 1
        return "".join(out)

    def _detect_codes(self, decoded: str) -> tuple:
        codes = []
        if "\r\n" in decoded:
            codes.append("CRLF_PAIR")
        if _BARE_CR.search(decoded):
            codes.append("CRLF_BARE_CR")
        if _BARE_LF.search(decoded):
            codes.append("CRLF_BARE_LF")
        if "\x00" in decoded:
            codes.append("CRLF_NUL_BYTE")
        if any(sep in decoded for sep in UNICODE_SEPARATORS):
            codes.append("CRLF_UNICODE_SEPARATOR")
        if any(zw in decoded for zw in ZERO_WIDTH):
            codes.append("CRLF_ZERO_WIDTH")
        return tuple(code for code in CODE_ORDER if code in codes)

    @staticmethod
    def _fingerprint_decoded(decoded: str) -> str:
        digest = hashlib.sha256(decoded.encode("utf-8")).hexdigest()
        return digest[:FINGERPRINT_LENGTH]

    def scan(self, value: str, sink: str, source: str = "default") -> ScanResult:
        if sink not in SINKS:
            raise CrlfError("CRLF_SINK_INVALID", sink)
        if not isinstance(value, str):
            raise CrlfError("CRLF_VALUE_INVALID", "value must be a str")
        if len(value) > self.max_length:
            with self._lock:
                self._length_rejects += 1
            raise CrlfError("CRLF_HEADER_TOO_LONG",
                            {"length": len(value), "max_length": self.max_length})
        decoded = self.decode_once(value)
        codes = self._detect_codes(decoded)
        with self._lock:
            self._scans += 1
            if codes:
                fingerprint = self._fingerprint_decoded(decoded)
                key = (source, fingerprint)
                entry = self._ledger.get(key)
                if entry is not None:
                    entry["count"] += 1
                    self._suppressed += 1
                elif len(self._ledger) >= self.max_findings:
                    self._suppressed += 1
                else:
                    self._ledger[key] = {
                        "source": source,
                        "sink": sink,
                        "fingerprint": fingerprint,
                        "code": codes[0],
                        "count": 1,
                    }
                    self._findings += 1
        return ScanResult(ok=not codes, codes=codes, decoded=decoded, sink=sink)

    def sanitize_header(self, value: str) -> str:
        decoded = self.decode_once(value)
        replaced = decoded.replace("\r", " ").replace("\n", " ").replace("\x00", " ")
        return _WHITESPACE_RUN.sub(" ", replaced).strip()

    def header_fingerprint(self, value: str) -> str:
        return self._fingerprint_decoded(self.decode_once(value))

    def finding_list(self) -> list[Finding]:
        with self._lock:
            entries = [dict(entry) for entry in self._ledger.values()]
        entries.sort(key=lambda entry: (entry["source"], entry["fingerprint"]))
        return [Finding(**entry) for entry in entries]

    def scan_batch(self, items) -> list:
        items = list(items)
        if not items:
            return []
        workers = min(8, len(items))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(self.scan, value, sink, source)
                for source, value, sink in items
            ]
            return [future.result() for future in futures]

    def is_folded_continuation(self, line: str) -> bool:
        if not isinstance(line, str):
            raise CrlfError("CRLF_VALUE_INVALID", "line must be a str")
        return line.startswith((" ", "\t"))

    def fold_lines(self, lines) -> str:
        logical = []
        folded = 0
        for line in lines:
            if logical and self.is_folded_continuation(line):
                logical[-1] = logical[-1] + " " + line.strip()
                folded += 1
            else:
                logical.append(line)
        if folded:
            with self._lock:
                self._folded += folded
        return "\n".join(logical)

    def stats(self) -> dict:
        with self._lock:
            return {
                "scans": self._scans,
                "findings": self._findings,
                "suppressed": self._suppressed,
                "length_rejects": self._length_rejects,
                "folded": self._folded,
            }

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "max_length": self.max_length,
                "max_findings": self.max_findings,
                "ledger": copy.deepcopy(self._ledger),
                "stats": {
                    "scans": self._scans,
                    "findings": self._findings,
                    "suppressed": self._suppressed,
                    "length_rejects": self._length_rejects,
                    "folded": self._folded,
                },
            }

    def restore(self, state: dict) -> None:
        if not isinstance(state, dict) or "ledger" not in state or "stats" not in state:
            raise CrlfError("CRLF_STATE_INVALID", "snapshot state is malformed")
        ledger = copy.deepcopy(state["ledger"])
        stats = copy.deepcopy(state["stats"])
        with self._lock:
            self._ledger = ledger
            self._scans = stats["scans"]
            self._findings = stats["findings"]
            self._suppressed = stats["suppressed"]
            self._length_rejects = stats["length_rejects"]
            self._folded = stats["folded"]
