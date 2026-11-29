"""Static audit of check-then-use windows on filesystem paths."""

from __future__ import annotations

import ast
import copy
import os
import threading
from dataclasses import dataclass, field


_VERBS = frozenset({"check", "write", "delete", "rename", "rebind", "log", "other"})
_PATH_VERBS = frozenset({"check", "write", "delete", "rename"})
_USE_RULES = {
    "write": "TOCTOU_WRITE",
    "delete": "TOCTOU_DELETE",
    "rename": "TOCTOU_RENAME",
}
_UNKNOWN = object()


class AuditError(ValueError):
    """Raised when an audit request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Window:
    function: str
    path: str
    check_index: int
    check_call: str
    use_index: int
    use_call: str
    rule_id: str


@dataclass(frozen=True)
class PathTrack:
    path: str
    checks: tuple[int, ...]
    uses: tuple[int, ...]
    rebinds: tuple[int, ...]


@dataclass(frozen=True)
class Suppression:
    rule_id: str
    function: str | None
    path: str | None
    reason: str
    approver: str


@dataclass
class _PathAggregate:
    checks: list[int] = field(default_factory=list)
    uses: list[int] = field(default_factory=list)
    rebinds: list[int] = field(default_factory=list)


@dataclass
class _AuditRecord:
    name: str
    statements: tuple[dict, ...]
    aliases: dict[str, str]
    tracks: dict[str, _PathAggregate]
    windows: tuple[Window, ...]


def _call_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _call_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return None


def _eval_ast(node: ast.AST, env: dict[str, str]) -> object:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return env.get(node.id, _UNKNOWN)
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
                continue
            if not isinstance(value, ast.FormattedValue):
                return _UNKNOWN
            item = _eval_ast(value.value, env)
            if item is _UNKNOWN:
                return _UNKNOWN
            if value.conversion == ord("r"):
                item = repr(item)
            elif value.conversion == ord("s"):
                item = str(item)
            spec = ""
            if value.format_spec is not None:
                raw_spec = _eval_ast(value.format_spec, env)
                if not isinstance(raw_spec, str):
                    return _UNKNOWN
                spec = raw_spec
            try:
                parts.append(format(item, spec))
            except (TypeError, ValueError):
                return _UNKNOWN
        return "".join(parts)
    if isinstance(node, (ast.Tuple, ast.List)):
        values = [_eval_ast(item, env) for item in node.elts]
        if any(value is _UNKNOWN for value in values):
            return _UNKNOWN
        return tuple(values) if isinstance(node, ast.Tuple) else values
    if isinstance(node, ast.Dict):
        result: dict[object, object] = {}
        for key_node, value_node in zip(node.keys, node.values):
            if key_node is None:
                return _UNKNOWN
            key = _eval_ast(key_node, env)
            value = _eval_ast(value_node, env)
            if key is _UNKNOWN or value is _UNKNOWN:
                return _UNKNOWN
            try:
                result[key] = value
            except TypeError:
                return _UNKNOWN
        return result
    if isinstance(node, ast.BinOp):
        left = _eval_ast(node.left, env)
        right = _eval_ast(node.right, env)
        if left is _UNKNOWN or right is _UNKNOWN:
            return _UNKNOWN
        try:
            if isinstance(node.op, ast.Add) and isinstance(left, str) and isinstance(right, str):
                return left + right
            if isinstance(node.op, ast.Mod) and isinstance(left, str):
                return left % right
            if isinstance(node.op, ast.Div) and isinstance(left, str) and isinstance(right, str):
                return os.path.join(left, right)
        except (TypeError, ValueError):
            return _UNKNOWN
        return _UNKNOWN
    if isinstance(node, ast.Call):
        name = _call_name(node.func)
        args = [_eval_ast(arg, env) for arg in node.args]
        kwargs = {
            item.arg: _eval_ast(item.value, env)
            for item in node.keywords
            if item.arg is not None
        }
        if any(value is _UNKNOWN for value in args) or any(
            value is _UNKNOWN for value in kwargs.values()
        ):
            return _UNKNOWN

        if isinstance(node.func, ast.Attribute) and node.func.attr == "format":
            base = _eval_ast(node.func.value, env)
            if not isinstance(base, str):
                return _UNKNOWN
            try:
                return base.format(*args, **kwargs)
            except (IndexError, KeyError, TypeError, ValueError):
                return _UNKNOWN
        if name in {"os.path.join", "posixpath.join", "ntpath.join"}:
            if args and all(isinstance(arg, str) for arg in args):
                return os.path.join(*args)
            return _UNKNOWN
        if name in {"pathlib.Path", "pathlib.PurePath", "Path", "PurePath"}:
            if args and all(isinstance(arg, str) for arg in args):
                return os.path.join(*args)
            return _UNKNOWN
        if isinstance(node.func, ast.Attribute) and node.func.attr == "joinpath":
            base = _eval_ast(node.func.value, env)
            if isinstance(base, str) and all(isinstance(arg, str) for arg in args):
                return os.path.join(base, *args)
            return _UNKNOWN
        if name in {"os.path.normpath", "posixpath.normpath", "ntpath.normpath", "normpath"}:
            if len(args) == 1 and isinstance(args[0], str):
                return os.path.normpath(args[0])
            return _UNKNOWN
        if name in {"os.path.dirname", "posixpath.dirname", "ntpath.dirname"}:
            if len(args) == 1 and isinstance(args[0], str):
                return os.path.dirname(args[0])
            return _UNKNOWN
        if name in {"os.path.basename", "posixpath.basename", "ntpath.basename"}:
            if len(args) == 1 and isinstance(args[0], str):
                return os.path.basename(args[0])
            return _UNKNOWN
        if name in {"str", "os.fspath", "os.path.abspath", "os.path.realpath"}:
            if len(args) == 1 and isinstance(args[0], str):
                if name.endswith("abspath") or name.endswith("realpath"):
                    return os.path.normpath(args[0])
                return str(args[0])
            return _UNKNOWN
        if isinstance(node.func, ast.Attribute) and node.func.attr == "join":
            base = _eval_ast(node.func.value, env)
            if isinstance(base, str) and len(args) == 1 and isinstance(args[0], (list, tuple)):
                if all(isinstance(item, str) for item in args[0]):
                    return base.join(args[0])
            return _UNKNOWN
        return _UNKNOWN
    return _UNKNOWN


def _path_expression(raw: str) -> ast.AST | None:
    text = raw.strip()
    if not text:
        return None
    try:
        return ast.parse(text, mode="eval").body
    except (SyntaxError, ValueError):
        return None


def _evaluated_path(raw: str, env: dict[str, str]) -> str | None:
    expression = _path_expression(raw)
    if expression is None:
        return None
    value = _eval_ast(expression, env)
    return value if isinstance(value, str) and value else None


def _canonical_path(raw: str, env: dict[str, str]) -> str:
    if raw in env:
        return env[raw]
    value = _evaluated_path(raw, env)
    if value is None:
        value = raw
    canonical = os.path.normpath(value)
    env[raw] = canonical
    return canonical


def _canonical_without_env(raw: str) -> str:
    return _canonical_path(raw, {})


def _parse_assignment(call: str) -> tuple[str | None, ast.AST | None]:
    try:
        tree = ast.parse(call, mode="exec")
    except (SyntaxError, ValueError):
        return None, None
    if len(tree.body) != 1:
        return None, None
    statement = tree.body[0]
    if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
        target = statement.targets[0]
        if isinstance(target, ast.Name):
            return target.id, statement.value
    if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
        if statement.value is not None:
            return statement.target.id, statement.value
    return None, None


def _is_reconstruction(node: ast.AST | None, call: str, path: str | None) -> bool:
    lowered = call.lower()
    markers = (
        "os.path.join",
        ".join(",
        ".joinpath(",
        ".format(",
        "joinpath",
        "reconstruct",
        "concat",
        "format",
        'f"',
        "f'",
    )
    if any(marker in lowered for marker in markers):
        return True
    if " + " in call or "%" in call:
        return True

    def _node_reconstructs(value: ast.AST | None) -> bool:
        if value is None:
            return False
        if isinstance(value, (ast.BinOp, ast.JoinedStr)):
            return True
        if isinstance(value, ast.Call):
            name = (_call_name(value.func) or "").lower()
            return any(
                marker in name
                for marker in ("join", "format", "path", "str", "normpath")
            )
        return False

    if _node_reconstructs(node):
        return True
    if path is not None:
        expression = _path_expression(path)
        if expression is not None and not isinstance(
            expression, (ast.Name, ast.Constant)
        ):
            return True
    return False


def _aggregate(tracks: dict[str, _PathAggregate], path: str) -> _PathAggregate:
    return tracks.setdefault(path, _PathAggregate())


def _merge_aliases(
    source: str,
    target: str,
    env: dict[str, str],
    pending: dict[str, list[tuple[int, str]]],
    tracks: dict[str, _PathAggregate],
) -> None:
    if source == target:
        for key, value in list(env.items()):
            if value == source:
                env[key] = target
        return
    if source in pending:
        pending.setdefault(target, []).extend(pending.pop(source))
    if source in tracks:
        source_track = tracks.pop(source)
        target_track = _aggregate(tracks, target)
        target_track.checks.extend(source_track.checks)
        target_track.uses.extend(source_track.uses)
        target_track.rebinds.extend(source_track.rebinds)
    for key, value in list(env.items()):
        if value == source:
            env[key] = target


def _window_key(window: Window) -> tuple:
    return (
        window.function,
        window.use_index,
        window.rule_id,
        window.path,
        window.check_index,
        window.use_call,
    )


def _suppression_key(suppression: Suppression) -> tuple:
    return (
        suppression.rule_id,
        suppression.function or "",
        suppression.path or "",
    )


def _window_to_dict(window: Window) -> dict:
    return {
        "function": window.function,
        "path": window.path,
        "check_index": window.check_index,
        "check_call": window.check_call,
        "use_index": window.use_index,
        "use_call": window.use_call,
        "rule_id": window.rule_id,
    }


def _suppression_to_dict(suppression: Suppression) -> dict:
    return {
        "rule_id": suppression.rule_id,
        "function": suppression.function,
        "path": suppression.path,
        "reason": suppression.reason,
        "approver": suppression.approver,
    }


def _require_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class ToctouWindowAuditor:
    """Track path variables inside a function and report check-then-use windows."""

    def __init__(self, *, max_statements: int = 4096) -> None:
        self.max_statements = max_statements
        self._lock = threading.RLock()
        self._audits: dict[str, _AuditRecord] = {}
        self._suppression_entries: list[Suppression] = []
        self._counters = {"audits": 0, "statements": 0, "restores": 0}

    def _validated_statements(self, node: object) -> tuple[str, tuple[dict, ...]]:
        if not isinstance(node, dict):
            raise AuditError("AUDIT_NODE_INVALID", {"reason": "node is not a dict"})
        name = node.get("name")
        if not isinstance(name, str) or not name.strip():
            raise AuditError("AUDIT_NODE_INVALID", {"reason": "missing name"})
        statements = node.get("statements")
        if not isinstance(statements, list):
            raise AuditError("AUDIT_NODE_INVALID", {"reason": "statements is not a list"})
        if any(not isinstance(statement, dict) for statement in statements):
            raise AuditError(
                "AUDIT_NODE_INVALID", {"reason": "statement is not a dict"}
            )
        if len(statements) > self.max_statements:
            raise AuditError(
                "AUDIT_NODE_TOO_LARGE",
                {"max_statements": self.max_statements, "statements": len(statements)},
            )

        checked: list[dict] = []
        for expected_index, statement in enumerate(statements):
            index = statement.get("index")
            verb = statement.get("verb")
            call = statement.get("call")
            path = statement.get("path")
            if not _require_int(index) or index != expected_index:
                raise AuditError(
                    "AUDIT_STATEMENT_INVALID",
                    {"index": index, "expected": expected_index},
                )
            if not isinstance(verb, str) or verb not in _VERBS:
                raise AuditError(
                    "AUDIT_STATEMENT_INVALID", {"index": index, "verb": verb}
                )
            if not isinstance(call, str) or not call.strip():
                raise AuditError(
                    "AUDIT_STATEMENT_INVALID", {"index": index, "call": call}
                )
            if verb in _PATH_VERBS and (
                not isinstance(path, str) or not path.strip()
            ):
                raise AuditError(
                    "AUDIT_STATEMENT_INVALID", {"index": index, "path": path}
                )
            if path is not None and not isinstance(path, str):
                raise AuditError(
                    "AUDIT_STATEMENT_INVALID", {"index": index, "path": path}
                )
            checked.append(
                {"index": index, "verb": verb, "call": call, "path": path}
            )
        return name, tuple(checked)

    def _analyze(
        self, name: str, statements: tuple[dict, ...]
    ) -> tuple[dict[str, str], dict[str, _PathAggregate], tuple[Window, ...]]:
        env: dict[str, str] = {}
        pending: dict[str, list[tuple[int, str]]] = {}
        tracks: dict[str, _PathAggregate] = {}
        windows: dict[tuple[str, int], Window] = {}

        for statement in statements:
            index = statement["index"]
            verb = statement["verb"]
            call = statement["call"]
            raw_path = statement.get("path")
            assignment_target, assigned_value = _parse_assignment(call)

            old_candidates: list[str] = []
            old_resolved: dict[str, str] = {}
            if verb == "rebind":
                possible: list[str] = []
                if assignment_target is not None:
                    possible.append(assignment_target)
                if isinstance(raw_path, str):
                    possible.append(raw_path)
                for candidate in possible:
                    if candidate in old_resolved:
                        continue
                    old_candidates.append(candidate)
                    old_resolved[candidate] = env.get(candidate, candidate)

            assigned_canonical: str | None = None
            if assigned_value is not None:
                assigned = _eval_ast(assigned_value, env)
                if isinstance(assigned, str) and assigned:
                    assigned_canonical = os.path.normpath(assigned)

            canonical: str | None = None
            if isinstance(raw_path, str) and raw_path:
                if assigned_canonical is not None:
                    canonical = assigned_canonical
                    env[raw_path] = canonical
                else:
                    canonical = _canonical_path(raw_path, env)

            if verb == "rebind":
                reconstruction = _is_reconstruction(
                    assigned_value, call, raw_path if isinstance(raw_path, str) else None
                )
                if canonical is None and isinstance(raw_path, str):
                    canonical = _canonical_path(raw_path, env)
                if canonical is None:
                    canonical = _canonical_without_env(f"<rebind:{index}>")

                source: str | None = None
                if reconstruction:
                    if canonical in pending or canonical in tracks:
                        source = canonical
                    else:
                        for candidate in old_candidates:
                            resolved = old_resolved[candidate]
                            tracked = (
                                candidate in pending
                                or candidate in tracks
                                or resolved in pending
                                or resolved in tracks
                            )
                            opaque_alias = (
                                tracked
                                and os.sep not in resolved
                                and not os.path.isabs(resolved)
                            )
                            if tracked and (resolved == canonical or opaque_alias):
                                source = (
                                    candidate
                                    if candidate in pending or candidate in tracks
                                    else resolved
                                )
                                break
                    if source is not None:
                        _merge_aliases(source, canonical, env, pending, tracks)

                if not reconstruction or source is None:
                    for candidate in old_candidates:
                        resolved = old_resolved[candidate]
                        pending.pop(resolved, None)
                    pending.pop(canonical, None)

                env[canonical] = canonical
                if isinstance(raw_path, str) and raw_path:
                    env[raw_path] = canonical
                if assignment_target is not None:
                    env[assignment_target] = canonical
                _aggregate(tracks, canonical).rebinds.append(index)
                continue

            if canonical is None:
                continue
            aggregate = _aggregate(tracks, canonical)
            if verb == "check":
                aggregate.checks.append(index)
                pending.setdefault(canonical, []).append((index, call))
            elif verb in _USE_RULES:
                aggregate.uses.append(index)
                checks = pending.get(canonical)
                if checks:
                    check_index, check_call = min(checks, key=lambda item: item[0])
                    key = (canonical, index)
                    if key not in windows:
                        windows[key] = Window(
                            name,
                            canonical,
                            check_index,
                            check_call,
                            index,
                            call,
                            _USE_RULES[verb],
                        )

        ordered = tuple(sorted(windows.values(), key=_window_key))
        return dict(env), tracks, ordered

    def audit_function(self, node: dict) -> tuple[Window, ...]:
        name, statements = self._validated_statements(node)
        aliases, tracks, windows = self._analyze(name, statements)
        record = _AuditRecord(name, statements, aliases, tracks, windows)
        with self._lock:
            self._audits[name] = record
            self._counters["audits"] += 1
            self._counters["statements"] += len(statements)
        return windows

    def _matching_tracks(self, name: str) -> list[_PathAggregate]:
        key = _canonical_without_env(name)
        matches: list[_PathAggregate] = []
        for record in self._audits.values():
            candidate = record.aliases.get(name, key)
            if candidate in record.tracks:
                matches.append(record.tracks[candidate])
            elif key in record.tracks:
                matches.append(record.tracks[key])
        return matches

    def track_path(self, name: str) -> PathTrack:
        with self._lock:
            checks: list[int] = []
            uses: list[int] = []
            rebinds: list[int] = []
            for aggregate in self._matching_tracks(name):
                checks.extend(aggregate.checks)
                uses.extend(aggregate.uses)
                rebinds.extend(aggregate.rebinds)
        return PathTrack(
            name,
            tuple(sorted(checks)),
            tuple(sorted(uses)),
            tuple(sorted(rebinds)),
        )

    def _all_windows_locked(self) -> list[Window]:
        windows: list[Window] = []
        for record in self._audits.values():
            windows.extend(record.windows)
        return windows

    def _suppression_matches(self, suppression: Suppression, window: Window) -> bool:
        if suppression.rule_id != window.rule_id:
            return False
        if suppression.function is not None and suppression.function != window.function:
            return False
        if suppression.path is not None:
            suppressed_path = _canonical_without_env(suppression.path)
            if suppressed_path != window.path:
                return False
        return True

    def window_of(self, check_index: int) -> Window:
        with self._lock:
            matches = [
                window
                for window in self._all_windows_locked()
                if window.check_index == check_index
            ]
            if not matches:
                raise AuditError(
                    "AUDIT_WINDOW_UNKNOWN", {"check_index": check_index}
                )
            return min(matches, key=_window_key)

    def suppress(
        self,
        rule_id: str,
        reason: str,
        *,
        approver: str,
        function: str | None = None,
        path: str | None = None,
    ) -> Suppression:
        if not isinstance(rule_id, str) or not rule_id.strip():
            raise AuditError("AUDIT_SUPPRESSION_INVALID", {"rule_id": rule_id})
        if not isinstance(reason, str) or not reason.strip():
            raise AuditError("AUDIT_SUPPRESSION_INVALID", {"reason": reason})
        if not isinstance(approver, str) or not approver.strip():
            raise AuditError("AUDIT_SUPPRESSION_INVALID", {"approver": approver})
        if function is not None and (
            not isinstance(function, str) or not function.strip()
        ):
            raise AuditError(
                "AUDIT_SUPPRESSION_INVALID", {"function": function}
            )
        if path is not None and (not isinstance(path, str) or not path.strip()):
            raise AuditError("AUDIT_SUPPRESSION_INVALID", {"path": path})

        suppression = Suppression(rule_id, function, path, reason, approver)
        key = (
            rule_id,
            function,
            _canonical_without_env(path) if path is not None else None,
        )
        with self._lock:
            for existing in self._suppression_entries:
                existing_key = (
                    existing.rule_id,
                    existing.function,
                    _canonical_without_env(existing.path)
                    if existing.path is not None
                    else None,
                )
                if existing_key == key:
                    return existing
            self._suppression_entries.append(suppression)
            return suppression

    def suppressions(self) -> tuple[Suppression, ...]:
        with self._lock:
            return tuple(sorted(self._suppression_entries, key=_suppression_key))

    def findings(self) -> tuple[Window, ...]:
        with self._lock:
            windows = self._all_windows_locked()
            suppressions = tuple(self._suppression_entries)
        visible = [
            window
            for window in windows
            if not any(
                self._suppression_matches(suppression, window)
                for suppression in suppressions
            )
        ]
        return tuple(sorted(visible, key=_window_key))

    def audited(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._audits)

    def _snapshot_stats_locked(self) -> dict:
        windows = self._all_windows_locked()
        suppressed = sum(
            1
            for window in windows
            if any(
                self._suppression_matches(suppression, window)
                for suppression in self._suppression_entries
            )
        )
        return {
            "audits": self._counters["audits"],
            "statements": self._counters["statements"],
            "windows": len(windows),
            "suppressed": suppressed,
            "restores": self._counters["restores"],
        }

    def snapshot(self) -> dict:
        with self._lock:
            audits = []
            for record in self._audits.values():
                tracks = []
                for path, aggregate in sorted(record.tracks.items()):
                    tracks.append(
                        {
                            "path": path,
                            "checks": list(aggregate.checks),
                            "uses": list(aggregate.uses),
                            "rebinds": list(aggregate.rebinds),
                        }
                    )
                audits.append(
                    {
                        "name": record.name,
                        "statements": copy.deepcopy(list(record.statements)),
                        "aliases": dict(record.aliases),
                        "tracks": tracks,
                    }
                )
            windows = [
                _window_to_dict(window)
                for window in sorted(self._all_windows_locked(), key=_window_key)
            ]
            suppressions = [
                _suppression_to_dict(suppression)
                for suppression in sorted(
                    self._suppression_entries, key=_suppression_key
                )
            ]
            return {
                "version": 1,
                "audits": audits,
                "windows": windows,
                "suppressions": suppressions,
                "stats": self._snapshot_stats_locked(),
            }

    @staticmethod
    def _snapshot_window(value: object) -> Window:
        if isinstance(value, Window):
            return value
        if not isinstance(value, dict):
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"window": value})
        required = {
            "function",
            "path",
            "check_index",
            "check_call",
            "use_index",
            "use_call",
            "rule_id",
        }
        if not required.issubset(value):
            raise AuditError(
                "AUDIT_SNAPSHOT_INVALID", {"reason": "window fields missing"}
            )
        if not isinstance(value["function"], str) or not value["function"]:
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"window": value})
        if not isinstance(value["path"], str) or not value["path"]:
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"window": value})
        if not _require_int(value["check_index"]) or not _require_int(
            value["use_index"]
        ):
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"window": value})
        if not isinstance(value["check_call"], str) or not isinstance(
            value["use_call"], str
        ):
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"window": value})
        if value["rule_id"] not in _USE_RULES.values():
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"window": value})
        return Window(
            value["function"],
            value["path"],
            value["check_index"],
            value["check_call"],
            value["use_index"],
            value["use_call"],
            value["rule_id"],
        )

    @staticmethod
    def _snapshot_suppression(value: object) -> Suppression:
        if isinstance(value, Suppression):
            if not value.reason.strip() or not value.approver.strip():
                raise AuditError(
                    "AUDIT_SNAPSHOT_INVALID", {"suppression": value}
                )
            return value
        if not isinstance(value, dict):
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"suppression": value})
        required = {"rule_id", "function", "path", "reason", "approver"}
        if not required.issubset(value):
            raise AuditError(
                "AUDIT_SNAPSHOT_INVALID", {"reason": "suppression fields missing"}
            )
        rule_id = value["rule_id"]
        function = value["function"]
        path = value["path"]
        reason = value["reason"]
        approver = value["approver"]
        if not isinstance(rule_id, str) or not rule_id.strip():
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"suppression": value})
        if function is not None and (
            not isinstance(function, str) or not function.strip()
        ):
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"suppression": value})
        if path is not None and (not isinstance(path, str) or not path.strip()):
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"suppression": value})
        if not isinstance(reason, str) or not reason.strip():
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"suppression": value})
        if not isinstance(approver, str) or not approver.strip():
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"suppression": value})
        return Suppression(rule_id, function, path, reason, approver)

    @staticmethod
    def _snapshot_audit(
        value: object,
    ) -> tuple[str, tuple[dict, ...], dict[str, str], list]:
        if isinstance(value, str):
            if not value:
                raise AuditError("AUDIT_SNAPSHOT_INVALID", {"audit": value})
            return value, (), {}, []
        if not isinstance(value, dict):
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"audit": value})
        name = value.get("name")
        if not isinstance(name, str) or not name:
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"audit": value})
        statements_value = value.get("statements", [])
        if not isinstance(statements_value, list) or any(
            not isinstance(statement, dict) for statement in statements_value
        ):
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"audit": value})
        checked_statements: list[dict] = []
        for expected_index, statement in enumerate(statements_value):
            index = statement.get("index")
            verb = statement.get("verb")
            call = statement.get("call")
            path = statement.get("path")
            if not _require_int(index) or index != expected_index:
                raise AuditError("AUDIT_SNAPSHOT_INVALID", {"statement": statement})
            if not isinstance(verb, str) or verb not in _VERBS:
                raise AuditError("AUDIT_SNAPSHOT_INVALID", {"statement": statement})
            if not isinstance(call, str) or not call.strip():
                raise AuditError("AUDIT_SNAPSHOT_INVALID", {"statement": statement})
            if verb in _PATH_VERBS and (
                not isinstance(path, str) or not path.strip()
            ):
                raise AuditError("AUDIT_SNAPSHOT_INVALID", {"statement": statement})
            if path is not None and not isinstance(path, str):
                raise AuditError("AUDIT_SNAPSHOT_INVALID", {"statement": statement})
            checked_statements.append(
                {"index": index, "verb": verb, "call": call, "path": path}
            )
        aliases_value = value.get("aliases", {})
        if not isinstance(aliases_value, dict) or any(
            not isinstance(key, str) or not isinstance(item, str)
            for key, item in aliases_value.items()
        ):
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"audit": value})
        tracks_value = value.get("tracks", [])
        if not isinstance(tracks_value, list):
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"audit": value})
        for track in tracks_value:
            if not isinstance(track, dict):
                raise AuditError("AUDIT_SNAPSHOT_INVALID", {"track": track})
            if not isinstance(track.get("path"), str) or not track["path"]:
                raise AuditError("AUDIT_SNAPSHOT_INVALID", {"track": track})
            for key in ("checks", "uses", "rebinds"):
                indexes = track.get(key, [])
                if not isinstance(indexes, list) or any(
                    not _require_int(index) for index in indexes
                ):
                    raise AuditError("AUDIT_SNAPSHOT_INVALID", {"track": track})
        return (
            name,
            tuple(copy.deepcopy(checked_statements)),
            dict(aliases_value),
            copy.deepcopy(tracks_value),
        )

    def restore(self, state: dict) -> None:
        if not isinstance(state, dict):
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"reason": "state is not a dict"})
        required = {"version", "audits", "windows", "suppressions", "stats"}
        if not required.issubset(state):
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"reason": "fields missing"})
        version = state["version"]
        if not _require_int(version) or version != 1:
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"version": version})
        if not isinstance(state["audits"], list):
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"audits": state["audits"]})
        if not isinstance(state["windows"], list):
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"windows": state["windows"]})
        if not isinstance(state["suppressions"], list):
            raise AuditError(
                "AUDIT_SNAPSHOT_INVALID", {"suppressions": state["suppressions"]}
            )
        stats_value = state["stats"]
        if not isinstance(stats_value, dict):
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"stats": stats_value})
        counter_names = ("audits", "statements", "windows", "suppressed", "restores")
        if any(
            name not in stats_value
            or not _require_int(stats_value[name])
            or stats_value[name] < 0
            for name in counter_names
        ):
            raise AuditError("AUDIT_SNAPSHOT_INVALID", {"stats": stats_value})

        parsed_audits: list[tuple[str, tuple[dict, ...], dict[str, str], list]] = []
        seen_names: set[str] = set()
        for value in state["audits"]:
            audit = self._snapshot_audit(value)
            if audit[0] in seen_names:
                raise AuditError("AUDIT_SNAPSHOT_INVALID", {"audit": audit[0]})
            seen_names.add(audit[0])
            parsed_audits.append(audit)

        parsed_windows: list[Window] = []
        for value in state["windows"]:
            window = self._snapshot_window(value)
            if window.function not in seen_names:
                raise AuditError("AUDIT_SNAPSHOT_INVALID", {"window": window})
            parsed_windows.append(window)

        parsed_suppressions: list[Suppression] = []
        suppression_keys: set[tuple] = set()
        for value in state["suppressions"]:
            suppression = self._snapshot_suppression(value)
            key = (
                suppression.rule_id,
                suppression.function,
                _canonical_without_env(suppression.path)
                if suppression.path is not None
                else None,
            )
            if key not in suppression_keys:
                suppression_keys.add(key)
                parsed_suppressions.append(suppression)

        windows_by_function: dict[str, list[Window]] = {
            name: [] for name in seen_names
        }
        for window in parsed_windows:
            windows_by_function[window.function].append(window)

        new_audits: dict[str, _AuditRecord] = {}
        for name, statements, aliases, tracks_value in parsed_audits:
            if statements:
                analyzed_aliases, analyzed_tracks, analyzed_windows = self._analyze(
                    name, statements
                )
            else:
                analyzed_aliases, analyzed_tracks, analyzed_windows = {}, {}, ()
            tracks: dict[str, _PathAggregate] = {}
            for track in tracks_value:
                tracks[track["path"]] = _PathAggregate(
                    list(track.get("checks", [])),
                    list(track.get("uses", [])),
                    list(track.get("rebinds", [])),
                )
            if not tracks and analyzed_tracks:
                tracks = analyzed_tracks
            if not aliases and analyzed_aliases:
                aliases = analyzed_aliases
            windows = tuple(
                sorted(
                    windows_by_function.get(name, analyzed_windows),
                    key=_window_key,
                )
            )
            if not tracks:
                for window in windows:
                    aggregate = _aggregate(tracks, window.path)
                    aggregate.checks.append(window.check_index)
                    aggregate.uses.append(window.use_index)
            new_audits[name] = _AuditRecord(
                name, statements, dict(aliases), tracks, windows
            )

        counters = {
            "audits": stats_value["audits"],
            "statements": stats_value["statements"],
            "restores": stats_value["restores"] + 1,
        }
        with self._lock:
            self._audits = new_audits
            self._suppression_entries = parsed_suppressions
            self._counters = counters

    def stats(self) -> dict:
        with self._lock:
            return self._snapshot_stats_locked()
