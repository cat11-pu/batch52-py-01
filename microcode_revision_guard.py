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
        # host -> {core: revision}
        self._cores = {}
        # host -> {batch_id: batch record}
        self._batches = {}
        self._stats = {
            "registered": 0,
            "batches_applied": 0,
            "batches_completed": 0,
            "batches_failed": 0,
            "batches_rolled_back": 0,
            "reads": 0,
        }

    @staticmethod
    def _is_int(value) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    @classmethod
    def _check_host(cls, host) -> None:
        if not isinstance(host, str) or not host:
            raise MicrocodeError(CODE_INVALID_REQUEST, "host")

    @classmethod
    def _check_core_id(cls, core) -> None:
        if not cls._is_int(core) or core < 0:
            raise MicrocodeError(CODE_INVALID_REQUEST, "core")

    @classmethod
    def _check_revision(cls, revision) -> None:
        if not cls._is_int(revision) or revision < 0:
            raise MicrocodeError(CODE_INVALID_REQUEST, "revision")

    def _host_cores(self, host):
        cores = self._cores.get(host)
        if cores is None:
            raise MicrocodeError(CODE_UNKNOWN_HOST, host)
        return cores

    def _host_batches(self, host):
        batches = self._batches.get(host)
        if batches is None:
            raise MicrocodeError(CODE_UNKNOWN_HOST, host)
        return batches

    def _batch_record(self, host, batch_id):
        batches = self._host_batches(host)
        record = batches.get(batch_id)
        if record is None:
            raise MicrocodeError(CODE_UNKNOWN_BATCH, batch_id)
        return record

    @staticmethod
    def _export(record) -> BatchState:
        return BatchState(
            host=record["host"],
            batch_id=record["batch_id"],
            status=record["status"],
            cores=tuple(record["cores"]),
            attempts=record["attempts"],
            revisions=tuple(record["revisions"]),
        )

    def register_core(self, host: str, core: int, revision: int, *,
                      now: float | None = None) -> CoreRevision:
        self._check_host(host)
        self._check_core_id(core)
        self._check_revision(revision)
        with self._lock:
            cores = self._cores.setdefault(host, {})
            self._batches.setdefault(host, {})
            if core in cores:
                if cores[core] == revision:
                    return CoreRevision(host, core, revision)
                raise MicrocodeError(CODE_DUPLICATE_CORE, (host, core))
            if self._stats["registered"] >= self.max_cores:
                raise MicrocodeError(CODE_CORE_LIMIT, self.max_cores)
            cores[core] = revision
            self._stats["registered"] += 1
            return CoreRevision(host, core, revision)

    def read_revision(self, host: str, core: int) -> int:
        with self._lock:
            cores = self._host_cores(host)
            if core not in cores:
                raise MicrocodeError(CODE_UNKNOWN_CORE, (host, core))
            self._stats["reads"] += 1
            return cores[core]

    def list_cores(self, host: str) -> tuple:
        with self._lock:
            cores = self._cores.get(host)
            if not cores:
                return ()
            return tuple(
                CoreRevision(host, core, cores[core])
                for core in sorted(cores)
            )

    def apply_batch(self, host: str, batch_id: str, targets: dict, *,
                    now: float | None = None) -> BatchState:
        self._check_host(host)
        if not isinstance(batch_id, str) or not batch_id:
            raise MicrocodeError(CODE_INVALID_REQUEST, "batch_id")
        if not isinstance(targets, dict) or not targets:
            raise MicrocodeError(CODE_INVALID_REQUEST, "targets")
        for core, target in targets.items():
            self._check_core_id(core)
            self._check_revision(target)
        with self._lock:
            cores = self._host_cores(host)
            batches = self._host_batches(host)
            if batch_id in batches:
                raise MicrocodeError(CODE_DUPLICATE_BATCH, batch_id)
            for core, target in targets.items():
                if core not in cores:
                    raise MicrocodeError(CODE_UNKNOWN_CORE, (host, core))
                if target <= cores[core]:
                    raise MicrocodeError(CODE_TARGET_NOT_NEWER, (host, core))
            if len(batches) >= self.max_batches:
                raise MicrocodeError(CODE_BATCH_LIMIT, self.max_batches)
            for record in batches.values():
                if record["status"] in (BATCH_APPLIED, BATCH_ROLLBACK_REQUIRED):
                    raise MicrocodeError(CODE_BATCH_CONFLICT,
                                         record["batch_id"])
            ordered = sorted(targets)
            record = {
                "host": host,
                "batch_id": batch_id,
                "status": BATCH_APPLIED,
                "cores": tuple(ordered),
                "targets": {core: targets[core] for core in ordered},
                "before": {core: cores[core] for core in ordered},
                "revisions": tuple(cores[core] for core in ordered),
                "attempts": 0,
            }
            batches[batch_id] = record
            self._stats["batches_applied"] += 1
            return self._export(record)

    def verify_batch(self, host: str, batch_id: str, readbacks: dict, *,
                     now: float | None = None) -> BatchState:
        self._check_host(host)
        if not isinstance(readbacks, dict):
            raise MicrocodeError(CODE_INVALID_REQUEST, "readbacks")
        for core, revision in readbacks.items():
            self._check_core_id(core)
            self._check_revision(revision)
        with self._lock:
            cores = self._host_cores(host)
            record = self._batch_record(host, batch_id)
            if record["status"] != BATCH_APPLIED:
                raise MicrocodeError(CODE_BATCH_STATE, record["status"])
            expected = set(record["cores"])
            provided = set(readbacks)
            if expected - provided:
                raise MicrocodeError(CODE_READBACK_MISSING,
                                     sorted(expected - provided))
            if provided - expected:
                raise MicrocodeError(CODE_READBACK_UNKNOWN,
                                     sorted(provided - expected))
            for core in record["cores"]:
                cores[core] = readbacks[core]
            record["revisions"] = tuple(readbacks[core]
                                        for core in record["cores"])
            if all(readbacks[core] >= record["targets"][core]
                   for core in record["cores"]):
                record["status"] = BATCH_COMPLETED
                self._stats["batches_completed"] += 1
            else:
                record["status"] = BATCH_ROLLBACK_REQUIRED
                self._stats["batches_failed"] += 1
            return self._export(record)

    def rollback_batch(self, host: str, batch_id: str, *,
                       now: float | None = None) -> BatchState:
        self._check_host(host)
        with self._lock:
            cores = self._host_cores(host)
            record = self._batch_record(host, batch_id)
            if record["status"] != BATCH_ROLLBACK_REQUIRED:
                raise MicrocodeError(CODE_BATCH_STATE, record["status"])
            for core in record["cores"]:
                cores[core] = record["before"][core]
            record["revisions"] = tuple(record["before"][core]
                                        for core in record["cores"])
            record["status"] = BATCH_RESCHEDULED
            record["attempts"] += 1
            self._stats["batches_rolled_back"] += 1
            return self._export(record)

    def batch_status(self, host: str, batch_id: str) -> BatchState:
        with self._lock:
            return self._export(self._batch_record(host, batch_id))

    def pending_batches(self, host: str) -> tuple:
        with self._lock:
            batches = self._batches.get(host)
            if not batches:
                return ()
            return tuple(
                batch_id for batch_id, record in batches.items()
                if record["status"] != BATCH_COMPLETED
            )

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": STATE_VERSION,
                "cores": {host: dict(cores)
                          for host, cores in self._cores.items()},
                "batches": {
                    host: {
                        batch_id: {
                            "host": record["host"],
                            "batch_id": record["batch_id"],
                            "status": record["status"],
                            "cores": list(record["cores"]),
                            "targets": dict(record["targets"]),
                            "before": dict(record["before"]),
                            "revisions": list(record["revisions"]),
                            "attempts": record["attempts"],
                        }
                        for batch_id, record in batches.items()
                    }
                    for host, batches in self._batches.items()
                },
                "stats": dict(self._stats),
            }

    @classmethod
    def _validate_snapshot(cls, state) -> None:
        if not isinstance(state, dict):
            raise MicrocodeError(CODE_SNAPSHOT_INVALID, "not a mapping")
        if state.get("version") != STATE_VERSION:
            raise MicrocodeError(CODE_SNAPSHOT_INVALID, "version")
        cores = state.get("cores")
        batches = state.get("batches")
        stats = state.get("stats")
        if not isinstance(cores, dict) or not isinstance(batches, dict) \
                or not isinstance(stats, dict):
            raise MicrocodeError(CODE_SNAPSHOT_INVALID, "sections")
        if set(stats) != {"registered", "batches_applied",
                          "batches_completed", "batches_failed",
                          "batches_rolled_back", "reads"}:
            raise MicrocodeError(CODE_SNAPSHOT_INVALID, "stats")
        for value in stats.values():
            if not cls._is_int(value) or value < 0:
                raise MicrocodeError(CODE_SNAPSHOT_INVALID, "stats")
        total_cores = 0
        for host, host_cores in cores.items():
            if not isinstance(host, str) or not host \
                    or not isinstance(host_cores, dict):
                raise MicrocodeError(CODE_SNAPSHOT_INVALID, "cores")
            for core, revision in host_cores.items():
                if not cls._is_int(core) or core < 0 \
                        or not cls._is_int(revision) or revision < 0:
                    raise MicrocodeError(CODE_SNAPSHOT_INVALID, "cores")
            total_cores += len(host_cores)
        statuses = {BATCH_APPLIED, BATCH_COMPLETED,
                    BATCH_ROLLBACK_REQUIRED, BATCH_RESCHEDULED}
        for host, host_batches in batches.items():
            if not isinstance(host, str) or not host \
                    or not isinstance(host_batches, dict):
                raise MicrocodeError(CODE_SNAPSHOT_INVALID, "batches")
            if host not in cores:
                raise MicrocodeError(CODE_SNAPSHOT_INVALID, "batches")
            for batch_id, record in host_batches.items():
                if not isinstance(batch_id, str) or not batch_id \
                        or not isinstance(record, dict):
                    raise MicrocodeError(CODE_SNAPSHOT_INVALID, "batches")
                if record.get("host") != host \
                        or record.get("batch_id") != batch_id \
                        or record.get("status") not in statuses:
                    raise MicrocodeError(CODE_SNAPSHOT_INVALID, "batches")
                rec_cores = record.get("cores")
                targets = record.get("targets")
                before = record.get("before")
                revisions = record.get("revisions")
                attempts = record.get("attempts")
                if not isinstance(rec_cores, (list, tuple)) \
                        or not rec_cores \
                        or not isinstance(targets, dict) \
                        or not isinstance(before, dict) \
                        or not isinstance(revisions, (list, tuple)) \
                        or not cls._is_int(attempts) or attempts < 0:
                    raise MicrocodeError(CODE_SNAPSHOT_INVALID, "batches")
                if len(rec_cores) != len(set(rec_cores)) \
                        or len(revisions) != len(rec_cores) \
                        or set(targets) != set(rec_cores) \
                        or set(before) != set(rec_cores):
                    raise MicrocodeError(CODE_SNAPSHOT_INVALID, "batches")
                for core in rec_cores:
                    if not cls._is_int(core) or core < 0 \
                            or core not in cores[host]:
                        raise MicrocodeError(CODE_SNAPSHOT_INVALID,
                                             "batches")
                for value in list(targets.values()) + list(before.values()) \
                        + list(revisions):
                    if not cls._is_int(value) or value < 0:
                        raise MicrocodeError(CODE_SNAPSHOT_INVALID,
                                             "batches")
        if stats["registered"] != total_cores:
            raise MicrocodeError(CODE_SNAPSHOT_INVALID, "stats")

    def restore(self, state: dict) -> None:
        with self._lock:
            self._validate_snapshot(state)
            new_cores = {host: dict(cores)
                         for host, cores in state["cores"].items()}
            new_batches = {}
            for host, host_batches in state["batches"].items():
                new_batches[host] = {}
                for batch_id, record in host_batches.items():
                    ordered = tuple(record["cores"])
                    new_batches[host][batch_id] = {
                        "host": record["host"],
                        "batch_id": record["batch_id"],
                        "status": record["status"],
                        "cores": ordered,
                        "targets": dict(record["targets"]),
                        "before": dict(record["before"]),
                        "revisions": tuple(record["revisions"]),
                        "attempts": record["attempts"],
                    }
            for host in new_cores:
                new_batches.setdefault(host, {})
            self._cores = new_cores
            self._batches = new_batches
            self._stats = dict(state["stats"])

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
