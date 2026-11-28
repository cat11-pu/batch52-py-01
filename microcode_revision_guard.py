"""Microcode revision guard.

Keeps the current revision of every core of every host, hands a batch of new
target revisions down, verifies the batch from the revisions read back out of
the hardware, and rolls a failed batch back to the revisions the host had
before the batch started.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

STATE_VERSION = 1

DEFAULT_MAX_CORES = 256
DEFAULT_MAX_BATCHES = 16

BATCH_APPLIED = "applied"
BATCH_COMPLETED = "completed"
BATCH_ROLLBACK_REQUIRED = "rollback_required"
BATCH_RESCHEDULED = "rescheduled"

CODE_OK = "MICRO_OK"
CODE_INVALID_REQUEST = "MICRO_INVALID_REQUEST"
CODE_UNKNOWN_HOST = "MICRO_UNKNOWN_HOST"
CODE_UNKNOWN_CORE = "MICRO_UNKNOWN_CORE"
CODE_DUPLICATE_CORE = "MICRO_DUPLICATE_CORE"
CODE_CORE_LIMIT = "MICRO_CORE_LIMIT"
CODE_UNKNOWN_BATCH = "MICRO_UNKNOWN_BATCH"
CODE_DUPLICATE_BATCH = "MICRO_DUPLICATE_BATCH"
CODE_BATCH_LIMIT = "MICRO_BATCH_LIMIT"
CODE_BATCH_CONFLICT = "MICRO_BATCH_CONFLICT"
CODE_BATCH_STATE = "MICRO_BATCH_STATE"
CODE_TARGET_NOT_NEWER = "MICRO_TARGET_NOT_NEWER"
CODE_READBACK_MISSING = "MICRO_READBACK_MISSING"
CODE_READBACK_UNKNOWN = "MICRO_READBACK_UNKNOWN"
CODE_SNAPSHOT_INVALID = "MICRO_SNAPSHOT_INVALID"


class MicrocodeError(ValueError):
    """Refused microcode operation."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class CoreRevision:
    host: str
    core: int
    revision: int


@dataclass(frozen=True)
class BatchState:
    host: str
    batch_id: str
    status: str
    cores: tuple
    attempts: int
    revisions: tuple


class MicrocodeRevisionGuard:
    """Batch microcode rollout with readback verification per core."""

    def __init__(self, *, max_cores: int = DEFAULT_MAX_CORES,
                 max_batches: int = DEFAULT_MAX_BATCHES,
                 clock=None) -> None:
        self.max_cores = max_cores
        self.max_batches = max_batches
        self._clock = clock
        self._lock = threading.RLock()

    def register_core(self, host: str, core: int, revision: int, *,
                      now: float | None = None) -> CoreRevision:
        raise NotImplementedError

    def read_revision(self, host: str, core: int) -> int:
        raise NotImplementedError

    def list_cores(self, host: str) -> tuple:
        raise NotImplementedError

    def apply_batch(self, host: str, batch_id: str, targets: dict, *,
                    now: float | None = None) -> BatchState:
        raise NotImplementedError

    def verify_batch(self, host: str, batch_id: str, readbacks: dict, *,
                     now: float | None = None) -> BatchState:
        raise NotImplementedError

    def rollback_batch(self, host: str, batch_id: str, *,
                       now: float | None = None) -> BatchState:
        raise NotImplementedError

    def batch_status(self, host: str, batch_id: str) -> BatchState:
        raise NotImplementedError

    def pending_batches(self, host: str) -> tuple:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
