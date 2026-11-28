"""NoSQL query object admission: operator keys, nesting budget, server-side evaluation ban."""

from __future__ import annotations

import threading
from dataclasses import dataclass

OPERATOR_PREFIX = "$"

ALLOWED_OPERATORS = frozenset({
    "$eq", "$ne", "$gt", "$gte", "$lt", "$lte", "$in", "$nin",
    "$exists", "$type", "$regex", "$size", "$all", "$elemMatch",
    "$and", "$or", "$not", "$nor",
})

DENIED_OPERATORS = frozenset({
    "$where", "$expr", "$function", "$accumulator",
})


class NoSqlGuardError(ValueError):
    """Raised when a payload cannot be inspected at all."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class InspectionResult:
    allowed: bool
    reason: str
    operator: str | None
    hit_path: str | None
    depth: int


@dataclass(frozen=True)
class RejectEntry:
    operator: str
    path: str
    count: int


class NoSqlOperatorGuard:
    """Walk request bodies before they reach the query builder and refuse dangerous operators."""

    def __init__(self, *, max_depth: int = 32, max_keys: int = 256,
                 max_rejects: int = 1024, clock=None) -> None:
        self.max_depth = max_depth
        self.max_keys = max_keys
        self.max_rejects = max_rejects
        self._clock = clock
        self._lock = threading.RLock()

    def inspect(self, payload) -> InspectionResult:
        raise NotImplementedError

    def inspect_batch(self, payloads) -> list:
        raise NotImplementedError

    def allowed_operator(self, name: str) -> bool:
        raise NotImplementedError

    def normalize_key(self, name: str) -> str:
        raise NotImplementedError

    def deny_operator(self, name: str) -> None:
        raise NotImplementedError

    def allow_operator(self, name: str) -> None:
        raise NotImplementedError

    def record_reject(self, key: str, path: str) -> None:
        raise NotImplementedError

    def rejects(self) -> list[RejectEntry]:
        raise NotImplementedError

    def depth_of(self, payload) -> int:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
