import pytest

import shot_boundary_detector as shot

A = (10.0, 20.0, 30.0)
B = (13.0, 22.0, 26.0)
C = (0.0, 0.0, 0.0)


def detector(**kwargs):
    unit = shot.ShotBoundaryDetector()
    base = dict(window=4, coefficient=3.0, min_shot_frames=2)
    base.update(kwargs)
    unit.configure(**base)
    return unit


def feed(unit, start, signature, count):
    for offset in range(count):
        unit.add_frame(start + offset, signature)


def test_signature_distance_is_mean_abs_diff():
    assert shot.ShotBoundaryDetector.signature_distance(A, B) == pytest.approx(3.0)
    assert shot.ShotBoundaryDetector.signature_distance(B, A) == pytest.approx(3.0)
    assert shot.ShotBoundaryDetector.signature_distance(A, A) == 0.0


def test_signature_distance_rejects_bad_shape():
    for pair in (((1.0, 2.0), (1.0, 2.0, 3.0)), (("a", 1.0, 2.0), (1.0, 2.0, 3.0))):
        with pytest.raises(shot.ShotError) as info:
            shot.ShotBoundaryDetector.signature_distance(*pair)
        assert info.value.code == "SHOT_BAD_SIGNATURE"


def test_configure_rejects_bad_values():
    unit = shot.ShotBoundaryDetector()
    bad = [
        dict(window=1, coefficient=3.0, min_shot_frames=2),
        dict(window=4, coefficient=0.0, min_shot_frames=2),
        dict(window=4, coefficient=3.0, min_shot_frames=0),
    ]
    for kwargs in bad:
        with pytest.raises(shot.ShotError) as info:
            unit.configure(**kwargs)
        assert info.value.code == "SHOT_BAD_CONFIG"


def test_static_stream_has_no_boundary():
    unit = detector()
    feed(unit, 0, A, 8)
    assert unit.boundaries() == []
    assert unit.scene_count() == 1
    assert unit.last_scene() == 1


def test_cut_after_scene_change():
    unit = detector()
    feed(unit, 0, A, 5)
    feed(unit, 5, B, 5)
    found = unit.boundaries()
    assert len(found) == 1
    assert found[0].frame_index == 5
    assert found[0].scene == 2
    assert found[0].kind == "cut"
    assert found[0].distance == pytest.approx(3.0)


def test_scene_numbering_across_three_scenes():
    unit = detector()
    feed(unit, 0, A, 5)
    feed(unit, 5, B, 5)
    feed(unit, 10, C, 5)
    found = unit.boundaries()
    assert [item.frame_index for item in found] == [5, 10]
    assert [item.scene for item in found] == [2, 3]
    assert unit.scene_count() == 3
    assert unit.last_scene() == 3
    assert found[1].distance == pytest.approx(61.0 / 3.0)


def test_distances_track_each_transition():
    unit = detector()
    feed(unit, 0, A, 5)
    feed(unit, 5, B, 5)
    assert unit.distances() == [0.0, 0.0, 0.0, 0.0,
                                pytest.approx(3.0), 0.0, 0.0, 0.0, 0.0]


def test_window_stats_reset_after_cut():
    unit = detector()
    feed(unit, 0, A, 5)
    feed(unit, 5, B, 5)
    stats = unit.window_stats()
    assert stats["count"] == 4
    assert stats["mean"] == 0.0
    assert stats["std"] == 0.0


def test_frame_gap_records_reset_boundary():
    unit = detector()
    unit.add_frame(10, A)
    unit.add_frame(11, A)
    unit.add_frame(13, A)
    found = unit.boundaries()
    assert len(found) == 1
    assert found[0].kind == "reset"
    assert found[0].frame_index == 13
    assert found[0].distance == 0.0
    assert unit.window_stats()["count"] == 0
    unit.add_frame(14, A)
    assert unit.window_stats()["count"] == 1
    assert unit.scene_count() == 2


def test_frame_index_must_increase():
    unit = detector()
    unit.add_frame(5, A)
    for value in (5, 4):
        with pytest.raises(shot.ShotError) as info:
            unit.add_frame(value, A)
        assert info.value.code == "SHOT_BAD_ORDER"


def test_add_frame_rejects_non_finite_component():
    unit = detector()
    bad = [(float("nan"), 0.0, 0.0), (float("inf"), 0.0, 0.0), ("x", 0.0, 0.0)]
    for signature in bad:
        with pytest.raises(shot.ShotError) as info:
            unit.add_frame(0, signature)
        assert info.value.code == "SHOT_BAD_SIGNATURE"


def test_reset_clears_state():
    unit = detector()
    feed(unit, 0, A, 5)
    feed(unit, 5, B, 5)
    unit.reset()
    assert unit.boundaries() == []
    assert unit.distances() == []
    assert unit.scene_count() == 0
    assert unit.last_scene() == 0
    assert unit.window_stats()["count"] == 0
    assert unit.stats() == {"frames": 0, "cuts": 0, "gradual": 0, "resets": 0}


def test_stats_counts_frames_cuts_resets():
    unit = detector()
    feed(unit, 0, A, 5)
    feed(unit, 5, B, 5)
    unit.add_frame(20, A)
    unit.add_frame(21, A)
    counters = unit.stats()
    assert counters["frames"] == 12
    assert counters["cuts"] == 1
    assert counters["resets"] == 1


def test_boundaries_call_is_idempotent():
    unit = detector()
    feed(unit, 0, A, 5)
    feed(unit, 5, B, 5)
    first = unit.boundaries()
    second = unit.boundaries()
    assert first == second
    assert unit.scene_count() == 2


def test_coefficient_controls_sensitivity():
    values = [(0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0),
              (1.0, 1.0, 1.0), (0.0, 0.0, 0.0)]
    sensitive = detector(coefficient=3.0)
    for index, signature in enumerate(values):
        sensitive.add_frame(index, signature)
    for index in range(5, 9):
        sensitive.add_frame(index, (50.0, 50.0, 50.0))
    assert len(sensitive.boundaries()) == 1

    tolerant = detector(coefficient=1000.0)
    for index, signature in enumerate(values):
        tolerant.add_frame(index, signature)
    for index in range(5, 9):
        tolerant.add_frame(index, (50.0, 50.0, 50.0))
    assert tolerant.boundaries() == []
