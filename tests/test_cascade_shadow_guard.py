import copy
import math

import pytest

import cascade_shadow_guard as cg

ZERO_COUNTERS = {"splits_computed": 0, "selections": 0, "matrices": 0,
                 "offsets": 0, "seams": 0, "restores": 0}


def guard(**kwargs):
    options = dict(cascade_count=2, split_lambda=0.0, max_distance=120.0,
                   resolution=1024, depth_bias=0.002, blend_ratio=0.1)
    options.update(kwargs)
    return cg.CascadeShadowGuard(**options)


def configured(**kwargs):
    instance = guard(**kwargs)
    instance.compute_splits(1.0, 101.0)
    return instance


def test_compute_splits_uniform_scheme():
    g = guard()
    splits = g.compute_splits(1.0, 101.0)
    assert splits == (51.0, 101.0)
    assert len(splits) == 2
    assert splits[-1] == 101.0
    assert g.compute_splits(1.0, 101.0) == splits
    four = guard(cascade_count=4)
    assert four.compute_splits(1.0, 101.0) == (26.0, 51.0, 76.0, 101.0)


def test_compute_splits_log_scheme_and_range_checks():
    g = guard(split_lambda=1.0)
    splits = g.compute_splits(1.0, 101.0)
    assert splits[0] == pytest.approx(math.sqrt(101.0))
    assert splits[1] == 101.0
    assert splits[0] < splits[1]
    for near, far in ((0.0, 100.0), (-1.0, 100.0), (10.0, 10.0), (10.0, 5.0)):
        with pytest.raises(cg.CascadeError) as exc:
            guard().compute_splits(near, far)
        assert exc.value.code == "CASCADE_RANGE_INVALID"


def test_cascade_index_boundaries():
    g = configured()
    assert g.cascade_index(0.0) == 0
    assert g.cascade_index(50.999) == 0
    assert g.cascade_index(51.0) == 1
    assert g.cascade_index(100.5) == 1
    assert g.cascade_index(101.0) == 1
    assert g.cascade_index(500.0) == 1
    for bad in (-0.001, float("nan"), float("inf"), "12"):
        with pytest.raises(cg.CascadeError) as exc:
            g.cascade_index(bad)
        assert exc.value.code == "CASCADE_DEPTH_INVALID"


def test_cascade_range_and_index_validation():
    g = configured()
    assert g.cascade_range(0) == pytest.approx((1.0, 51.0))
    assert g.cascade_range(1) == pytest.approx((51.0, 101.0))
    for bad in (-1, 2, 7):
        with pytest.raises(cg.CascadeError) as exc:
            g.cascade_range(bad)
        assert exc.value.code == "CASCADE_INDEX_INVALID"


def test_queries_before_splits_are_refused():
    g = guard()
    calls = [
        lambda: g.cascade_index(5.0),
        lambda: g.cascade_range(0),
        lambda: g.texel_world_size(0),
        lambda: g.blend_weight(5.0),
        lambda: g.light_frame(0, (0.0, 0.0, -1.0)),
        lambda: g.depth_offset(0, (0.0, 0.0, 1.0)),
    ]
    for call in calls:
        with pytest.raises(cg.CascadeError) as exc:
            call()
        assert exc.value.code == "CASCADE_NOT_CONFIGURED"
    assert g.stats() == dict(ZERO_COUNTERS)


def test_select_cascade_follows_camera_depth():
    g = configured()
    assert g.select_cascade(10.0) == 0
    assert g.select_cascade(30.0) == 0
    assert g.select_cascade(60.0) == 1
    assert g.select_cascade(150.0) == 1
    with pytest.raises(cg.CascadeError) as exc:
        g.select_cascade(10.0, screen_ratio=1.5)
    assert exc.value.code == "CASCADE_RATIO_INVALID"
    with pytest.raises(cg.CascadeError) as exc:
        g.select_cascade(10.0, screen_ratio="half")
    assert exc.value.code == "CASCADE_RATIO_INVALID"
    assert g.stats()["selections"] == 4


def test_texel_world_size_per_cascade():
    g = guard(split_lambda=0.5)
    middle = (math.sqrt(101.0) + 51.0) / 2
    splits = g.compute_splits(1.0, 101.0)
    assert splits[0] == pytest.approx(middle)
    assert g.texel_world_size(0) == pytest.approx(2 * (middle - 1.0) / 1024)
    assert g.texel_world_size(1) == pytest.approx(2 * (101.0 - middle) / 1024)
    with pytest.raises(cg.CascadeError) as exc:
        g.texel_world_size(2)
    assert exc.value.code == "CASCADE_INDEX_INVALID"


def test_blend_weight_ramps_in_overlap_band():
    g = configured()
    assert g.blend_weight(10.0) == pytest.approx(1.0)
    assert g.blend_weight(46.0) == pytest.approx(1.0)
    assert g.blend_weight(48.5) == pytest.approx(0.5)
    assert g.blend_weight(50.9) == pytest.approx(0.02)
    assert g.blend_weight(51.0) == pytest.approx(1.0)
    assert g.blend_weight(80.0) == pytest.approx(1.0)
    with pytest.raises(cg.CascadeError) as exc:
        g.blend_weight(-1.0)
    assert exc.value.code == "CASCADE_DEPTH_INVALID"


