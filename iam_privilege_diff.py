"""Compare two versions of a cloud IAM policy and measure privilege growth."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class IamDiffError(ValueError):
    """Raised when a policy document or diff request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class PolicyVersion:
    version: str
    statements: tuple[dict, ...]
    digest: str


@dataclass(frozen=True)
class PrivilegeDiff:
    added: tuple[tuple[str, str], ...]
    removed: tuple[tuple[str, str], ...]
    verdict: str
    old_digest: str
    new_digest: str
    cached: bool


class IamPrivilegeDiff:
    """Expand wildcards in two policy versions and diff effective grants."""

    def __init__(self, *, action_universe=(), resource_universe=(),
                 max_statements: int = 32, cache_size: int = 64) -> None:
        self.action_universe = tuple(action_universe)
        self.resource_universe = tuple(resource_universe)
        self.max_statements = max_statements
        self.cache_size = cache_size
        self._lock = threading.RLock()

    def parse_policy(self, doc) -> PolicyVersion:
        raise NotImplementedError

    def expand(self, pattern, universe) -> tuple[str, ...]:
        raise NotImplementedError

    def expand_actions(self, pattern) -> tuple[str, ...]:
        raise NotImplementedError

    def expand_resources(self, pattern) -> tuple[str, ...]:
        raise NotImplementedError

    def effective(self, version: PolicyVersion) -> tuple[tuple[str, str], ...]:
        raise NotImplementedError

    def diff(self, old: PolicyVersion, new: PolicyVersion) -> PrivilegeDiff:
        raise NotImplementedError

    def verdict(self) -> str:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def reset(self) -> None:
        raise NotImplementedError
