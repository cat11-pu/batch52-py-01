"""SQL injection taint guard: query analysis, parameterized building and second-order rescan."""

from __future__ import annotations

import threading
from dataclasses import dataclass

IDENTIFIER_KINDS = ("table", "column")
OPERATORS = ("=", "<>", "<", "<=", ">", ">=", "LIKE")


class SqliGuardError(ValueError):
    """Raised when an input, an identifier or a snapshot is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class SourceSpec:
    source_id: str
    kind: str
    taint_ids: tuple[str, ...]


@dataclass(frozen=True)
class QueryReport:
    placeholders: int
    words: tuple[str, ...]
    literals: tuple[str, ...]


@dataclass(frozen=True)
class Finding:
    code: str
    position: int
    fragment: str


@dataclass(frozen=True)
class ScanReport:
    safe: bool
    findings: tuple[Finding, ...]


@dataclass(frozen=True)
class ParamReport:
    placeholders: int
    params: int


@dataclass(frozen=True)
class PreparedStatement:
    sql: str
    params: tuple[object, ...]
    placeholders: int


@dataclass(frozen=True)
class PersistedValue:
    table: str
    column: str
    taint_id: str
    value: str


class SqliTaintGuard:
    """Track tainted values, analyse SQL text and build parameterized statements."""

    def __init__(self, *, max_findings: int = 200) -> None:
        if max_findings < 1:
            raise ValueError("max_findings must be positive")
        self.max_findings = max_findings
        self._lock = threading.RLock()

    def register_source(self, source_id: str, *, kind: str = "request") -> SourceSpec:
        raise NotImplementedError

    def mark_value(self, source_id: str, value: str) -> str:
        raise NotImplementedError

    def sources(self) -> tuple[SourceSpec, ...]:
        raise NotImplementedError

    def allow_identifier(self, kind: str, name: str) -> None:
        raise NotImplementedError

    def validate_identifier(self, kind: str, name: str) -> str:
        raise NotImplementedError

    def analyze_query(self, sql: str) -> QueryReport:
        raise NotImplementedError

    def check_parameterization(self, sql: str, params) -> ParamReport:
        raise NotImplementedError

    def build_query(self, *, table: str, columns, where=()) -> PreparedStatement:
        raise NotImplementedError

    def record_persisted(self, table: str, column: str,
                         taint_id: str) -> PersistedValue:
        raise NotImplementedError

    def scan_query(self, sql: str) -> ScanReport:
        raise NotImplementedError

    def scan_second_order(self, sql: str) -> ScanReport:
        raise NotImplementedError

    def findings(self) -> list[dict]:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
