"""Deserialization type-graph guard: whitelist adjudication for gadget chains."""

from __future__ import annotations

import copy
import json
import threading
from dataclasses import dataclass

SCALAR_TYPES = ("str", "int", "float", "bool")
GENESIS_HASH = "0" * 64
SCHEMA_VERSION = 1
MAX_TRAVERSAL_NODES = 100_000

_SENTINEL = object()


class TypeGuardError(ValueError):
    """Raised when a type, a payload or a snapshot is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class FieldSpec:
    name: str
    type_name: str


@dataclass(frozen=True)
class TypeSpec:
    qualified_name: str
    fields: tuple[FieldSpec, ...]
    polymorphic: bool


@dataclass(frozen=True)
class TypeGraph:
    root: str
    nodes: tuple[str, ...]
    edges: tuple[tuple[str, str], ...]
    depth: int


@dataclass(frozen=True)
class Decision:
    allowed: bool
    code: str
    blocked_type: str | None
    chain: tuple[str, ...]


class _Reject(Exception):
    def __init__(self, code: str, blocked_type: str | None,
                 detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.blocked_type = blocked_type
        self.detail = detail


class DeserializationTypeGuard:
    """Decide whether a nested payload may be deserialized under a type whitelist."""

    def __init__(self, *, max_depth: int = 4, max_audit: int = 200) -> None:
        if max_depth < 0:
            raise ValueError("max_depth must be non-negative")
        if max_audit < 1:
            raise ValueError("max_audit must be positive")
        self.max_depth = max_depth
        self.max_audit = max_audit
        self._lock = threading.RLock()
        self._types: dict[str, TypeSpec] = {}
        self._allowed: set[str] = set()
        self._audit: list[dict] = []
        self._next_seq = 1
        self._stats = {
            "decisions": 0,
            "allowed": 0,
            "blocked": 0,
            "graphs": 0,
            "duplicates": 0,
        }

    def register_type(self, qualified_name: str, fields, *,
                      polymorphic: bool = False) -> TypeSpec:
        with self._lock:
            name = self._require_name(qualified_name, "qualified_name")
            if not isinstance(polymorphic, bool):
                raise TypeGuardError(
                    "TYPE_INVALID", "polymorphic must be a bool")
            normalized = self._normalize_fields(fields)
            spec = TypeSpec(name, normalized, polymorphic)
            current = self._types.get(name)
            if current is not None:
                if current == spec:
                    self._stats["duplicates"] += 1
                    return current
                raise TypeGuardError(
                    "TYPE_DUPLICATE", f"conflicting registration for {name}")
            self._types[name] = spec
            return spec

    def allow_type(self, qualified_name: str) -> None:
        with self._lock:
            if qualified_name not in self._types:
                raise TypeGuardError(
                    "TYPE_UNKNOWN", f"unknown type: {qualified_name}")
            self._allowed.add(qualified_name)

    def disallow_type(self, qualified_name: str) -> bool:
        with self._lock:
            if qualified_name not in self._allowed:
                return False
            self._allowed.remove(qualified_name)
            return True

    def is_allowed(self, qualified_name: str) -> bool:
        with self._lock:
            return qualified_name in self._allowed

    def describe_type(self, qualified_name: str) -> TypeSpec:
        with self._lock:
            spec = self._types.get(qualified_name)
            if spec is None:
                raise TypeGuardError(
                    "TYPE_UNKNOWN", f"unknown type: {qualified_name}")
            return spec

    def resolve_field_type(self, type_name: str, field_name: str) -> str:
        with self._lock:
            spec = self._types.get(type_name)
            if spec is None:
                raise TypeGuardError(
                    "TYPE_UNKNOWN", f"unknown type: {type_name}")
            for field in spec.fields:
                if field.name == field_name:
                    return field.type_name
            raise TypeGuardError(
                "FIELD_NOT_DECLARED",
                f"{type_name} has no field {field_name}",
            )

    def build_type_graph(self, root_type: str) -> TypeGraph:
        with self._lock:
            if root_type not in self._types:
                raise TypeGuardError(
                    "TYPE_UNKNOWN", f"unknown root type: {root_type}")

            nodes: set[str] = set()
            edges: set[tuple[str, str]] = set()
            colors: dict[str, int] = {}
            parents: dict[str, str | None] = {}
            maximum_depth = 0
            stack: list[tuple[str, str, int, str | None]] = [
                ("enter", root_type, 0, None)
            ]

            while stack:
                action, node, depth, incoming = stack.pop()
                if action == "exit":
                    colors[node] = 2
                    parents.pop(node, None)
                    continue
                if depth > self.max_depth:
                    raise TypeGuardError(
                        "DEPTH_LIMIT_EXCEEDED",
                        f"depth {depth} exceeds max_depth {self.max_depth}: "
                        + " -> ".join(self._graph_path(node, parents)),
                    )
                if node in colors and colors[node] == 1:
                    cycle = self._graph_cycle(node, incoming, parents)
                    raise TypeGuardError(
                        "DEPTH_LIMIT_EXCEEDED",
                        "cycle detected: " + " -> ".join(cycle),
                    )
                if node in colors and colors[node] == 2:
                    continue

                nodes.add(node)
                if len(nodes) > MAX_TRAVERSAL_NODES:
                    raise TypeGuardError(
                        "DEPTH_LIMIT_EXCEEDED",
                        f"type graph exceeds node budget {MAX_TRAVERSAL_NODES}",
                    )
                colors[node] = 1
                parents[node] = incoming
                maximum_depth = max(maximum_depth, depth)
                stack.append(("exit", node, depth, incoming))

                spec = self._types[node]
                for field in reversed(spec.fields):
                    child = field.type_name
                    if child in SCALAR_TYPES:
                        continue
                    if child not in self._types:
                        raise TypeGuardError(
                            "TYPE_UNKNOWN",
                            f"unknown type {child} referenced by {node}",
                        )
                    edges.add((node, child))
                    maximum_depth = max(maximum_depth, depth + 1)
                    if colors.get(child) == 1:
                        cycle = self._graph_cycle(node, child, parents)
                        raise TypeGuardError(
                            "DEPTH_LIMIT_EXCEEDED",
                            "cycle detected: " + " -> ".join(cycle),
                        )
                    if depth + 1 > self.max_depth:
                        child_path = (
                            self._graph_path(node, parents) + (child,)
                        )
                        raise TypeGuardError(
                            "DEPTH_LIMIT_EXCEEDED",
                            f"depth {depth + 1} exceeds max_depth "
                            f"{self.max_depth}: " + " -> ".join(child_path),
                        )
                    if colors.get(child) != 2:
                        stack.append(("enter", child, depth + 1, node))

            self._stats["graphs"] += 1
            return TypeGraph(
                root=root_type,
                nodes=tuple(sorted(nodes)),
                edges=tuple(sorted(edges)),
                depth=maximum_depth,
            )

    @staticmethod
    def _graph_path(node: str,
                    parents: dict[str, str | None]) -> tuple[str, ...]:
        path = [node]
        current = node
        while parents.get(current) is not None:
            current = parents[current]
            path.append(current)
        path.reverse()
        return tuple(path)

    @classmethod
    def _graph_cycle(cls, node: str, child: str,
                     parents: dict[str, str | None]) -> tuple[str, ...]:
        path = [node]
        current = node
        while current != child:
            current = parents[current]
            path.append(current)
        path.reverse()
        path.append(child)
        return tuple(path)

    def parse_payload(self, raw: str) -> dict:
        def reject_constant(value: str) -> None:
            raise ValueError(f"invalid JSON constant: {value}")

        try:
            payload = json.loads(raw, parse_constant=reject_constant)
        except (TypeError, ValueError, RecursionError) as exc:
            raise TypeGuardError("PAYLOAD_INVALID", str(exc)) from None
        if not isinstance(payload, dict):
            raise TypeGuardError(
                "PAYLOAD_INVALID", "payload must be a JSON object")
        return payload

    def validate_payload(self, payload: dict, *, root_type: str,
                         now: str | None = None) -> Decision:
        with self._lock:
            chain: list[str] = []
            try:
                self._validate_payload_locked(payload, root_type, chain)
            except _Reject as exc:
                decision = Decision(
                    False, exc.code, exc.blocked_type, tuple(chain))
                self._record_decision(root_type, decision, now)
                return decision

            decision = Decision(True, "OK", None, tuple(chain))
            self._record_decision(root_type, decision, now)
            return decision

    def audit_entries(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self._audit)

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def snapshot(self) -> dict:
        with self._lock:
            types = [
                {
                    "qualified_name": spec.qualified_name,
                    "fields": [
                        {"name": field.name, "type_name": field.type_name}
                        for field in spec.fields
                    ],
                    "polymorphic": spec.polymorphic,
                }
                for spec in sorted(
                    self._types.values(),
                    key=lambda item: item.qualified_name,
                )
            ]
            state = {
                "schema": SCHEMA_VERSION,
                "types": types,
                "allowed": sorted(self._allowed),
                "audit": copy.deepcopy(self._audit),
                "stats": dict(self._stats),
            }
            return copy.deepcopy(state)

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                restored = self._decode_snapshot(state)
            except TypeGuardError:
                raise
            except Exception as exc:
                raise TypeGuardError("SNAPSHOT_INVALID", str(exc)) from None

            self._types = restored["types"]
            self._allowed = restored["allowed"]
            self._audit = restored["audit"]
            self._stats = restored["stats"]
            self._next_seq = restored["next_seq"]

    def _resolve_field_type(self, type_name: str, field_name: str,
                            payload: dict) -> str:
        with self._lock:
            spec = self._types.get(type_name)
            if spec is None:
                raise TypeGuardError(
                    "TYPE_UNKNOWN", f"unknown type: {type_name}")
            field = next(
                (item for item in spec.fields if item.name == field_name),
                None,
            )
            if field is None:
                raise TypeGuardError(
                    "FIELD_NOT_DECLARED",
                    f"{type_name} has no field {field_name}",
                )
            if not isinstance(payload, dict):
                raise TypeGuardError(
                    "FIELD_MISSING", f"field {field_name} is missing")
            if field_name not in payload:
                raise TypeGuardError(
                    "FIELD_MISSING", f"field {field_name} is missing")

            value = payload[field_name]
            declared_spec = self._types.get(field.type_name)
            is_polymorphic = bool(
                spec.polymorphic
                or (declared_spec is not None and declared_spec.polymorphic)
            )
            if isinstance(value, dict) and "__type__" in value:
                actual = value["__type__"]
                if not isinstance(actual, str) or not actual:
                    raise TypeGuardError(
                        "FIELD_TYPE_MISMATCH", self._value_type(actual))
                if is_polymorphic or actual == field.type_name:
                    return actual
                raise TypeGuardError("FIELD_TYPE_MISMATCH", actual)
            if is_polymorphic:
                raise TypeGuardError(
                    "FIELD_TYPE_MISMATCH", self._value_type(value))
            return field.type_name

    @staticmethod
    def _require_name(value: object, label: str) -> str:
        if not isinstance(value, str) or not value:
            raise TypeGuardError(
                "TYPE_INVALID", f"{label} must be a non-empty string")
        return value

    def _normalize_fields(self, fields) -> tuple[FieldSpec, ...]:
        if isinstance(fields, dict):
            source = list(fields.items())
        elif isinstance(fields, (str, bytes)) or fields is None:
            raise TypeGuardError("TYPE_INVALID", "fields must be iterable")
        else:
            try:
                source = list(fields)
            except TypeError:
                raise TypeGuardError(
                    "TYPE_INVALID", "fields must be iterable") from None

        normalized: list[FieldSpec] = []
        seen: set[str] = set()
        for item in source:
            if isinstance(item, FieldSpec):
                name, type_name = item.name, item.type_name
            elif isinstance(item, dict):
                name = item.get("name")
                type_name = item.get("type_name")
            else:
                try:
                    name, type_name = item
                except (TypeError, ValueError):
                    raise TypeGuardError(
                        "TYPE_INVALID", "invalid field declaration") from None
            name = self._require_name(name, "field name")
            type_name = self._require_name(type_name, "field type")
            if name in seen:
                raise TypeGuardError(
                    "TYPE_INVALID", f"duplicate field declaration: {name}")
            seen.add(name)
            normalized.append(FieldSpec(name, type_name))
        return tuple(normalized)

    @staticmethod
    def _value_type(value: object) -> str:
        if isinstance(value, dict):
            declared = value.get("__type__")
            if isinstance(declared, str) and declared:
                return declared
        return type(value).__name__

    def _validate_payload_locked(self, payload: object, root_type: object,
                                 chain: list[str]) -> None:
        root_name = root_type if isinstance(root_type, str) else str(root_type)
        if not isinstance(root_type, str) or root_type not in self._types:
            chain.append(root_name)
            raise _Reject("TYPE_UNKNOWN", root_name)
        if root_type not in self._allowed:
            chain.append(root_type)
            raise _Reject("TYPE_NOT_ALLOWED", root_type)
        if not isinstance(payload, dict):
            chain.append(root_type)
            raise _Reject("PAYLOAD_INVALID", root_type)

        declared_root = payload.get("__type__", _SENTINEL)
        if declared_root is not _SENTINEL and declared_root != root_type:
            actual = (
                declared_root if isinstance(declared_root, str)
                and declared_root else self._value_type(declared_root)
            )
            chain.append(root_type)
            chain.append(actual)
            raise _Reject("FIELD_TYPE_MISMATCH", actual)

        stack: list[tuple] = [("enter", root_type, payload, 0)]
        active: set[int] = set()
        visited = 0

        while stack:
            event = stack.pop()
            if event[0] == "exit":
                active.discard(event[1])
                continue
            if event[0] == "field":
                _, field, parent, parent_type, depth = event
                value = parent[field.name]
                declared = field.type_name

                if declared in SCALAR_TYPES:
                    actual = self._value_type(value)
                    if actual != declared:
                        if isinstance(value, dict) and "__type__" in value:
                            chain.append(actual)
                        raise _Reject("FIELD_TYPE_MISMATCH", actual)
                    continue

                if not isinstance(value, dict):
                    raise _Reject(
                        "FIELD_TYPE_MISMATCH", self._value_type(value))

                declared_spec = self._types.get(declared)
                parent_spec = self._types[parent_type]
                is_polymorphic = bool(
                    parent_spec.polymorphic
                    or (declared_spec is not None
                        and declared_spec.polymorphic)
                )

                if is_polymorphic:
                    declared_actual = value.get("__type__", _SENTINEL)
                    if (not isinstance(declared_actual, str)
                            or not declared_actual):
                        raise _Reject(
                            "FIELD_TYPE_MISMATCH", self._value_type(value))
                    actual = declared_actual
                else:
                    declared_actual = value.get("__type__", _SENTINEL)
                    if declared_actual is not _SENTINEL:
                        if (not isinstance(declared_actual, str)
                                or not declared_actual):
                            raise _Reject(
                                "FIELD_TYPE_MISMATCH",
                                self._value_type(declared_actual),
                            )
                        if declared_actual != declared:
                            chain.append(declared_actual)
                            raise _Reject(
                                "FIELD_TYPE_MISMATCH", declared_actual)
                    actual = declared

                if actual not in self._types:
                    chain.append(actual)
                    raise _Reject("TYPE_UNKNOWN", actual)
                if actual not in self._allowed:
                    chain.append(actual)
                    raise _Reject("TYPE_NOT_ALLOWED", actual)
                stack.append(("enter", actual, value, depth + 1))
                continue

            _, type_name, value, depth = event
            chain.append(type_name)
            if depth > self.max_depth:
                raise _Reject("DEPTH_LIMIT_EXCEEDED", type_name)
            if id(value) in active:
                raise _Reject("DEPTH_LIMIT_EXCEEDED", type_name)

            spec = self._types[type_name]
            declared_names = {field.name for field in spec.fields}
            for key in value:
                if key == "__type__":
                    continue
                if key not in declared_names:
                    raise _Reject("FIELD_NOT_DECLARED", type_name)
            for field in spec.fields:
                if field.name not in value:
                    raise _Reject("FIELD_MISSING", type_name)

            visited += 1
            if visited > MAX_TRAVERSAL_NODES:
                raise _Reject("DEPTH_LIMIT_EXCEEDED", type_name)
            active.add(id(value))
            stack.append(("exit", id(value)))
            for field in reversed(spec.fields):
                stack.append(
                    ("field", field, value, type_name, depth))

    def _record_decision(self, root_type: object, decision: Decision,
                         now: str | None) -> None:
        self._stats["decisions"] += 1
        if decision.allowed:
            self._stats["allowed"] += 1
        else:
            self._stats["blocked"] += 1

        entry = {
            "seq": self._next_seq,
            "root_type": (
                root_type if isinstance(root_type, str) else str(root_type)
            ),
            "allowed": decision.allowed,
            "code": decision.code,
            "blocked_type": decision.blocked_type,
            "chain": list(decision.chain),
        }
        self._next_seq += 1
        self._audit.append(entry)
        if len(self._audit) > self.max_audit:
            del self._audit[0:len(self._audit) - self.max_audit]

    def _decode_snapshot(self, state: object) -> dict:
        if not isinstance(state, dict):
            raise TypeGuardError(
                "SNAPSHOT_INVALID", "snapshot must be a dict")
        if set(state) != {"schema", "types", "allowed", "audit", "stats"}:
            raise TypeGuardError(
                "SNAPSHOT_INVALID", "snapshot has unsupported keys")
        schema = state.get("schema")
        if (not isinstance(schema, int) or isinstance(schema, bool)
                or schema != SCHEMA_VERSION):
            raise TypeGuardError(
                "SNAPSHOT_INVALID", "unsupported snapshot schema")

        raw_types = state.get("types")
        if isinstance(raw_types, (list, tuple)):
            type_records = list(raw_types)
        elif isinstance(raw_types, dict):
            type_records = []
            for name, record in raw_types.items():
                if not isinstance(record, dict):
                    raise TypeGuardError(
                        "SNAPSHOT_INVALID", "invalid type record")
                item = dict(record)
                item.setdefault("qualified_name", name)
                type_records.append(item)
        else:
            raise TypeGuardError(
                "SNAPSHOT_INVALID", "types must be a list or dict")
        types: dict[str, TypeSpec] = {}
        for record in type_records:
            if not isinstance(record, dict):
                raise TypeGuardError(
                    "SNAPSHOT_INVALID", "invalid type record")
            try:
                name = self._require_name(
                    record.get("qualified_name"), "qualified_name")
                fields = self._normalize_fields(record.get("fields"))
            except TypeGuardError as exc:
                raise TypeGuardError(
                    "SNAPSHOT_INVALID", exc.detail) from None
            polymorphic = record.get("polymorphic")
            if not isinstance(polymorphic, bool):
                raise TypeGuardError(
                    "SNAPSHOT_INVALID", "polymorphic must be a bool")
            if name in types:
                raise TypeGuardError(
                    "SNAPSHOT_INVALID", f"duplicate type {name}")
            types[name] = TypeSpec(name, fields, polymorphic)

        raw_allowed = state.get("allowed")
        if not isinstance(raw_allowed, (list, tuple, set)):
            raise TypeGuardError(
                "SNAPSHOT_INVALID", "allowed must be a sequence")
        allowed: set[str] = set()
        for name in raw_allowed:
            if not isinstance(name, str) or name not in types:
                raise TypeGuardError(
                    "SNAPSHOT_INVALID", "allowed contains an unknown type")
            allowed.add(name)

        raw_audit = state.get("audit")
        if not isinstance(raw_audit, (list, tuple)):
            raise TypeGuardError(
                "SNAPSHOT_INVALID", "audit must be a sequence")
        audit: list[dict] = []
        previous_seq = 0
        for record in raw_audit:
            if not isinstance(record, dict):
                raise TypeGuardError(
                    "SNAPSHOT_INVALID", "invalid audit record")
            required = {
                "seq", "root_type", "allowed", "code",
                "blocked_type", "chain",
            }
            if not required.issubset(record):
                raise TypeGuardError(
                    "SNAPSHOT_INVALID", "incomplete audit record")
            seq = record["seq"]
            if (not isinstance(seq, int) or isinstance(seq, bool)
                    or seq <= previous_seq):
                raise TypeGuardError(
                    "SNAPSHOT_INVALID", "audit seq must increase")
            root_name = record["root_type"]
            is_allowed = record["allowed"]
            code = record["code"]
            blocked = record["blocked_type"]
            chain = record["chain"]
            if not isinstance(root_name, str):
                raise TypeGuardError(
                    "SNAPSHOT_INVALID", "invalid audit root_type")
            if not isinstance(is_allowed, bool):
                raise TypeGuardError(
                    "SNAPSHOT_INVALID", "invalid audit allowed flag")
            if not isinstance(code, str):
                raise TypeGuardError(
                    "SNAPSHOT_INVALID", "invalid audit code")
            if blocked is not None and not isinstance(blocked, str):
                raise TypeGuardError(
                    "SNAPSHOT_INVALID", "invalid audit blocked_type")
            if (not isinstance(chain, (list, tuple))
                    or not all(isinstance(item, str) for item in chain)):
                raise TypeGuardError(
                    "SNAPSHOT_INVALID", "invalid audit chain")
            audit.append({
                "seq": seq,
                "root_type": root_name,
                "allowed": is_allowed,
                "code": code,
                "blocked_type": blocked,
                "chain": list(chain),
            })
            previous_seq = seq

        raw_stats = state.get("stats")
        expected_stats = {
            "decisions", "allowed", "blocked", "graphs", "duplicates",
        }
        if not isinstance(raw_stats, dict) or set(raw_stats) != expected_stats:
            raise TypeGuardError(
                "SNAPSHOT_INVALID", "invalid stats")
        stats: dict[str, int] = {}
        for key, value in raw_stats.items():
            if (not isinstance(value, int) or isinstance(value, bool)
                    or value < 0):
                raise TypeGuardError(
                    "SNAPSHOT_INVALID", f"invalid stat {key}")
            stats[key] = value
        if stats["allowed"] + stats["blocked"] != stats["decisions"]:
            raise TypeGuardError(
                "SNAPSHOT_INVALID", "inconsistent decision stats")

        audit = audit[-self.max_audit:]
        next_seq = max(
            previous_seq,
            stats["decisions"],
        ) + 1
        return {
            "types": types,
            "allowed": allowed,
            "audit": audit,
            "stats": stats,
            "next_seq": next_seq,
        }
