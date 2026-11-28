import pytest

import numa_policy_guard as npg


def guard(node_ids=(0, 1, 2), **kwargs):
    return npg.NumaPolicyGuard(node_ids, **kwargs)


def test_topology_validation_and_node_listing():
    g = guard((3, 1, 2))
    assert g.node_ids() == (1, 2, 3)
    assert g.online_nodes() == (1, 2, 3)
    assert g.node_capacity(1) == 1000
    with pytest.raises(npg.NumaError) as capacity:
        g.node_capacity(9)
    assert capacity.value.code == "NUMA_UNKNOWN_NODE"
    for bad in ([], [1, 1], [-1]):
        with pytest.raises(npg.NumaError) as err:
            npg.NumaPolicyGuard(bad)
        assert err.value.code == "NUMA_INVALID_TOPOLOGY"
    with pytest.raises(npg.NumaError) as unknown_capacity:
        npg.NumaPolicyGuard([0, 1], node_capacity={5: 10})
    assert unknown_capacity.value.code == "NUMA_INVALID_TOPOLOGY"


def test_resolve_nodes_intersects_nodemask_with_cpuset():
    g = guard((0, 1, 2, 3))
    assert g.resolve_nodes(npg.MPOL_BIND, [0, 1, 2], [1, 2, 3]) == (1, 2)
    assert g.resolve_nodes(npg.MPOL_BIND, [3, 1], [1, 2, 3]) == (1, 3)
    assert g.resolve_nodes(npg.MPOL_DEFAULT, [], [2, 0]) == (0, 2)
    assert g.resolve_nodes(npg.MPOL_INTERLEAVE, [0, 2], [2, 3]) == (2,)


def test_resolve_nodes_rejects_unknown_mode_or_nodes():
    g = guard((0, 1))
    with pytest.raises(npg.NumaError) as mode:
        g.resolve_nodes("MPOL_WEIRD", [], [0])
    assert mode.value.code == "NUMA_UNKNOWN_MODE"
    with pytest.raises(npg.NumaError) as node:
        g.resolve_nodes(npg.MPOL_BIND, [0, 9], [0])
    assert node.value.code == "NUMA_UNKNOWN_NODE"
    with pytest.raises(npg.NumaError) as nodemask:
        g.resolve_nodes(npg.MPOL_DEFAULT, [0], [0])
    assert nodemask.value.code == "NUMA_INVALID_NODEMASK"


def test_set_policy_records_generation_and_previous():
    g = guard()
    change = g.set_policy("t1", npg.MPOL_BIND, [1, 0])
    assert change.tenant == "t1"
    assert change.previous is None
    assert change.current == npg.NumaPolicy(
        tenant="t1", mode="MPOL_BIND", nodes=(0, 1),
        weights=((0, 1), (1, 1)), generation=1)
    assert g.policy("t1") == change.current
    second = g.set_policy("t1", npg.MPOL_BIND, [2])
    assert second.previous == change.current
    assert second.current.nodes == (2,)
    assert second.current.generation == 2


def test_set_policy_rejects_unknown_mode_and_stray_weights():
    g = guard()
    with pytest.raises(npg.NumaError) as mode:
        g.set_policy("t1", "MPOL_WEIRD", [0])
    assert mode.value.code == "NUMA_UNKNOWN_MODE"
    with pytest.raises(npg.NumaError) as weights:
        g.set_policy("t1", npg.MPOL_BIND, [0], weights={0: 2})
    assert weights.value.code == "NUMA_WEIGHTS_NOT_ALLOWED"
    assert g.policy("t1") is None


def test_interleave_defaults_to_equal_weights_and_validates():
    g = guard()
    change = g.set_policy("t1", npg.MPOL_INTERLEAVE, [0, 1, 2])
    assert change.current.weights == ((0, 1), (1, 1), (2, 1))
    with pytest.raises(npg.NumaError) as negative:
        g.set_policy("t2", npg.MPOL_INTERLEAVE, [0], weights={0: -1})
    assert negative.value.code == "NUMA_INVALID_WEIGHT"
    with pytest.raises(npg.NumaError) as unknown:
        g.set_policy("t2", npg.MPOL_INTERLEAVE, [0], weights={9: 1})
    assert unknown.value.code == "NUMA_UNKNOWN_NODE"
    with pytest.raises(npg.NumaError) as outside:
        g.set_policy("t2", npg.MPOL_INTERLEAVE, [0], weights={1: 2})
    assert outside.value.code == "NUMA_NODE_NOT_ALLOWED"
    assert g.policy("t2") is None


def test_charge_enforces_per_node_quota():
    g = guard()
    g.set_policy("t1", npg.MPOL_BIND, [0])
    assert g.charge("t1", 0, 600) == 400
    assert g.charge("t1", 0, 400) == 0
    with pytest.raises(npg.NumaError) as over:
        g.charge("t1", 0, 1)
    assert over.value.code == "NUMA_QUOTA_EXCEEDED"
    assert g.usage("t1") == {0: 1000}


