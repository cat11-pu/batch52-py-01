import threading

import pytest

import asset_bundle_packer as bs


def packer(**kwargs):
    return bs.AssetBundlePacker(**kwargs)


def test_add_asset_defaults_and_counters():
    pack = packer()
    node = pack.add_asset("hero", deps=["weapon", "weapon", "skin"])
    assert (node.asset_id, node.size, node.atomic_group) == ("hero", 1, None)
    assert node.deps == ("skin", "weapon")
    pack.add_asset("weapon", deps=("skin",), size=4)
    assert pack.assets() == ("hero", "weapon")
    assert pack.deps_of("weapon") == ("skin",)
    assert pack.dependents("skin") == ("hero", "weapon")
    assert pack.stats() == {"assets": 2, "edges": 3, "plans": 0, "repacks": 0,
                            "conflicts": 0, "rejected": 0}


def test_duplicate_asset_requires_identical_content():
    pack = packer()
    first = pack.add_asset("mat", deps=("shader",), size=2)
    again = pack.add_asset("mat", deps=("shader",), size=2)
    assert again == first
    with pytest.raises(bs.BundleError) as exc:
        pack.add_asset("mat", deps=("shader",), size=3)
    assert exc.value.code == "BUNDLE_ASSET_CONFLICT"
    assert pack.asset("mat").size == 2
    assert pack.stats()["conflicts"] == 1


def test_closure_reports_missing_dependency():
    pack = packer()
    pack.add_asset("hero", deps=("missing",))
    with pytest.raises(bs.BundleError) as exc:
        pack.closure(["hero"])
    assert exc.value.code == "BUNDLE_UNKNOWN_DEPENDENCY"
    assert "missing" in str(exc.value.detail)
    assert pack.stats()["assets"] == 1


def test_capacity_limit_blocks_new_assets():
    pack = packer(max_assets=2)
    pack.add_asset("a")
    pack.add_asset("b")
    with pytest.raises(bs.BundleError) as exc:
        pack.add_asset("c")
    assert exc.value.code == "BUNDLE_CAPACITY_EXCEEDED"
    assert pack.assets() == ("a", "b")
    assert pack.stats()["rejected"] == 1


def test_invalid_arguments_are_refused():
    pack = packer()
    cases = [
        ("", (), 1, None),
        ("ok", (5,), 1, None),
        ("ok", (), 0, None),
        ("ok", (), -2, None),
        ("ok", (), 1, ""),
    ]
    for asset_id, deps, size, group in cases:
        with pytest.raises(bs.BundleError) as exc:
            pack.add_asset(asset_id, deps, size, atomic_group=group)
        assert exc.value.code == "BUNDLE_INVALID_REQUEST"
    with pytest.raises(bs.BundleError) as exc:
        pack.closure([])
    assert exc.value.code == "BUNDLE_INVALID_REQUEST"
    with pytest.raises(bs.BundleError) as exc:
        pack.plan(0)
    assert exc.value.code == "BUNDLE_INVALID_REQUEST"
    assert pack.assets() == ()
    assert pack.stats()["rejected"] == 7


def test_closure_walks_transitive_dependencies():
    pack = packer()
    pack.add_asset("a", deps=("b", "c"), size=1)
    pack.add_asset("b", deps=("d",), size=1)
    pack.add_asset("c", size=1)
    pack.add_asset("d", size=1)
    assert pack.closure(["a"]) == ("a", "b", "c", "d")
    assert pack.closure(["c"]) == ("c",)


def test_closure_unions_multiple_roots():
    pack = packer()
    pack.add_asset("r1", deps=("x",), size=1)
    pack.add_asset("r2", deps=("y", "x"), size=1)
    pack.add_asset("x", size=1)
    pack.add_asset("y", size=1)
    assert pack.closure(["r2", "r1", "r1"]) == ("r1", "r2", "x", "y")


def test_cycle_reports_full_path():
    pack = packer()
    pack.add_asset("a", deps=("b",))
    pack.add_asset("b", deps=("c",))
    pack.add_asset("c", deps=("a",))
    with pytest.raises(bs.BundleError) as exc:
        pack.closure(["a"])
    assert exc.value.code == "BUNDLE_CYCLE"
    assert tuple(exc.value.detail) == ("a", "b", "c", "a")


def test_self_dependency_is_a_cycle():
    pack = packer()
    pack.add_asset("loop", deps=("loop",))
    with pytest.raises(bs.BundleError) as exc:
        pack.closure(["loop"])
    assert exc.value.code == "BUNDLE_CYCLE"
    assert tuple(exc.value.detail) == ("loop", "loop")


