import copy
import math

import pytest

import sprite_light_compositor as sl


WALL = ((50.0, 100.0), (150.0, 100.0))


def compositor(**kwargs):
    return sl.SpriteLightCompositor(**kwargs)


def with_lamp(**kwargs):
    lights = compositor(**kwargs)
    lights.add_light("lamp", (100.0, 150.0), 200.0, "hero", 1.0)
    return lights


def test_add_light_rejects_non_positive_radius_and_intensity():
    lights = compositor()
    with pytest.raises(sl.LightError) as exc:
        lights.add_light("bad", (0.0, 0.0), 0.0, "hero", 1.0)
    assert exc.value.code == "SL_INVALID_LIGHT"
    with pytest.raises(sl.LightError) as exc:
        lights.add_light("bad", (0.0, 0.0), 10.0, "hero", 0.0)
    assert exc.value.code == "SL_INVALID_LIGHT"
    assert lights.light_count() == 0


def test_add_light_rejects_duplicate_id():
    lights = compositor()
    lights.add_light("lamp", (0.0, 0.0), 10.0, "hero", 1.0)
    with pytest.raises(sl.LightError) as exc:
        lights.add_light("lamp", (5.0, 0.0), 10.0, "hero", 2.0)
    assert exc.value.code == "SL_DUPLICATE_LIGHT"
    assert lights.light_count() == 1


def test_remove_light_reports_presence():
    lights = with_lamp()
    assert lights.remove_light("lamp") is True
    assert lights.remove_light("lamp") is False
    assert lights.light_count() == 0


def test_light_of_returns_detached_view():
    lights = with_lamp()
    view = lights.light_of("lamp")
    assert view["pos"] == (100.0, 150.0)
    assert view["radius"] == 200.0
    assert view["group"] == "hero"
    assert view["intensity"] == 1.0
    view["radius"] = 1.0
    assert lights.light_of("lamp")["radius"] == 200.0


def test_contribution_falls_off_linearly_and_stops_at_radius():
    lights = with_lamp()
    assert lights.contribution("lamp", (100.0, 150.0)) == pytest.approx(1.0)
    assert lights.contribution("lamp", (150.0, 150.0)) == pytest.approx(0.75)
    assert lights.contribution("lamp", (100.0, 250.0)) == pytest.approx(0.5)
    assert lights.contribution("lamp", (100.0, 350.0)) == pytest.approx(0.0)
    assert lights.contribution("lamp", (100.0, 400.0)) == pytest.approx(0.0)


def test_contribution_rejects_unknown_light():
    lights = with_lamp()
    with pytest.raises(sl.LightError) as exc:
        lights.contribution("missing", (0.0, 0.0))
    assert exc.value.code == "SL_UNKNOWN_LIGHT"


def test_cull_lights_filters_by_bounds_and_validates_rect():
    lights = compositor()
    lights.add_light("near", (0.0, 0.0), 10.0, "hero", 1.0)
    lights.add_light("far", (500.0, 500.0), 10.0, "hero", 1.0)
    assert lights.cull_lights((-5.0, -5.0, 5.0, 5.0)) == ["near"]
    assert lights.cull_lights((480.0, 480.0, 520.0, 520.0)) == ["far"]
    with pytest.raises(sl.LightError) as exc:
        lights.cull_lights((10.0, 0.0, -10.0, 5.0))
    assert exc.value.code == "SL_INVALID_BOUNDS"


def test_set_occluders_rejects_zero_length_segment():
    lights = with_lamp()
    with pytest.raises(sl.LightError) as exc:
        lights.set_occluders([((10.0, 10.0), (10.0, 10.0))])
    assert exc.value.code == "SL_INVALID_SEGMENT"
    assert lights.segment_count() == 0


def test_shadow_polygon_for_single_wall():
    lights = with_lamp()
    assert lights.set_occluders([WALL]) == 1
    quads = lights.shadow_polygon("lamp")
    assert len(quads) == 1
    quad = quads[0]
    assert len(quad) == 4
    assert quad[0] == pytest.approx((50.0, 100.0))
    assert quad[1] == pytest.approx((150.0, 100.0))
    for endpoint, far_point in ((quad[1], quad[2]), (quad[0], quad[3])):
        distance = math.hypot(far_point[0] - 100.0, far_point[1] - 150.0)
        assert distance == pytest.approx(1000.0)
        cross = ((endpoint[0] - 100.0) * (far_point[1] - 150.0)
                 - (endpoint[1] - 150.0) * (far_point[0] - 100.0))
        assert cross == pytest.approx(0.0)
        assert far_point[1] < 100.0


