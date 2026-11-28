import copy

import pytest

import planar_reflection_scheduler as pr


CAMERA = {"position": (0.0, 2.0, 5.0),
          "forward": (0.0, -0.6, -0.8),
          "up": (0.0, 1.0, 0.0)}


def scheduler(**kwargs):
    return pr.PlanarReflectionScheduler(**kwargs)


def floors(sched, specs):
    for plane_id, offset, priority in specs:
        sched.register(plane_id, (0.0, 1.0, 0.0), offset, priority)
        sched.camera_for(plane_id, CAMERA)
    return sched


def test_register_normalizes_normal_and_keeps_priority():
    sched = scheduler()
    target = sched.register("floor", (0.0, 2.0, 0.0), 0.0, priority=3)
    assert isinstance(target, int)
    plane = sched.plane_of("floor")
    assert plane["normal"] == pytest.approx((0.0, 1.0, 0.0))
    assert plane["offset"] == 0.0
    assert plane["priority"] == 3
    assert plane["id"] == "floor"


def test_register_rejects_zero_normal():
    sched = scheduler()
    with pytest.raises(pr.ReflectionError) as exc:
        sched.register("bad", (0.0, 0.0, 0.0), 0.0)
    assert exc.value.code == "PR_INVALID_PLANE"
    assert sched.plane_count() == 0


def test_register_rejects_duplicate_plane():
    sched = scheduler()
    sched.register("floor", (0.0, 1.0, 0.0), 0.0)
    with pytest.raises(pr.ReflectionError) as exc:
        sched.register("floor", (0.0, 1.0, 0.0), 1.0)
    assert exc.value.code == "PR_DUPLICATE_PLANE"
    assert sched.plane_count() == 1


def test_register_respects_target_capacity():
    sched = scheduler(max_targets=1)
    sched.register("floor", (0.0, 1.0, 0.0), 0.0)
    with pytest.raises(pr.ReflectionError) as exc:
        sched.register("ceiling", (0.0, -1.0, 0.0), 4.0)
    assert exc.value.code == "PR_TARGET_EXHAUSTED"
    assert sched.plane_count() == 1


def test_unregister_unknown_raises_and_frees_targets():
    sched = scheduler(max_targets=1)
    with pytest.raises(pr.ReflectionError) as exc:
        sched.unregister("missing")
    assert exc.value.code == "PR_UNKNOWN_PLANE"

    target = sched.register("floor", (0.0, 1.0, 0.0), 0.0)
    assert sched.unregister("floor") is True
    assert sched.plane_count() == 0
    fresh = sched.register("wall", (0.0, 1.0, 0.0), -2.0)
    assert fresh == target
    assert sched.render_target("wall") == target


def test_distance_to_plane_is_signed():
    sched = scheduler()
    sched.register("floor", (0.0, 1.0, 0.0), 0.0)
    assert sched.distance_to_plane("floor", (0.0, 3.0, 0.0)) == pytest.approx(3.0)
    assert sched.distance_to_plane("floor", (7.0, -2.0, 9.0)) == pytest.approx(-2.0)


def test_camera_position_is_mirrored():
    sched = scheduler()
    sched.register("floor", (0.0, 1.0, 0.0), 0.0)
    mirror = sched.camera_for("floor", CAMERA)
    assert mirror.position == pytest.approx((0.0, -2.0, 5.0))
    assert mirror.visible is True
    assert sched.state_of("floor") == "visible"


def test_camera_forward_is_mirrored():
    sched = scheduler()
    sched.register("floor", (0.0, 1.0, 0.0), 0.0)
    mirror = sched.camera_for("floor", CAMERA)
    assert mirror.forward == pytest.approx((0.0, 0.6, -0.8))
    assert len(mirror.oblique_clip) == 4


def test_camera_behind_mirror_is_hidden_and_skipped():
    sched = scheduler()
    sched.register("floor", (0.0, 1.0, 0.0), 0.0)
    behind = dict(CAMERA, position=(0.0, -1.0, 5.0))
    mirror = sched.camera_for("floor", behind)
    assert mirror.visible is False
    assert sched.state_of("floor") == "hidden"
    assert sched.begin_frame(8) == []


def test_distinct_planes_get_distinct_targets():
    sched = scheduler()
    first = sched.register("floor", (0.0, 1.0, 0.0), 0.0)
    second = sched.register("ceiling", (0.0, -1.0, 0.0), 4.0)
    assert first != second
    assert sched.target_owners() == {"floor": first, "ceiling": second}
    assert sched.stats()["targets"] == 2


def test_begin_frame_orders_by_priority():
    sched = floors(scheduler(), [("a", 0.0, 1), ("b", -10.0, 5), ("c", -20.0, 3)])
    assert sched.begin_frame(8) == ["b", "c", "a"]
    assert sched.state_of("b") == "rendered"
    assert sched.stats()["rendered"] == 3


def test_begin_frame_respects_budget_and_marks_stale():
    sched = floors(scheduler(), [("a", 0.0, 1), ("b", -10.0, 5), ("c", -20.0, 3)])
    assert sched.begin_frame(2) == ["b", "c"]
    assert sched.state_of("a") == "stale"
    assert sched.state_of("b") == "rendered"
    assert sched.stats()["rendered"] == 2


def test_begin_frame_zero_budget_and_invalid_budget():
    sched = floors(scheduler(), [("a", 0.0, 1), ("b", -10.0, 5)])
    assert sched.begin_frame(0) == []
    assert sched.state_of("a") == "stale"
    assert sched.state_of("b") == "stale"
    with pytest.raises(pr.ReflectionError) as exc:
        sched.begin_frame(-1)
    assert exc.value.code == "PR_INVALID_BUDGET"


def test_snapshot_is_detached_and_restore_roundtrips():
    sched = floors(scheduler(), [("a", 0.0, 1), ("b", -10.0, 5), ("c", -20.0, 3)])
    sched.begin_frame(2)
    state = sched.snapshot()
    pristine = copy.deepcopy(state)
    state["planes"].clear()
    assert sched.plane_count() == 3

    clone = scheduler()
    clone.restore(pristine)
    assert clone.plane_count() == 3
    assert clone.state_of("a") == "stale"
    assert clone.state_of("b") == "rendered"
    assert clone.target_owners() == sched.target_owners()
    assert clone.render_target("c") == sched.render_target("c")
    assert clone.distance_to_plane("b", (0.0, -7.0, 0.0)) == pytest.approx(3.0)


def test_restore_rejects_malformed_state():
    sched = floors(scheduler(), [("a", 0.0, 1)])
    bad_states = [
        None,
        {},
        {"version": 1, "planes": [{"id": "a", "normal": (0.0, 1.0, 0.0),
                                   "offset": 0.0, "priority": 0,
                                   "target": 0, "state": "idle", "active": False}],
         "next_target": 0, "rendered": 0},
        {"version": 1, "planes": [{"id": "a", "normal": (0.0, 0.0, 0.0),
                                   "offset": 0.0, "priority": 0,
                                   "target": 0, "state": "idle", "active": False}],
         "next_target": 1, "rendered": 0},
    ]
    for bad in bad_states:
        with pytest.raises(pr.ReflectionError) as exc:
            sched.restore(bad)
        assert exc.value.code == "PR_SNAPSHOT_INVALID"
    assert sched.plane_count() == 1
    assert sched.target_owners() == {"a": 0}
