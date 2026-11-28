"""WebDAV 写锁治理：锁令牌签发、If 头校验、深度锁冲突与超时回收。"""

from __future__ import annotations

import re
import secrets
import threading
from dataclasses import dataclass

SCOPE_EXCLUSIVE = "exclusive"
SCOPE_SHARED = "shared"
DEPTH_ZERO = "0"
DEPTH_INFINITY = "infinity"


class WebdavLockError(ValueError):
    """锁操作被拒绝时抛出，code 为稳定原因码。"""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class LockInfo:
    token: str
    path: str
    owner: str
    scope: str
    depth: str
    timeout: int
    acquired_at: int
    expires_at: int


@dataclass(frozen=True)
class LockResult:
    status: int
    token: str | None
    conflicts: tuple[str, ...]
    code: str


class WebdavLockGuard:
    """维护资源锁表、按资源与持有者封顶并支持快照。"""

    _COUNTER_NAMES = ("granted", "conflicts", "refreshed", "released", "purged")
    _logical_now = 0

    def __init__(self, *, max_locks_per_resource: int = 2,
                 max_locks_per_owner: int = 8, default_timeout: int = 600,
                 min_timeout: int = 60, max_timeout: int = 3600) -> None:
        if max_locks_per_resource < 0 or max_locks_per_owner < 0:
            raise WebdavLockError("WEBDAV_INVALID_CONFIG", "lock caps must be non-negative")
        if min_timeout <= 0 or max_timeout < min_timeout:
            raise WebdavLockError("WEBDAV_INVALID_CONFIG", "invalid timeout bounds")
        self.max_locks_per_resource = max_locks_per_resource
        self.max_locks_per_owner = max_locks_per_owner
        self.default_timeout = default_timeout
        self.min_timeout = min_timeout
        self.max_timeout = max_timeout
        self._lock = threading.RLock()
        self._locks: dict[str, LockInfo] = {}
        self._counters = {name: 0 for name in self._COUNTER_NAMES}

    def effective_timeout(self, requested: int | None) -> int:
        value = self.default_timeout if requested is None else requested
        if isinstance(value, bool):
            raise WebdavLockError("WEBDAV_INVALID_TIMEOUT", value)
        try:
            value = int(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise WebdavLockError("WEBDAV_INVALID_TIMEOUT", requested) from exc
        return max(self.min_timeout, min(self.max_timeout, value))

    def acquire_lock(self, *, path: str, owner: str,
                     scope: str = SCOPE_EXCLUSIVE, depth: str = DEPTH_INFINITY,
                     timeout: int | None = None,
                     now: int | None = None) -> LockResult:
        path = self._normalize_path(path)
        if not isinstance(owner, str) or not owner:
            raise WebdavLockError("WEBDAV_INVALID_OWNER", owner)
        if scope not in (SCOPE_EXCLUSIVE, SCOPE_SHARED):
            raise WebdavLockError("WEBDAV_INVALID_SCOPE", scope)
        if depth not in (DEPTH_ZERO, DEPTH_INFINITY):
            raise WebdavLockError("WEBDAV_INVALID_DEPTH", depth)

        with self._lock:
            now = self._resolve_now(now, remember=True)
            timeout = self.effective_timeout(timeout)
            active = [lock for lock in self._locks.values()
                      if lock.expires_at > now]
            exact = [lock for lock in active if lock.path == path]
            conflicts: set[str] = set()

            for lock in active:
                overlaps = self._covers(lock, path)
                if depth == DEPTH_INFINITY and self._is_descendant(lock.path, path):
                    overlaps = True
                if not overlaps:
                    continue
                if scope == SCOPE_EXCLUSIVE or lock.scope == SCOPE_EXCLUSIVE:
                    conflicts.add(lock.path)

            if len(exact) >= self.max_locks_per_resource:
                conflicts.add(path)

            if conflicts:
                self._counters["conflicts"] += 1
                return LockResult(
                    status=423,
                    token=None,
                    conflicts=tuple(sorted(conflicts)),
                    code="WEBDAV_LOCK_CONFLICT",
                )

            owner_count = sum(1 for lock in active if lock.owner == owner)
            if owner_count >= self.max_locks_per_owner:
                raise WebdavLockError(
                    "WEBDAV_OWNER_LIMIT",
                    {"owner": owner, "limit": self.max_locks_per_owner},
                )

            token = "opaquelocktoken:" + secrets.token_hex(16)
            while token in self._locks:
                token = "opaquelocktoken:" + secrets.token_hex(16)
            info = LockInfo(
                token=token,
                path=path,
                owner=owner,
                scope=scope,
                depth=depth,
                timeout=timeout,
                acquired_at=now,
                expires_at=now + timeout,
            )
            self._locks[token] = info
            self._counters["granted"] += 1
            return LockResult(
                status=201,
                token=token,
                conflicts=(),
                code="WEBDAV_LOCK_CREATED",
            )

    def refresh_lock(self, *, path: str, token: str,
                     timeout: int | None = None,
                     now: int | None = None) -> LockInfo:
        path = self._normalize_path(path)
        with self._lock:
            now = self._resolve_now(now)
            if not isinstance(token, str):
                raise WebdavLockError(
                    "WEBDAV_TOKEN_MISMATCH",
                    {"path": path, "token": token},
                )
            lock = self._locks.get(token)
            if lock is None or lock.path != path:
                raise WebdavLockError(
                    "WEBDAV_TOKEN_MISMATCH",
                    {"path": path, "token": token},
                )
            if lock.expires_at <= now:
                raise WebdavLockError(
                    "WEBDAV_LOCK_EXPIRED",
                    {"path": path, "token": token, "expires_at": lock.expires_at},
                )

            timeout = self.effective_timeout(timeout)
            refreshed = LockInfo(
                token=lock.token,
                path=lock.path,
                owner=lock.owner,
                scope=lock.scope,
                depth=lock.depth,
                timeout=timeout,
                acquired_at=lock.acquired_at,
                expires_at=now + timeout,
            )
            self._locks[token] = refreshed
            self._counters["refreshed"] += 1
            return refreshed

    def release_lock(self, *, path: str, token: str) -> bool:
        path = self._normalize_path(path)
        with self._lock:
            if not isinstance(token, str):
                return False
            lock = self._locks.get(token)
            if lock is None or lock.path != path:
                return False
            del self._locks[token]
            self._counters["released"] += 1
            return True

    def parse_if_header(self, header: str) -> tuple[str, ...]:
        if not header or not isinstance(header, str):
            return ()

        tokens: list[str] = []
        for condition_list in re.findall(r"\(([^()]*)\)", header):
            tokens.extend(re.findall(r"<([^<>]+)>", condition_list))
        return tuple(tokens)

    def check_if_header(self, *, path: str, header: str,
                        now: int | None = None) -> LockResult:
        path = self._normalize_path(path)
        with self._lock:
            now = self._resolve_now(now)
            applicable = [
                lock for lock in self._locks.values()
                if lock.expires_at > now and self._covers(lock, path)
            ]
            if not applicable:
                return LockResult(
                    status=200,
                    token=None,
                    conflicts=(),
                    code="WEBDAV_NO_LOCK",
                )

            for token in self.parse_if_header(header):
                if any(lock.token == token for lock in applicable):
                    return LockResult(
                        status=200,
                        token=token,
                        conflicts=(),
                        code="WEBDAV_LOCK_MATCH",
                    )

            return LockResult(
                status=423,
                token=None,
                conflicts=tuple(sorted({lock.path for lock in applicable})),
                code="WEBDAV_LOCK_CONFLICT",
            )

    def is_locked(self, path: str, now: int | None = None) -> bool:
        path = self._normalize_path(path)
        with self._lock:
            now = self._resolve_now(now)
            return any(
                lock.expires_at > now and self._covers(lock, path)
                for lock in self._locks.values()
            )

    def locks_for(self, path: str) -> list[LockInfo]:
        path = self._normalize_path(path)
        with self._lock:
            return [lock for lock in self._locks.values() if lock.path == path]

    def owner_lock_count(self, owner: str) -> int:
        with self._lock:
            return sum(1 for lock in self._locks.values() if lock.owner == owner)

    def purge_expired(self, now: int | None = None) -> int:
        with self._lock:
            now = self._resolve_now(now)
            expired = [
                token for token, lock in self._locks.items()
                if lock.expires_at <= now
            ]
            for token in expired:
                del self._locks[token]
            self._counters["purged"] += len(expired)
            return len(expired)

    def snapshot(self) -> dict:
        with self._lock:
            locks = [
                {
                    "token": lock.token,
                    "path": lock.path,
                    "owner": lock.owner,
                    "scope": lock.scope,
                    "depth": lock.depth,
                    "timeout": lock.timeout,
                    "acquired_at": lock.acquired_at,
                    "expires_at": lock.expires_at,
                }
                for lock in self._locks.values()
            ]
            return {
                "version": 1,
                "locks": locks,
                "counters": dict(self._counters),
            }

    def restore(self, state: dict) -> None:
        try:
            locks, counters = self._decode_snapshot(state)
        except WebdavLockError:
            raise
        except Exception as exc:
            raise WebdavLockError("WEBDAV_SNAPSHOT_INVALID", str(exc)) from exc

        with self._lock:
            self._locks = locks
            self._counters = counters

    def stats(self) -> dict:
        with self._lock:
            return dict(self._counters)

    @staticmethod
    def _normalize_path(path: str) -> str:
        if not isinstance(path, str) or not path.startswith("/"):
            raise WebdavLockError("WEBDAV_INVALID_PATH", path)
        if path != "/":
            path = path.rstrip("/")
        return path

    @classmethod
    def _resolve_now(cls, now: int | None, *, remember: bool = False) -> int:
        if now is None:
            return cls._logical_now
        if isinstance(now, bool) or not isinstance(now, int):
            raise WebdavLockError("WEBDAV_INVALID_TIMESTAMP", now)
        if remember:
            cls._logical_now = now
        return now

    @staticmethod
    def _is_descendant(path: str, ancestor: str) -> bool:
        if ancestor == "/":
            return path != "/" and path.startswith("/")
        return path.startswith(ancestor + "/")

    @classmethod
    def _covers(cls, lock: LockInfo, path: str) -> bool:
        return lock.path == path or (
            lock.depth == DEPTH_INFINITY
            and cls._is_descendant(path, lock.path)
        )

    @classmethod
    def _decode_snapshot(
        cls, state: object
    ) -> tuple[dict[str, LockInfo], dict[str, int]]:
        if not isinstance(state, dict):
            raise WebdavLockError("WEBDAV_SNAPSHOT_INVALID", "state must be a dict")
        if type(state.get("version")) is not int or state.get("version") != 1:
            raise WebdavLockError("WEBDAV_SNAPSHOT_INVALID", "unsupported version")

        raw_locks = state.get("locks")
        raw_counters = state.get("counters")
        if not isinstance(raw_locks, list):
            raise WebdavLockError("WEBDAV_SNAPSHOT_INVALID", "locks must be a list")
        if not isinstance(raw_counters, dict):
            raise WebdavLockError("WEBDAV_SNAPSHOT_INVALID", "counters must be a dict")

        counters: dict[str, int] = {}
        for name in cls._COUNTER_NAMES:
            value = raw_counters.get(name)
            if type(value) is not int or value < 0:
                raise WebdavLockError(
                    "WEBDAV_SNAPSHOT_INVALID",
                    "invalid counter: %s" % name,
                )
            counters[name] = value
        for name, value in raw_counters.items():
            if name not in counters and (
                not isinstance(name, str) or type(value) is not int or value < 0
            ):
                raise WebdavLockError(
                    "WEBDAV_SNAPSHOT_INVALID",
                    "invalid counter: %r" % (name,),
                )

        locks: dict[str, LockInfo] = {}
        for raw in raw_locks:
            if not isinstance(raw, dict):
                raise WebdavLockError(
                    "WEBDAV_SNAPSHOT_INVALID",
                    "lock entry must be a dict",
                )
            try:
                token = raw["token"]
                path = raw["path"]
                owner = raw["owner"]
                scope = raw["scope"]
                depth = raw["depth"]
                timeout = raw["timeout"]
                acquired_at = raw["acquired_at"]
                expires_at = raw["expires_at"]
            except KeyError as exc:
                raise WebdavLockError(
                    "WEBDAV_SNAPSHOT_INVALID",
                    "missing lock field: %s" % exc.args[0],
                ) from exc

            if not isinstance(token, str) or not re.fullmatch(
                r"opaquelocktoken:[0-9a-fA-F]{32}", token
            ):
                raise WebdavLockError("WEBDAV_SNAPSHOT_INVALID", "invalid token")
            if token in locks:
                raise WebdavLockError("WEBDAV_SNAPSHOT_INVALID", "duplicate token")
            if not isinstance(path, str) or not path.startswith("/"):
                raise WebdavLockError("WEBDAV_SNAPSHOT_INVALID", "invalid path")
            if not isinstance(owner, str) or not owner:
                raise WebdavLockError("WEBDAV_SNAPSHOT_INVALID", "invalid owner")
            if scope not in (SCOPE_EXCLUSIVE, SCOPE_SHARED):
                raise WebdavLockError("WEBDAV_SNAPSHOT_INVALID", "invalid scope")
            if depth not in (DEPTH_ZERO, DEPTH_INFINITY):
                raise WebdavLockError("WEBDAV_SNAPSHOT_INVALID", "invalid depth")
            if type(timeout) is not int or timeout <= 0:
                raise WebdavLockError("WEBDAV_SNAPSHOT_INVALID", "invalid timeout")
            if type(acquired_at) is not int or type(expires_at) is not int:
                raise WebdavLockError("WEBDAV_SNAPSHOT_INVALID", "invalid timestamps")

            locks[token] = LockInfo(
                token=token,
                path=path,
                owner=owner,
                scope=scope,
                depth=depth,
                timeout=timeout,
                acquired_at=acquired_at,
                expires_at=expires_at,
            )

        return locks, counters
