import threading

import pytest

import floating_origin_rebaser as fo

ORIGIN = (0.0, 0.0, 0.0)


def rebaser(**kwargs):
    return fo.FloatingOriginRebaser(**kwargs)


def register(reb, entity, x, y=0.0, z=0.0, **kwargs):
    return reb.register(entity, (float(x), float(y), float(z)), **kwargs)


def test_render_positions_match_world_before_any_rebase():
    reb = rebaser()
    record = register(reb, "ship", 100.0, 0.0, -40.0, radius=2.5)
    assert record.entity == "ship"
    assert record.pos == (100.0, 0.0, -40.0)
    assert record.radius == 2.5
    assert record.lod_bias == 0
    assert record.registered_epoch == 0
    assert reb.origin() == ORIGIN
    assert reb.origin_epoch() == 0
    assert reb.render_pos("ship") == (100.0, 0.0, -40.0)
    assert reb.world_pos("ship") == (100.0, 0.0, -40.0)
    assert reb.entities() == ("ship",)
    assert reb.stats() == {"entities": 1, "registered": 1, "unregistered": 0,
                           "rebases": 0, "rejected": 0, "origin_epoch": 0}


def test_duplicate_registration_is_refused():
    reb = rebaser()
    register(reb, "rock", 12.0)
    with pytest.raises(fo.RebaseError) as exc:
        register(reb, "rock", 24.0)
    assert exc.value.code == "REBASE_DUPLICATE_ENTITY"
    assert reb.render_pos("rock") == (12.0, 0.0, 0.0)
    assert reb.stats()["registered"] == 1
    assert reb.stats()["rejected"] == 1


def test_unknown_entity_lookups_raise():
    reb = rebaser()
    lookups = [
        lambda: reb.render_pos("ghost"),
        lambda: reb.world_pos("ghost"),
        lambda: reb.bounds("ghost"),
        lambda: reb.lod_of("ghost"),
    ]
    for lookup in lookups:
        with pytest.raises(fo.RebaseError) as exc:
            lookup()
        assert exc.value.code == "REBASE_UNKNOWN_ENTITY"
    assert reb.stats()["rejected"] == 4


def test_capacity_limit_blocks_new_entities():
    reb = rebaser(max_entities=2)
    register(reb, "a", 0.0)
    register(reb, "b", 1.0)
    with pytest.raises(fo.RebaseError) as exc:
        register(reb, "c", 2.0)
    assert exc.value.code == "REBASE_CAPACITY_EXCEEDED"
    assert reb.entities() == ("a", "b")
    assert reb.unregister("a") == 1
    assert reb.unregister("a") == 0
    register(reb, "c", 2.0)
    assert reb.entities() == ("b", "c")
    assert reb.stats()["entities"] == 2
    assert reb.stats()["unregistered"] == 1


def test_invalid_arguments_are_refused():
    reb = rebaser()
    cases = [
        ("", (0.0, 0.0, 0.0), {}),
        ("ok", (0.0, 0.0), {}),
        ("ok", (0.0, 0.0, "far"), {}),
        ("ok", (0.0, 0.0, 0.0), {"radius": -1.0}),
    ]
    for entity, pos, kwargs in cases:
        with pytest.raises(fo.RebaseError) as exc:
            reb.register(entity, pos, **kwargs)
        assert exc.value.code == "REBASE_INVALID_REQUEST"
    with pytest.raises(fo.RebaseError) as exc:
        reb.maybe_rebase((0.0, 0.0))
    assert exc.value.code == "REBASE_INVALID_REQUEST"
    assert reb.entities() == ()
    assert reb.stats()["rejected"] == 5


def test_below_trigger_keeps_origin():
    reb = rebaser(threshold=8000.0, hysteresis=500.0)
    register(reb, "ship", 9500.0)
    assert reb.maybe_rebase((3000.0, 0.0, 0.0)) is None
    assert reb.maybe_rebase((7000.0, 0.0, -7000.0)) is None
    assert reb.origin() == ORIGIN
    assert reb.origin_epoch() == 0
    assert reb.stats()["rebases"] == 0
    assert reb.render_pos("ship") == (9500.0, 0.0, 0.0)


def test_rebase_shifts_origin_camera_and_entities():
    reb = rebaser(threshold=8000.0, hysteresis=500.0)
    register(reb, "ship", 9500.0, 0.0, -200.0, radius=4.0)
    offset = reb.maybe_rebase((9000.0, 120.0, -300.0))
    assert offset == (9000.0, 0.0, -300.0)
    assert reb.origin() == (9000.0, 0.0, -300.0)
    assert reb.origin_epoch() == 1
    assert reb.camera_render_pos((9000.0, 120.0, -300.0)) == (0.0, 120.0, 0.0)
    assert reb.render_pos("ship") == (500.0, 0.0, 100.0)
    assert reb.stats()["rebases"] == 1
    assert reb.stats()["origin_epoch"] == 1


def test_vertical_drift_never_triggers_rebase():
    reb = rebaser(threshold=8000.0, hysteresis=500.0)
    register(reb, "probe", 0.0, 40000.0, 0.0, radius=1.0)
    assert reb.maybe_rebase((0.0, 40000.0, 0.0)) is None
    assert reb.origin() == ORIGIN
    assert reb.render_pos("probe") == (0.0, 40000.0, 0.0)
    assert reb.bounds("probe") == ((-1.0, 39999.0, -1.0), (1.0, 40001.0, 1.0))


