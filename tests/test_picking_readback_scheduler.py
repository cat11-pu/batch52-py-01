import threading

import pytest

import picking_readback_scheduler as ps


def scheduler(**kwargs):
    return ps.PickingReadbackScheduler(**kwargs)


def test_request_assigns_monotonic_token_ids():
    sched = scheduler()
    first = sched.request(100, 100)
    second = sched.request(110, 140, ps.HOVER)
    third = sched.request(90, 120, ps.CLICK, camera_version=3)
    assert (first.token_id, second.token_id, third.token_id) == (1, 2, 3)
    assert (first.kind, second.kind, third.kind) == ("click", "hover", "click")
    assert first.camera_version == 0
    assert third.camera_version == 3
    assert [token.token_id for token in sched.pending()] == [1, 2, 3]
    assert sched.pool_used() == 0
    assert sched.stats()["requested"] == 3
    assert sched.stats()["dispatched"] == 0


def test_flush_on_empty_queue_returns_none():
    sched = scheduler(pool_size=2)
    assert sched.flush_frame() is None
    assert sched.pending() == ()
    assert sched.pool_used() == 0
    assert sched.stats()["frames"] == 0
    assert sched.stats()["dispatched"] == 0


def test_clicks_are_scheduled_in_order_with_covering_region():
    sched = scheduler(pool_size=4)
    for x, y in ((100, 100), (110, 140), (90, 120)):
        sched.request(x, y)
    batch = sched.flush_frame()
    assert batch.frame == 1
    assert batch.merged == 0
    assert batch.region == (90, 100, 110, 140)
    assert [token.token_id for token in batch.tokens] == [1, 2, 3]
    assert [token.kind for token in batch.tokens] == ["click", "click", "click"]
    assert sched.pending() == ()
    assert sched.pool_used() == 3
    assert sched.stats()["frames"] == 1


def test_hover_requests_merge_to_latest():
    sched = scheduler(pool_size=2)
    sched.request(10, 10, "hover")
    sched.request(20, 20, "hover")
    newest = sched.request(30, 30, "hover")
    batch = sched.flush_frame()
    assert batch.merged == 2
    assert [token.token_id for token in batch.tokens] == [newest.token_id]
    assert batch.region == (30, 30, 30, 30)
    assert sched.stats()["merged"] == 2
    assert sched.stats()["dispatched"] == 1


def test_pool_limit_defers_extra_clicks_to_next_frame():
    sched = scheduler(pool_size=2)
    sched.request(10, 10)
    sched.request(20, 20)
    sched.request(30, 30)
    first = sched.flush_frame()
    assert first.frame == 1
    assert [token.token_id for token in first.tokens] == [1, 2]
    assert sched.pool_used() == 2
    assert [token.token_id for token in sched.pending()] == [3]
    assert sched.release(1) is True
    second = sched.flush_frame()
    assert second.frame == 2
    assert [token.token_id for token in second.tokens] == [3]
    assert sched.pending() == ()
    assert sched.pool_used() == 2


def test_queue_capacity_rejects_new_requests():
    sched = scheduler(pool_size=2, max_queue=3)
    for index in range(3):
        sched.request(10 + index, 10)
    with pytest.raises(ps.PickingError) as exc:
        sched.request(99, 99)
    assert exc.value.code == "PICKING_POOL_EXHAUSTED"
    assert len(sched.pending()) == 3
    assert sched.stats()["rejected"] == 1


def test_resolve_returns_nearest_pick_and_frees_buffer():
    sched = scheduler()
    token = sched.request(100, 100)
    sched.flush_frame()
    result = sched.resolve(token.token_id, [(90, 90, 7), (105, 100, 9), (200, 200, 3)])
    assert (result.token_id, result.status, result.entity_id) == (1, "hit", 9)
    assert sched.pool_used() == 0
    assert sched.in_flight() == ()
    assert sched.stats()["hits"] == 1
    assert sched.stats()["resolved"] == 1


def test_resolve_tie_breaks_on_smallest_entity_id():
    sched = scheduler()
    token = sched.request(50, 50)
    sched.flush_frame()
    result = sched.resolve(token.token_id, [(45, 50, 8), (55, 50, 4)])
    assert result.status == "hit"
    assert result.entity_id == 4


