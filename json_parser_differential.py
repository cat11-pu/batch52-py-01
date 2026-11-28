"""Differential JSON evaluation: first-value versus last-value duplicate keys."""

from __future__ import annotations

import threading
from dataclasses import dataclass

HIGH_RISK_SEGMENTS = frozenset({
    "role", "roles", "admin", "is_admin", "uid", "user_id", "owner",
    "tenant", "balance", "plan",
})


class JsonDiffError(ValueError):
    """Raised when a differential parse or comparison is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class FieldDiff:
    """One flattened field whose value differs between the two semantics."""

    path: str
    state: str
    first: object
    last: object
    severity: str


class JsonParserDifferential:
    """Evaluate one payload under two duplicate-key semantics and diff the result."""

    def __init__(self, *, max_input_bytes: int = 65536, max_depth: int = 32,
                 max_fields: int = 1000) -> None:
        self.max_input_bytes = max_input_bytes
        self.max_depth = max_depth
        self.max_fields = max_fields
        self._lock = threading.RLock()

    def parse_first(self, text: str) -> dict:
        raise NotImplementedError

    def parse_last(self, text: str) -> dict:
        raise NotImplementedError

    def flatten(self, value: object) -> dict:
        raise NotImplementedError

    def diff(self, first: dict, last: dict) -> tuple[FieldDiff, ...]:
        raise NotImplementedError

    def analyze(self, text: str) -> tuple[FieldDiff, ...]:
        raise NotImplementedError

    def risky_paths(self) -> tuple[str, ...]:
        raise NotImplementedError

    def cache_size(self) -> int:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
