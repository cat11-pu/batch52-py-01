"""Static audit of package install hooks.

Install hook scripts are parsed and walked for process execution, dynamic
evaluation, network download and writes outside the install tree. Findings are
weighted by control-flow reachability and cached by content hash.
"""

from __future__ import annotations

import ast
import copy
import hashlib
import io
import math
import os
import threading
import time
import tokenize
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any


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


_RULE_WEIGHTS = {
    "process_exec": 40,
    "dynamic_eval": 25,
    "network_fetch": 20,
    "out_of_tree_write": 30,
}

_COUNTER_KEYS = (
    "files_audited",
    "cache_hits",
    "findings",
    "high",
    "medium",
    "low",
    "clean",
    "truncated",
    "packages",
    "restores",
)

_VERDICT_RANK = {
    "UNKNOWN": 0,
    "CLEAN": 1,
    "LOW": 2,
    "MEDIUM": 3,
    "HIGH": 4,
    "SUSPICIOUS": 5,
}

_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
_LOOP_NODES = (ast.For, ast.AsyncFor, ast.While)

_PROCESS_EXACT = {
    "subprocess.Popen",
    "subprocess.run",
    "subprocess.call",
    "subprocess.check_call",
    "subprocess.check_output",
    "subprocess.getoutput",
    "subprocess.getstatusoutput",
    "os.system",
    "os.popen",
    "os.fork",
    "os.forkpty",
    "os.posix_spawn",
    "os.posix_spawnp",
    "os.startfile",
    "pty.spawn",
    "commands.getoutput",
    "commands.getstatusoutput",
    "asyncio.create_subprocess_exec",
    "asyncio.create_subprocess_shell",
    "multiprocessing.Process",
    "multiprocessing.get_context",
}

_DYNAMIC_EXACT = {
    "eval",
    "exec",
    "compile",
    "__import__",
    "execfile",
    "builtins.eval",
    "builtins.exec",
    "builtins.compile",
    "builtins.__import__",
    "importlib.import_module",
    "runpy.run_path",
    "runpy.run_module",
}

_NETWORK_EXACT = {
    "urllib.urlopen",
    "urllib.urlretrieve",
    "urllib.request.urlopen",
    "urllib.request.urlretrieve",
    "requests.get",
    "requests.post",
    "requests.put",
    "requests.patch",
    "requests.delete",
    "requests.head",
    "requests.options",
    "requests.request",
    "requests.api.get",
    "requests.api.post",
    "requests.api.put",
    "requests.api.patch",
    "requests.api.delete",
    "requests.api.head",
    "requests.api.options",
    "requests.api.request",
    "httpx.get",
    "httpx.post",
    "httpx.put",
    "httpx.patch",
    "httpx.delete",
    "httpx.head",
    "httpx.options",
    "httpx.request",
    "aiohttp.request",
    "ftplib.FTP.retrbinary",
    "ftplib.FTP.retrlines",
}

_NETWORK_METHODS = {
    "get",
    "post",
    "put",
    "patch",
    "delete",
    "head",
    "options",
    "request",
    "stream",
}

_WRITE_EXACT = {
    "open",
    "builtins.open",
    "io.open",
    "os.open",
    "os.mkdir",
    "os.makedirs",
    "os.remove",
    "os.unlink",
    "os.rmdir",
    "os.removedirs",
    "os.rename",
    "os.renames",
    "os.replace",
    "os.symlink",
    "os.link",
    "os.truncate",
    "shutil.copy",
    "shutil.copy2",
    "shutil.copyfile",
    "shutil.copytree",
    "shutil.move",
    "shutil.rmtree",
}

_PATH_WRITE_METHODS = {
    "write_text",
    "write_bytes",
    "touch",
    "mkdir",
    "rmdir",
    "unlink",
    "rename",
    "replace",
    "symlink_to",
    "hardlink_to",
}


def _score_value(value: float) -> int:
    return int(round(value))


def _reachability(value: float) -> float:
    return round(value, 6)


def _kind(node: ast.AST) -> str:
    return type(node).__name__.lower()


def _is_write_mode(mode: str | None) -> bool:
    if mode is None:
        return False
    return any(flag in mode for flag in ("w", "a", "x", "+"))


