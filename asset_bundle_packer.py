"""Asset bundle packing from a dependency graph.

The packer keeps the asset graph, computes dependency closures, splits the
graph into bundles under a size budget and hands the download layer a manifest
of bundle hashes so a client can fetch exactly the bundles it needs.
"""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass

SNAPSHOT_VERSION = 1

SHARED_BUNDLE = "@shared"

COUNTER_KEYS = ("plans", "repacks", "conflicts", "rejected")


class BundleError(ValueError):
    """Refused packing operation."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class AssetNode:
    asset_id: str
    deps: tuple
    size: int
    atomic_group: str | None


@dataclass(frozen=True)
class BundlePlan:
    bundle_id: str
    assets: tuple
    size: int
    hash: str


class AssetBundlePacker:
    """Dependency graph plus deterministic bundle planner."""

    def __init__(self, *, max_assets: int = 4096) -> None:
        self.max_assets = max_assets
        self._lock = threading.RLock()
        self._assets = {}
        self._bundles = ()
        self._manifest = {}
        self._counters = {key: 0 for key in COUNTER_KEYS}

    def add_asset(self, asset_id: str, deps=(), size: int = 1, *,
                  atomic_group=None) -> AssetNode:
        raise NotImplementedError

    def update_size(self, asset_id: str, size: int) -> AssetNode:
        raise NotImplementedError

    def asset(self, asset_id: str) -> AssetNode:
        raise NotImplementedError

    def deps_of(self, asset_id: str) -> tuple:
        raise NotImplementedError

    def dependents(self, asset_id: str) -> tuple:
        raise NotImplementedError

    def assets(self) -> tuple:
        raise NotImplementedError

    def closure(self, roots) -> tuple:
        raise NotImplementedError

    def shared_assets(self, roots=None) -> tuple:
        raise NotImplementedError

    def plan(self, budget: int, roots=None) -> tuple:
        raise NotImplementedError

    def bundles(self) -> tuple:
        raise NotImplementedError

    def manifest(self) -> dict:
        raise NotImplementedError

    def repack(self, changed_assets, budget: int, roots=None) -> tuple:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