def test_light_frame_builds_orthographic_basis():
    g = guard(split_lambda=0.5)
    middle = (math.sqrt(101.0) + 51.0) / 2
    g.compute_splits(1.0, 101.0)
    frame = g.light_frame(0, (0.0, 0.0, -3.0))
    assert isinstance(frame, cg.CascadeFrame)
    assert frame.cascade == 0
    assert frame.direction == pytest.approx((0.0, 0.0, -1.0))
    assert frame.right == pytest.approx((1.0, 0.0, 0.0))
    assert frame.up == pytest.approx((0.0, 1.0, 0.0))
    assert frame.half_extent == pytest.approx((middle - 1.0) / 2)
    assert frame.texel == pytest.approx(2 * (middle - 1.0) / 1024)
    assert frame.near == 0.0
    assert frame.far == pytest.approx(240.0)
    flipped = g.light_frame(1, (0.0, 0.0, 1.0))
    assert flipped.right == pytest.approx((-1.0, 0.0, 0.0))
    assert flipped.up == pytest.approx((0.0, 1.0, 0.0))
    assert flipped.half_extent == pytest.approx((101.0 - middle) / 2)


def test_light_frame_rejects_bad_direction():
    g = configured()
    for bad in ((0.0, 0.0, 0.0), (0.0, 0.0), (0.0, 0.0, "up"), None,
                (float("nan"), 0.0, 1.0)):
        with pytest.raises(cg.CascadeError) as exc:
            g.light_frame(0, bad)
        assert exc.value.code == "CASCADE_LIGHT_INVALID"
    with pytest.raises(cg.CascadeError) as exc:
        g.light_frame(2, (0.0, 0.0, -1.0))
    assert exc.value.code == "CASCADE_INDEX_INVALID"


def test_depth_offset_without_grazing_equals_base_bias():
    g = configured()
    assert g.depth_offset(0, (0.0, 0.0, -1.0)) == pytest.approx(0.002)
    assert g.depth_offset(1, (0.0, 0.0, 1.0)) == pytest.approx(0.002)
    with pytest.raises(cg.CascadeError) as exc:
        g.depth_offset(0, (0.0, 0.0, 0.0))
    assert exc.value.code == "CASCADE_LIGHT_INVALID"
    assert g.stats()["offsets"] == 2


def test_correct_seam_validates_arguments():
    g = configured()
    with pytest.raises(cg.CascadeError) as exc:
        g.correct_seam(2, 3, 10.0, 10.5, (0.0, 0.0, 1.0))
    assert exc.value.code == "CASCADE_INDEX_INVALID"
    with pytest.raises(cg.CascadeError) as exc:
        g.correct_seam(1, 0, 10.0, 10.5, (0.0, 0.0, 1.0))
    assert exc.value.code == "CASCADE_INDEX_INVALID"
    with pytest.raises(cg.CascadeError) as exc:
        g.correct_seam(0, 1, 10.0, 10.5, (0.0, 0.0, 1.0), weight=1.2)
    assert exc.value.code == "CASCADE_WEIGHT_INVALID"
    with pytest.raises(cg.CascadeError) as exc:
        g.correct_seam(0, 1, -1.0, 10.5, (0.0, 0.0, 1.0))
    assert exc.value.code == "CASCADE_DEPTH_INVALID"
    assert g.stats()["seams"] == 0


def test_stats_track_query_counters():
    g = configured()
    g.compute_splits(1.0, 101.0)
    g.select_cascade(10.0)
    g.select_cascade(60.0, screen_ratio=0.5)
    g.light_frame(0, (0.0, 0.0, -1.0))
    g.depth_offset(0, (0.0, 0.0, 1.0))
    with pytest.raises(cg.CascadeError):
        g.correct_seam(0, 1, 10.0, 10.5, (0.0, 0.0, 1.0), weight=-0.5)
    assert g.stats() == {"splits_computed": 2, "selections": 2, "matrices": 1,
                         "offsets": 1, "seams": 0, "restores": 0}


def test_snapshot_is_detached_and_restore_roundtrips():
    g = configured()
    state = g.snapshot()
    pristine = copy.deepcopy(state)
    assert set(state) == {"version", "near", "far", "splits", "counters"}
    state["splits"][0] = 999.0
    assert g.cascade_range(0) == pytest.approx((1.0, 51.0))
    clone = guard()
    with pytest.raises(cg.CascadeError) as exc:
        clone.cascade_index(10.0)
    assert exc.value.code == "CASCADE_NOT_CONFIGURED"
    clone.restore(pristine)
    assert clone.cascade_index(10.0) == 0
    assert clone.cascade_range(1) == pytest.approx((51.0, 101.0))
    assert clone.stats()["restores"] == 1


def test_restore_rejects_malformed_state():
    g = configured()
    counters = dict(ZERO_COUNTERS)
    counters["splits_computed"] = 1
    bad_states = [
        None,
        {},
        {"version": 2, "near": 1.0, "far": 101.0, "splits": [51.0, 101.0],
         "counters": dict(counters)},
        {"version": 1, "near": 0.0, "far": 101.0, "splits": [51.0, 101.0],
         "counters": dict(counters)},
        {"version": 1, "near": 1.0, "far": 101.0, "splits": [51.0],
         "counters": dict(counters)},
        {"version": 1, "near": 1.0, "far": 101.0, "splits": [101.0, 51.0],
         "counters": dict(counters)},
        {"version": 1, "near": 1.0, "far": 101.0, "splits": [51.0, 101.0],
         "counters": {"selections": 0}},
    ]
    for bad in bad_states:
        with pytest.raises(cg.CascadeError) as exc:
            g.restore(bad)
        assert exc.value.code == "SNAPSHOT_INVALID"
    assert g.cascade_range(0) == pytest.approx((1.0, 51.0))
    assert g.stats()["splits_computed"] == 1
