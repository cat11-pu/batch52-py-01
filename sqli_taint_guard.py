"""SQL injection taint guard: query analysis, parameterized building and second-order rescan."""

from __future__ import annotations

import copy
import re
import threading
from dataclasses import dataclass

IDENTIFIER_KINDS = ("table", "column")
OPERATORS = ("=", "<>", "<", "<=", ">", ">=", "LIKE")

_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_WORD_START_RE = re.compile(r"[A-Za-z_]")
_WORD_CHAR_RE = re.compile(r"[A-Za-z0-9_]")
_TAINT_ID_RE = re.compile(r"taint-(\d+)\Z")

_SNAPSHOT_KEYS = {"schema", "sources", "taints", "persisted", "findings", "stats"}
_STATS_KEYS = {"sources", "taints", "scans", "findings", "persisted", "statements"}
_FINDING_KEYS = {"seq", "code", "position", "fragment"}
_SOURCE_KEYS = {"source_id", "kind", "taint_ids"}
_TAINT_KEYS = {"taint_id", "value"}
_PERSISTED_KEYS = {"table", "column", "taint_id", "value"}
_SNAPSHOT_SCHEMA = 1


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


@dataclass(frozen=True)
class _WordToken:
    word: str
    position: int
    raw: str


@dataclass(frozen=True)
class _LexedQuery:
    placeholders: int
    words: tuple[str, ...]
    literals: tuple[str, ...]
    word_tokens: tuple[_WordToken, ...]
    escaped_quotes: tuple[int, ...]
    semicolons: tuple[int, ...]
    outside_literal: tuple[bool, ...]


