"""Thumbnail render scheduling with versioned cache and byte-budget LRU."""

from __future__ import annotations

import copy
import sys
import threading
import uuid
from dataclasses import dataclass, replace
from typing import Any


class SchedulerError(ValueError):
    """Raised when a thumbnail request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class RenderTask:
    """A queued or finished thumbnail render request."""

    request_id: str
    asset_id: str
    version: int
    priority: int
    seq: int
    state: str


@dataclass
class _RenderGroup:
    group_id: str
    asset_id: str
    version: int
    priority: int
    seq: int
    members: list[str]
    state: str


@dataclass
class _CacheEntry:
    asset_id: str
    version: int
    payload: Any
    size: int
    last_used: int
    pinned: bool = False


@dataclass
class _NegativeEntry:
    attempts: int
    reason: Any


_STAT_KEYS = (
    "requests",
    "hits",
    "misses",
    "completions",
    "failures",
    "cancels",
    "evictions",
)
_TASK_STATES = frozenset(
    {"pending", "running", "done", "failed", "cancelled"},
)
_SNAPSHOT_VERSION = 1


class ThumbnailRenderScheduler:
    """Queue thumbnail renders and keep a bounded, versioned cache."""

    def __init__(self, *, byte_budget: int = 8 * 1024 * 1024,
                 max_attempts: int = 3) -> None:
        if not _is_positive_int(byte_budget):
            raise SchedulerError("SCHED_INVALID_BUDGET", byte_budget)
        if not _is_positive_int(max_attempts):
            raise SchedulerError("SCHED_INVALID_BUDGET", max_attempts)

        self.byte_budget = byte_budget
        self.max_attempts = max_attempts
        self._lock = threading.RLock()

        self._tasks: dict[str, RenderTask] = {}
        self._groups: dict[str, _RenderGroup] = {}
        self._request_group: dict[str, str] = {}
        self._inflight: dict[tuple[str, int], str] = {}
        self._cache: dict[tuple[str, int], _CacheEntry] = {}
        self._negative: dict[tuple[str, int], _NegativeEntry] = {}

        self._total_bytes = 0
        self._next_seq = 0
        self._clock = 0
        self._stats = {key: 0 for key in _STAT_KEYS}

    def request(self, asset_id: str, version: int,
                priority: int = 0) -> str:
        """Queue or join a render, returning a unique request id."""
        self._validate_request(asset_id, version, priority)
        key = (asset_id, version)

        with self._lock:
            request_id = uuid.uuid4().hex
            seq = self._next_seq
            self._next_seq += 1

            cache_entry = self._cache.get(key)
            if cache_entry is not None:
                task = RenderTask(
                    request_id=request_id,
                    asset_id=asset_id,
                    version=version,
                    priority=priority,
                    seq=seq,
                    state="done",
                )
                self._tasks[request_id] = task
                self._groups[request_id] = _RenderGroup(
                    group_id=request_id,
                    asset_id=asset_id,
                    version=version,
                    priority=priority,
                    seq=seq,
                    members=[request_id],
                    state="done",
                )
                self._request_group[request_id] = request_id
                self._stats["requests"] += 1
                return request_id

            group_id = self._inflight.get(key)
            if group_id is not None:
                group = self._groups[group_id]
                task = RenderTask(
                    request_id=request_id,
                    asset_id=asset_id,
                    version=version,
                    priority=priority,
                    seq=seq,
                    state=group.state,
                )
                self._tasks[request_id] = task
                group.members.append(request_id)
                self._request_group[request_id] = group_id
                self._stats["requests"] += 1
                return request_id

            negative = self._negative.get(key)
            if negative is not None and negative.attempts >= self.max_attempts:
                raise SchedulerError(
                    "SCHED_RETRY_EXHAUSTED",
                    {"asset_id": asset_id, "version": version},
                )

            task = RenderTask(
                request_id=request_id,
                asset_id=asset_id,
                version=version,
                priority=priority,
                seq=seq,
                state="pending",
            )
            group = _RenderGroup(
                group_id=request_id,
                asset_id=asset_id,
                version=version,
                priority=priority,
                seq=seq,
                members=[request_id],
                state="pending",
            )
            self._tasks[request_id] = task
            self._groups[request_id] = group
            self._request_group[request_id] = request_id
            self._inflight[key] = request_id
            self._stats["requests"] += 1
            return request_id

    def begin(self, request_id: str) -> None:
        """Mark a queued request as running."""
        with self._lock:
            group = self._group_for(request_id)
            if group is None:
                raise SchedulerError("SCHED_UNKNOWN_REQUEST", request_id)
            if group.state != "pending":
                return

            self._set_group_state(group, "running")
            self._inflight[(group.asset_id, group.version)] = group.group_id

    def complete(self, request_id: str, payload) -> None:
        """Complete the shared render represented by ``request_id``."""
        with self._lock:
            group = self._group_for(request_id)
            if group is None:
                raise SchedulerError("SCHED_UNKNOWN_REQUEST", request_id)
            if group.state == "done":
                return
            if group.state in {"failed", "cancelled"}:
                return

            self._set_group_state(group, "done")
            self._inflight.pop((group.asset_id, group.version), None)
            self._negative.pop((group.asset_id, group.version), None)
            self._stats["completions"] += 1

            size = _payload_size(payload)
            if size > self.byte_budget:
                return

            key = (group.asset_id, group.version)
            if key in self._cache:
                return

            entry = _CacheEntry(
                asset_id=group.asset_id,
                version=group.version,
                payload=payload,
                size=size,
                last_used=self._next_clock(),
            )
            self._cache[key] = entry
            self._total_bytes += size
            self._evict_to_budget()

    def fail(self, request_id: str, reason: str = "error") -> None:
        """Fail the shared render and add a retry-limited negative entry."""
        with self._lock:
            group = self._group_for(request_id)
            if group is None:
                raise SchedulerError("SCHED_UNKNOWN_REQUEST", request_id)
            if group.state in {"done", "failed", "cancelled"}:
                return

            self._set_group_state(group, "failed")
            self._inflight.pop((group.asset_id, group.version), None)
            key = (group.asset_id, group.version)
            entry = self._negative.get(key)
            if entry is None:
                self._negative[key] = _NegativeEntry(1, reason)
            else:
                entry.attempts += 1
                entry.reason = reason
            self._stats["failures"] += 1

    def cancel(self, prefix: str) -> int:
        """Cancel matching requests that have not started rendering."""
        if not isinstance(prefix, str) or not prefix:
            return 0

        with self._lock:
            cancelled = 0
            for group in list(self._groups.values()):
                if group.state != "pending":
                    continue
                if not group.asset_id.startswith(prefix):
                    continue
                self._set_group_state(group, "cancelled")
                self._inflight.pop((group.asset_id, group.version), None)
                cancelled += len(group.members)
            self._stats["cancels"] += cancelled
            return cancelled

    def get(self, asset_id: str, version):
        """Return a cached payload for the exact asset version."""
        key = (asset_id, version)
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                self._stats["misses"] += 1
                return None

            entry.last_used = self._next_clock()
            self._stats["hits"] += 1
            return entry.payload

    def set_budget(self, n: int) -> None:
        """Replace the byte budget and evict immediately if necessary."""
        if not _is_positive_int(n):
            raise SchedulerError("SCHED_INVALID_BUDGET", n)
        with self._lock:
            self.byte_budget = n
            self._evict_to_budget()

    def pin(self, asset_id: str, version=None) -> None:
        """Protect cached entries for an asset from budget eviction."""
        if not isinstance(asset_id, str) or not asset_id.strip():
            raise SchedulerError(
                "SCHED_INVALID_REQUEST",
                {"asset_id": asset_id, "version": version},
            )
        if version is not None and not _is_version(version):
            raise SchedulerError(
                "SCHED_INVALID_REQUEST",
                {"asset_id": asset_id, "version": version},
            )

        with self._lock:
            for (entry_asset, entry_version), entry in self._cache.items():
                if entry_asset != asset_id:
                    continue
                if version is not None and entry_version != version:
                    continue
                entry.pinned = True

    def unpin(self, asset_id: str) -> None:
        """Allow matching cached entries to participate in eviction again."""
        with self._lock:
            for (entry_asset, _), entry in self._cache.items():
                if entry_asset == asset_id:
                    entry.pinned = False
            self._evict_to_budget()

    def pending(self) -> list[str]:
        """Return one request id per unstarted render in priority order."""
        with self._lock:
            groups = [
                group for group in self._groups.values()
                if group.state == "pending"
            ]
            groups.sort(key=lambda group: (
                -group.priority,
                group.seq,
                group.group_id,
            ))
            return [group.group_id for group in groups]

    def task(self, request_id: str):
        """Return the current task snapshot for a request id."""
        with self._lock:
            return self._tasks.get(request_id)

    def stats(self) -> dict:
        """Return a copy of the scheduler counters."""
        with self._lock:
            return dict(self._stats)

    def reset_stats(self) -> None:
        """Reset all counters to zero."""
        with self._lock:
            self._stats = {key: 0 for key in _STAT_KEYS}

    def snapshot(self) -> dict:
        """Return a detached, restorable copy of all scheduler state."""
        with self._lock:
            tasks = []
            for task in sorted(
                    self._tasks.values(),
                    key=lambda item: (item.seq, item.request_id)):
                tasks.append({
                    "request_id": task.request_id,
                    "asset_id": task.asset_id,
                    "version": task.version,
                    "priority": task.priority,
                    "seq": task.seq,
                    "state": task.state,
                    "group_id": self._request_group[task.request_id],
                })

            cache = []
            for (asset_id, version), entry in sorted(
                    self._cache.items(), key=lambda item: item[0]):
                cache.append({
                    "asset_id": asset_id,
                    "version": version,
                    "payload": copy.deepcopy(entry.payload),
                    "size": entry.size,
                    "last_used": entry.last_used,
                    "pinned": entry.pinned,
                })

            negative = []
            for (asset_id, version), entry in sorted(
                    self._negative.items(), key=lambda item: item[0]):
                negative.append({
                    "asset_id": asset_id,
                    "version": version,
                    "attempts": entry.attempts,
                    "reason": copy.deepcopy(entry.reason),
                })

            return {
                "version": _SNAPSHOT_VERSION,
                "byte_budget": self.byte_budget,
                "max_attempts": self.max_attempts,
                "tasks": tasks,
                "cache": cache,
                "negative": negative,
                "stats": dict(self._stats),
            }

    def restore(self, state: dict) -> None:
        """Atomically replace scheduler state from a snapshot."""
        with self._lock:
            try:
                restored = self._parse_snapshot(state)
            except Exception:
                raise SchedulerError("SCHED_SNAPSHOT_INVALID") from None

            (
                byte_budget,
                max_attempts,
                tasks,
                groups,
                request_group,
                inflight,
                cache,
                negative,
                total_bytes,
                next_seq,
                clock,
                stats,
            ) = restored

            self.byte_budget = byte_budget
            self.max_attempts = max_attempts
            self._tasks = tasks
            self._groups = groups
            self._request_group = request_group
            self._inflight = inflight
            self._cache = cache
            self._negative = negative
            self._total_bytes = total_bytes
            self._next_seq = next_seq
            self._clock = clock
            self._stats = stats

    def _validate_request(self, asset_id: str, version: int,
                          priority: int) -> None:
        if not isinstance(asset_id, str) or not asset_id.strip():
            raise SchedulerError(
                "SCHED_INVALID_REQUEST",
                {"asset_id": asset_id, "version": version},
            )
        if not _is_version(version):
            raise SchedulerError(
                "SCHED_INVALID_REQUEST",
                {"asset_id": asset_id, "version": version},
            )
        if not isinstance(priority, int) or isinstance(priority, bool):
            raise SchedulerError(
                "SCHED_INVALID_REQUEST",
                {"asset_id": asset_id, "version": version},
            )

    def _group_for(self, request_id: str) -> _RenderGroup | None:
        group_id = self._request_group.get(request_id)
        if group_id is None:
            return None
        return self._groups.get(group_id)

    def _set_group_state(self, group: _RenderGroup, state: str) -> None:
        group.state = state
        for request_id in group.members:
            task = self._tasks[request_id]
            self._tasks[request_id] = replace(task, state=state)

    def _next_clock(self) -> int:
        value = self._clock
        self._clock += 1
        return value

    def _evict_to_budget(self) -> None:
        while self._total_bytes > self.byte_budget:
            victim_key = None
            victim_used = None
            for key, entry in self._cache.items():
                if entry.pinned:
                    continue
                if victim_used is None or entry.last_used < victim_used:
                    victim_key = key
                    victim_used = entry.last_used
            if victim_key is None:
                return

            entry = self._cache.pop(victim_key)
            self._total_bytes -= entry.size
            self._stats["evictions"] += 1

    def _parse_snapshot(self, state: dict):
        if not isinstance(state, dict):
            raise ValueError("snapshot must be a dict")
        required = {
            "version",
            "byte_budget",
            "max_attempts",
            "tasks",
            "cache",
            "negative",
            "stats",
        }
        if not required.issubset(state):
            raise ValueError("missing snapshot fields")
        if state["version"] != _SNAPSHOT_VERSION:
            raise ValueError("unsupported snapshot version")

        byte_budget = state["byte_budget"]
        max_attempts = state["max_attempts"]
        if not _is_positive_int(byte_budget):
            raise ValueError("invalid byte budget")
        if not _is_positive_int(max_attempts):
            raise ValueError("invalid max attempts")

        raw_tasks = state["tasks"]
        if not isinstance(raw_tasks, list):
            raise ValueError("tasks must be a list")

        tasks: dict[str, RenderTask] = {}
        task_group: dict[str, str] = {}
        group_members: dict[str, list[str]] = {}
        group_details: dict[str, tuple[str, int, str]] = {}
        for raw in raw_tasks:
            if not isinstance(raw, dict):
                raise ValueError("invalid task")
            fields = {
                "request_id",
                "asset_id",
                "version",
                "priority",
                "seq",
                "state",
                "group_id",
            }
            if not fields.issubset(raw):
                raise ValueError("incomplete task")

            request_id = raw["request_id"]
            asset_id = raw["asset_id"]
            version = raw["version"]
            priority = raw["priority"]
            seq = raw["seq"]
            task_state = raw["state"]
            group_id = raw["group_id"]

            if not isinstance(request_id, str) or not request_id:
                raise ValueError("invalid request id")
            if request_id in tasks:
                raise ValueError("duplicate request id")
            if not isinstance(asset_id, str) or not asset_id.strip():
                raise ValueError("invalid asset id")
            if not _is_version(version):
                raise ValueError("invalid version")
            if not isinstance(priority, int) or isinstance(priority, bool):
                raise ValueError("invalid priority")
            if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
                raise ValueError("invalid sequence")
            if task_state not in _TASK_STATES:
                raise ValueError("invalid task state")
            if not isinstance(group_id, str) or not group_id:
                raise ValueError("invalid group id")

            task = RenderTask(
                request_id=request_id,
                asset_id=asset_id,
                version=version,
                priority=priority,
                seq=seq,
                state=task_state,
            )
            tasks[request_id] = task
            task_group[request_id] = group_id
            group_members.setdefault(group_id, []).append(request_id)

            detail = (asset_id, version, task_state)
            previous = group_details.setdefault(group_id, detail)
            if previous != detail:
                raise ValueError("inconsistent group")

        groups: dict[str, _RenderGroup] = {}
        for group_id, members in group_members.items():
            if group_id not in tasks:
                raise ValueError("missing group leader")
            leader = tasks[group_id]
            if task_group[group_id] != group_id:
                raise ValueError("invalid group leader")
            members.sort(key=lambda request_id: (
                tasks[request_id].seq,
                request_id,
            ))
            groups[group_id] = _RenderGroup(
                group_id=group_id,
                asset_id=leader.asset_id,
                version=leader.version,
                priority=leader.priority,
                seq=leader.seq,
                members=members,
                state=leader.state,
            )

        inflight: dict[tuple[str, int], str] = {}
        for group in groups.values():
            if group.state not in {"pending", "running"}:
                continue
            key = (group.asset_id, group.version)
            if key in inflight:
                raise ValueError("duplicate inflight group")
            inflight[key] = group.group_id

        raw_cache = state["cache"]
        if not isinstance(raw_cache, list):
            raise ValueError("cache must be a list")
        cache: dict[tuple[str, int], _CacheEntry] = {}
        total_bytes = 0
        for raw in raw_cache:
            if not isinstance(raw, dict):
                raise ValueError("invalid cache entry")
            fields = {
                "asset_id",
                "version",
                "payload",
                "size",
                "last_used",
                "pinned",
            }
            if not fields.issubset(raw):
                raise ValueError("incomplete cache entry")

            asset_id = raw["asset_id"]
            version = raw["version"]
            size = raw["size"]
            last_used = raw["last_used"]
            pinned = raw["pinned"]
            if not isinstance(asset_id, str) or not asset_id.strip():
                raise ValueError("invalid cache asset id")
            if not _is_version(version):
                raise ValueError("invalid cache version")
            if not isinstance(size, int) or isinstance(size, bool) or size < 0:
                raise ValueError("invalid payload size")
            if not isinstance(last_used, int) or isinstance(last_used, bool):
                raise ValueError("invalid last-used value")
            if last_used < 0:
                raise ValueError("invalid last-used value")
            if not isinstance(pinned, bool):
                raise ValueError("invalid pinned flag")

            payload = copy.deepcopy(raw["payload"])
            if _payload_size(payload) != size:
                raise ValueError("payload size mismatch")
            key = (asset_id, version)
            if key in cache:
                raise ValueError("duplicate cache entry")
            if key in inflight:
                raise ValueError("cache entry is also inflight")
            cache[key] = _CacheEntry(
                asset_id=asset_id,
                version=version,
                payload=payload,
                size=size,
                last_used=last_used,
                pinned=pinned,
            )
            total_bytes += size

        raw_negative = state["negative"]
        if not isinstance(raw_negative, list):
            raise ValueError("negative cache must be a list")
        negative: dict[tuple[str, int], _NegativeEntry] = {}
        for raw in raw_negative:
            if not isinstance(raw, dict):
                raise ValueError("invalid negative entry")
            fields = {"asset_id", "version", "attempts", "reason"}
            if not fields.issubset(raw):
                raise ValueError("incomplete negative entry")
            asset_id = raw["asset_id"]
            version = raw["version"]
            attempts = raw["attempts"]
            if not isinstance(asset_id, str) or not asset_id.strip():
                raise ValueError("invalid negative asset id")
            if not _is_version(version):
                raise ValueError("invalid negative version")
            if (not isinstance(attempts, int)
                    or isinstance(attempts, bool)
                    or attempts < 1):
                raise ValueError("invalid attempt count")
            key = (asset_id, version)
            if key in negative:
                raise ValueError("duplicate negative entry")
            if key in cache:
                raise ValueError("negative cache overlaps cache")
            negative[key] = _NegativeEntry(
                attempts=attempts,
                reason=copy.deepcopy(raw["reason"]),
            )

        raw_stats = state["stats"]
        if not isinstance(raw_stats, dict) or set(raw_stats) != set(_STAT_KEYS):
            raise ValueError("invalid stats")
        stats: dict[str, int] = {}
        for key in _STAT_KEYS:
            value = raw_stats[key]
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError("invalid stat value")
            stats[key] = value

        next_seq = max((task.seq for task in tasks.values()), default=-1) + 1
        clock = 0
        if cache:
            clock = max(entry.last_used for entry in cache.values()) + 1

        return (
            byte_budget,
            max_attempts,
            tasks,
            groups,
            task_group,
            inflight,
            cache,
            negative,
            total_bytes,
            next_seq,
            clock,
            stats,
        )


def _is_positive_int(value: object) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value > 0
    )


def _is_version(value: object) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value >= 1
    )


def _payload_size(payload: object) -> int:
    if isinstance(payload, memoryview):
        return payload.nbytes
    if isinstance(payload, str):
        return len(payload.encode("utf-8"))
    try:
        size = len(payload)
    except TypeError:
        size = sys.getsizeof(payload)
    if not isinstance(size, int) or size < 0:
        raise TypeError("payload has no byte size")
    return size
