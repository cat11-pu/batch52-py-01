import pytest

import vbv_budget_planner as vbv

BUFFER = 1000000
BITRATE = 2000000


def planner(initial=0.9, low=0.1):
    unit = vbv.VbvBudgetPlanner()
    unit.configure(buffer_bits=BUFFER, bitrate_bps=BITRATE,
                   initial_fullness=initial, low_watermark=low)
    return unit


def test_configure_rejects_invalid_values():
    unit = vbv.VbvBudgetPlanner()
    bad = [
        dict(buffer_bits=0, bitrate_bps=BITRATE, initial_fullness=0.5),
        dict(buffer_bits=BUFFER, bitrate_bps=0, initial_fullness=0.5),
        dict(buffer_bits=BUFFER, bitrate_bps=BITRATE, initial_fullness=0.0),
        dict(buffer_bits=BUFFER, bitrate_bps=BITRATE, initial_fullness=1.5),
        dict(buffer_bits=BUFFER, bitrate_bps=BITRATE, initial_fullness=0.5,
             low_watermark=0.0),
    ]
    for kwargs in bad:
        with pytest.raises(vbv.VbvError) as info:
            unit.configure(**kwargs)
        assert info.value.code == "VBV_BAD_CONFIG"


def test_initial_fullness_is_a_ratio():
    unit = planner(initial=0.9)
    assert unit.buffer_level() == 900000
    assert unit.fullness_ratio() == pytest.approx(0.9)
    assert unit.capacity_bits() == BUFFER
    assert unit.low_watermark_bits() == 100000


def test_plan_frame_grants_wanted_and_updates_level():
    unit = planner()
    plan = unit.plan_frame(0, 40, 100000)
    assert plan.drained_bits == 80000
    assert plan.granted_bits == 100000
    assert plan.compressed is False
    assert plan.underflow is False
    assert plan.padding_bits == 0
    assert plan.buffer_after == 920000
    assert unit.buffer_level() == 920000


def test_plan_frame_caps_at_capacity_and_marks_compressed():
    unit = planner()
    plan = unit.plan_frame(0, 40, 850000)
    assert plan.granted_bits == 180000
    assert plan.compressed is True
    assert plan.buffer_after == 1000000
    assert unit.buffer_level() == 1000000


def test_plan_pads_to_low_watermark():
    unit = planner(initial=0.1)
    plan = unit.plan_frame(0, 40, 1000)
    assert plan.granted_bits == 1000
    assert plan.compressed is False
    assert plan.padding_bits == 79000
    assert unit.stats()["padding_bits"] == 79000


def test_plan_rejects_bad_duration():
    unit = planner()
    for value in (0, 10001):
        with pytest.raises(vbv.VbvError) as info:
            unit.plan_frame(0, value, 1000)
        assert info.value.code == "VBV_BAD_DURATION"


def test_plan_rejects_negative_wanted():
    unit = planner()
    with pytest.raises(vbv.VbvError) as info:
        unit.plan_frame(0, 40, -1)
    assert info.value.code == "VBV_BAD_WANTED"


def test_frame_index_must_increase():
    unit = planner()
    unit.plan_frame(2, 40, 1000)
    for value in (2, 1):
        with pytest.raises(vbv.VbvError) as info:
            unit.plan_frame(value, 40, 1000)
        assert info.value.code == "VBV_BAD_ORDER"
    assert unit.plan_frame(3, 40, 1000).frame_index == 3


def test_begin_segment_requires_increasing_ids():
    unit = planner()
    assert unit.segment_index() == 0
    unit.begin_segment(1)
    assert unit.segment_index() == 1
    for value in (1, 0):
        with pytest.raises(vbv.VbvError) as info:
            unit.begin_segment(value)
        assert info.value.code == "VBV_BAD_SEGMENT"


def test_stats_aggregate_counters():
    unit = planner()
    unit.plan_frame(0, 40, 100000)
    unit.plan_frame(1, 40, 850000)
    counters = unit.stats()
    assert counters["frames"] == 2
    assert counters["granted_bits"] == 260000
    assert counters["wanted_bits"] == 950000
    assert counters["compressed_frames"] == 1
    assert counters["padding_bits"] == 0


def test_fullness_ratio_matches_level():
    unit = planner(initial=0.25)
    assert unit.buffer_level() == 250000
    assert unit.fullness_ratio() == pytest.approx(0.25)


def test_underflow_is_reported_and_budget_still_granted():
    unit = planner(initial=0.01)
    plan = unit.plan_frame(0, 40, 300000)
    assert plan.underflow is True
    assert plan.granted_bits == 300000
    assert plan.compressed is False
    assert plan.buffer_after == 300000


def test_zero_wanted_still_drains():
    unit = planner()
    plan = unit.plan_frame(0, 40, 0)
    assert plan.granted_bits == 0
    assert plan.compressed is False
    assert plan.padding_bits == 0
    assert plan.buffer_after == 820000


def test_configure_resets_counters_and_level():
    unit = planner()
    unit.plan_frame(0, 40, 100000)
    unit.configure(buffer_bits=BUFFER, bitrate_bps=BITRATE, initial_fullness=0.5)
    assert unit.stats()["frames"] == 0
    assert unit.buffer_level() == 500000


def test_accessors_and_drain_helper():
    unit = planner()
    assert unit.capacity_bits() == BUFFER
    assert unit.bitrate_bps() == BITRATE
    assert unit.low_watermark_bits() == 100000
    assert unit.drain_for(40) == 80000
    assert unit.drain_for(1000) == 2000000
