"""NoSQL query object admission: operator keys, nesting budget, server-side evaluation ban."""

from __future__ import annotations

import copy
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor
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
        self._allowed = set(ALLOWED_OPERATORS)
        self._denied = set(DENIED_OPERATORS)
        self._ledger: dict = {}
        self._inspections = 0
        self._allowed_count = 0
        self._rejected_count = 0
        self._max_depth_seen = 0
        self._quota_exceeded = 0

    def inspect(self, payload) -> InspectionResult:
        if not isinstance(payload, (dict, list)):
            raise NoSqlGuardError(
                "NOSQL_PAYLOAD_INVALID",
                {"type": type(payload).__name__},
            )
        depth = self.depth_of(payload)
        with self._lock:
            self._inspections += 1
            if depth > self._max_depth_seen:
                self._max_depth_seen = depth
            allowed = set(self._allowed)
            denied = set(self._denied)
        if depth > self.max_depth:
            return self._finish(InspectionResult(
                False, "NOSQL_DEPTH_EXCEEDED", None, None, depth,
            ))
        result = self._walk(payload, depth, allowed, denied)
        return self._finish(result)

    def _finish(self, result: InspectionResult) -> InspectionResult:
        with self._lock:
            if result.allowed:
                self._allowed_count += 1
            else:
                self._rejected_count += 1
        if not result.allowed and result.operator is not None:
            self.record_reject(result.operator, result.hit_path)
        return result

    def _walk(self, payload, depth: int, allowed: set, denied: set) -> InspectionResult:
        key_count = 0
        stack = [(payload, "")]
        while stack:
            node, path = stack.pop()
            if isinstance(node, dict):
                for key, value in node.items():
                    key_count += 1
                    if key_count > self.max_keys:
                        with self._lock:
                            self._quota_exceeded += 1
                        return InspectionResult(
                            False, "NOSQL_KEY_BUDGET", None, None, depth,
                        )
                    norm = self.normalize_key(key) if isinstance(key, str) else key
                    child_path = norm if not path else "{}.{}".format(path, norm)
                    if isinstance(norm, str) and norm.startswith(OPERATOR_PREFIX):
                        if norm in denied:
                            return InspectionResult(
                                False, "NOSQL_OPERATOR_DENIED", norm, child_path, depth,
                            )
                        if norm not in allowed:
                            return InspectionResult(
                                False, "NOSQL_OPERATOR_UNKNOWN", norm, child_path, depth,
                            )
                    if isinstance(value, (dict, list)):
                        stack.append((value, child_path))
            else:
                for index, item in enumerate(node):
                    child_path = "{}[{}]".format(path, index)
                    if isinstance(item, (dict, list)):
                        stack.append((item, child_path))
        return InspectionResult(True, "", None, None, depth)

    def inspect_batch(self, payloads) -> list:
        payloads = list(payloads)
        if not payloads:
            return []
        workers = min(8, len(payloads))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(self.inspect, payloads))

    def allowed_operator(self, name: str) -> bool:
        norm = self.normalize_key(name)
        with self._lock:
            return norm in self._allowed and norm not in self._denied

    def normalize_key(self, name: str) -> str:
        if not isinstance(name, str):
            return name
        return unicodedata.normalize("NFKC", name).strip()

    def deny_operator(self, name: str) -> None:
        norm = self.normalize_key(name)
        with self._lock:
            self._denied.add(norm)
            self._allowed.discard(norm)

    def allow_operator(self, name: str) -> None:
        norm = self.normalize_key(name)
        with self._lock:
            self._allowed.add(norm)
            self._denied.discard(norm)

    def record_reject(self, key: str, path: str) -> None:
        norm = self.normalize_key(key) if isinstance(key, str) else key
        with self._lock:
            pair = (norm, path)
            if pair in self._ledger:
                self._ledger[pair] += 1
            else:
                if len(self._ledger) >= self.max_rejects:
                    oldest = next(iter(self._ledger))
                    del self._ledger[oldest]
                self._ledger[pair] = 1

    def rejects(self) -> list[RejectEntry]:
        with self._lock:
            return [
                RejectEntry(operator, path, count)
                for (operator, path), count in self._ledger.items()
            ]

    def depth_of(self, payload) -> int:
        if not isinstance(payload, (dict, list)):
            return 0
        max_depth = 1
        stack = [(payload, 1)]
        while stack:
            node, depth = stack.pop()
            if depth > max_depth:
                max_depth = depth
            if isinstance(node, dict):
                children = node.values()
            else:
                children = node
            for child in children:
                if isinstance(child, (dict, list)):
                    stack.append((child, depth + 1))
        return max_depth

    def stats(self) -> dict:
        with self._lock:
            return {
                "inspections": self._inspections,
                "allowed": self._allowed_count,
                "rejected": self._rejected_count,
                "rejects": len(self._ledger),
                "max_depth_seen": self._max_depth_seen,
                "quota_exceeded": self._quota_exceeded,
            }

    def snapshot(self) -> dict:
        with self._lock:
            return copy.deepcopy({
                "max_depth": self.max_depth,
                "max_keys": self.max_keys,
                "max_rejects": self.max_rejects,
                "allowed": sorted(self._allowed),
                "denied": sorted(self._denied),
                "ledger": [
                    [operator, path, count]
                    for (operator, path), count in self._ledger.items()
                ],
                "inspections": self._inspections,
                "allowed_count": self._allowed_count,
                "rejected_count": self._rejected_count,
                "max_depth_seen": self._max_depth_seen,
                "quota_exceeded": self._quota_exceeded,
            })

    def restore(self, state: dict) -> None:
        state = copy.deepcopy(state)
        with self._lock:
            self.max_depth = state.get("max_depth", self.max_depth)
            self.max_keys = state.get("max_keys", self.max_keys)
            self.max_rejects = state.get("max_rejects", self.max_rejects)
            self._allowed = set(state.get("allowed", ()))
            self._denied = set(state.get("denied", ()))
            self._ledger = {
                (operator, path): count
                for operator, path, count in state.get("ledger", ())
            }
            self._inspections = state.get("inspections", 0)
            self._allowed_count = state.get("allowed_count", 0)
            self._rejected_count = state.get("rejected_count", 0)
            self._max_depth_seen = state.get("max_depth_seen", 0)
            self._quota_exceeded = state.get("quota_exceeded", 0)
