"""NUMA memory policy guard: nodemask/cpuset intersection and the per-node quota ledger."""

from __future__ import annotations

import threading
from dataclasses import dataclass

MPOL_DEFAULT = "MPOL_DEFAULT"
MPOL_BIND = "MPOL_BIND"
MPOL_PREFERRED = "MPOL_PREFERRED"
MPOL_INTERLEAVE = "MPOL_INTERLEAVE"

MODES = (MPOL_DEFAULT, MPOL_BIND, MPOL_PREFERRED, MPOL_INTERLEAVE)
SNAPSHOT_VERSION = 1


class NumaError(ValueError):
    """Raised when a policy or a charge is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class NumaPolicy:
    tenant: str
    mode: str
    nodes: tuple[int, ...]
    weights: tuple[tuple[int, int], ...]
    generation: int


@dataclass(frozen=True)
class PolicyChange:
    tenant: str
    previous: NumaPolicy | None
    current: NumaPolicy


class NumaPolicyGuard:
    """Resolve each tenant's memory policy onto a node set and keep its ledger."""

    def __init__(self, node_ids, *, node_capacity: dict[int, int] | None = None,
                 max_tenants: int = 8) -> None:
        self._lock = threading.RLock()

    def node_ids(self) -> tuple[int, ...]:
        raise NotImplementedError

    def online_nodes(self) -> tuple[int, ...]:
        raise NotImplementedError

    def node_capacity(self, node: int) -> int:
        raise NotImplementedError

    def declare_cpuset(self, tenant: str, mems) -> tuple[int, ...]:
        raise NotImplementedError

    def cpuset(self, tenant: str) -> tuple[int, ...]:
        raise NotImplementedError

    def resolve_nodes(self, mode: str, nodemask, cpuset_mems) -> tuple[int, ...]:
        raise NotImplementedError

    def set_policy(self, tenant: str, mode: str, nodemask, *, weights=None) -> PolicyChange:
        raise NotImplementedError

    def policy(self, tenant: str) -> NumaPolicy | None:
        raise NotImplementedError

    def quota(self, tenant: str) -> dict[int, int]:
        raise NotImplementedError

    def charge(self, tenant: str, node: int, size: int) -> int:
        raise NotImplementedError

    def usage(self, tenant: str) -> dict[int, int]:
        raise NotImplementedError

    def node_usage(self, node: int) -> int:
        raise NotImplementedError

    def set_online(self, nodes) -> tuple[int, ...]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