class SqliTaintGuard:
    """Track tainted values, analyse SQL text and build parameterized statements."""

    def __init__(self, *, max_findings: int = 200) -> None:
        if not isinstance(max_findings, int) or isinstance(max_findings, bool):
            raise ValueError("max_findings must be a positive integer")
        if max_findings < 1:
            raise ValueError("max_findings must be positive")
        self.max_findings = max_findings
        self._lock = threading.RLock()

        self._sources: dict[str, SourceSpec] = {}
        self._taints: dict[str, str] = {}
        self._value_taints: dict[str, str] = {}
        self._persisted: list[PersistedValue] = []
        self._finding_log: list[dict[str, object]] = []
        self._allowed_identifiers: dict[str, set[str]] = {
            "table": set(),
            "column": set(),
        }

        self._next_taint = 1
        self._scans = 0
        self._finding_count = 0
        self._statements = 0

    def register_source(self, source_id: str, *, kind: str = "request") -> SourceSpec:
        with self._lock:
            if not isinstance(source_id, str) or not source_id:
                raise SqliGuardError("SOURCE_UNKNOWN", source_id)
            existing = self._sources.get(source_id)
            if existing is None:
                spec = SourceSpec(source_id, kind, ())
            else:
                spec = SourceSpec(source_id, kind, existing.taint_ids)
            self._sources[source_id] = spec
            return spec

    def mark_value(self, source_id: str, value: str) -> str:
        with self._lock:
            source = self._sources.get(source_id)
            if source is None:
                raise SqliGuardError("SOURCE_UNKNOWN", source_id)
            if not isinstance(value, str):
                raise SqliGuardError("QUERY_INVALID", "taint value must be text")

            taint_id = self._value_taints.get(value)
            if taint_id is None:
                taint_id = f"taint-{self._next_taint}"
                self._next_taint += 1
                self._taints[taint_id] = value
                self._value_taints[value] = taint_id

            if taint_id not in source.taint_ids:
                self._sources[source_id] = SourceSpec(
                    source.source_id,
                    source.kind,
                    source.taint_ids + (taint_id,),
                )
            return taint_id

    def sources(self) -> tuple[SourceSpec, ...]:
        with self._lock:
            return tuple(self._sources.values())

    def allow_identifier(self, kind: str, name: str) -> None:
        with self._lock:
            if not self._valid_identifier(kind, name):
                raise SqliGuardError("IDENTIFIER_INVALID", name)
            self._allowed_identifiers[kind].add(name)

    def validate_identifier(self, kind: str, name: str) -> str:
        with self._lock:
            if not self._valid_identifier(kind, name):
                raise SqliGuardError("IDENTIFIER_INVALID", name)
            if name not in self._allowed_identifiers[kind]:
                raise SqliGuardError("IDENTIFIER_NOT_ALLOWED", name)
            return name

    def analyze_query(self, sql: str) -> QueryReport:
        with self._lock:
            lexed = self._lex_query(sql)
            return QueryReport(
                placeholders=lexed.placeholders,
                words=lexed.words,
                literals=lexed.literals,
            )

    def check_parameterization(self, sql: str, params) -> ParamReport:
        with self._lock:
            lexed = self._lex_query(sql)
            try:
                param_count = len(params)
            except (TypeError, AttributeError):
                try:
                    param_count = len(tuple(params))
                except (TypeError, AttributeError):
                    raise SqliGuardError(
                        "PARAM_COUNT_MISMATCH",
                        {"placeholders": lexed.placeholders, "params": None},
                    ) from None
            if lexed.placeholders != param_count:
                raise SqliGuardError(
                    "PARAM_COUNT_MISMATCH",
                    {
                        "placeholders": lexed.placeholders,
                        "params": param_count,
                    },
                )
            return ParamReport(
                placeholders=lexed.placeholders,
                params=param_count,
            )

    def build_query(self, *, table: str, columns, where=()) -> PreparedStatement:
        with self._lock:
            table_name = self.validate_identifier("table", table)
            if isinstance(columns, (str, bytes)) or columns is None:
                raise SqliGuardError("QUERY_INVALID", "columns must be a sequence")
            try:
                column_items = list(columns)
            except TypeError:
                raise SqliGuardError(
                    "QUERY_INVALID", "columns must be a sequence"
                ) from None
            if not column_items:
                raise SqliGuardError("QUERY_INVALID", "columns must not be empty")
            column_names = [
                self.validate_identifier("column", column)
                for column in column_items
            ]

            if where is None:
                raise SqliGuardError("QUERY_INVALID", "where must be a sequence")
            if isinstance(where, (str, bytes)):
                raise SqliGuardError("QUERY_INVALID", "where must be a sequence")
            try:
                where_items = list(where)
            except TypeError:
                raise SqliGuardError(
                    "QUERY_INVALID", "where must be a sequence"
                ) from None

            predicates: list[str] = []
            params: list[object] = []
            for item in where_items:
                try:
                    column, operator, value = item
                except (TypeError, ValueError):
                    raise SqliGuardError(
                        "QUERY_INVALID",
                        "each where item must be (column, operator, value)",
                    ) from None
                column_name = self.validate_identifier("column", column)
                if not isinstance(operator, str) or operator not in OPERATORS:
                    raise SqliGuardError("OPERATOR_INVALID", operator)
                predicates.append(f"{column_name} {operator} ?")
                params.append(value)

            sql = f"SELECT {', '.join(column_names)} FROM {table_name}"
            if predicates:
                sql += " WHERE " + " AND ".join(predicates)
            self._statements += 1
            return PreparedStatement(
                sql=sql,
                params=tuple(params),
                placeholders=len(params),
            )

    def record_persisted(
        self, table: str, column: str, taint_id: str
    ) -> PersistedValue:
        with self._lock:
            table_name = self.validate_identifier("table", table)
            column_name = self.validate_identifier("column", column)
            value = self._taints.get(taint_id)
            if value is None:
                raise SqliGuardError("TAINT_UNKNOWN", taint_id)

            for record in self._persisted:
                if (
                    record.table == table_name
                    and record.column == column_name
                    and record.taint_id == taint_id
                ):
                    return record

            record = PersistedValue(table_name, column_name, taint_id, value)
            self._persisted.append(record)
            return record

    def scan_query(self, sql: str) -> ScanReport:
        with self._lock:
            lexed = self._lex_query(sql)
            findings = self._collect_findings(sql, lexed, second_order=False)
            return self._commit_scan(findings)

    def scan_second_order(self, sql: str) -> ScanReport:
        with self._lock:
            lexed = self._lex_query(sql)
            findings = self._collect_findings(sql, lexed, second_order=True)
            return self._commit_scan(findings)

    def findings(self) -> list[dict]:
        with self._lock:
            return [dict(entry) for entry in self._finding_log]

    def stats(self) -> dict:
        with self._lock:
            return {
                "sources": len(self._sources),
                "taints": len(self._taints),
                "scans": self._scans,
                "findings": self._finding_count,
                "persisted": len(self._persisted),
                "statements": self._statements,
            }

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "schema": _SNAPSHOT_SCHEMA,
                "sources": [
                    {
                        "source_id": source.source_id,
                        "kind": source.kind,
                        "taint_ids": list(source.taint_ids),
                    }
                    for source in self._sources.values()
                ],
                "taints": [
                    {"taint_id": taint_id, "value": value}
                    for taint_id, value in self._taints.items()
                ],
                "persisted": [
                    {
                        "table": record.table,
                        "column": record.column,
                        "taint_id": record.taint_id,
                        "value": record.value,
                    }
                    for record in self._persisted
                ],
                "findings": [dict(entry) for entry in self._finding_log],
                "stats": self.stats(),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            restored = self._validate_snapshot(state)
            (
                sources,
                taints,
                value_taints,
                persisted,
                finding_log,
                scans,
                finding_count,
                statements,
                next_taint,
            ) = restored

            self._sources = sources
            self._taints = taints
            self._value_taints = value_taints
            self._persisted = persisted
            self._finding_log = finding_log
            self._scans = scans
            self._finding_count = finding_count
            self._statements = statements
            self._next_taint = next_taint

    @staticmethod
    def _valid_identifier(kind: object, name: object) -> bool:
        return (
            isinstance(kind, str)
            and kind in IDENTIFIER_KINDS
            and isinstance(name, str)
            and bool(_IDENTIFIER_RE.fullmatch(name))
        )

    @staticmethod
    def _lex_query(sql: str) -> _LexedQuery:
        if not isinstance(sql, str) or not sql.strip():
            raise SqliGuardError("QUERY_INVALID", "SQL text is empty")

        length = len(sql)
        outside = [True] * length
        words: list[str] = []
        word_tokens: list[_WordToken] = []
        literals: list[str] = []
        escaped_quotes: list[int] = []
        semicolons: list[int] = []
        placeholders = 0
        index = 0

        while index < length:
            char = sql[index]
            if char == "'":
                outside[index] = False
                index += 1
                literal: list[str] = []
                closed = False
                while index < length:
                    outside[index] = False
                    current = sql[index]
                    if current == "\\" and index + 1 < length and sql[index + 1] == "'":
                        escaped_quotes.append(index)
                        literal.append("\\'")
                        outside[index + 1] = False
                        index += 2
                        continue
                    if current == "'":
                        if index + 1 < length and sql[index + 1] == "'":
                            literal.append("'")
                            outside[index + 1] = False
                            index += 2
                            continue
                        closed = True
                        index += 1
                        break
                    literal.append(current)
                    index += 1
                if not closed:
                    raise SqliGuardError(
                        "QUERY_INVALID", "unterminated string literal"
                    )
                literals.append("".join(literal))
                continue

            if _WORD_START_RE.fullmatch(char):
                start = index
                index += 1
                while index < length and _WORD_CHAR_RE.fullmatch(sql[index]):
                    index += 1
                raw = sql[start:index]
                word = raw.upper()
                words.append(word)
                word_tokens.append(_WordToken(word, start, raw))
                continue

            if char == "?":
                placeholders += 1
            elif char == ";":
                semicolons.append(index)
            index += 1

        return _LexedQuery(
            placeholders=placeholders,
            words=tuple(words),
            literals=tuple(literals),
            word_tokens=tuple(word_tokens),
            escaped_quotes=tuple(escaped_quotes),
            semicolons=tuple(semicolons),
            outside_literal=tuple(outside),
        )

    def _collect_findings(
        self, sql: str, lexed: _LexedQuery, *, second_order: bool
    ) -> list[Finding]:
        findings: list[Finding] = []
        outside = lexed.outside_literal

        for marker in ("--", "#", "/*"):
            position = sql.find(marker)
            while position != -1:
                if all(outside[position:position + len(marker)]):
                    findings.append(Finding("COMMENT_STRIPPED", position, marker))
                    break
                position = sql.find(marker, position + 1)

        select_positions = [
            token.position
            for token in lexed.word_tokens
            if token.word == "SELECT"
        ]
        for token in lexed.word_tokens:
            if token.word != "UNION":
                continue
            if any(position > token.position for position in select_positions):
                findings.append(
                    Finding("UNION_INJECTION", token.position, token.raw)
                )

        for position in lexed.semicolons:
            if sql[position + 1:].strip():
                findings.append(Finding("STACKED_QUERY", position, ";"))

        for position in lexed.escaped_quotes:
            findings.append(
                Finding("ESCAPE_BYPASS", position, sql[position:position + 2])
            )

        if second_order:
            values: dict[str, None] = {}
            for record in self._persisted:
                values.setdefault(record.value, None)
            for value in values:
                position = self._first_nonempty_occurrence(sql, value)
                if position is not None:
                    findings.append(
                        Finding(
                            "SECOND_ORDER_INJECTION",
                            position,
                            value[:32],
                        )
                    )
        else:
            for value in self._taints.values():
                position = self._first_nonempty_occurrence(sql, value)
                if position is not None:
                    findings.append(
                        Finding("TAINT_CONCAT", position, value[:32])
                    )

        findings.sort(key=lambda finding: (finding.position, finding.code))
        return findings

    @staticmethod
    def _first_nonempty_occurrence(sql: str, value: str) -> int | None:
        if not value:
            return None
        position = sql.find(value)
        return position if position >= 0 else None

    def _commit_scan(self, findings: list[Finding]) -> ScanReport:
        self._scans += 1
        for finding in findings:
            self._finding_count += 1
            self._finding_log.append(
                {
                    "seq": self._finding_count,
                    "code": finding.code,
                    "position": finding.position,
                    "fragment": finding.fragment,
                }
            )
        if len(self._finding_log) > self.max_findings:
            del self._finding_log[:-self.max_findings]
        return ScanReport(
            safe=not findings,
            findings=tuple(findings),
        )

    def _validate_snapshot(self, state: dict):
        try:
            return self._parse_snapshot(state)
        except SqliGuardError:
            raise
        except Exception as exc:
            raise SqliGuardError("SNAPSHOT_INVALID", str(exc)) from None

    def _parse_snapshot(self, state: dict):
        if not isinstance(state, dict) or set(state) != _SNAPSHOT_KEYS:
            raise SqliGuardError("SNAPSHOT_INVALID", "invalid snapshot keys")
        copied = copy.deepcopy(state)
        if copied.get("schema") != _SNAPSHOT_SCHEMA:
            raise SqliGuardError("SNAPSHOT_INVALID", "unsupported schema")

        source_items = copied["sources"]
        if not isinstance(source_items, list):
            raise SqliGuardError("SNAPSHOT_INVALID", "sources must be a list")
        sources: dict[str, SourceSpec] = {}
        for item in source_items:
            if not isinstance(item, dict) or set(item) != _SOURCE_KEYS:
                raise SqliGuardError("SNAPSHOT_INVALID", "invalid source entry")
            source_id = item["source_id"]
            kind = item["kind"]
            taint_ids = item["taint_ids"]
            if (
                not isinstance(source_id, str)
                or not source_id
                or not isinstance(kind, str)
                or not isinstance(taint_ids, list)
                or any(not isinstance(taint_id, str) or not taint_id
                       for taint_id in taint_ids)
                or len(set(taint_ids)) != len(taint_ids)
                or source_id in sources
            ):
                raise SqliGuardError("SNAPSHOT_INVALID", "invalid source entry")
            sources[source_id] = SourceSpec(source_id, kind, tuple(taint_ids))

        taint_items = copied["taints"]
        if isinstance(taint_items, dict):
            taint_items = [
                {"taint_id": taint_id, "value": value}
                for taint_id, value in taint_items.items()
            ]
        if not isinstance(taint_items, list):
            raise SqliGuardError("SNAPSHOT_INVALID", "taints must be a list")
        taints: dict[str, str] = {}
        for item in taint_items:
            if not isinstance(item, dict) or set(item) != _TAINT_KEYS:
                raise SqliGuardError("SNAPSHOT_INVALID", "invalid taint entry")
            taint_id = item["taint_id"]
            value = item["value"]
            if (
                not isinstance(taint_id, str)
                or not taint_id
                or not isinstance(value, str)
                or taint_id in taints
            ):
                raise SqliGuardError("SNAPSHOT_INVALID", "invalid taint entry")
            taints[taint_id] = value

        for source in sources.values():
            if any(taint_id not in taints for taint_id in source.taint_ids):
                raise SqliGuardError(
                    "SNAPSHOT_INVALID", "source references unknown taint"
                )

        value_taints: dict[str, str] = {}
        for taint_id, value in taints.items():
            existing = value_taints.get(value)
            if existing is not None and existing != taint_id:
                raise SqliGuardError(
                    "SNAPSHOT_INVALID", "taint value is not unique"
                )
            value_taints[value] = taint_id

        persisted_items = copied["persisted"]
        if not isinstance(persisted_items, list):
            raise SqliGuardError("SNAPSHOT_INVALID", "persisted must be a list")
        persisted: list[PersistedValue] = []
        persisted_keys: set[tuple[str, str, str]] = set()
        for item in persisted_items:
            if not isinstance(item, dict) or set(item) != _PERSISTED_KEYS:
                raise SqliGuardError("SNAPSHOT_INVALID", "invalid persisted entry")
            table = item["table"]
            column = item["column"]
            taint_id = item["taint_id"]
            value = item["value"]
            if (
                not isinstance(table, str)
                or not isinstance(column, str)
                or not isinstance(taint_id, str)
                or not isinstance(value, str)
                or taint_id not in taints
                or taints[taint_id] != value
            ):
                raise SqliGuardError("SNAPSHOT_INVALID", "invalid persisted entry")
            key = (table, column, taint_id)
            if key in persisted_keys:
                raise SqliGuardError(
                    "SNAPSHOT_INVALID", "duplicate persisted entry"
                )
            persisted_keys.add(key)
            persisted.append(PersistedValue(table, column, taint_id, value))

        finding_items = copied["findings"]
        if not isinstance(finding_items, list):
            raise SqliGuardError("SNAPSHOT_INVALID", "findings must be a list")
        finding_log: list[dict[str, object]] = []
        previous_seq = 0
        for item in finding_items:
            if not isinstance(item, dict) or set(item) != _FINDING_KEYS:
                raise SqliGuardError("SNAPSHOT_INVALID", "invalid finding entry")
            seq = item["seq"]
            code = item["code"]
            position = item["position"]
            fragment = item["fragment"]
            if (
                not isinstance(seq, int)
                or isinstance(seq, bool)
                or seq <= previous_seq
                or not isinstance(code, str)
                or not code
                or not isinstance(position, int)
                or isinstance(position, bool)
                or position < 0
                or not isinstance(fragment, str)
            ):
                raise SqliGuardError("SNAPSHOT_INVALID", "invalid finding entry")
            previous_seq = seq
            finding_log.append(
                {
                    "seq": seq,
                    "code": code,
                    "position": position,
                    "fragment": fragment,
                }
            )

        stats = copied["stats"]
        if not isinstance(stats, dict) or set(stats) != _STATS_KEYS:
            raise SqliGuardError("SNAPSHOT_INVALID", "invalid stats")
        for key in _STATS_KEYS:
            value = stats[key]
            if (
                not isinstance(value, int)
                or isinstance(value, bool)
                or value < 0
            ):
                raise SqliGuardError("SNAPSHOT_INVALID", "invalid stats")
        if stats["sources"] != len(sources):
            raise SqliGuardError("SNAPSHOT_INVALID", "source count mismatch")
        if stats["taints"] != len(taints):
            raise SqliGuardError("SNAPSHOT_INVALID", "taint count mismatch")
        if stats["persisted"] != len(persisted):
            raise SqliGuardError(
                "SNAPSHOT_INVALID", "persisted count mismatch"
            )
        if stats["findings"] < len(finding_log):
            raise SqliGuardError("SNAPSHOT_INVALID", "finding count mismatch")
        if finding_log and stats["findings"] < finding_log[-1]["seq"]:
            raise SqliGuardError("SNAPSHOT_INVALID", "finding sequence mismatch")

        if len(finding_log) > self.max_findings:
            finding_log = finding_log[-self.max_findings:]

        next_taint = 1
        for taint_id in taints:
            match = _TAINT_ID_RE.fullmatch(taint_id)
            if match is not None:
                next_taint = max(next_taint, int(match.group(1)) + 1)
        while f"taint-{next_taint}" in taints:
            next_taint += 1

        return (
            sources,
            taints,
            value_taints,
            persisted,
            finding_log,
            stats["scans"],
            stats["findings"],
            stats["statements"],
            next_taint,
        )
