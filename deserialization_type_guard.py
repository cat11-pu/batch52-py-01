"""Deserialization type-graph guard: whitelist adjudication for gadget chains."""

from __future__ import annotations

import copy
import json
import threading
from dataclasses import dataclass

SCALAR_TYPES = ("str", "int", "float", "bool")
GENESIS_HASH = "0" * 64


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

    def register_type(self, qualified_name: str, fields, *,
                      polymorphic: bool = False) -> TypeSpec:
        raise NotImplementedError

    def allow_type(self, qualified_name: str) -> None:
        raise NotImplementedError

    def disallow_type(self, qualified_name: str) -> bool:
        raise NotImplementedError

    def is_allowed(self, qualified_name: str) -> bool:
        raise NotImplementedError

    def describe_type(self, qualified_name: str) -> TypeSpec:
        raise NotImplementedError

    def resolve_field_type(self, type_name: str, field_name: str) -> str:
        raise NotImplementedError

    def build_type_graph(self, root_type: str) -> TypeGraph:
        raise NotImplementedError

    def parse_payload(self, raw: str) -> dict:
        raise NotImplementedError

    def validate_payload(self, payload: dict, *, root_type: str,
                         now: str | None = None) -> Decision:
        raise NotImplementedError

    def audit_entries(self) -> list[dict]:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def _resolve_field_type(self, type_name: str, field_name: str,
                            payload: dict) -> str:
        raise NotImplementedError
