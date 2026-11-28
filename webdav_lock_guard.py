"""WebDAV 写锁治理：锁令牌签发、If 头校验、深度锁冲突与超时回收。"""

from __future__ import annotations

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

    def __init__(self, *, max_locks_per_resource: int = 2,
                 max_locks_per_owner: int = 8, default_timeout: int = 600,
                 min_timeout: int = 60, max_timeout: int = 3600) -> None:
        self.max_locks_per_resource = max_locks_per_resource
        self.max_locks_per_owner = max_locks_per_owner
        self.default_timeout = default_timeout
        self.min_timeout = min_timeout
        self.max_timeout = max_timeout
        self._lock = threading.RLock()

    def effective_timeout(self, requested: int | None) -> int:
        raise NotImplementedError

    def acquire_lock(self, *, path: str, owner: str,
                     scope: str = SCOPE_EXCLUSIVE, depth: str = DEPTH_INFINITY,
                     timeout: int | None = None, now: int = 0) -> LockResult:
        raise NotImplementedError

    def refresh_lock(self, *, path: str, token: str,
                     timeout: int | None = None, now: int = 0) -> LockInfo:
        raise NotImplementedError

    def release_lock(self, *, path: str, token: str) -> bool:
        raise NotImplementedError

    def parse_if_header(self, header: str) -> tuple[str, ...]:
        raise NotImplementedError

    def check_if_header(self, *, path: str, header: str,
                        now: int = 0) -> LockResult:
        raise NotImplementedError

    def is_locked(self, path: str, now: int = 0) -> bool:
        raise NotImplementedError

    def locks_for(self, path: str) -> list[LockInfo]:
        raise NotImplementedError

    def owner_lock_count(self, owner: str) -> int:
        raise NotImplementedError

    def purge_expired(self, now: int = 0) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