def test_resolve_without_pixels_is_miss():
    sched = scheduler(pool_size=3)
    first = sched.request(10, 10)
    second = sched.request(20, 20)
    sched.flush_frame()
    empty = sched.resolve(first.token_id, [])
    assert (empty.status, empty.entity_id) == ("miss", None)
    zero = sched.resolve(second.token_id, [(20, 20, 0)])
    assert (zero.status, zero.entity_id) == ("miss", None)
    assert sched.stats()["misses"] == 2
    assert sched.pool_used() == 0


def test_resolve_unknown_token_raises():
    sched = scheduler()
    with pytest.raises(ps.PickingError) as exc:
        sched.resolve(42, [(1, 1, 1)])
    assert exc.value.code == "PICKING_UNKNOWN_TOKEN"
    assert sched.stats()["rejected"] == 1


def test_resolve_twice_raises_consumed():
    sched = scheduler()
    token = sched.request(5, 5)
    sched.flush_frame()
    sched.resolve(token.token_id, [(5, 5, 2)])
    with pytest.raises(ps.PickingError) as exc:
        sched.resolve(token.token_id, [(5, 5, 2)])
    assert exc.value.code == "PICKING_TOKEN_CONSUMED"
    assert sched.stats()["hits"] == 1


def test_cancel_stale_drops_older_requests():
    sched = scheduler(pool_size=4)
    sched.request(10, 10, camera_version=1)
    sched.request(20, 20, camera_version=1)
    sched.flush_frame()
    assert sched.pool_used() == 2
    fresh = sched.request(30, 30, camera_version=2)
    assert sched.cancel_stale(2) == 2
    assert sched.camera_version() == 2
    assert sched.pool_used() == 0
    assert [token.token_id for token in sched.pending()] == [fresh.token_id]
    assert sched.stats()["cancelled"] == 2
    assert sched.cancel_stale(2) == 0
    batch = sched.flush_frame()
    assert [token.token_id for token in batch.tokens] == [fresh.token_id]


def test_invalid_requests_are_refused():
    sched = scheduler()
    cases = [
        (-1, 10, "click", 0),
        (10.5, 10, "click", 0),
        (10, 10, "drag", 0),
        (10, 10, "click", -1),
        ("10", 10, "click", 0),
    ]
    for x, y, kind, version in cases:
        with pytest.raises(ps.PickingError) as exc:
            sched.request(x, y, kind, camera_version=version)
        assert exc.value.code == "PICKING_INVALID_REQUEST"
    assert sched.pending() == ()
    assert sched.stats()["rejected"] == 5


def test_snapshot_restore_roundtrip_and_malformed_state():
    sched = scheduler(pool_size=3)
    sched.request(10, 10)
    sched.request(20, 20)
    sched.flush_frame()
    sched.request(30, 30)
    state = sched.snapshot()
    assert set(state) == {"version", "frame", "camera_version", "next_token",
                          "pending", "in_flight", "cancelled", "counters"}
    assert state["version"] == ps.SNAPSHOT_VERSION
    assert [row["token_id"] for row in state["pending"]] == [3]
    assert sorted(row["token_id"] for row in state["in_flight"]) == [1, 2]

    clone = scheduler(pool_size=3)
    clone.restore(state)
    assert clone.pool_used() == 2
    assert [token.token_id for token in clone.pending()] == [3]
    result = clone.resolve(2, [(20, 20, 6)])
    assert (result.status, result.entity_id) == ("hit", 6)
    assert clone.request(40, 40).token_id == 4

    bad_states = [
        None,
        {},
        dict(state, version=2),
        dict(state, pending={}),
        dict(state, in_flight=[1, 2]),
        dict(state, counters={}),
        dict(state, next_token=0),
        dict(state, frame=-1),
    ]
    for bad in bad_states:
        with pytest.raises(ps.PickingError) as exc:
            sched.restore(bad)
        assert exc.value.code == "PICKING_SNAPSHOT_INVALID"
    assert sched.pool_used() == 2
    assert [token.token_id for token in sched.pending()] == [3]


def test_concurrent_requests_get_unique_ids():
    sched = scheduler(pool_size=4, max_queue=128)
    errors = []
    barrier = threading.Barrier(8)

    def worker(base):
        try:
            barrier.wait(timeout=5)
            for index in range(4):
                sched.request(base * 10 + index, index)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(base,)) for base in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    ids = [token.token_id for token in sched.pending()]
    assert len(ids) == 32
    assert sorted(ids) == list(range(1, 33))
    assert sched.stats()["requested"] == 32
