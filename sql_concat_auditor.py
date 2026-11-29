"""SQL statement assembly audit: template normalization, fingerprint clustering, idempotent findings."""

from __future__ import annotations

import ast
import copy
import hashlib
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Mapping

SQL_KEYWORDS = ("SELECT", "INSERT", "UPDATE", "DELETE", "WITH", "REPLACE")

PLACEHOLDER = "?"

FINGERPRINT_LENGTH = 16

_STAT_KEYS = (
    "files_scanned",
    "statements_seen",
    "findings",
    "duplicates_suppressed",
    "whitelisted",
    "errors",
)

_SQL_START = re.compile(
    r"^\s*(?:" + "|".join(SQL_KEYWORDS) + r")\b",
    re.IGNORECASE,
)

_NAMED_PERCENT_PLACEHOLDER = re.compile(r"%\([^)]+\)s")
_PERCENT_PLACEHOLDER = re.compile(r"%s")
_FINGERPRINT_RE = re.compile(r"^[0-9a-f]{16}$")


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
        if isinstance(max_findings, bool) or not isinstance(max_findings, int) or max_findings < 0:
            raise SqlAuditError("SQL_CONFIG_INVALID", "max_findings must be a non-negative integer")
        if isinstance(max_template_len, bool) or not isinstance(max_template_len, int) or max_template_len < 1:
            raise SqlAuditError("SQL_CONFIG_INVALID", "max_template_len must be a positive integer")
        if clock is not None and not callable(clock):
            raise SqlAuditError("SQL_CONFIG_INVALID", "clock must be callable")

        self.max_findings = max_findings
        self.max_template_len = max_template_len
        self._clock = clock
        self._lock = threading.RLock()
        self._stats: dict[str, int] = {key: 0 for key in _STAT_KEYS}
        self._findings: dict[tuple[str, int, str], Finding] = {}
        self._reported: set[tuple[str, int, str]] = set()
        self._whitelist: set[str] = set()

    def scan_file(self, path: str, text: str) -> list[Finding]:
        if not isinstance(path, str):
            self._record_error()
            raise SqlAuditError("SQL_PATH_INVALID", "path must be a string")
        if not isinstance(text, str):
            self._record_error()
            raise SqlAuditError("SQL_SOURCE_INVALID", "text must be a string")

        try:
            candidates, candidate_errors = self._extract_candidates(path, text)
        except SyntaxError as exc:
            with self._lock:
                self._stats["files_scanned"] += 1
                self._stats["errors"] += 1
            raise SqlAuditError(
                "SQL_SOURCE_INVALID",
                {
                    "line": exc.lineno,
                    "offset": exc.offset,
                    "message": exc.msg,
                },
            ) from exc

        reported: list[Finding] = []
        with self._lock:
            self._stats["files_scanned"] += 1
            self._stats["errors"] += candidate_errors
            for line, template, fingerprint, kind in candidates:
                self._stats["statements_seen"] += 1

                if template in self._whitelist:
                    self._stats["whitelisted"] += 1
                    continue

                key = (path, line, fingerprint)
                if key in self._reported:
                    self._stats["duplicates_suppressed"] += 1
                    continue
                if len(self._findings) >= self.max_findings:
                    continue

                finding = Finding(path, line, template, fingerprint, kind)
                self._reported.add(key)
                self._findings[key] = finding
                self._stats["findings"] = len(self._findings)
                reported.append(finding)

        reported.sort(key=lambda item: (item.path, item.line, item.fingerprint))
        return reported

    def scan_many(self, files: Mapping[str, str]) -> dict[str, int]:
        if not isinstance(files, Mapping):
            raise SqlAuditError("SQL_FILES_INVALID", "files must be a mapping")

        items = list(files.items())
        for path, text in items:
            if not isinstance(path, str) or not isinstance(text, str):
                raise SqlAuditError(
                    "SQL_FILES_INVALID",
                    "files must map string paths to string source text",
                )

        counts = {path: 0 for path, _ in items}
        if not items:
            return counts

        workers = min(8, len(items))
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {
                path: executor.submit(self.scan_file, path, text)
                for path, text in items
            }
            for path, _ in items:
                try:
                    counts[path] = len(futures[path].result())
                except SqlAuditError:
                    counts[path] = 0
        return counts

    def normalize_template(self, raw: str) -> str:
        if not isinstance(raw, str):
            raise SqlAuditError("SQL_TEMPLATE_INVALID", "template must be a string")

        template, _ = self._replace_format_fields(raw)
        template = self._normalize_common(template)
        if len(template) > self.max_template_len:
            raise SqlAuditError(
                "SQL_TEMPLATE_TOO_LONG",
                {"length": len(template), "max_template_len": self.max_template_len},
            )
        return template

    def template_fingerprint(self, template: str) -> str:
        normalized = self.normalize_template(template)
        digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        return digest[:FINGERPRINT_LENGTH]

    def placeholder_count(self, template: str) -> int:
        if not isinstance(template, str):
            raise SqlAuditError("SQL_TEMPLATE_INVALID", "template must be a string")
        return template.count(PLACEHOLDER)

    def allow_template(self, template: str) -> None:
        normalized = self.normalize_template(template)
        with self._lock:
            self._whitelist.add(normalized)

    def is_whitelisted(self, template: str) -> bool:
        normalized = self.normalize_template(template)
        with self._lock:
            return normalized in self._whitelist

    def findings(self) -> list[Finding]:
        with self._lock:
            result = list(self._findings.values())
        result.sort(key=lambda item: (item.path, item.line, item.fingerprint))
        return result

    def stats(self) -> dict:
        with self._lock:
            return {key: self._stats[key] for key in _STAT_KEYS}

    def snapshot(self) -> dict:
        with self._lock:
            ordered_findings = sorted(
                self._findings.values(),
                key=lambda item: (item.path, item.line, item.fingerprint),
            )
            state = {
                "version": 1,
                "findings": [
                    {
                        "path": finding.path,
                        "line": finding.line,
                        "template": finding.template,
                        "fingerprint": finding.fingerprint,
                        "kind": finding.kind,
                    }
                    for finding in ordered_findings
                ],
                "reported": [
                    list(key)
                    for key in sorted(self._reported)
                ],
                "whitelist": sorted(self._whitelist),
                "stats": {key: self._stats[key] for key in _STAT_KEYS},
            }
            return copy.deepcopy(state)

    def restore(self, state: dict) -> None:
        try:
            validated = self._validate_snapshot(state)
        except SqlAuditError as exc:
            if exc.code == "SQL_SNAPSHOT_INVALID":
                raise
            raise SqlAuditError("SQL_SNAPSHOT_INVALID", exc.detail) from exc
        except Exception as exc:
            raise SqlAuditError("SQL_SNAPSHOT_INVALID", str(exc)) from exc

        with self._lock:
            self._findings = validated["findings"]
            self._reported = validated["reported"]
            self._whitelist = validated["whitelist"]
            self._stats = validated["stats"]

    def _record_error(self) -> None:
        with self._lock:
            self._stats["errors"] += 1

    def _extract_candidates(
        self,
        path: str,
        text: str,
    ) -> tuple[list[tuple[int, str, str, str]], int]:
        tree = ast.parse(text, filename=path)
        parent: dict[ast.AST, ast.AST] = {}
        joined_descendants: set[ast.AST] = set()

        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parent[child] = node
            if isinstance(node, ast.JoinedStr):
                for child in ast.walk(node):
                    if child is not node:
                        joined_descendants.add(child)

        roots: set[ast.AST] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if node in joined_descendants:
                    continue
                roots.add(self._assembly_root(node, parent))
            elif isinstance(node, ast.JoinedStr):
                roots.add(self._assembly_root(node, parent))

        candidates: list[tuple[int, str, str, str]] = []
        candidate_errors = 0
        for root in roots:
            rendered = self._render(node=root, concat_context=False, escape_braces=True)
            if rendered is None:
                continue
            raw, kinds = rendered
            if not _SQL_START.match(raw):
                continue

            template = self._normalize_common(raw)
            if len(template) > self.max_template_len:
                candidate_errors += 1
                continue
            if not template:
                continue

            kind = self._finding_kind(kinds)
            line = int(getattr(root, "lineno", 1) or 1)
            fingerprint = self._fingerprint_normalized(template)
            candidates.append((line, template, fingerprint, kind))

        candidates.sort(key=lambda item: (item[0], item[2], item[1], item[3]))
        return candidates, candidate_errors

    def _assembly_root(
        self,
        node: ast.AST,
        parent: dict[ast.AST, ast.AST],
    ) -> ast.AST:
        root = node
        while True:
            ancestor = parent.get(root)
            if ancestor is None:
                return root
            if isinstance(ancestor, ast.BinOp) and isinstance(ancestor.op, ast.Add):
                root = ancestor
                continue
            if (
                isinstance(ancestor, ast.Attribute)
                and ancestor.attr == "format"
                and ancestor.value is root
            ):
                root = ancestor
                continue
            if (
                isinstance(ancestor, ast.Call)
                and isinstance(ancestor.func, ast.Attribute)
                and ancestor.func.attr == "format"
                and ancestor.func is root
            ):
                root = ancestor
                continue
            if isinstance(ancestor, ast.JoinedStr) and root in ancestor.values:
                root = ancestor
                continue
            return root

    def _render(
        self,
        node: ast.AST,
        *,
        concat_context: bool,
        escape_braces: bool,
    ) -> tuple[str, set[str]] | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
            return (self._escape_literal_braces(text) if escape_braces else text), set()

        if isinstance(node, ast.JoinedStr):
            parts: list[str] = []
            kinds: set[str] = set()
            for value in node.values:
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    parts.append(self._escape_literal_braces(value.value))
                elif isinstance(value, ast.FormattedValue):
                    parts.append(PLACEHOLDER)
                    kinds.add("fstring")
                else:
                    parts.append(PLACEHOLDER)
                    kinds.add("fstring")
            return "".join(parts), kinds

        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left = self._render(
                node.left,
                concat_context=True,
                escape_braces=escape_braces,
            )
            right = self._render(
                node.right,
                concat_context=True,
                escape_braces=escape_braces,
            )
            if left is None or right is None:
                return None
            return left[0] + right[0], left[1] | right[1]

        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "format"
        ):
            base = self._render(
                node.func.value,
                concat_context=False,
                escape_braces=False,
            )
            if base is None:
                if concat_context:
                    return PLACEHOLDER, {"concat"}
                return None
            template, field_count = self._replace_format_fields(base[0])
            kinds = set(base[1])
            if field_count:
                kinds.add("format")
            return template, kinds

        if concat_context:
            return PLACEHOLDER, {"concat"}
        return None

    @staticmethod
    def _finding_kind(kinds: set[str]) -> str:
        if "concat" in kinds:
            return "concat"
        if "format" in kinds:
            return "format"
        if "fstring" in kinds:
            return "fstring"
        return "param"

    @staticmethod
    def _escape_literal_braces(text: str) -> str:
        return text.replace("{", "{{").replace("}", "}}")

    @staticmethod
    def _replace_format_fields(text: str) -> tuple[str, int]:
        parts: list[str] = []
        count = 0
        index = 0
        length = len(text)

        while index < length:
            char = text[index]
            if char == "{" and index + 1 < length and text[index + 1] == "{":
                parts.append("{{")
                index += 2
                continue
            if char == "}" and index + 1 < length and text[index + 1] == "}":
                parts.append("}}")
                index += 2
                continue
            if char == "{":
                end = text.find("}", index + 1)
                if end == -1:
                    parts.append("{{")
                    index += 1
                    continue
                parts.append(PLACEHOLDER)
                count += 1
                index = end + 1
                continue
            if char == "}":
                parts.append("}}")
                index += 1
                continue
            parts.append(char)
            index += 1

        return "".join(parts), count

    @staticmethod
    def _normalize_common(template: str) -> str:
        template = template.replace("%%", "\x00")
        template = _NAMED_PERCENT_PLACEHOLDER.sub(PLACEHOLDER, template)
        template = _PERCENT_PLACEHOLDER.sub(PLACEHOLDER, template)
        template = template.replace("\x00", "%")
        template = re.sub(r"\s+", " ", template).strip()
        while template.endswith(";"):
            template = template[:-1].rstrip()
        return template

    @staticmethod
    def _fingerprint_normalized(template: str) -> str:
        digest = hashlib.sha256(template.encode("utf-8")).hexdigest()
        return digest[:FINGERPRINT_LENGTH]

    def _validate_snapshot(self, state: dict) -> dict[str, Any]:
        if not isinstance(state, dict):
            raise SqlAuditError("SQL_SNAPSHOT_INVALID", "snapshot must be a dictionary")
        if state.get("version") != 1:
            raise SqlAuditError("SQL_SNAPSHOT_INVALID", "unsupported snapshot version")

        required = {"version", "findings", "reported", "whitelist", "stats"}
        if set(state) != required:
            raise SqlAuditError("SQL_SNAPSHOT_INVALID", "snapshot fields are invalid")

        raw_findings = state["findings"]
        if not isinstance(raw_findings, list):
            raise SqlAuditError("SQL_SNAPSHOT_INVALID", "findings must be a list")
        findings: dict[tuple[str, int, str], Finding] = {}
        for raw_finding in raw_findings:
            if not isinstance(raw_finding, dict):
                raise SqlAuditError("SQL_SNAPSHOT_INVALID", "finding must be a dictionary")
            if set(raw_finding) != {"path", "line", "template", "fingerprint", "kind"}:
                raise SqlAuditError("SQL_SNAPSHOT_INVALID", "finding fields are invalid")
            path = raw_finding["path"]
            line = raw_finding["line"]
            template = raw_finding["template"]
            fingerprint = raw_finding["fingerprint"]
            kind = raw_finding["kind"]
            if not isinstance(path, str):
                raise SqlAuditError("SQL_SNAPSHOT_INVALID", "finding path is invalid")
            if isinstance(line, bool) or not isinstance(line, int) or line < 1:
                raise SqlAuditError("SQL_SNAPSHOT_INVALID", "finding line is invalid")
            if not isinstance(template, str):
                raise SqlAuditError("SQL_SNAPSHOT_INVALID", "finding template is invalid")
            if not isinstance(fingerprint, str) or not _FINGERPRINT_RE.fullmatch(fingerprint):
                raise SqlAuditError("SQL_SNAPSHOT_INVALID", "finding fingerprint is invalid")
            if not isinstance(kind, str) or not kind:
                raise SqlAuditError("SQL_SNAPSHOT_INVALID", "finding kind is invalid")
            key = (path, line, fingerprint)
            if key in findings:
                raise SqlAuditError("SQL_SNAPSHOT_INVALID", "duplicate finding key")
            findings[key] = Finding(path, line, template, fingerprint, kind)

        raw_reported = state["reported"]
        if not isinstance(raw_reported, list):
            raise SqlAuditError("SQL_SNAPSHOT_INVALID", "reported must be a list")
        reported: set[tuple[str, int, str]] = set()
        for raw_key in raw_reported:
            if not isinstance(raw_key, (list, tuple)) or len(raw_key) != 3:
                raise SqlAuditError("SQL_SNAPSHOT_INVALID", "reported key is invalid")
            path, line, fingerprint = raw_key
            if not isinstance(path, str):
                raise SqlAuditError("SQL_SNAPSHOT_INVALID", "reported path is invalid")
            if isinstance(line, bool) or not isinstance(line, int) or line < 1:
                raise SqlAuditError("SQL_SNAPSHOT_INVALID", "reported line is invalid")
            if not isinstance(fingerprint, str) or not _FINGERPRINT_RE.fullmatch(fingerprint):
                raise SqlAuditError("SQL_SNAPSHOT_INVALID", "reported fingerprint is invalid")
            key = (path, line, fingerprint)
            if key in reported:
                raise SqlAuditError("SQL_SNAPSHOT_INVALID", "duplicate reported key")
            reported.add(key)
        if not set(findings).issubset(reported):
            raise SqlAuditError("SQL_SNAPSHOT_INVALID", "findings are not marked as reported")

        raw_whitelist = state["whitelist"]
        if not isinstance(raw_whitelist, list):
            raise SqlAuditError("SQL_SNAPSHOT_INVALID", "whitelist must be a list")
        whitelist: set[str] = set()
        for raw_template in raw_whitelist:
            if not isinstance(raw_template, str):
                raise SqlAuditError("SQL_SNAPSHOT_INVALID", "whitelist template is invalid")
            try:
                normalized = self.normalize_template(raw_template)
            except SqlAuditError as exc:
                raise SqlAuditError("SQL_SNAPSHOT_INVALID", exc.detail) from exc
            whitelist.add(normalized)

        raw_stats = state["stats"]
        if not isinstance(raw_stats, dict) or set(raw_stats) != set(_STAT_KEYS):
            raise SqlAuditError("SQL_SNAPSHOT_INVALID", "stats fields are invalid")
        stats: dict[str, int] = {}
        for key in _STAT_KEYS:
            value = raw_stats[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise SqlAuditError("SQL_SNAPSHOT_INVALID", f"stats value {key} is invalid")
            stats[key] = value
        if stats["findings"] != len(findings):
            raise SqlAuditError("SQL_SNAPSHOT_INVALID", "findings count is inconsistent")

        return {
            "findings": findings,
            "reported": reported,
            "whitelist": whitelist,
            "stats": stats,
        }
