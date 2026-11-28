import copy
import threading

import pytest

import rdma_cgroup_guard as rcg


def guard(**kwargs):
    return rcg.RdmaCgroupGuard(**kwargs)


def registered(**kwargs):
    item = guard(**kwargs)
    item.register_device("mlx5_0", hca_handle_limit=4, hca_object_limit=8)
    return item


def test_register_device_returns_quota_and_lists_devices():
    g = guard()
    quota = g.register_device("mlx5_1", hca_handle_limit=8, hca_object_limit=16)
    assert (quota.device, quota.hca_handle_limit, quota.hca_object_limit) == (
        "mlx5_1", 8, 16)
    g.register_device("mlx5_0", hca_handle_limit=4, hca_object_limit=8)
    assert g.devices() == ("mlx5_0", "mlx5_1")
    assert g.limits("mlx5_0").hca_object_limit == 8
    assert g.stats() == {"acquired_handles": 0, "released_handles": 0,
                         "acquired_objects": 0, "released_objects": 0,
                         "rejections": 0, "devices": 2}


def test_duplicate_device_is_rejected():
    g = registered()
    with pytest.raises(rcg.RdmaError) as exc:
        g.register_device("mlx5_0", hca_handle_limit=1, hca_object_limit=1)
    assert exc.value.code == "RDMA_DEVICE_EXISTS"
    assert g.limits("mlx5_0").hca_handle_limit == 4


def test_invalid_device_name_and_limits_are_rejected():
    g = guard()
    with pytest.raises(rcg.RdmaError) as exc:
        g.register_device("", hca_handle_limit=1, hca_object_limit=1)
    assert exc.value.code == "RDMA_INVALID_REQUEST"
    for handle_limit, object_limit in [(0, 1), (1, 0), (-1, 2)]:
        with pytest.raises(rcg.RdmaError) as exc:
            g.register_device("mlx5_0", hca_handle_limit=handle_limit,
                              hca_object_limit=object_limit)
        assert exc.value.code == "RDMA_CONFIG_INVALID"
    assert g.devices() == ()


def test_unknown_device_operations_are_rejected():
    g = guard()
    for call in [lambda: g.acquire_handle("nope"),
                 lambda: g.release_handle("nope"),
                 lambda: g.acquire_object("nope"),
                 lambda: g.limits("nope"),
                 lambda: g.remove_device("nope")]:
        with pytest.raises(rcg.RdmaError) as exc:
            call()
        assert exc.value.code == "RDMA_DEVICE_UNKNOWN"


def test_handle_limit_is_a_hard_cap():
    g = registered()
    g.acquire_handle("mlx5_0", count=2)
    assert g.usage("mlx5_0").hca_handle == 2
    g.acquire_handle("mlx5_0", count=2)
    assert g.usage("mlx5_0").hca_handle == 4
    with pytest.raises(rcg.RdmaError) as exc:
        g.acquire_handle("mlx5_0")
    assert exc.value.code == "RDMA_QUOTA_EXCEEDED"
    assert g.usage("mlx5_0").hca_handle == 4
    assert g.stats()["rejections"] == 1


def test_release_handle_checks_underflow_and_count():
    g = registered()
    g.acquire_handle("mlx5_0", count=2)
    assert g.release_handle("mlx5_0", count=2).hca_handle == 0
    with pytest.raises(rcg.RdmaError) as exc:
        g.release_handle("mlx5_0", count=1)
    assert exc.value.code == "RDMA_RELEASE_UNDERFLOW"
    assert g.usage("mlx5_0").hca_handle == 0
    g.acquire_handle("mlx5_0", count=1)
    with pytest.raises(rcg.RdmaError) as exc:
        g.release_handle("mlx5_0", count=0)
    assert exc.value.code == "RDMA_INVALID_REQUEST"
    assert g.usage("mlx5_0").hca_handle == 1


def test_object_tokens_are_unique_and_counted_separately():
    g = registered()
    first = g.acquire_object("mlx5_0")
    second = g.acquire_object("mlx5_0")
    assert first.device == "mlx5_0"
    assert first.token != second.token
    assert g.usage("mlx5_0").hca_object == 2
    assert g.usage("mlx5_0").hca_handle == 0
    assert g.active_objects() == tuple(sorted((first.token, second.token)))


def test_release_object_requires_a_live_token():
    g = registered()
    token = g.acquire_object("mlx5_0")
    released = g.release_object(token.token)
    assert released.hca_object == 0
    with pytest.raises(rcg.RdmaError) as exc:
        g.release_object(token.token)
    assert exc.value.code == "RDMA_OBJECT_UNKNOWN"
    with pytest.raises(rcg.RdmaError) as exc:
        g.release_object("obj-404")
    assert exc.value.code == "RDMA_OBJECT_UNKNOWN"
    assert g.active_objects() == ()