class _ImportResolver:
    def __init__(self, tree: ast.AST) -> None:
        self.aliases: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname:
                        self.aliases[alias.asname] = alias.name
                    else:
                        root = alias.name.split(".", 1)[0]
                        self.aliases[root] = root
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    local = alias.asname or alias.name
                    canonical = ".".join(
                        part for part in (module, alias.name) if part
                    )
                    self.aliases[local] = canonical or alias.name

    def qualify(self, node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            return self.aliases.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            base = self.qualify(node.value)
            if not base:
                return node.attr
            return f"{base}.{node.attr}"
        if isinstance(node, ast.Call):
            return self.qualify(node.func)
        if isinstance(node, ast.Subscript):
            return self.qualify(node.value)
        return None


@dataclass
class _ScanState:
    findings: list[Finding]
    statements: int = 0
    truncated: bool = False
    reason: str = ""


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
        self._reports: dict[str, AuditReport] = {}
        self._cache: dict[str, AuditReport] = {}
        self._counters = {key: 0 for key in _COUNTER_KEYS}

    def audit_file(self, path: str) -> AuditReport:
        path_text, file_path = self._coerce_path(path)
        with self._lock:
            deadline = time.monotonic() + max(
                float(self.max_scan_seconds), 0.0,
            )
            raw = self._read_bytes(file_path)
            if len(raw) > self.max_file_bytes:
                digest = hashlib.sha256(raw).hexdigest()
                report = self._make_report(
                    path_text, digest, [], truncated=True,
                    reason="file_too_large", cached=False,
                )
                self._commit(report, digest, files=1)
                return report

            tree = self._parse_source(raw, file_path)
            root = os.path.dirname(file_path)
            sources = self._source_plan(
                [(file_path, raw, tree)], root, [root],
            )
            digest = self._digest_audited_sources(sources)
            cached = self._cache.get(digest)
            if cached is not None:
                report = replace(cached, path=path_text, cached=True)
                self._reports[path_text] = report
                self._counters["cache_hits"] += 1
                return report

            report = self._audit_sources(
                path_text, digest, sources, root, [root], deadline,
            )
            self._commit(report, digest, files=1)
            return report

    def audit_package(self, path: str) -> AuditReport:
        path_text, package_path = self._coerce_path(path)
        with self._lock:
            deadline = time.monotonic() + max(
                float(self.max_scan_seconds), 0.0,
            )
            if os.path.isdir(package_path):
                root = os.path.abspath(package_path)
                if os.path.isfile(os.path.join(root, "pyproject.toml")):
                    package_path = os.path.join(root, "pyproject.toml")
            elif os.path.isfile(package_path):
                root = os.path.abspath(os.path.dirname(package_path))
            else:
                raise HookAuditError(
                    "HOOK_FILE_ERROR", f"package not found: {path_text}",
                )

            seeds, digest_parts, backend_roots = self._package_sources(
                package_path, root,
            )
            import_roots = [root]
            for extra in backend_roots:
                if extra not in import_roots:
                    import_roots.append(extra)
            sources = self._source_plan(seeds, root, import_roots)
            digest_parts.extend(
                (source_path, raw) for source_path, raw, _ in sources
            )
            digest = self._digest_sources(digest_parts, root)
            cached = self._cache.get(digest)
            if cached is not None:
                report = replace(cached, path=path_text, cached=True)
                self._reports[path_text] = report
                self._counters["cache_hits"] += 1
                return report

            report = self._audit_sources(
                path_text, digest, sources, root, import_roots, deadline,
            )
            self._commit(
                report, digest, files=len(sources), packages=1,
            )
            return report

    def walk_branches(self, node) -> list[BranchNode]:
        if not isinstance(node, ast.AST):
            raise HookAuditError("HOOK_NODE_INVALID", type(node).__name__)
        if isinstance(node, ast.stmt):
            body = [node]
        else:
            body = getattr(node, "body", None)
        if not isinstance(body, list):
            return []
        rows: list[BranchNode] = []

        def visit(stmt: ast.AST, reach: float) -> None:
            rows.append(BranchNode(
                getattr(stmt, "lineno", 0), _kind(stmt), _reachability(reach),
            ))
            if isinstance(stmt, _FUNCTION_NODES):
                for child in stmt.body:
                    visit(child, reach * 0.8)
            elif isinstance(stmt, ast.ClassDef):
                for child in stmt.body:
                    visit(child, reach * 0.7)
            elif isinstance(stmt, ast.If):
                for child in stmt.body:
                    visit(child, reach * 0.9)
                for child in stmt.orelse:
                    visit(child, reach * 0.9)
            elif isinstance(stmt, _LOOP_NODES):
                for child in stmt.body:
                    visit(child, reach * 0.9)
                for child in stmt.orelse:
                    visit(child, reach * 0.9)
            elif isinstance(stmt, ast.Match):
                for case in stmt.cases:
                    for child in case.body:
                        visit(child, reach * 0.9)
            elif isinstance(stmt, (ast.Try, ast.TryStar)):
                for child in stmt.body:
                    visit(child, reach)
                for handler in stmt.handlers:
                    for child in handler.body:
                        visit(child, reach * 0.9)
                for child in stmt.orelse:
                    visit(child, reach * 0.9)
                for child in stmt.finalbody:
                    visit(child, reach)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for child in stmt.body:
                    visit(child, reach)

        for statement in body:
            if isinstance(statement, ast.stmt):
                visit(statement, 1.0)
        return rows

    def score(self, call_chain) -> int:
        if isinstance(call_chain, (str, bytes, bytearray)):
            raise HookAuditError(
                "HOOK_CHAIN_INVALID", type(call_chain).__name__,
            )
        if not isinstance(call_chain, Sequence):
            raise HookAuditError(
                "HOOK_CHAIN_INVALID", type(call_chain).__name__,
            )
        total = 0.0
        for item in call_chain:
            if isinstance(item, str):
                rule = item
                reach = 1.0
            elif isinstance(item, Mapping):
                if "rule" not in item:
                    raise HookAuditError("HOOK_RULE_UNKNOWN", item)
                rule = item["rule"]
                reach = item.get("reachability", 1.0)
            else:
                raise HookAuditError(
                    "HOOK_CHAIN_INVALID", type(item).__name__,
                )
            if not isinstance(rule, str) or rule not in _RULE_WEIGHTS:
                raise HookAuditError("HOOK_RULE_UNKNOWN", rule)
            if (isinstance(reach, bool)
                    or not isinstance(reach, (int, float))
                    or not math.isfinite(float(reach))
                    or not 0.0 <= float(reach) <= 1.0):
                raise HookAuditError(
                    "HOOK_REACHABILITY_INVALID", reach,
                )
            total += _RULE_WEIGHTS[rule] * float(reach)
        return min(100, _score_value(total))

    def verdict(self) -> str:
        with self._lock:
            if not self._reports:
                return "UNKNOWN"
            return max(
                (report.verdict for report in self._reports.values()),
                key=lambda value: _VERDICT_RANK.get(value, 0),
            )

    def report(self, path: str | None = None) -> AuditReport | None:
        with self._lock:
            if path is None:
                if not self._reports:
                    return None
                return next(reversed(self._reports.values()))
            try:
                key = os.fspath(path)
            except TypeError:
                return None
            report = self._reports.get(key)
            if report is not None:
                return report
            absolute = os.path.abspath(key)
            for stored_path, stored_report in self._reports.items():
                if os.path.abspath(stored_path) == absolute:
                    return stored_report
            return None

    def findings(self, path: str | None = None) -> list[Finding]:
        with self._lock:
            if path is not None:
                try:
                    key = os.fspath(path)
                except TypeError:
                    return []
                report = self._reports.get(key)
                if report is None:
                    absolute = os.path.abspath(key)
                    for stored_path, stored_report in self._reports.items():
                        if os.path.abspath(stored_path) == absolute:
                            report = stored_report
                            break
                return list(report.findings) if report is not None else []
            result: list[Finding] = []
            seen_digests: set[str] = set()
            for report in self._reports.values():
                if report.digest in seen_digests:
                    continue
                seen_digests.add(report.digest)
                result.extend(report.findings)
            return result

    def rules(self) -> dict:
        return dict(_RULE_WEIGHTS)

    def snapshot(self) -> dict:
        with self._lock:
            reports = copy.deepcopy(self._reports)
            represented = {
                report.digest for report in reports.values()
            }
            for digest, report in self._cache.items():
                if digest not in represented:
                    reports[f"__hook_cache__:{digest}"] = copy.deepcopy(report)
            return copy.deepcopy({
                "version": 1,
                "reports": reports,
                "counters": self._counters,
            })

    def restore(self, state: dict) -> None:
        if not isinstance(state, dict):
            raise HookAuditError("HOOK_SNAPSHOT_INVALID", "state")
        required = {"version", "reports", "counters"}
        if set(state) != required:
            raise HookAuditError("HOOK_SNAPSHOT_INVALID", "fields")
        version = state["version"]
        if (isinstance(version, bool) or not isinstance(version, int)
                or version != 1):
            raise HookAuditError("HOOK_SNAPSHOT_INVALID", "version")
        reports_value = state["reports"]
        counters_value = state["counters"]
        if not isinstance(reports_value, dict):
            raise HookAuditError("HOOK_SNAPSHOT_INVALID", "reports")
        if not isinstance(counters_value, dict):
            raise HookAuditError("HOOK_SNAPSHOT_INVALID", "counters")

        reports: dict[str, AuditReport] = {}
        cached_only: dict[str, AuditReport] = {}
        for key, value in reports_value.items():
            if not isinstance(key, str):
                raise HookAuditError("HOOK_SNAPSHOT_INVALID", "report path")
            report = self._report_from_snapshot(key, value)
            if key.startswith("__hook_cache__:"):
                cached_only[report.digest] = report
            else:
                reports[key] = report

        counters: dict[str, int] = {}
        for key in _COUNTER_KEYS:
            if key not in counters_value:
                raise HookAuditError("HOOK_SNAPSHOT_INVALID", key)
            value = counters_value[key]
            if (isinstance(value, bool) or not isinstance(value, int)
                    or value < 0):
                raise HookAuditError("HOOK_SNAPSHOT_INVALID", key)
            counters[key] = value

        cache: dict[str, AuditReport] = {}
        for report in reports.values():
            current = cache.get(report.digest)
            if current is None or (current.cached and not report.cached):
                cache[report.digest] = report
        cache.update(cached_only)

        with self._lock:
            self._reports = reports
            self._cache = cache
            counters["restores"] += 1
            self._counters = counters

    def stats(self) -> dict:
        with self._lock:
            return {key: self._counters[key] for key in _COUNTER_KEYS}

    def _coerce_path(self, path: str) -> tuple[str, str]:
        try:
            value = os.fspath(path)
        except TypeError as exc:
            raise HookAuditError(
                "HOOK_FILE_ERROR", type(path).__name__,
            ) from exc
        if isinstance(value, bytes):
            value = os.fsdecode(value)
        if not isinstance(value, str):
            raise HookAuditError("HOOK_FILE_ERROR", type(path).__name__)
        return value, os.path.abspath(value)

    def _read_bytes(self, path: str) -> bytes:
        try:
            with open(path, "rb") as handle:
                return handle.read()
        except OSError as exc:
            raise HookAuditError("HOOK_FILE_ERROR", str(exc)) from exc

    def _parse_source(self, raw: bytes, path: str) -> ast.Module:
        try:
            encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
            text = raw.decode(encoding)
            return ast.parse(text, filename=path)
        except (SyntaxError, UnicodeError, LookupError, ValueError) as exc:
            raise HookAuditError("HOOK_PARSE_ERROR", str(exc)) from exc

    def _package_sources(
        self, package_path: str, root: str,
    ) -> tuple[list[tuple[str, bytes, ast.Module]],
               list[tuple[str, bytes]], list[str]]:
        seeds: list[tuple[str, bytes, ast.Module]] = []
        digest_parts: list[tuple[str, bytes]] = []
        backend_roots: list[str] = []
        seen: set[str] = set()

        candidates: list[str] = []
        backend_candidates: list[str] = []
        if os.path.basename(package_path) == "pyproject.toml":
            pyproject_path = package_path
        else:
            pyproject_path = os.path.join(root, "pyproject.toml")
        if os.path.isfile(pyproject_path):
            pyproject_raw = self._read_bytes(pyproject_path)
            if len(pyproject_raw) > self.max_file_bytes:
                placeholder = ast.Module(body=[], type_ignores=[])
                return (
                    [(pyproject_path, pyproject_raw, placeholder)],
                    [(pyproject_path, pyproject_raw)],
                    [],
                )
            try:
                metadata = tomllib.loads(pyproject_raw.decode("utf-8"))
            except (UnicodeError, tomllib.TOMLDecodeError) as exc:
                raise HookAuditError("HOOK_PARSE_ERROR", str(exc)) from exc
            digest_parts.append((pyproject_path, pyproject_raw))
            build_system = metadata.get("build-system", {})
            if isinstance(build_system, dict):
                backend_paths = build_system.get("backend-path", [])
                if isinstance(backend_paths, list):
                    for item in backend_paths:
                        if isinstance(item, str):
                            candidate = os.path.abspath(
                                os.path.join(root, item),
                            )
                            if self._is_within(candidate, root):
                                backend_roots.append(candidate)
                backend = build_system.get("build-backend")
                if isinstance(backend, str):
                    backend_module = backend.split(":", 1)[0]
                    resolved_backend = self._resolve_module_files(
                        backend_module, backend_roots or [root], root,
                    )
                    backend_candidates.extend(resolved_backend)

        setup_py = os.path.join(root, "setup.py")
        if os.path.isfile(setup_py):
            candidates.append(setup_py)
        candidates.extend(backend_candidates)

        for candidate in candidates:
            if candidate in seen or not os.path.isfile(candidate):
                continue
            seen.add(candidate)
            raw = self._read_bytes(candidate)
            digest_parts.append((candidate, raw))
            if len(raw) > self.max_file_bytes:
                seeds.append((
                    candidate, raw, ast.Module(body=[], type_ignores=[]),
                ))
                continue
            tree = self._parse_source(raw, candidate)
            seeds.append((candidate, raw, tree))
        return seeds, digest_parts, backend_roots

    def _digest_sources(
        self, parts: list[tuple[str, bytes]], root: str,
    ) -> str:
        digest = hashlib.sha256()
        unique: dict[str, bytes] = {}
        for path, raw in parts:
            unique[os.path.abspath(path)] = raw
        for path, raw in sorted(
                unique.items(),
                key=lambda item: os.path.relpath(item[0], root)):
            relative = os.path.relpath(path, root)
            encoded = relative.encode("utf-8", "surrogatepass")
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
            digest.update(len(raw).to_bytes(8, "big"))
            digest.update(raw)
        return digest.hexdigest()

    def _digest_audited_sources(
        self, sources: list[tuple[str, bytes, ast.Module]],
    ) -> str:
        digest = hashlib.sha256()
        for _, raw, _ in sources:
            digest.update(len(raw).to_bytes(8, "big"))
            digest.update(raw)
        return digest.hexdigest()

    def _source_plan(
        self,
        seeds: list[tuple[str, bytes, ast.Module]],
        root: str,
        import_roots: list[str],
    ) -> list[tuple[str, bytes, ast.Module]]:
        result: list[tuple[str, bytes, ast.Module]] = []
        seen: set[str] = set()
        for path, raw, tree in seeds:
            canonical = os.path.abspath(path)
            if canonical not in seen:
                seen.add(canonical)
                result.append((canonical, raw, tree))
            if not self.include_imports:
                continue
            for imported in self._collect_local_imports(
                    tree, canonical, import_roots, root):
                if imported in seen:
                    continue
                seen.add(imported)
                imported_raw = self._read_bytes(imported)
                if len(imported_raw) > self.max_file_bytes:
                    result.append((imported, imported_raw, ast.Module(
                        body=[], type_ignores=[],
                    )))
                    continue
                imported_tree = self._parse_source(imported_raw, imported)
                result.append((imported, imported_raw, imported_tree))
        return result

    def _audit_sources(
        self,
        report_path: str,
        digest: str,
        sources: list[tuple[str, bytes, ast.Module]],
        root: str,
        import_roots: list[str],
        deadline: float,
    ) -> AuditReport:
        state = _ScanState(findings=[])
        oversized = any(
            len(raw) > self.max_file_bytes for _, raw, _ in sources
        )
        if oversized:
            return self._make_report(
                report_path, digest, [], truncated=True,
                reason="file_too_large", cached=False,
            )
        if time.monotonic() >= deadline:
            return self._make_report(
                report_path, digest, [], truncated=True,
                reason="time_limit", cached=False,
            )

        for source_path, raw, tree in sources:
            if not self._check_deadline(state, deadline):
                break
            resolver = _ImportResolver(tree)
            self._scan_statements(
                tree.body, 1.0, resolver, root, state, deadline,
            )
            if state.truncated:
                break

        if state.truncated and not state.reason:
            state.reason = "statement_limit"
        findings = tuple(state.findings)
        if state.truncated:
            return self._make_report(
                report_path, digest, findings, truncated=True,
                reason=state.reason, cached=False,
            )
        score = self.score([
            {"rule": item.rule, "reachability": item.reachability}
            for item in findings
        ])
        verdict = self._verdict_for_score(score)
        return AuditReport(
            path=report_path,
            digest=digest,
            findings=findings,
            score=score,
            verdict=verdict,
            truncated=False,
            reason="",
            cached=False,
        )

    def _scan_statements(
        self,
        statements: list[ast.stmt],
        reach: float,
        resolver: _ImportResolver,
        root: str,
        state: _ScanState,
        deadline: float,
    ) -> None:
        for statement in statements:
            if state.truncated:
                return
            if not self._check_deadline(state, deadline):
                return
            state.statements += 1
            if state.statements > self.max_statements:
                state.truncated = True
                state.reason = "statement_limit"
                return
            self._scan_statement(
                statement, reach, resolver, root, state, deadline,
            )

    def _scan_statement(
        self,
        statement: ast.stmt,
        reach: float,
        resolver: _ImportResolver,
        root: str,
        state: _ScanState,
        deadline: float,
    ) -> None:
        if isinstance(statement, _FUNCTION_NODES):
            self._scan_fields(
                statement, reach, resolver, root, state, deadline,
                skip={"body"},
            )
            self._scan_statements(
                statement.body, reach * 0.8, resolver, root, state, deadline,
            )
            return
        if isinstance(statement, ast.ClassDef):
            self._scan_fields(
                statement, reach, resolver, root, state, deadline,
                skip={"body"},
            )
            self._scan_statements(
                statement.body, reach * 0.7, resolver, root, state, deadline,
            )
            return
        if isinstance(statement, ast.If):
            self._scan_node(
                statement.test, reach, resolver, root, state, deadline,
            )
            self._scan_statements(
                statement.body, reach * 0.9, resolver, root, state, deadline,
            )
            self._scan_statements(
                statement.orelse, reach * 0.9, resolver, root, state, deadline,
            )
            return
        if isinstance(statement, _LOOP_NODES):
            self._scan_fields(
                statement, reach, resolver, root, state, deadline,
                skip={"body", "orelse"},
            )
            self._scan_statements(
                statement.body, reach * 0.9, resolver, root, state, deadline,
            )
            self._scan_statements(
                statement.orelse, reach * 0.9, resolver, root, state, deadline,
            )
            return
        if isinstance(statement, ast.Match):
            self._scan_node(
                statement.subject, reach, resolver, root, state, deadline,
            )
            for case in statement.cases:
                if case.guard is not None:
                    self._scan_node(
                        case.guard, reach * 0.9, resolver, root, state,
                        deadline,
                    )
                self._scan_statements(
                    case.body, reach * 0.9, resolver, root, state, deadline,
                )
            return
        if isinstance(statement, (ast.Try, ast.TryStar)):
            self._scan_statements(
                statement.body, reach, resolver, root, state, deadline,
            )
            for handler in statement.handlers:
                self._scan_statements(
                    handler.body, reach * 0.9, resolver, root, state, deadline,
                )
            self._scan_statements(
                statement.orelse, reach * 0.9, resolver, root, state, deadline,
            )
            self._scan_statements(
                statement.finalbody, reach, resolver, root, state, deadline,
            )
            return
        if isinstance(statement, (ast.With, ast.AsyncWith)):
            self._scan_fields(
                statement, reach, resolver, root, state, deadline,
                skip={"body"},
            )
            self._scan_statements(
                statement.body, reach, resolver, root, state, deadline,
            )
            return
        self._scan_fields(statement, reach, resolver, root, state, deadline)

    def _scan_fields(
        self,
        node: ast.AST,
        reach: float,
        resolver: _ImportResolver,
        root: str,
        state: _ScanState,
        deadline: float,
        *,
        skip: set[str] | None = None,
    ) -> None:
        skipped = skip or set()
        for field, value in ast.iter_fields(node):
            if field in skipped:
                continue
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, ast.AST):
                        self._scan_node(
                            item, reach, resolver, root, state, deadline,
                        )
            elif isinstance(value, ast.AST):
                self._scan_node(
                    value, reach, resolver, root, state, deadline,
                )

    def _scan_node(
        self,
        node: ast.AST,
        reach: float,
        resolver: _ImportResolver,
        root: str,
        state: _ScanState,
        deadline: float,
    ) -> None:
        if state.truncated:
            return
        if not self._check_deadline(state, deadline):
            return
        if isinstance(node, ast.stmt):
            return
        if isinstance(node, ast.Lambda):
            self._scan_fields(
                node, reach, resolver, root, state, deadline,
                skip={"body"},
            )
            self._scan_node(
                node.body, reach * 0.8, resolver, root, state, deadline,
            )
            return
        if isinstance(node, ast.IfExp):
            self._scan_node(node.test, reach, resolver, root, state, deadline)
            self._scan_node(
                node.body, reach * 0.9, resolver, root, state, deadline,
            )
            self._scan_node(
                node.orelse, reach * 0.9, resolver, root, state, deadline,
            )
            return
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp,
                             ast.GeneratorExp)):
            for generator in node.generators:
                self._scan_node(
                    generator.iter, reach * 0.9, resolver, root, state,
                    deadline,
                )
                for condition in generator.ifs:
                    self._scan_node(
                        condition, reach * 0.9, resolver, root, state, deadline,
                    )
            for field in ("elt", "key", "value"):
                child = getattr(node, field, None)
                if isinstance(child, ast.AST):
                    self._scan_node(
                        child, reach * 0.9, resolver, root, state, deadline,
                    )
            return
        if isinstance(node, ast.Call):
            target = resolver.qualify(node.func)
            if target:
                rule = self._rule_for_call(target, node, resolver, root)
                if rule is not None:
                    weight = _RULE_WEIGHTS[rule]
                    value = _reachability(reach)
                    state.findings.append(Finding(
                        rule=rule,
                        lineno=getattr(node, "lineno", 0),
                        target=target,
                        weight=weight,
                        reachability=value,
                        score=_score_value(weight * value),
                    ))
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.stmt):
                continue
            self._scan_node(child, reach, resolver, root, state, deadline)

    def _rule_for_call(
        self,
        target: str,
        node: ast.Call,
        resolver: _ImportResolver,
        root: str,
    ) -> str | None:
        if (target in _PROCESS_EXACT
                or target.startswith(
                    ("os.exec", "os.spawn", "os.posix_spawn"),
                )):
            return "process_exec"
        if target in _DYNAMIC_EXACT:
            return "dynamic_eval"
        if self._is_network_target(target):
            return "network_fetch"
        if self._is_out_of_tree_write(target, node, resolver, root):
            return "out_of_tree_write"
        return None

    def _is_network_target(self, target: str) -> bool:
        if target in _NETWORK_EXACT:
            return True
        parts = target.rsplit(".", 1)
        if len(parts) == 2 and parts[1] in _NETWORK_METHODS:
            prefix = parts[0]
            return (
                prefix in {
                    "requests", "requests.Session", "requests.sessions",
                    "httpx", "httpx.Client", "httpx.AsyncClient",
                    "aiohttp", "aiohttp.ClientSession",
                }
                or prefix.startswith((
                    "requests.", "httpx.", "aiohttp.", "urllib3.",
                    "http.client.",
                ))
            )
        return False

    def _is_out_of_tree_write(
        self,
        target: str,
        node: ast.Call,
        resolver: _ImportResolver,
        root: str,
    ) -> bool:
        path_node: ast.AST | None = None
        if target in {"open", "builtins.open", "io.open", "os.open"}:
            if not self._call_has_write_mode(node):
                return False
            if node.args:
                path_node = node.args[0]
        elif target in {
            "os.rename", "os.renames", "os.replace", "os.link", "os.symlink",
        }:
            if len(node.args) >= 2:
                path_node = node.args[1]
        elif target in {
            "shutil.copy", "shutil.copy2", "shutil.copyfile", "shutil.move",
        }:
            if len(node.args) >= 2:
                path_node = node.args[1]
        elif target in _WRITE_EXACT:
            if node.args:
                path_node = node.args[0]
        elif (target.rsplit(".", 1)[-1] == "open"
              and isinstance(node.func, ast.Attribute)):
            if self._call_has_write_mode(node, mode_index=0):
                path_node = node.func.value
        elif target.rsplit(".", 1)[-1] in _PATH_WRITE_METHODS:
            if isinstance(node.func, ast.Attribute):
                path_node = node.func.value
        if path_node is None:
            return False
        value = self._static_path(path_node, resolver)
        if value is None:
            return False
        return not self._is_within(value, root)

    def _call_has_write_mode(
        self, node: ast.Call, *, mode_index: int = 1,
    ) -> bool:
        mode_node: ast.AST | None = None
        if len(node.args) > mode_index:
            mode_node = node.args[mode_index]
        else:
            for keyword in node.keywords:
                if keyword.arg == "mode":
                    mode_node = keyword.value
                    break
        if mode_node is None:
            return False
        if isinstance(mode_node, ast.Constant) and isinstance(
                mode_node.value, str):
            return _is_write_mode(mode_node.value)
        return self._write_flag_node(mode_node)

    def _write_flag_node(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Attribute):
            return node.attr in {
                "O_WRONLY", "O_RDWR", "O_CREAT", "O_TRUNC", "O_APPEND",
            }
        if isinstance(node, ast.Name):
            return node.id in {
                "O_WRONLY", "O_RDWR", "O_CREAT", "O_TRUNC", "O_APPEND",
            }
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            return (
                self._write_flag_node(node.left)
                or self._write_flag_node(node.right)
            )
        return False

    def _static_path(
        self, node: ast.AST, resolver: _ImportResolver,
    ) -> str | None:
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                return node.value
            if isinstance(node.value, bytes):
                return os.fsdecode(node.value)
            return None
        if isinstance(node, ast.JoinedStr):
            chunks: list[str] = []
            for value in node.values:
                if isinstance(value, ast.Constant):
                    chunks.append(str(value.value))
                else:
                    chunks.append("*")
            return "".join(chunks)
        if isinstance(node, ast.BinOp) and isinstance(
                node.op, (ast.Add, ast.Div)):
            left = self._static_path(node.left, resolver)
            right = self._static_path(node.right, resolver)
            if left is not None and right is not None:
                if isinstance(node.op, ast.Add):
                    return left + right
                return os.path.join(left, right)
            return None
        if isinstance(node, ast.Call):
            target = resolver.qualify(node.func)
            if target in {
                "Path", "pathlib.Path", "PurePath", "pathlib.PurePath",
            } and node.args:
                return self._static_path(node.args[0], resolver)
            if target in {"os.path.join", "posixpath.join"}:
                parts = [
                    self._static_path(arg, resolver) for arg in node.args
                ]
                if all(part is not None for part in parts):
                    return os.path.join(*parts)  # type: ignore[arg-type]
            if (target and target.endswith(".joinpath")
                    and isinstance(node.func, ast.Attribute)):
                base = self._static_path(node.func.value, resolver)
                parts = [
                    self._static_path(arg, resolver) for arg in node.args
                ]
                if base is not None and all(
                        part is not None for part in parts):
                    return os.path.join(base, *parts)  # type: ignore[arg-type]
            if target in {"os.fspath", "os.fsdecode"} and node.args:
                return self._static_path(node.args[0], resolver)
        return None

    def _is_within(self, path: str, root: str) -> bool:
        expanded = os.path.expanduser(path)
        absolute = (
            os.path.abspath(expanded) if os.path.isabs(expanded)
            else os.path.abspath(os.path.join(root, expanded))
        )
        try:
            return os.path.commonpath(
                [os.path.abspath(root), absolute],
            ) == os.path.abspath(root)
        except ValueError:
            return False

    def _collect_local_imports(
        self,
        tree: ast.AST,
        current_path: str,
        import_roots: list[str],
        project_root: str,
    ) -> list[str]:
        result: list[str] = []
        seen: set[str] = set()
        for node in ast.walk(tree):
            modules: list[str] = []
            if isinstance(node, ast.Import):
                modules.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = ""
                if node.level:
                    base = os.path.dirname(current_path)
                    for _ in range(node.level - 1):
                        base = os.path.dirname(base)
                    if node.module:
                        modules.append(node.module)
                    for alias in node.names:
                        if alias.name == "*":
                            continue
                        full = ".".join(
                            part for part in (node.module, alias.name) if part
                        )
                        modules.append(full)
                else:
                    if node.module:
                        modules.append(node.module)
                    for alias in node.names:
                        if alias.name == "*":
                            continue
                        modules.append(
                            ".".join(
                                part for part in (node.module, alias.name)
                                if part
                            )
                        )
            if not modules:
                continue
            if isinstance(node, ast.ImportFrom) and node.level:
                bases = [base]
            else:
                bases = import_roots
            for module in modules:
                for resolved in self._resolve_module_files(
                        module, bases, project_root):
                    if resolved not in seen:
                        seen.add(resolved)
                        result.append(resolved)
        return result

    def _resolve_module_files(
        self, module: str, bases: list[str], project_root: str,
    ) -> list[str]:
        if not module:
            return []
        parts = module.split(".")
        result: list[str] = []
        for base in bases:
            current = os.path.abspath(base)
            initializers: list[str] = []
            for index, part in enumerate(parts):
                current = os.path.join(current, part)
                if index < len(parts) - 1:
                    initializer = os.path.join(current, "__init__.py")
                    if (os.path.isfile(initializer)
                            and self._is_within(initializer, project_root)):
                        initializers.append(os.path.abspath(initializer))
            candidates = initializers + [
                current + ".py", os.path.join(current, "__init__.py"),
            ]
            for candidate in candidates:
                if (os.path.isfile(candidate)
                        and self._is_within(candidate, project_root)):
                    absolute = os.path.abspath(candidate)
                    if absolute not in result:
                        result.append(absolute)
        return result

    def _check_deadline(self, state: _ScanState, deadline: float) -> bool:
        if time.monotonic() >= deadline:
            state.truncated = True
            state.reason = "time_limit"
            return False
        return True

    def _make_report(
        self,
        path: str,
        digest: str,
        findings: list[Finding],
        *,
        truncated: bool,
        reason: str,
        cached: bool,
    ) -> AuditReport:
        if truncated:
            return AuditReport(
                path=path,
                digest=digest,
                findings=tuple(findings),
                score=100,
                verdict="SUSPICIOUS",
                truncated=True,
                reason=reason,
                cached=cached,
            )
        score = self.score([
            {"rule": item.rule, "reachability": item.reachability}
            for item in findings
        ])
        return AuditReport(
            path=path,
            digest=digest,
            findings=tuple(findings),
            score=score,
            verdict=self._verdict_for_score(score),
            truncated=False,
            reason=reason,
            cached=cached,
        )

    def _commit(
        self, report: AuditReport, digest: str, *,
        files: int = 0, packages: int = 0,
    ) -> None:
        self._reports[report.path] = report
        self._cache[digest] = report
        self._counters["files_audited"] += files
        self._counters["packages"] += packages
        self._counters["findings"] += len(report.findings)
        if report.truncated:
            self._counters["truncated"] += 1
            return
        key = report.verdict.lower()
        if key in {"high", "medium", "low", "clean"}:
            self._counters[key] += 1

    def _verdict_for_score(self, score: int) -> str:
        if score >= 70:
            return "HIGH"
        if score >= 40:
            return "MEDIUM"
        if score > 0:
            return "LOW"
        return "CLEAN"

    def _report_from_snapshot(self, key: str, value: Any) -> AuditReport:
        if isinstance(value, AuditReport):
            report = copy.deepcopy(value)
        elif isinstance(value, dict):
            try:
                raw_findings = value["findings"]
                if not isinstance(raw_findings, (list, tuple)):
                    raise TypeError("findings")
                findings = [
                    self._finding_from_snapshot(item)
                    for item in raw_findings
                ]
                report = AuditReport(
                    path=value["path"],
                    digest=value["digest"],
                    findings=tuple(findings),
                    score=value["score"],
                    verdict=value["verdict"],
                    truncated=value["truncated"],
                    reason=value["reason"],
                    cached=value["cached"],
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise HookAuditError(
                    "HOOK_SNAPSHOT_INVALID", key,
                ) from exc
        else:
            raise HookAuditError("HOOK_SNAPSHOT_INVALID", key)

        valid = (
            isinstance(report.path, str)
            and isinstance(report.digest, str)
            and isinstance(report.findings, tuple)
            and all(isinstance(item, Finding) for item in report.findings)
            and isinstance(report.score, int)
            and not isinstance(report.score, bool)
            and 0 <= report.score <= 100
            and isinstance(report.verdict, str)
            and report.verdict in _VERDICT_RANK
            and isinstance(report.truncated, bool)
            and isinstance(report.reason, str)
            and isinstance(report.cached, bool)
        )
        if not valid:
            raise HookAuditError("HOOK_SNAPSHOT_INVALID", key)
        return copy.deepcopy(report)

    def _finding_from_snapshot(self, value: Any) -> Finding:
        if isinstance(value, Finding):
            return copy.deepcopy(value)
        if not isinstance(value, dict):
            raise HookAuditError("HOOK_SNAPSHOT_INVALID", "finding")
        try:
            finding = Finding(
                rule=value["rule"],
                lineno=value["lineno"],
                target=value["target"],
                weight=value["weight"],
                reachability=value["reachability"],
                score=value["score"],
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise HookAuditError(
                "HOOK_SNAPSHOT_INVALID", "finding",
            ) from exc
        if (not isinstance(finding.rule, str)
                or not isinstance(finding.lineno, int)
                or isinstance(finding.lineno, bool)
                or not isinstance(finding.target, str)
                or not isinstance(finding.weight, int)
                or isinstance(finding.weight, bool)
                or isinstance(finding.reachability, bool)
                or not isinstance(finding.reachability, (int, float))
                or not 0.0 <= float(finding.reachability) <= 1.0
                or not isinstance(finding.score, int)
                or isinstance(finding.score, bool)):
            raise HookAuditError("HOOK_SNAPSHOT_INVALID", "finding")
        return finding
