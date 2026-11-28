import pytest

import gop_structure_planner as gsp

FramePlan = gsp.FramePlan
GopStructureError = gsp.GopStructureError
Planner = gsp.GopStructurePlanner


def planner(**kwargs):
    options = dict(keyframe_interval=60, max_b=1, pyramid_depth=1,
                   ref_frames=2, closed_gop=True)
    options.update(kwargs)
    return Planner(**options)


def test_default_pattern_builds_b_then_p_runs():
    p = planner(keyframe_interval=60, max_b=1)
    assert p.frame_types(8) == ["I", "B", "P", "B", "P", "B", "P", "B"]


def test_plan_covers_every_frame_in_order():
    p = planner()
    frames = p.plan(5)
    assert [f.index for f in frames] == [0, 1, 2, 3, 4]
    assert all(isinstance(f, FramePlan) for f in frames)
    assert [f.frame_type for f in frames] == ["I", "B", "P", "B", "P"]
    assert frames[0].gop == 0


def test_segment_starts_force_idr_and_new_gop():
    p = planner()
    frames = p.plan(10, segment_starts=[7, 4, 4])
    assert frames[4].frame_type == "I"
    assert frames[7].frame_type == "I"
    assert [f.gop for f in frames] == [0, 0, 0, 0, 1, 1, 1, 2, 2, 2]


def test_keyframe_interval_inserts_idr_without_scene_cut():
    p = planner(keyframe_interval=4, max_b=0)
    assert p.frame_types(10) == [
        "I", "P", "P", "P", "I", "P", "P", "P", "I", "P",
    ]


def test_zero_max_b_has_no_b_frames():
    p = planner(keyframe_interval=3, max_b=0)
    types = p.frame_types(7)
    assert "B" not in types
    assert types == ["I", "P", "P", "I", "P", "P", "I"]


def test_b_levels_stay_within_effective_depth():
    p = planner(max_b=3, pyramid_depth=3, ref_frames=4)
    frames = p.plan(6)
    levels = [f.level for f in frames if f.frame_type == "B"]
    assert levels
    assert max(levels) == 3
    assert min(levels) >= 1


def test_anchor_dts_offsets_advance_with_b_depth():
    p = planner(keyframe_interval=4, max_b=1, pyramid_depth=1, ref_frames=2)
    frames = p.plan(8)
    assert frames[0].dts == 0
    assert frames[2].dts == 3
    assert frames[4].dts == 6
    assert frames[6].dts == 9


def test_configure_switches_pattern_and_clears_plan():
    p = planner(keyframe_interval=60, max_b=1)
    assert p.frame_types(4) == ["I", "B", "P", "B"]
    p.configure(keyframe_interval=4, max_b=0)
    assert p.frame_types(6) == ["I", "P", "P", "P", "I", "P"]


def test_open_gop_marks_leading_b_disposable():
    p = planner(max_b=1, closed_gop=False)
    frames = p.plan(8)
    assert [f.disposable for f in frames] == [
        False, True, False, False, False, False, False, False,
    ]


def test_closed_gop_marks_nothing_disposable():
    p = planner(max_b=2, closed_gop=True)
    assert not any(f.disposable for f in p.plan(10))


def test_invalid_configuration_rejected():
    with pytest.raises(GopStructureError):
        Planner(keyframe_interval=0)
    with pytest.raises(GopStructureError):
        Planner(max_b=-1)
    with pytest.raises(GopStructureError):
        planner().configure(pyramid_depth=0)


def test_negative_frame_count_rejected():
    with pytest.raises(GopStructureError):
        planner().plan(-1)


def test_segment_start_out_of_range_rejected():
    p = planner()
    with pytest.raises(GopStructureError):
        p.plan(10, segment_starts=[10])
    with pytest.raises(GopStructureError):
        p.plan(10, segment_starts=[-1])


def test_snapshot_restore_replays_identical_plan():
    p = planner(keyframe_interval=5, max_b=2, pyramid_depth=2,
                ref_frames=4, closed_gop=False)
    expected = p.plan(13, segment_starts=[6])
    state = p.snapshot()
    clone = Planner()
    clone.restore(state)
    assert clone.plan(13, segment_starts=[6]) == expected


def test_stats_reports_frame_and_gop_counts():
    p = planner(keyframe_interval=60, max_b=1)
    p.plan(8)
    result = p.stats()
    assert result["frames"] == 8
    assert result["gops"] == 1
    assert result["b_frames"] == 4
    assert result["idr_frames"] == 1
    assert result["max_dts"] == 11