def test_usage_total_sums_across_devices():
    g = guard()
    g.register_device("mlx5_0", hca_handle_limit=4, hca_object_limit=8)
    g.register_device("mlx5_1", hca_handle_limit=4, hca_object_limit=8)
    g.acquire_handle("mlx5_0", count=2)
    g.acquire_handle("mlx5_1", count=1)
    g.acquire_object("mlx5_1")
    assert g.usage_total() == {"hca_handle": 3, "hca_object": 1}
    assert g.usage("mlx5_0") == rcg.Usage("mlx5_0", 2, 0)
    assert g.usage("mlx5_1") == rcg.Usage("mlx5_1", 1, 1)


def test_active_objects_is_sorted_and_global():
    g = guard()
    g.register_device("mlx5_0", hca_handle_limit=4, hca_object_limit=8)
    g.register_device("mlx5_1", hca_handle_limit=4, hca_object_limit=8)
    g.acquire_object("mlx5_1")
    g.acquire_object("mlx5_0")
    tokens = g.active_objects()
    assert len(tokens) == 2
    assert tokens == tuple(sorted(tokens))
    assert g.stats()["acquired_objects"] == 2


def test_state_file_restores_usage_after_restart(tmp_path):
    path = tmp_path / "rdma.json"
    g = registered(state_path=str(path))
    g.acquire_handle("mlx5_0", count=1)
    token = g.acquire_object("mlx5_0")
    clone = guard(state_path=str(path))
    assert clone.usage("mlx5_0") == rcg.Usage("mlx5_0", 1, 1)
    assert clone.active_objects() == (token.token,)
    clone.release_object(token.token)
    assert clone.usage("mlx5_0").hca_object == 0
    assert clone.stats()["acquired_objects"] == 1


def test_snapshot_is_detached_and_restore_roundtrips():
    g = registered()
    g.acquire_handle("mlx5_0", count=2)
    token = g.acquire_object("mlx5_0")
    state = g.snapshot()
    assert set(state) == {"version", "devices", "handles", "objects",
                          "tokens", "stats"}
    saved = copy.deepcopy(state)
    state["handles"].clear()
    state["stats"]["acquired_handles"] = 99
    assert g.stats()["acquired_handles"] == 1
    clone = guard()
    clone.restore(saved)
    assert clone.usage("mlx5_0") == rcg.Usage("mlx5_0", 2, 1)
    assert clone.active_objects() == (token.token,)
    assert clone.stats()["acquired_handles"] == 1
    assert clone.release_object(token.token).hca_object == 0


def test_restore_rejects_malformed_state_without_touching_live_data():
    g = registered()
    g.acquire_handle("mlx5_0", count=1)
    bad_states = [
        None,
        {},
        {"version": 1},
        {"version": 1, "devices": [], "handles": {}, "objects": {},
         "tokens": {}, "stats": {}},
        {"version": 1, "devices": {}, "handles": [], "objects": [],
         "tokens": [], "stats": {}},
    ]
    for bad in bad_states:
        with pytest.raises(rcg.RdmaError) as exc:
            g.restore(bad)
        assert exc.value.code == "RDMA_SNAPSHOT_INVALID"
    assert g.usage("mlx5_0").hca_handle == 1


def test_concurrent_handle_requests_cannot_exceed_the_limit():
    g = guard()
    g.register_device("mlx5_0", hca_handle_limit=5, hca_object_limit=8)
    successes = []
    rejections = []
    barrier = threading.Barrier(20)

    def worker():
        try:
            barrier.wait(timeout=5)
            g.acquire_handle("mlx5_0")
            successes.append(1)
        except Exception as exc:  # pragma: no cover - reported via rejections
            rejections.append(getattr(exc, "code", repr(exc)))

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert len(successes) == 5
    assert rejections == ["RDMA_QUOTA_EXCEEDED"] * 15
    assert g.usage("mlx5_0").hca_handle == 5


def test_stats_track_each_operation_exactly():
    g = guard()
    g.register_device("mlx5_0", hca_handle_limit=1, hca_object_limit=1)
    g.acquire_handle("mlx5_0")
    with pytest.raises(rcg.RdmaError):
        g.acquire_handle("mlx5_0")
    g.release_handle("mlx5_0")
    token = g.acquire_object("mlx5_0")
    g.release_object(token.token)
    with pytest.raises(rcg.RdmaError):
        g.release_object(token.token)
    assert g.stats() == {"acquired_handles": 1, "released_handles": 1,
                         "acquired_objects": 1, "released_objects": 1,
                         "rejections": 2, "devices": 1}