def test_charge_rejects_bad_requests():
    g = guard()
    g.set_policy("t1", npg.MPOL_BIND, [0, 1])
    with pytest.raises(npg.NumaError) as size:
        g.charge("t1", 0, 0)
    assert size.value.code == "NUMA_INVALID_SIZE"
    with pytest.raises(npg.NumaError) as node:
        g.charge("t1", 2, 10)
    assert node.value.code == "NUMA_NODE_NOT_ALLOWED"
    with pytest.raises(npg.NumaError) as no_policy:
        g.charge("t2", 0, 10)
    assert no_policy.value.code == "NUMA_NO_POLICY"
    assert g.usage("t1") == {0: 0, 1: 0}


def test_policy_switch_rebuilds_ledger_and_bumps_generation():
    g = guard()
    g.set_policy("t1", npg.MPOL_BIND, [0, 1])
    g.charge("t1", 0, 100)
    switch = g.set_policy("t1", npg.MPOL_BIND, [2])
    assert switch.current.nodes == (2,)
    assert switch.current.generation == 2
    assert g.usage("t1") == {2: 0}
    with pytest.raises(npg.NumaError) as stale:
        g.charge("t1", 0, 10)
    assert stale.value.code == "NUMA_NODE_NOT_ALLOWED"
    assert g.charge("t1", 2, 300) == 700


def test_quota_ledger_splits_evenly_and_reports_shares():
    g = guard()
    g.set_policy("t1", npg.MPOL_INTERLEAVE, [0, 1, 2])
    assert g.quota("t1") == {0: 333, 1: 333, 2: 333}
    assert g.charge("t1", 1, 200) == 133
    assert g.usage("t1") == {0: 0, 1: 200, 2: 0}
    assert g.node_usage(1) == 200
    assert g.node_usage(0) == 0
    with pytest.raises(npg.NumaError) as unknown:
        g.node_usage(7)
    assert unknown.value.code == "NUMA_UNKNOWN_NODE"


def test_tenant_isolation_and_tenant_cap():
    g = guard((0, 1), max_tenants=2)
    g.set_policy("t1", npg.MPOL_BIND, [0])
    g.set_policy("t2", npg.MPOL_BIND, [0])
    g.charge("t1", 0, 100)
    assert g.usage("t2") == {0: 0}
    assert g.node_usage(0) == 100
    with pytest.raises(npg.NumaError) as limit:
        g.set_policy("t3", npg.MPOL_BIND, [0])
    assert limit.value.code == "NUMA_TENANT_LIMIT"


def test_cpuset_declaration_narrows_resolution():
    g = guard()
    assert g.cpuset("t1") == (0, 1, 2)
    assert g.declare_cpuset("t1", [2, 0]) == (0, 2)
    assert g.cpuset("t1") == (0, 2)
    change = g.set_policy("t1", npg.MPOL_BIND, [0, 1, 2])
    assert change.current.nodes == (0, 2)
    with pytest.raises(npg.NumaError) as empty:
        g.declare_cpuset("t2", [])
    assert empty.value.code == "NUMA_INVALID_CPUSET"
    with pytest.raises(npg.NumaError) as unknown:
        g.declare_cpuset("t2", [7])
    assert unknown.value.code == "NUMA_UNKNOWN_NODE"


def test_stats_shape_and_counters():
    g = guard((0, 1))
    assert g.stats() == {"tenants": 0, "policies": 0, "nodes_online": 2,
                         "charged_bytes": 0, "refused": 0}
    g.set_policy("t1", npg.MPOL_BIND, [0])
    g.charge("t1", 0, 250)
    assert g.stats() == {"tenants": 1, "policies": 1, "nodes_online": 2,
                         "charged_bytes": 250, "refused": 0}


def test_snapshot_restore_roundtrip():
    g = guard()
    g.declare_cpuset("t1", [0, 1])
    g.set_policy("t1", npg.MPOL_INTERLEAVE, [0, 1])
    g.charge("t1", 0, 100)
    saved = g.snapshot()
    assert saved["version"] == 1
    clone = guard()
    clone.restore(saved)
    assert clone.online_nodes() == g.online_nodes()
    assert clone.cpuset("t1") == (0, 1)
    assert clone.policy("t1") == g.policy("t1")
    assert clone.usage("t1") == g.usage("t1")
    assert clone.stats() == g.stats()
    assert clone.charge("t1", 1, 50) == 450
    saved["tenants"].clear()
    assert clone.policy("t1") is not None


def test_restore_rejects_malformed_state():
    g = guard((0, 1))
    g.set_policy("t1", npg.MPOL_BIND, [0])
    for bad in ({"version": 2}, {"version": 1, "node_ids": [0, 1], "tenant": "x"}):
        with pytest.raises(npg.NumaError) as err:
            g.restore(bad)
        assert err.value.code == "NUMA_SNAPSHOT_INVALID"
    assert g.policy("t1").nodes == (0,)
    assert g.restore(g.snapshot()) is None
    assert g.policy("t1").nodes == (0,)