def test_plan_splits_a_root_closure_by_budget():
    pack = packer()
    pack.add_asset("root", deps=("a", "b", "c"), size=1)
    pack.add_asset("a", size=2)
    pack.add_asset("b", size=3)
    pack.add_asset("c", size=4)
    plans = pack.plan(6, roots=["root"])
    assert [plan.bundle_id for plan in plans] == ["bundle:root", "bundle:root#2"]
    assert [plan.assets for plan in plans] == [("a", "b"), ("c", "root")]
    assert [plan.size for plan in plans] == [5, 5]
    assert len({plan.hash for plan in plans}) == 2
    assert pack.manifest() == {plan.bundle_id: plan.hash for plan in plans}
    assert pack.bundles() == tuple(plans)
    assert pack.stats()["plans"] == 1


def test_plan_is_deterministic_across_calls():
    pack = packer()
    pack.add_asset("root", deps=("z", "y"), size=1)
    pack.add_asset("y", size=2)
    pack.add_asset("z", size=2)
    first = pack.plan(10, roots=["root"])
    second = pack.plan(10, roots=["root"])
    assert first == second
    assert [plan.assets for plan in first] == [("root", "y", "z")]
    assert len(first[0].hash) == 64
    assert first[0].hash == second[0].hash
    assert pack.manifest() == {first[0].bundle_id: first[0].hash}


def test_budget_violation_when_single_asset_is_too_large():
    pack = packer()
    pack.add_asset("root", deps=("huge",), size=1)
    pack.add_asset("huge", size=9)
    with pytest.raises(bs.BundleError) as exc:
        pack.plan(5, roots=["root"])
    assert exc.value.code == "BUNDLE_BUDGET_EXCEEDED"
    assert pack.manifest() == {}
    assert pack.bundles() == ()


def test_repack_only_rehashes_affected_bundles():
    pack = packer()
    pack.add_asset("alpha", deps=("mesh-a",), size=1)
    pack.add_asset("beta", deps=("mesh-b",), size=1)
    pack.add_asset("mesh-a", size=2)
    pack.add_asset("mesh-b", size=2)
    roots = ["alpha", "beta"]
    pack.plan(10, roots=roots)
    before = pack.manifest()
    assert set(before) == {"bundle:alpha", "bundle:beta"}
    assert pack.repack([], 10, roots=roots) == ()
    assert pack.manifest() == before
    pack.update_size("mesh-a", 5)
    touched = pack.repack(["mesh-a"], 10, roots=roots)
    assert touched == ("bundle:alpha",)
    after = pack.manifest()
    assert after["bundle:beta"] == before["bundle:beta"]
    assert after["bundle:alpha"] != before["bundle:alpha"]
    assert pack.stats()["repacks"] == 2


def test_snapshot_restore_roundtrip_and_malformed_state():
    pack = packer()
    pack.add_asset("root", deps=("a",), size=1)
    pack.add_asset("a", size=2, atomic_group="mat")
    pack.plan(10, roots=["root"])
    state = pack.snapshot()
    assert set(state) == {"version", "assets", "counters", "bundles"}
    assert state["version"] == bs.SNAPSHOT_VERSION
    assert sorted(row["asset_id"] for row in state["assets"]) == ["a", "root"]
    assert [row["bundle_id"] for row in state["bundles"]] == ["bundle:root"]

    clone = packer()
    clone.restore(state)
    assert clone.asset("a") == pack.asset("a")
    assert clone.closure(["root"]) == ("a", "root")
    assert clone.bundles() == pack.bundles()
    assert clone.manifest() == pack.manifest()

    bad_states = [
        None,
        {},
        dict(state, version=2),
        dict(state, assets={}),
        dict(state, counters={}),
        dict(state, bundles="none"),
        dict(state, assets=[{"asset_id": "", "deps": [], "size": 1,
                             "atomic_group": None}]),
    ]
    for bad in bad_states:
        with pytest.raises(bs.BundleError) as exc:
            pack.restore(bad)
        assert exc.value.code == "BUNDLE_SNAPSHOT_INVALID"
    assert pack.asset("a").size == 2
    assert pack.manifest() != {}


def test_concurrent_registration_keeps_graph_consistent():
    pack = packer(max_assets=200)
    errors = []
    barrier = threading.Barrier(8)

    def worker(base):
        try:
            barrier.wait(timeout=5)
            for index in range(5):
                pack.add_asset("a%d-%d" % (base, index), deps=("shared",), size=1)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(base,)) for base in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    expected = tuple(sorted("a%d-%d" % (base, index)
                            for base in range(8) for index in range(5)))
    assert errors == []
    assert pack.assets() == expected
    assert pack.dependents("shared") == expected
    assert pack.stats()["assets"] == 40
    assert pack.stats()["edges"] == 40