def test_shadow_polygon_rejects_unknown_light():
    lights = with_lamp()
    lights.set_occluders([WALL])
    with pytest.raises(sl.LightError) as exc:
        lights.shadow_polygon("missing")
    assert exc.value.code == "SL_UNKNOWN_LIGHT"


def test_shadow_polygon_is_cached_until_occluders_change():
    lights = with_lamp()
    lights.set_occluders([WALL])
    first = lights.shadow_polygon("lamp")
    second = lights.shadow_polygon("lamp")
    assert first == second
    assert lights.stats()["polygon_builds"] == 1
    lights.set_occluders([((0.0, 0.0), (50.0, 0.0)), WALL])
    assert len(lights.shadow_polygon("lamp")) == 2
    assert lights.stats()["polygon_builds"] == 2


def test_composite_orders_lights_by_contribution():
    lights = compositor()
    lights.add_light("a", (0.0, 0.0), 100.0, "hero", 1.0)
    lights.add_light("b", (50.0, 0.0), 100.0, "hero", 1.0)
    lights.add_light("c", (80.0, 0.0), 100.0, "hero", 1.0)
    rows = lights.composite({"id": "knight", "pos": (0.0, 0.0), "group": "hero"})
    assert [row[0] for row in rows] == ["a", "b", "c"]
    assert [row[1] for row in rows] == pytest.approx([1.0, 0.5, 0.2])
    assert lights.stats()["composites"] == 1


def test_composite_limits_top_n_and_drops_dark_lights():
    lights = compositor(max_lights_per_sprite=2)
    lights.add_light("a", (0.0, 0.0), 100.0, "hero", 1.0)
    lights.add_light("b", (50.0, 0.0), 100.0, "hero", 1.0)
    lights.add_light("c", (80.0, 0.0), 100.0, "hero", 1.0)
    lights.add_light("dark", (900.0, 0.0), 10.0, "hero", 1.0)
    rows = lights.composite({"id": "knight", "pos": (0.0, 0.0), "group": "hero"})
    assert [row[0] for row in rows] == ["a", "b"]
    assert [row[1] for row in rows] == pytest.approx([1.0, 0.5])


def test_snapshot_is_detached_and_restore_roundtrips():
    lights = with_lamp()
    lights.add_light("torch", (0.0, 0.0), 40.0, "hero", 0.5)
    lights.set_occluders([WALL])
    lights.shadow_polygon("lamp")
    state = lights.snapshot()
    pristine = copy.deepcopy(state)
    state["lights"].clear()
    assert lights.light_count() == 2

    clone = compositor()
    clone.restore(pristine)
    assert clone.light_count() == 2
    assert clone.segment_count() == 1
    assert clone.stats() == lights.stats()
    sprite = {"id": "knight", "pos": (10.0, 10.0), "group": "hero"}
    assert clone.composite(sprite) == lights.composite(sprite)
    assert clone.contribution("torch", (20.0, 0.0)) == pytest.approx(
        lights.contribution("torch", (20.0, 0.0)))


def test_restore_rejects_malformed_state():
    lights = with_lamp()
    lights.set_occluders([WALL])
    bad_states = [
        None,
        {},
        {"version": 1, "lights": {"lamp": {"pos": (0.0, 0.0), "radius": 0.0,
                                           "group": "hero", "intensity": 1.0}},
         "occluders": [], "segment_version": 0, "polygon_builds": 0,
         "composites": 0},
        {"version": 1, "lights": {}, "occluders": [((0.0, 0.0), (0.0, 0.0))],
         "segment_version": 1, "polygon_builds": 0, "composites": 0},
    ]
    for bad in bad_states:
        with pytest.raises(sl.LightError) as exc:
            lights.restore(bad)
        assert exc.value.code == "SL_SNAPSHOT_INVALID"
    assert lights.light_count() == 1
    assert lights.segment_count() == 1
    assert lights.contribution("lamp", (100.0, 150.0)) == pytest.approx(1.0)
