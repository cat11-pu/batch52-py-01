"""Audit log integrity guard: hash chain, range proofs, retention and truncation."""

from __future__ import annotations

import copy
import threading
from dataclasses import dataclass

GENESIS_HASH = "0" * 64


class AuditIntegrityError(ValueError):
    """Raised when an audit operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ChainReport:
    valid: bool
    checked: int
    break_at: int | None
    reason: str


@dataclass(frozen=True)
class RangeReport:
    valid: bool
    start_seq: int
    end_seq: int
    reason: str


@dataclass(frozen=True)
class TruncationReport:
    truncated: bool
    missing_from: int | None
    reason: str


class AuditLogIntegrityGuard:
    """Append audit records into a hash chain and verify ranges after retention."""

    def __init__(self, *, max_records: int = 5000) -> None:
        if max_records < 1:
            raise ValueError("max_records must be positive")
        self.max_records = max_records
        self._lock = threading.RLock()

    def append(self, payload: dict, *, actor: str,
               now: str | None = None) -> dict:
        raise NotImplementedError

    def head(self) -> dict:
        raise NotImplementedError

    def record_count(self) -> int:
        raise NotImplementedError

    def checkpoint(self, *, label: str = "default",
                   now: str | None = None) -> dict:
        raise NotImplementedError

    def checkpoints(self) -> list[dict]:
        raise NotImplementedError

    def verify_chain(self, records: list[dict]) -> ChainReport:
        raise NotImplementedError

    def verify_range(self, records: list[dict], *, start_seq: int, end_seq: int,
                     anchor: dict | None = None) -> RangeReport:
        raise NotImplementedError

    def detect_truncation(self, records: list[dict], *,
                          checkpoint: dict) -> TruncationReport:
        raise NotImplementedError

    def compact(self, *, retain_after: str, now: str | None = None) -> int:
        raise NotImplementedError

    def range_proof(self, *, start_seq: int, end_seq: int) -> dict:
        raise NotImplementedError

    def verify_range_proof(self, proof: dict, records: list[dict]) -> bool:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
