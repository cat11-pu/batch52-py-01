"""EDNS Client Subnet privacy guard for recursive resolvers."""

from __future__ import annotations

import threading
from dataclasses import dataclass

MODE_FORWARD = "forward"
MODE_STRIP = "strip"
MODE_OPT_OUT = "opt_out"

SNAPSHOT_VERSION = 1


class EcsError(ValueError):
    """Raised when an ECS policy or cache request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class EcsPolicy:
    domain: str
    mode: str
    max_prefix_v4: int
    max_prefix_v6: int


@dataclass(frozen=True)
class EcsDecision:
    domain: str
    mode: str
    upstream_ecs: str | None
    family: str


class EcsPrivacyGuard:
    """Decide per domain whether ECS is forwarded and how cache keys are scoped."""

    def __init__(self, *, default_prefix_v4: int = 24, default_prefix_v6: int = 56,
                 max_cache_entries: int = 1024) -> None:
        self.default_prefix_v4 = default_prefix_v4
        self.default_prefix_v6 = default_prefix_v6
        self.max_cache_entries = max_cache_entries
        self._lock = threading.RLock()

    def set_default_policy(self, *, mode: str = MODE_FORWARD,
                           max_prefix_v4: int | None = None,
                           max_prefix_v6: int | None = None) -> EcsPolicy:
        raise NotImplementedError

    def set_policy(self, domain: str, *, mode: str, max_prefix_v4: int | None = None,
                   max_prefix_v6: int | None = None) -> int:
        raise NotImplementedError

    def remove_policy(self, domain: str) -> int:
        raise NotImplementedError

    def policy_for(self, domain: str) -> EcsPolicy:
        raise NotImplementedError

    def plan_query(self, domain: str, client_addr: str) -> EcsDecision:
        raise NotImplementedError

    def cache_key(self, *, domain: str, qtype: str, client_addr: str,
                  scope_prefix: int) -> str:
        raise NotImplementedError

    def cache_store(self, key: str, payload, ttl: int, now: float = 0.0) -> None:
        raise NotImplementedError

    def cache_get(self, key: str, now: float = 0.0):
        raise NotImplementedError

    def cache_entries(self) -> int:
        raise NotImplementedError

    def invalidate_domain(self, domain: str) -> int:
        raise NotImplementedError

    def purge_expired(self, now: float) -> int:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
