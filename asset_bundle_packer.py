"""Asset bundle packing from a dependency graph.

The packer keeps the asset graph, computes dependency closures, splits the
graph into bundles under a size budget and hands the download layer a manifest
of bundle hashes so a client can fetch exactly the bundles it needs.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import defaultdict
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
        if (not isinstance(max_assets, int) or isinstance(max_assets, bool)
                or max_assets < 0):
            raise BundleError("BUNDLE_INVALID_REQUEST", "invalid max_assets")
        self.max_assets = max_assets
        self._lock = threading.RLock()
        self._assets: dict[str, AssetNode] = {}
        self._bundles: tuple[BundlePlan, ...] = ()
        self._manifest: dict[str, str] = {}
        self._counters = {key: 0 for key in COUNTER_KEYS}
        self._plan_groups: dict[str, tuple[BundlePlan, ...]] | None = None
        self._last_roots: tuple[str, ...] | None = None
        self._last_budget: int | None = None

    @staticmethod
    def _valid_id(value: object) -> bool:
        return isinstance(value, str) and value != ""

    def _reject(self, code: str, detail: object = None) -> None:
        self._counters["rejected"] += 1
        raise BundleError(code, detail)

    def _validate_size(self, size: object) -> int:
        if (not isinstance(size, int) or isinstance(size, bool)
                or size <= 0):
            self._reject("BUNDLE_INVALID_REQUEST", "size must be positive")
        return size

    def _validate_budget(self, budget: object) -> int:
        if (not isinstance(budget, int) or isinstance(budget, bool)
                or budget <= 0):
            self._reject("BUNDLE_INVALID_REQUEST", "budget must be positive")
        return budget

    def _validate_atomic_group(self, group: object) -> str | None:
        if group is None:
            return None
        if not self._valid_id(group):
            self._reject("BUNDLE_INVALID_REQUEST", "invalid atomic_group")
        return group

    def _normalise_deps(self, deps: object) -> tuple:
        if isinstance(deps, (str, bytes)) or deps is None:
            self._reject("BUNDLE_INVALID_REQUEST", "deps must be iterable")
        try:
            values = list(deps)
        except TypeError:
            self._reject("BUNDLE_INVALID_REQUEST", "deps must be iterable")
        for dep in values:
            if not self._valid_id(dep):
                self._reject(
                    "BUNDLE_INVALID_REQUEST",
                    "dependency ids must be non-empty strings",
                )
        return tuple(sorted(set(values)))

    def _normalise_roots(self, roots: object) -> tuple:
        if isinstance(roots, (str, bytes)) or roots is None:
            self._reject("BUNDLE_INVALID_REQUEST", "roots must be iterable")
        try:
            values = list(roots)
        except TypeError:
            self._reject("BUNDLE_INVALID_REQUEST", "roots must be iterable")
        if not values:
            self._reject("BUNDLE_INVALID_REQUEST", "roots must not be empty")
        for root in values:
            if not self._valid_id(root):
                self._reject(
                    "BUNDLE_INVALID_REQUEST",
                    "root ids must be non-empty strings",
                )
        return tuple(sorted(set(values)))

    def _normalise_changed_assets(self, changed_assets: object) -> tuple:
        if (isinstance(changed_assets, (str, bytes))
                or changed_assets is None):
            self._reject(
                "BUNDLE_INVALID_REQUEST",
                "changed_assets must be iterable",
            )
        try:
            values = list(changed_assets)
        except TypeError:
            self._reject(
                "BUNDLE_INVALID_REQUEST",
                "changed_assets must be iterable",
            )
        for asset_id in values:
            if not self._valid_id(asset_id):
                self._reject(
                    "BUNDLE_INVALID_REQUEST",
                    "changed asset ids must be non-empty strings",
                )
            if asset_id not in self._assets:
                self._reject(
                    "BUNDLE_INVALID_REQUEST",
                    "unknown changed asset %r" % (asset_id,),
                )
        return tuple(sorted(set(values)))

    def add_asset(self, asset_id: str, deps=(), size: int = 1, *,
                  atomic_group=None) -> AssetNode:
        with self._lock:
            if not self._valid_id(asset_id):
                self._reject(
                    "BUNDLE_INVALID_REQUEST",
                    "asset_id must be a non-empty string",
                )
            normal_deps = self._normalise_deps(deps)
            normal_size = self._validate_size(size)
            normal_group = self._validate_atomic_group(atomic_group)

            node = AssetNode(asset_id, normal_deps, normal_size, normal_group)
            existing = self._assets.get(asset_id)
            if existing is not None:
                if existing != node:
                    self._counters["conflicts"] += 1
                    self._reject(
                        "BUNDLE_ASSET_CONFLICT",
                        "asset %r already registered with different content"
                        % (asset_id,),
                    )
                return existing

            if len(self._assets) >= self.max_assets:
                self._reject(
                    "BUNDLE_CAPACITY_EXCEEDED",
                    "asset capacity %d reached" % (self.max_assets,),
                )
            self._assets[asset_id] = node
            return node

    def update_size(self, asset_id: str, size: int) -> AssetNode:
        with self._lock:
            if not self._valid_id(asset_id):
                self._reject(
                    "BUNDLE_INVALID_REQUEST",
                    "asset_id must be a non-empty string",
                )
            normal_size = self._validate_size(size)
            existing = self._assets.get(asset_id)
            if existing is None:
                self._reject(
                    "BUNDLE_INVALID_REQUEST",
                    "unknown asset %r" % (asset_id,),
                )
            if existing.size == normal_size:
                return existing
            node = AssetNode(
                existing.asset_id,
                existing.deps,
                normal_size,
                existing.atomic_group,
            )
            self._assets[asset_id] = node
            return node

    def asset(self, asset_id: str) -> AssetNode:
        with self._lock:
            if not self._valid_id(asset_id):
                self._reject(
                    "BUNDLE_INVALID_REQUEST",
                    "asset_id must be a non-empty string",
                )
            try:
                return self._assets[asset_id]
            except KeyError:
                self._reject(
                    "BUNDLE_INVALID_REQUEST",
                    "unknown asset %r" % (asset_id,),
                )

    def deps_of(self, asset_id: str) -> tuple:
        with self._lock:
            if not self._valid_id(asset_id):
                self._reject(
                    "BUNDLE_INVALID_REQUEST",
                    "asset_id must be a non-empty string",
                )
            node = self._assets.get(asset_id)
            return () if node is None else node.deps

    def dependents(self, asset_id: str) -> tuple:
        with self._lock:
            if not self._valid_id(asset_id):
                self._reject(
                    "BUNDLE_INVALID_REQUEST",
                    "asset_id must be a non-empty string",
                )
            return tuple(sorted(
                other_id
                for other_id, node in self._assets.items()
                if asset_id in node.deps
            ))

    def assets(self) -> tuple:
        with self._lock:
            return tuple(sorted(self._assets))

    def _closure_locked(self, roots: object) -> tuple:
        root_list = self._normalise_roots(roots)
        closed: set[str] = set()
        finished: set[str] = set()

        for root in root_list:
            if root not in self._assets:
                self._reject(
                    "BUNDLE_UNKNOWN_DEPENDENCY",
                    "unknown root %r" % (root,),
                )
            if root in finished:
                continue

            visiting: set[str] = {root}
            path = [root]
            path_index = {root: 0}
            stack = [(root, iter(self._assets[root].deps))]

            while stack:
                node_id, iterator = stack[-1]
                try:
                    dep = next(iterator)
                except StopIteration:
                    stack.pop()
                    visiting.remove(node_id)
                    finished.add(node_id)
                    closed.add(node_id)
                    path_index.pop(node_id, None)
                    path.pop()
                    continue

                if dep not in self._assets:
                    self._reject(
                        "BUNDLE_UNKNOWN_DEPENDENCY",
                        "missing dependency %r required by %r"
                        % (dep, node_id),
                    )

                if dep in visiting:
                    start = path_index[dep]
                    cycle = tuple(path[start:] + [dep])
                    self._reject("BUNDLE_CYCLE", cycle)
                if dep in finished:
                    continue

                visiting.add(dep)
                path_index[dep] = len(path)
                path.append(dep)
                stack.append((dep, iter(self._assets[dep].deps)))

        return tuple(sorted(closed))

    def closure(self, roots) -> tuple:
        with self._lock:
            return self._closure_locked(roots)

    def _default_roots_locked(self) -> tuple:
        if not self._assets:
            return ()
        referenced = {
            dep
            for node in self._assets.values()
            for dep in node.deps
        }
        roots = tuple(sorted(
            asset_id for asset_id in self._assets
            if asset_id not in referenced
        ))
        return roots or tuple(sorted(self._assets))

    def _roots_for_locked(self, roots: object | None) -> tuple:
        if roots is None:
            return self._default_roots_locked()
        return self._normalise_roots(roots)

    def _group_members_locked(self) -> dict[str, tuple]:
        groups: dict[str, list[str]] = defaultdict(list)
        for asset_id, node in self._assets.items():
            if node.atomic_group is not None:
                groups[node.atomic_group].append(asset_id)
        return {
            group: tuple(sorted(asset_ids))
            for group, asset_ids in groups.items()
        }

    def _expanded_root_set_locked(
        self, root: str, groups: dict[str, tuple]
    ) -> set[str]:
        expanded = set(self._closure_locked([root]))
        pending = list(expanded)
        scanned: set[str] = set()

        while pending:
            asset_id = pending.pop()
            if asset_id in scanned:
                continue
            scanned.add(asset_id)
            group = self._assets[asset_id].atomic_group
            if group is None:
                continue
            for member in groups[group]:
                if member in expanded:
                    continue
                for new_asset in self._closure_locked([member]):
                    if new_asset not in expanded:
                        expanded.add(new_asset)
                        pending.append(new_asset)
        return expanded

    def shared_assets(self, roots=None) -> tuple:
        with self._lock:
            root_list = self._roots_for_locked(roots)
            if not root_list:
                return ()
            groups = self._group_members_locked()
            counts: dict[str, int] = defaultdict(int)
            for root in root_list:
                for asset_id in self._expanded_root_set_locked(root, groups):
                    counts[asset_id] += 1
            return tuple(sorted(
                asset_id for asset_id, count in counts.items() if count > 1
            ))

    @staticmethod
    def _bundle_hash(bundle_id: str, nodes: list[AssetNode]) -> str:
        payload = {
            "bundle_id": bundle_id,
            "assets": [
                {
                    "asset_id": node.asset_id,
                    "deps": list(node.deps),
                    "size": node.size,
                    "atomic_group": node.atomic_group,
                }
                for node in nodes
            ],
        }
        encoded = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def _units_for_locked(self, asset_ids: set[str]) -> list[tuple[str, ...]]:
        groups: dict[str, list[str]] = defaultdict(list)
        units: list[tuple[str, ...]] = []
        for asset_id in sorted(asset_ids):
            group = self._assets[asset_id].atomic_group
            if group is None:
                units.append((asset_id,))
            else:
                groups[group].append(asset_id)
        units.extend(
            tuple(sorted(members)) for members in groups.values()
        )
        units.sort(key=lambda unit: (unit[0], unit))
        return units

    def _pack_assets_locked(
        self, root_label: str, asset_ids: set[str], budget: int
    ) -> tuple[BundlePlan, ...]:
        if not asset_ids:
            return ()

        units = self._units_for_locked(asset_ids)
        chunks: list[list[str]] = []
        current: list[str] = []
        current_size = 0

        for unit in units:
            unit_size = sum(self._assets[asset_id].size for asset_id in unit)
            if unit_size > budget:
                detail = unit[0] if len(unit) == 1 else unit
                self._reject(
                    "BUNDLE_BUDGET_EXCEEDED",
                    "asset or atomic group %r exceeds budget %d"
                    % (detail, budget),
                )
            if current and current_size + unit_size > budget:
                chunks.append(current)
                current = []
                current_size = 0
            current.extend(unit)
            current_size += unit_size
        if current:
            chunks.append(current)

        plans: list[BundlePlan] = []
        for index, chunk in enumerate(chunks, start=1):
            bundle_id = "bundle:%s" % (root_label,)
            if index > 1:
                bundle_id += "#%d" % (index,)
            assets = tuple(sorted(chunk))
            nodes = [self._assets[asset_id] for asset_id in assets]
            plans.append(BundlePlan(
                bundle_id=bundle_id,
                assets=assets,
                size=sum(node.size for node in nodes),
                hash=self._bundle_hash(bundle_id, nodes),
            ))
        return tuple(plans)

    def _build_plan_locked(
        self, roots: tuple, budget: int
    ) -> tuple[
        dict[str, tuple[BundlePlan, ...]],
        dict[str, set[str]],
        set[str],
    ]:
        if not roots:
            return {}, {}, set()

        groups = self._group_members_locked()
        root_sets = {
            root: self._expanded_root_set_locked(root, groups)
            for root in roots
        }
        counts: dict[str, int] = defaultdict(int)
        for asset_set in root_sets.values():
            for asset_id in asset_set:
                counts[asset_id] += 1
        shared = {
            asset_id for asset_id, count in counts.items() if count > 1
        }

        groups_out: dict[str, tuple[BundlePlan, ...]] = {}
        owned: dict[str, set[str]] = {}

        if shared:
            groups_out[SHARED_BUNDLE] = self._pack_assets_locked(
                SHARED_BUNDLE, shared, budget
            )

        for root in roots:
            owner_assets = root_sets[root] - shared
            owned[root] = owner_assets
            plans = self._pack_assets_locked(root, owner_assets, budget)
            if plans:
                groups_out[root] = plans

        return groups_out, owned, shared

    @staticmethod
    def _flatten_groups(
        groups: dict[str, tuple[BundlePlan, ...]]
    ) -> tuple[BundlePlan, ...]:
        return tuple(sorted(
            (plan for plans in groups.values() for plan in plans),
            key=lambda plan: plan.bundle_id,
        ))

    def _restored_groups_locked(
        self, root_list: tuple
    ) -> tuple[dict[str, tuple[BundlePlan, ...]], bool]:
        """Recover root ownership for an incremental repack after restore."""
        if not self._bundles:
            return {}, False

        labels = set(root_list) | set(self._assets)
        if any(
            plan.bundle_id.startswith("bundle:%s" % (SHARED_BUNDLE,))
            for plan in self._bundles
        ):
            labels.add(SHARED_BUNDLE)
        ordered_labels = sorted(labels, key=len, reverse=True)

        def owner(plan: BundlePlan) -> str | None:
            for label in ordered_labels:
                prefix = "bundle:%s" % (label,)
                if plan.bundle_id == prefix:
                    return label
                if plan.bundle_id.startswith(prefix + "#"):
                    suffix = plan.bundle_id[len(prefix) + 1:]
                    if suffix.isdigit() and int(suffix) >= 2:
                        return label
            return None

        groups: dict[str, list[BundlePlan]] = {}
        for plan in self._bundles:
            label = owner(plan)
            if label is None:
                return {}, False
            groups.setdefault(label, []).append(plan)
        return {
            label: tuple(plans) for label, plans in groups.items()
        }, True

    def _publish_locked(
        self,
        groups: dict[str, tuple[BundlePlan, ...]],
        roots: tuple,
        budget: int,
    ) -> tuple[BundlePlan, ...]:
        bundles = self._flatten_groups(groups)
        self._bundles = bundles
        self._manifest = {
            plan.bundle_id: plan.hash for plan in bundles
        }
        self._plan_groups = dict(groups)
        self._last_roots = roots
        self._last_budget = budget
        return bundles

    def plan(self, budget: int, roots=None) -> tuple:
        with self._lock:
            normal_budget = self._validate_budget(budget)
            root_list = self._roots_for_locked(roots)
            groups, _owned, _shared = self._build_plan_locked(
                root_list, normal_budget
            )
            bundles = self._publish_locked(
                groups, root_list, normal_budget
            )
            self._counters["plans"] += 1
            return bundles

    def bundles(self) -> tuple:
        with self._lock:
            return self._bundles

    def manifest(self) -> dict:
        with self._lock:
            return dict(self._manifest)

    def repack(self, changed_assets, budget: int, roots=None) -> tuple:
        with self._lock:
            normal_budget = self._validate_budget(budget)
            root_list = self._roots_for_locked(roots)
            changed = self._normalise_changed_assets(changed_assets)

            if not changed:
                self._counters["repacks"] += 1
                return ()

            old_groups = self._plan_groups
            can_merge = False
            context_roots: tuple = root_list
            if old_groups is not None:
                prior_roots = self._last_roots or ()
                context_roots = tuple(sorted(
                    set(prior_roots) | set(root_list)
                ))
                can_merge = self._last_budget == normal_budget
            else:
                old_groups, complete = self._restored_groups_locked(root_list)
                if complete:
                    restored_roots = {
                        label for label in old_groups
                        if label != SHARED_BUNDLE
                    }
                    context_roots = tuple(sorted(
                        set(root_list) | restored_roots
                    ))
                can_merge = (
                    complete
                    and all(
                        plan.size <= normal_budget
                        for plans in old_groups.values()
                        for plan in plans
                    )
                )

            groups, owned, shared = self._build_plan_locked(
                context_roots, normal_budget
            )

            affected_labels: set[str] = set()
            changed_set = set(changed)
            if changed_set & shared:
                affected_labels.add(SHARED_BUNDLE)
            for root in root_list:
                if root in owned and changed_set & owned[root]:
                    affected_labels.add(root)

            if can_merge:
                merged: dict[str, tuple[BundlePlan, ...]] = dict(old_groups)
                touched: set[str] = set()

                for label in set(old_groups) | set(groups):
                    old_plans = old_groups.get(label, ())
                    new_plans = groups.get(label, ())
                    if label not in affected_labels:
                        if not old_plans and new_plans:
                            merged[label] = new_plans
                            touched.update(
                                plan.bundle_id for plan in new_plans
                            )
                        continue

                    old_by_id = {
                        plan.bundle_id: plan for plan in old_plans
                    }
                    new_by_id = {
                        plan.bundle_id: plan for plan in new_plans
                    }
                    keep: list[BundlePlan] = []
                    for bundle_id, new_plan in new_by_id.items():
                        old_plan = old_by_id.get(bundle_id)
                        if (
                            old_plan is not None
                            and old_plan.assets == new_plan.assets
                            and old_plan.size == new_plan.size
                        ):
                            keep.append(old_plan)
                        else:
                            keep.append(new_plan)
                            touched.add(bundle_id)
                    touched.update(
                        set(old_by_id) - set(new_by_id)
                    )
                    if keep:
                        merged[label] = tuple(sorted(
                            keep, key=lambda plan: plan.bundle_id
                        ))
                    else:
                        merged.pop(label, None)

                self._publish_locked(merged, context_roots, normal_budget)
                self._counters["repacks"] += 1
                return tuple(sorted(touched))

            bundles = self._publish_locked(
                groups, context_roots, normal_budget
            )
            self._counters["repacks"] += 1
            return tuple(plan.bundle_id for plan in bundles)

    def snapshot(self) -> dict:
        with self._lock:
            assets = [
                {
                    "asset_id": node.asset_id,
                    "deps": list(node.deps),
                    "size": node.size,
                    "atomic_group": node.atomic_group,
                }
                for node in (
                    self._assets[asset_id]
                    for asset_id in sorted(self._assets)
                )
            ]
            bundles = [
                {
                    "bundle_id": plan.bundle_id,
                    "assets": list(plan.assets),
                    "size": plan.size,
                    "hash": plan.hash,
                }
                for plan in self._bundles
            ]
            return {
                "version": SNAPSHOT_VERSION,
                "assets": assets,
                "counters": dict(self._counters),
                "bundles": bundles,
            }

    @staticmethod
    def _snapshot_error(detail: object) -> None:
        raise BundleError("BUNDLE_SNAPSHOT_INVALID", detail)

    def restore(self, state: dict) -> None:
        with self._lock:
            if not isinstance(state, dict):
                self._snapshot_error("snapshot must be a mapping")
            expected_keys = {"version", "assets", "counters", "bundles"}
            if set(state) != expected_keys:
                self._snapshot_error("snapshot has invalid keys")
            if (
                not isinstance(state["version"], int)
                or isinstance(state["version"], bool)
                or state["version"] != SNAPSHOT_VERSION
            ):
                self._snapshot_error("unsupported snapshot version")
            if not isinstance(state["assets"], list):
                self._snapshot_error("assets must be a list")
            if not isinstance(state["bundles"], list):
                self._snapshot_error("bundles must be a list")
            if not isinstance(state["counters"], dict):
                self._snapshot_error("counters must be a mapping")

            counters = state["counters"]
            if set(counters) != set(COUNTER_KEYS):
                self._snapshot_error("invalid counter keys")
            new_counters: dict[str, int] = {}
            for key in COUNTER_KEYS:
                value = counters[key]
                if (not isinstance(value, int) or isinstance(value, bool)
                        or value < 0):
                    self._snapshot_error("invalid counter %r" % (key,))
                new_counters[key] = value

            new_assets: dict[str, AssetNode] = {}
            for row in state["assets"]:
                if not isinstance(row, dict):
                    self._snapshot_error("asset row must be a mapping")
                if set(row) != {
                    "asset_id", "deps", "size", "atomic_group"
                }:
                    self._snapshot_error("asset row has invalid keys")
                asset_id = row["asset_id"]
                if not self._valid_id(asset_id) or asset_id in new_assets:
                    self._snapshot_error("invalid or duplicate asset id")
                deps = row["deps"]
                if not isinstance(deps, (list, tuple)):
                    self._snapshot_error("asset deps must be a list")
                if any(not self._valid_id(dep) for dep in deps):
                    self._snapshot_error("invalid asset dependency")
                size = row["size"]
                if (not isinstance(size, int) or isinstance(size, bool)
                        or size <= 0):
                    self._snapshot_error("invalid asset size")
                group = row["atomic_group"]
                if group is not None and not self._valid_id(group):
                    self._snapshot_error("invalid atomic_group")
                new_assets[asset_id] = AssetNode(
                    asset_id,
                    tuple(sorted(set(deps))),
                    size,
                    group,
                )

            if len(new_assets) > self.max_assets:
                raise BundleError(
                    "BUNDLE_CAPACITY_EXCEEDED",
                    "snapshot exceeds asset capacity",
                )

            new_bundles: list[BundlePlan] = []
            seen_bundle_ids: set[str] = set()
            for row in state["bundles"]:
                if not isinstance(row, dict):
                    self._snapshot_error("bundle row must be a mapping")
                if set(row) != {"bundle_id", "assets", "size", "hash"}:
                    self._snapshot_error("bundle row has invalid keys")
                bundle_id = row["bundle_id"]
                if not self._valid_id(bundle_id):
                    self._snapshot_error("invalid bundle id")
                if bundle_id in seen_bundle_ids:
                    self._snapshot_error("duplicate bundle id")
                seen_bundle_ids.add(bundle_id)

                asset_ids = row["assets"]
                if not isinstance(asset_ids, (list, tuple)) or not asset_ids:
                    self._snapshot_error(
                        "bundle assets must be a non-empty list"
                    )
                if any(
                    not self._valid_id(asset_id)
                    or asset_id not in new_assets
                    for asset_id in asset_ids
                ):
                    self._snapshot_error("invalid bundle asset")
                if len(set(asset_ids)) != len(asset_ids):
                    self._snapshot_error("duplicate bundle asset")

                size = row["size"]
                if (not isinstance(size, int) or isinstance(size, bool)
                        or size <= 0):
                    self._snapshot_error("invalid bundle size")
                digest = row["hash"]
                if (
                    not isinstance(digest, str)
                    or len(digest) != 64
                    or any(ch not in "0123456789abcdef" for ch in digest)
                ):
                    self._snapshot_error("invalid bundle hash")
                new_bundles.append(BundlePlan(
                    bundle_id=bundle_id,
                    assets=tuple(sorted(asset_ids)),
                    size=size,
                    hash=digest,
                ))

            new_bundles.sort(key=lambda plan: plan.bundle_id)
            new_bundle_tuple = tuple(new_bundles)
            new_manifest = {
                plan.bundle_id: plan.hash for plan in new_bundle_tuple
            }

            self._assets = new_assets
            self._bundles = new_bundle_tuple
            self._manifest = new_manifest
            self._counters = new_counters
            self._plan_groups = None
            self._last_roots = None
            self._last_budget = None

    def stats(self) -> dict:
        with self._lock:
            return {
                "assets": len(self._assets),
                "edges": sum(
                    len(node.deps) for node in self._assets.values()
                ),
                "plans": self._counters["plans"],
                "repacks": self._counters["repacks"],
                "conflicts": self._counters["conflicts"],
                "rejected": self._counters["rejected"],
            }
