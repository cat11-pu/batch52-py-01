"""NUMA memory policy guard: nodemask/cpuset intersection and the per-node quota ledger."""

from __future__ import annotations

import threading
from collections.abc import Mapping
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


@dataclass(frozen=True)
class _TenantState:
    cpuset: tuple[int, ...]
    policy: NumaPolicy | None
    usage: dict[int, int]


class NumaPolicyGuard:
    """Resolve each tenant's memory policy onto a node set and keep its ledger."""

    def __init__(self, node_ids, *, node_capacity: dict[int, int] | None = None,
                 max_tenants: int = 8) -> None:
        self._lock = threading.RLock()
        self._node_ids = self._normalize_topology(node_ids)
        if (isinstance(max_tenants, bool) or not isinstance(max_tenants, int)
                or max_tenants < 1):
            raise NumaError("NUMA_INVALID_TOPOLOGY", "max_tenants")
        self._max_tenants = max_tenants
        self._capacities = self._normalize_capacities(
            node_capacity, self._node_ids)
        self._online = set(self._node_ids)
        self._tenants: dict[str, _TenantState] = {}
        self._charged_bytes = 0
        self._refused = 0
        self._recalculations = 0

    @staticmethod
    def _normalize_topology(node_ids) -> tuple[int, ...]:
        try:
            values = list(node_ids)
        except TypeError as exc:
            raise NumaError("NUMA_INVALID_TOPOLOGY", "node_ids") from exc
        if not values:
            raise NumaError("NUMA_INVALID_TOPOLOGY", "node_ids")
        seen: set[int] = set()
        for node in values:
            if (isinstance(node, bool) or not isinstance(node, int)
                    or node < 0 or node in seen):
                raise NumaError("NUMA_INVALID_TOPOLOGY", node)
            seen.add(node)
        return tuple(sorted(values))

    @staticmethod
    def _normalize_capacities(node_capacity, node_ids: tuple[int, ...],
                              *, require_all: bool = False) -> dict[int, int]:
        capacities = {node: 1000 for node in node_ids}
        if node_capacity is None:
            return capacities
        if not isinstance(node_capacity, Mapping):
            raise NumaError("NUMA_INVALID_TOPOLOGY", "node_capacity")
        known = set(node_ids)
        for node, capacity in node_capacity.items():
            if (isinstance(node, bool) or not isinstance(node, int)
                    or node not in known):
                raise NumaError("NUMA_INVALID_TOPOLOGY", node)
            if (isinstance(capacity, bool) or not isinstance(capacity, int)
                    or capacity < 0):
                raise NumaError("NUMA_INVALID_TOPOLOGY", capacity)
            capacities[node] = capacity
        if require_all and set(node_capacity) != known:
            raise NumaError("NUMA_INVALID_TOPOLOGY", "node_capacity")
        return capacities

    def _normalize_nodes(self, nodes) -> tuple[int, ...]:
        if nodes is None:
            return ()
        try:
            values = list(nodes)
        except TypeError as exc:
            raise NumaError("NUMA_UNKNOWN_NODE", nodes) from exc
        known = set(self._node_ids)
        result: set[int] = set()
        for node in values:
            if (isinstance(node, bool) or not isinstance(node, int)
                    or node not in known):
                raise NumaError("NUMA_UNKNOWN_NODE", node)
            result.add(node)
        return tuple(sorted(result))

    def _resolve_nodes(self, mode: str, nodemask,
                       cpuset_mems) -> tuple[int, ...]:
        if mode not in MODES:
            raise NumaError("NUMA_UNKNOWN_MODE", mode)
        nodemask_nodes = self._normalize_nodes(nodemask)
        cpuset_nodes = self._normalize_nodes(cpuset_mems)
        if not cpuset_nodes:
            raise NumaError("NUMA_INVALID_CPUSET", cpuset_mems)
        if mode == MPOL_DEFAULT:
            if nodemask_nodes:
                raise NumaError("NUMA_INVALID_NODEMASK", nodemask)
            return cpuset_nodes

        cpuset_set = set(cpuset_nodes)
        intersection = tuple(
            node for node in nodemask_nodes if node in cpuset_set)
        if mode == MPOL_PREFERRED:
            if intersection:
                return intersection
            return cpuset_nodes
        if not intersection:
            raise NumaError("NUMA_EMPTY_INTERSECTION", {
                "nodemask": nodemask_nodes,
                "cpuset_mems": cpuset_nodes,
            })
        return intersection

    def _normalize_weights(self, weights, nodes: tuple[int, ...]
                           ) -> tuple[tuple[int, int], ...]:
        weight_by_node = {node: 1 for node in nodes}
        if weights is not None:
            if not isinstance(weights, Mapping):
                raise NumaError("NUMA_INVALID_WEIGHT", weights)
            known = set(self._node_ids)
            allowed = set(nodes)
            for node, weight in weights.items():
                if (isinstance(node, bool) or not isinstance(node, int)
                        or node not in known):
                    raise NumaError("NUMA_UNKNOWN_NODE", node)
                if node not in allowed:
                    raise NumaError("NUMA_NODE_NOT_ALLOWED", node)
                if (isinstance(weight, bool) or not isinstance(weight, int)
                        or weight < 0):
                    raise NumaError("NUMA_INVALID_WEIGHT", weight)
                weight_by_node[node] = weight
        if sum(weight_by_node.values()) <= 0:
            raise NumaError("NUMA_INVALID_WEIGHT", "zero total weight")
        return tuple((node, weight_by_node[node]) for node in nodes)

    def _quota_for(self, policy: NumaPolicy,
                   online: set[int] | None = None) -> dict[int, int]:
        if online is None:
            online = self._online
        total_weight = sum(weight for _, weight in policy.weights)
        full_quota = {
            node: self._capacities[node] * weight // total_weight
            for node, weight in policy.weights
        }
        eligible = tuple(node for node in policy.nodes if node in online)
        if not eligible:
            return {}
        if len(eligible) == len(policy.nodes):
            return {node: full_quota[node] for node in policy.nodes}

        total_quota = sum(full_quota.values())
        weight_by_node = dict(policy.weights)
        numerators = {
            node: self._capacities[node] * weight_by_node[node]
            for node in eligible
        }
        denominator = sum(numerators.values())
        if denominator == 0:
            numerators = {node: weight_by_node[node] for node in eligible}
            denominator = sum(numerators.values())
        if denominator == 0:
            return {node: 0 for node in eligible}

        quotas: dict[int, int] = {}
        remainders: list[tuple[int, int]] = []
        for node in eligible:
            share, remainder = divmod(total_quota * numerators[node],
                                      denominator)
            quotas[node] = share
            remainders.append((remainder, node))
        leftover = total_quota - sum(quotas.values())
        for _, node in sorted(remainders, key=lambda item: (-item[0], item[1])
                              )[:leftover]:
            quotas[node] += 1
        return quotas

    def node_ids(self) -> tuple[int, ...]:
        with self._lock:
            return self._node_ids

    def online_nodes(self) -> tuple[int, ...]:
        with self._lock:
            return tuple(sorted(self._online))

    def node_capacity(self, node: int) -> int:
        with self._lock:
            try:
                if (isinstance(node, bool) or not isinstance(node, int)
                        or node not in self._capacities):
                    raise NumaError("NUMA_UNKNOWN_NODE", node)
                return self._capacities[node]
            except NumaError:
                self._refused += 1
                raise

    def declare_cpuset(self, tenant: str, mems) -> tuple[int, ...]:
        with self._lock:
            try:
                cpuset_nodes = self._normalize_nodes(mems)
                if not cpuset_nodes:
                    raise NumaError("NUMA_INVALID_CPUSET", mems)
                record = self._tenants.get(tenant)
                if record is None and len(self._tenants) >= self._max_tenants:
                    raise NumaError("NUMA_TENANT_LIMIT", tenant)
                if record is None:
                    self._tenants[tenant] = _TenantState(
                        cpuset_nodes, None, {})
                else:
                    self._tenants[tenant] = _TenantState(
                        cpuset_nodes, record.policy, dict(record.usage))
                return cpuset_nodes
            except NumaError:
                self._refused += 1
                raise

    def cpuset(self, tenant: str) -> tuple[int, ...]:
        with self._lock:
            record = self._tenants.get(tenant)
            if record is None:
                return self._node_ids
            return record.cpuset

    def resolve_nodes(self, mode: str, nodemask,
                      cpuset_mems) -> tuple[int, ...]:
        with self._lock:
            try:
                return self._resolve_nodes(mode, nodemask, cpuset_mems)
            except NumaError:
                self._refused += 1
                raise

    def set_policy(self, tenant: str, mode: str, nodemask, *,
                   weights=None) -> PolicyChange:
        with self._lock:
            try:
                if mode not in MODES:
                    raise NumaError("NUMA_UNKNOWN_MODE", mode)
                if mode != MPOL_INTERLEAVE and weights is not None:
                    raise NumaError("NUMA_WEIGHTS_NOT_ALLOWED", weights)

                record = self._tenants.get(tenant)
                cpuset_nodes = (record.cpuset if record is not None
                                else self._node_ids)
                nodes = self._resolve_nodes(mode, nodemask, cpuset_nodes)
                policy_weights = self._normalize_weights(weights, nodes)

                if record is None and len(self._tenants) >= self._max_tenants:
                    raise NumaError("NUMA_TENANT_LIMIT", tenant)
                previous = record.policy if record is not None else None
                generation = (previous.generation + 1
                              if previous is not None else 1)
                current = NumaPolicy(
                    tenant=tenant,
                    mode=mode,
                    nodes=nodes,
                    weights=policy_weights,
                    generation=generation,
                )
                usage = {node: 0 for node in nodes}
                self._tenants[tenant] = _TenantState(
                    cpuset_nodes, current, usage)
                return PolicyChange(tenant, previous, current)
            except NumaError:
                self._refused += 1
                raise

    def policy(self, tenant: str) -> NumaPolicy | None:
        with self._lock:
            record = self._tenants.get(tenant)
            return None if record is None else record.policy

    def quota(self, tenant: str) -> dict[int, int]:
        with self._lock:
            record = self._tenants.get(tenant)
            if record is None or record.policy is None:
                return {}
            return self._quota_for(record.policy)

    def charge(self, tenant: str, node: int, size: int) -> int:
        with self._lock:
            try:
                if (isinstance(size, bool) or not isinstance(size, int)
                        or size <= 0):
                    raise NumaError("NUMA_INVALID_SIZE", size)
                record = self._tenants.get(tenant)
                if record is None or record.policy is None:
                    raise NumaError("NUMA_NO_POLICY", tenant)
                if (isinstance(node, bool) or not isinstance(node, int)
                        or node not in self._capacities):
                    raise NumaError("NUMA_UNKNOWN_NODE", node)
                if (node not in record.policy.nodes
                        or node not in record.cpuset
                        or node not in self._online):
                    raise NumaError("NUMA_NODE_NOT_ALLOWED", node)

                quotas = self._quota_for(record.policy)
                limit = quotas.get(node, 0)
                used = record.usage.get(node, 0)
                if used + size > limit:
                    raise NumaError("NUMA_QUOTA_EXCEEDED", {
                        "node": node,
                        "requested": size,
                        "used": used,
                        "quota": limit,
                    })
                usage = dict(record.usage)
                usage[node] = used + size
                self._tenants[tenant] = _TenantState(
                    record.cpuset, record.policy, usage)
                self._charged_bytes += size
                return limit - usage[node]
            except NumaError:
                self._refused += 1
                raise

    def usage(self, tenant: str) -> dict[int, int]:
        with self._lock:
            record = self._tenants.get(tenant)
            if record is None or record.policy is None:
                return {}
            return dict(record.usage)

    def node_usage(self, node: int) -> int:
        with self._lock:
            try:
                if (isinstance(node, bool) or not isinstance(node, int)
                        or node not in self._capacities):
                    raise NumaError("NUMA_UNKNOWN_NODE", node)
                return sum(record.usage.get(node, 0)
                           for record in self._tenants.values())
            except NumaError:
                self._refused += 1
                raise

    def set_online(self, nodes) -> tuple[int, ...]:
        with self._lock:
            try:
                new_online = set(self._normalize_nodes(nodes))
                if new_online == self._online:
                    return tuple(sorted(self._online))
                changed = any(
                    self._quota_for(record.policy, self._online)
                    != self._quota_for(record.policy, new_online)
                    for record in self._tenants.values()
                    if record.policy is not None
                )
                self._online = new_online
                if changed:
                    self._recalculations += 1
                return tuple(sorted(self._online))
            except NumaError:
                self._refused += 1
                raise

    @staticmethod
    def _policy_to_state(policy: NumaPolicy | None):
        if policy is None:
            return None
        return {
            "tenant": policy.tenant,
            "mode": policy.mode,
            "nodes": list(policy.nodes),
            "weights": [[node, weight]
                        for node, weight in policy.weights],
            "generation": policy.generation,
        }

    def snapshot(self) -> dict:
        with self._lock:
            tenants = {}
            for tenant, record in self._tenants.items():
                tenants[tenant] = {
                    "cpuset": list(record.cpuset),
                    "policy": self._policy_to_state(record.policy),
                    "usage": dict(sorted(record.usage.items())),
                }
            return {
                "version": SNAPSHOT_VERSION,
                "node_ids": list(self._node_ids),
                "capacities": dict(sorted(self._capacities.items())),
                "online": list(sorted(self._online)),
                "tenants": tenants,
                "stats": self.stats(),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                if not isinstance(state, Mapping):
                    raise ValueError("snapshot")
                required = {
                    "version", "node_ids", "capacities",
                    "online", "tenants", "stats",
                }
                if not required.issubset(state):
                    raise ValueError("snapshot")
                if (isinstance(state["version"], bool)
                        or state["version"] != SNAPSHOT_VERSION):
                    raise ValueError("version")

                node_ids = self._normalize_topology(state["node_ids"])
                if not isinstance(state["capacities"], Mapping):
                    raise ValueError("capacities")
                capacities = self._normalize_capacities(
                    state["capacities"], node_ids, require_all=True)
                online = set(self._normalize_nodes_for(
                    state["online"], node_ids))

                raw_tenants = state["tenants"]
                if not isinstance(raw_tenants, Mapping):
                    raise ValueError("tenants")
                if len(raw_tenants) > self._max_tenants:
                    raise ValueError("tenants")

                tenants: dict[str, _TenantState] = {}
                for tenant, raw_record in raw_tenants.items():
                    if not isinstance(raw_record, Mapping):
                        raise ValueError("tenant")
                    if not {"cpuset", "policy", "usage"}.issubset(raw_record):
                        raise ValueError("tenant")
                    cpuset = self._normalize_nodes_for(
                        raw_record["cpuset"], node_ids)
                    if not cpuset:
                        raise ValueError("cpuset")

                    raw_policy = raw_record["policy"]
                    if raw_policy is None:
                        policy = None
                    else:
                        if not isinstance(raw_policy, Mapping):
                            raise ValueError("policy")
                        if not {"tenant", "mode", "nodes", "weights",
                                "generation"}.issubset(raw_policy):
                            raise ValueError("policy")
                        if raw_policy["tenant"] != tenant:
                            raise ValueError("policy tenant")
                        mode = raw_policy["mode"]
                        if mode not in MODES:
                            raise ValueError("policy mode")
                        policy_nodes = self._normalize_nodes_for(
                            raw_policy["nodes"], node_ids)
                        if not policy_nodes:
                            raise ValueError("policy nodes")
                        generation = raw_policy["generation"]
                        if (isinstance(generation, bool)
                                or not isinstance(generation, int)
                                or generation < 1):
                            raise ValueError("generation")
                        raw_weights = raw_policy["weights"]
                        if not isinstance(raw_weights, (list, tuple)):
                            raise ValueError("weights")
                        weight_by_node: dict[int, int] = {}
                        for pair in raw_weights:
                            if (not isinstance(pair, (list, tuple))
                                    or len(pair) != 2):
                                raise ValueError("weights")
                            node, weight = pair
                            if (isinstance(node, bool)
                                    or not isinstance(node, int)
                                    or node not in policy_nodes
                                    or node in weight_by_node):
                                raise ValueError("weights")
                            if (isinstance(weight, bool)
                                    or not isinstance(weight, int)
                                    or weight < 0):
                                raise ValueError("weights")
                            weight_by_node[node] = weight
                        if set(weight_by_node) != set(policy_nodes):
                            raise ValueError("weights")
                        if sum(weight_by_node.values()) <= 0:
                            raise ValueError("weights")
                        policy = NumaPolicy(
                            tenant=tenant,
                            mode=mode,
                            nodes=policy_nodes,
                            weights=tuple(
                                (node, weight_by_node[node])
                                for node in policy_nodes),
                            generation=generation,
                        )

                    raw_usage = raw_record["usage"]
                    if not isinstance(raw_usage, Mapping):
                        raise ValueError("usage")
                    usage: dict[int, int] = {}
                    allowed_usage_nodes = (
                        set(policy.nodes) if policy is not None else set())
                    for node, amount in raw_usage.items():
                        if (isinstance(node, bool)
                                or not isinstance(node, int)
                                or node not in allowed_usage_nodes):
                            raise ValueError("usage")
                        if (isinstance(amount, bool)
                                or not isinstance(amount, int)
                                or amount < 0):
                            raise ValueError("usage")
                        usage[node] = amount
                    tenants[tenant] = _TenantState(cpuset, policy, usage)

                raw_stats = state["stats"]
                if not isinstance(raw_stats, Mapping):
                    raise ValueError("stats")
                stat_keys = {
                    "tenants", "policies", "nodes_online",
                    "charged_bytes", "refused",
                }
                if not stat_keys.issubset(raw_stats):
                    raise ValueError("stats")
                for key in ("tenants", "policies", "nodes_online",
                            "charged_bytes", "refused"):
                    value = raw_stats[key]
                    if (isinstance(value, bool)
                            or not isinstance(value, int) or value < 0):
                        raise ValueError("stats")
                if raw_stats["tenants"] != len(tenants):
                    raise ValueError("stats tenants")
                if raw_stats["policies"] != sum(
                        record.policy is not None
                        for record in tenants.values()):
                    raise ValueError("stats policies")
                if raw_stats["nodes_online"] != len(online):
                    raise ValueError("stats online")
                recalculations = raw_stats.get("recalculations", 0)
                if (isinstance(recalculations, bool)
                        or not isinstance(recalculations, int)
                        or recalculations < 0):
                    raise ValueError("stats recalculations")
            except (NumaError, TypeError, ValueError, KeyError) as exc:
                raise NumaError("NUMA_SNAPSHOT_INVALID", str(exc)) from exc

            self._node_ids = node_ids
            self._capacities = capacities
            self._online = online
            self._tenants = tenants
            self._charged_bytes = raw_stats["charged_bytes"]
            self._refused = raw_stats["refused"]
            self._recalculations = recalculations

    @staticmethod
    def _normalize_nodes_for(nodes, node_ids: tuple[int, ...]
                             ) -> tuple[int, ...]:
        if nodes is None:
            return ()
        try:
            values = list(nodes)
        except TypeError as exc:
            raise ValueError("nodes") from exc
        known = set(node_ids)
        result: set[int] = set()
        for node in values:
            if (isinstance(node, bool) or not isinstance(node, int)
                    or node not in known or node in result):
                raise ValueError("nodes")
            result.add(node)
        return tuple(sorted(result))

    def stats(self) -> dict:
        with self._lock:
            result = {
                "tenants": len(self._tenants),
                "policies": sum(
                    record.policy is not None
                    for record in self._tenants.values()),
                "nodes_online": len(self._online),
                "charged_bytes": self._charged_bytes,
                "refused": self._refused,
            }
            if self._recalculations:
                result["recalculations"] = self._recalculations
            return result
