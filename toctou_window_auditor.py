"""Static audit of check-then-use windows on filesystem paths."""

from __future__ import annotations

import threading
from dataclasses import dataclass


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


class ToctouWindowAuditor:
    """Track path variables inside a function and report check-then-use windows."""

    def __init__(self, *, max_statements: int = 4096) -> None:
        self.max_statements = max_statements
        self._lock = threading.RLock()

    def audit_function(self, node: dict) -> tuple[Window, ...]:
        raise NotImplementedError

    def track_path(self, name: str) -> PathTrack:
        raise NotImplementedError

    def window_of(self, check_index: int) -> Window:
        raise NotImplementedError

    def suppress(self, rule_id: str, reason: str, *, approver: str,
                 function: str | None = None, path: str | None = None) -> Suppression:
        raise NotImplementedError

    def suppressions(self) -> tuple[Suppression, ...]:
        raise NotImplementedError

    def findings(self) -> tuple[Window, ...]:
        raise NotImplementedError

    def audited(self) -> tuple[str, ...]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