def test_second_rebase_accumulates_offset_once():
    reb = rebaser(threshold=8000.0, hysteresis=500.0)
    register(reb, "beacon", 9500.0)
    assert reb.maybe_rebase((9000.0, 0.0, 0.0)) == (9000.0, 0.0, 0.0)
    assert reb.maybe_rebase((9000.0, 0.0, 0.0)) is None
    assert reb.maybe_rebase((19000.0, 0.0, 0.0)) == (10000.0, 0.0, 0.0)
    assert reb.origin() == (19000.0, 0.0, 0.0)
    assert reb.origin_epoch() == 2
    assert reb.render_pos("beacon") == (-9500.0, 0.0, 0.0)


def test_visible_uses_box_distance():
    reb = rebaser()
    register(reb, "near", 0.0, 0.0, 0.0, radius=10.0)
    register(reb, "edge", 30.0, 0.0, 0.0, radius=10.0)
    register(reb, "far", 100.0, 0.0, 0.0, radius=10.0)
    camera = (0.0, 0.0, 0.0)
    assert reb.visible(camera, 5.0) == ("near",)
    assert reb.visible(camera, 25.0) == ("near", "edge")
    assert reb.visible(camera, 95.0) == ("near", "edge", "far")
    assert reb.visible(camera, 0.25) == ()


def test_lod_bands_follow_distance_buckets():
    reb = rebaser()
    register(reb, "a", 0.0)
    register(reb, "b", 500.0)
    register(reb, "c", 2000.0)
    register(reb, "d", 5000.0)
    register(reb, "e", 600.0, lod_bias=1)
    assert [reb.lod_of(name) for name in ("a", "b", "c", "d", "e")] == [0, 1, 2, 3, 2]


def test_snapshot_restore_roundtrip():
    reb = rebaser(threshold=8000.0, hysteresis=500.0)
    register(reb, "ship", 9500.0, radius=3.0)
    register(reb, "rock", -400.0)
    reb.maybe_rebase((9000.0, 0.0, 0.0))
    state = reb.snapshot()
    assert set(state) == {"version", "origin", "epoch", "entities", "counters"}
    assert state["version"] == fo.SNAPSHOT_VERSION
    assert tuple(state["origin"]) == (9000.0, 0.0, 0.0)
    assert state["epoch"] == 1
    assert [row["entity"] for row in state["entities"]] == ["rock", "ship"]
    assert set(state["entities"][0]) == {"entity", "pos", "radius", "lod_bias",
                                         "registered_epoch"}

    clone = rebaser(threshold=8000.0, hysteresis=500.0)
    clone.restore(state)
    assert clone.origin() == (9000.0, 0.0, 0.0)
    assert clone.origin_epoch() == 1
    assert clone.render_pos("ship") == (500.0, 0.0, 0.0)
    assert clone.render_pos("rock") == (-9400.0, 0.0, 0.0)
    assert clone.stats() == reb.stats()


def test_snapshot_is_detached_from_live_state():
    reb = rebaser()
    register(reb, "ship", 10.0)
    state = reb.snapshot()
    state["entities"].clear()
    state["origin"][0] = 1.0e9
    state["counters"]["registered"] = 99
    assert reb.entities() == ("ship",)
    assert reb.origin() == ORIGIN
    assert reb.stats()["registered"] == 1


def test_restore_rejects_malformed_state():
    counters = {"registered": 1, "unregistered": 0, "rebases": 0, "rejected": 0}
    good = {"version": 1, "origin": [0.0, 0.0, 0.0], "epoch": 0, "entities": [],
            "counters": dict(counters)}
    bad_states = [
        None,
        {},
        dict(good, version=2),
        dict(good, origin=[0.0, 0.0]),
        dict(good, entities={}),
        dict(good, counters={}),
        dict(good, epoch=-1),
        dict(good, entities=[{"entity": "", "pos": [0.0, 0.0, 0.0], "radius": 0.0,
                              "lod_bias": 0, "registered_epoch": 0}]),
    ]
    reb = rebaser()
    register(reb, "ship", 12.0)
    for bad in bad_states:
        with pytest.raises(fo.RebaseError) as exc:
            reb.restore(bad)
        assert exc.value.code == "REBASE_SNAPSHOT_INVALID"
    assert reb.entities() == ("ship",)
    assert reb.render_pos("ship") == (12.0, 0.0, 0.0)


def test_concurrent_registration_and_rebase_keep_one_origin():
    reb = rebaser(threshold=8000.0, hysteresis=500.0, max_entities=200)
    worlds = {}
    errors = []
    barrier = threading.Barrier(9)

    def writer(base):
        try:
            barrier.wait(timeout=5)
            for index in range(6):
                entity = "e%d-%d" % (base, index)
                pos = (float(base * 1000 + index), 0.0, float(index))
                reb.register(entity, pos)
                worlds[entity] = pos
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    def rebase_worker():
        try:
            barrier.wait(timeout=5)
            reb.maybe_rebase((9000.0, 0.0, 0.0))
            reb.maybe_rebase((9000.0, 0.0, 0.0))
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=writer, args=(base,)) for base in range(8)]
    threads.append(threading.Thread(target=rebase_worker))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(reb.entities()) == 48
    assert reb.stats()["registered"] == 48
    origin = reb.origin()
    for entity, pos in worlds.items():
        local = reb.render_pos(entity)
        assert local == (pos[0] - origin[0], pos[1] - origin[1], pos[2] - origin[2])
