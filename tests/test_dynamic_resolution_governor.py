import math

import pytest

import dynamic_resolution_governor as drg


def governor(**kwargs):
    return drg.DynamicResolutionGovernor(**kwargs)


def test_initial_state_is_full_resolution():
    g = governor()
    assert g.current_scale() == pytest.approx(1.0)
    assert g.current_level() == 0
    assert g.render_size() == (3840, 2160)
    assert g.ui_size() == (3840, 2160)
    assert g.history_frames() == 0


def test_single_over_budget_sample_does_not_downgrade():
    g = governor()
    decision = g.submit_frame(20.0)
    assert decision.changed is False
    assert decision.scale == pytest.approx(1.0)
    assert g.current_level() == 0


def test_consecutive_over_budget_downgrades_one_level():
    g = governor()
    g.submit_frame(20.0)
    g.submit_frame(20.0)
    decision = g.submit_frame(20.0)
    assert decision.changed is True
    assert decision.history_reset is True
    assert g.current_level() == 1
    assert 0.0 < g.current_scale() < 1.0
    assert g.history_frames() == 0


def test_under_budget_samples_do_not_upgrade_immediately():
    g = governor(scales=(1.0, 0.8), downgrade_frames=1, upgrade_frames=4)
    g.submit_frame(20.0)
    assert g.current_level() == 1
    for _ in range(3):
        assert g.submit_frame(10.0).changed is False
    assert g.current_level() == 1
    decision = g.submit_frame(10.0)
    assert decision.changed is True
    assert g.current_level() == 0
    assert g.current_scale() == pytest.approx(1.0)


def test_direction_flip_resets_consecutive_counter():
    g = governor()
    g.submit_frame(20.0)
    g.submit_frame(20.0)
    g.submit_frame(10.0)
    g.submit_frame(20.0)
    g.submit_frame(20.0)
    assert g.current_level() == 0
    decision = g.submit_frame(20.0)
    assert decision.changed is True
    assert g.current_level() == 1


def test_scale_bounds_are_clamped():
    g = governor()
    for _ in range(40):
        g.submit_frame(30.0)
    assert g.current_level() == 5
    assert g.current_scale() == pytest.approx(0.5)
    for _ in range(40):
        g.submit_frame(5.0)
    assert g.current_level() == 0
    assert g.current_scale() == pytest.approx(1.0)


def test_output_size_changes_render_and_ui_size():
    g = governor(native_width=800, native_height=600)
    assert g.render_size() == (800, 600)
    g.set_output_size(1920, 1080)
    assert g.render_size() == (1920, 1080)
    assert g.ui_size() == (1920, 1080)
    for bad in ((0, 100), (100, 0), (-5, 100)):
        with pytest.raises(drg.DynamicResolutionError) as exc:
            g.set_output_size(*bad)
        assert exc.value.code == "DR_INVALID_SIZE"


def test_history_resets_when_scale_changes():
    g = governor()
    g.submit_frame(10.0)
    g.submit_frame(10.0)
    assert g.history_frames() == 2
    g.submit_frame(20.0)
    g.submit_frame(20.0)
    decision = g.submit_frame(20.0)
    assert decision.history_reset is True
    assert g.history_frames() == 0
    assert g.stats()["resets"] == 1


def test_invalid_gpu_sample_is_rejected():
    g = governor()
    for bad in (-1.0, 0.0, math.nan, math.inf):
        with pytest.raises(drg.DynamicResolutionError) as exc:
            g.submit_frame(bad)
        assert exc.value.code == "DR_INVALID_SAMPLE"
    assert g.current_level() == 0
    assert g.stats()["samples"] == 0


def test_invalid_configuration_is_rejected_on_use():
    cases = [
        dict(target_frame_ms=0.0),
        dict(downgrade_frames=0),
        dict(upgrade_frames=0),
        dict(scales=(0.5, 0.8, 1.0)),
        dict(scales=(1.2, 0.5)),
        dict(scales=(1.0,)),
        dict(scales=(1.0, 0.0)),
    ]
    for kwargs in cases:
        with pytest.raises(drg.DynamicResolutionError) as exc:
            governor(**kwargs).submit_frame(10.0)
        assert exc.value.code == "DR_INVALID_CONFIG"


def test_target_frame_time_updates_judgement():
    g = governor()
    with pytest.raises(drg.DynamicResolutionError) as exc:
        g.set_target_frame_ms(0.0)
    assert exc.value.code == "DR_INVALID_CONFIG"
    g.set_target_frame_ms(33.0)
    for _ in range(5):
        g.submit_frame(20.0)
    assert g.current_level() == 0


def test_snapshot_restore_roundtrip():
    g = governor(downgrade_frames=1, upgrade_frames=2)
    g.submit_frame(20.0)
    g.submit_frame(20.0)
    state = g.snapshot()
    other = governor()
    other.restore(state)
    assert other.current_level() == 2
    assert other.render_size() == g.render_size()
    assert other.stats() == g.stats()


def test_invalid_snapshot_leaves_state_untouched():
    g = governor()
    g.submit_frame(20.0)
    before = g.stats()
    state = g.snapshot()
    state["level"] = 99
    with pytest.raises(drg.DynamicResolutionError) as exc:
        g.restore(state)
    assert exc.value.code == "DR_SNAPSHOT_INVALID"
    assert g.stats() == before
    with pytest.raises(drg.DynamicResolutionError) as exc:
        g.restore({"level": 0})
    assert exc.value.code == "DR_SNAPSHOT_INVALID"


def test_stats_reports_initial_ladder():
    g = governor()
    g.submit_frame(10.0)
    stats = g.stats()
    assert stats["samples"] == 1
    assert stats["resets"] == 0
    assert stats["level"] == 0
    assert stats["scale"] == pytest.approx(1.0)
    assert stats["native_width"] == 3840
    assert stats["native_height"] == 2160


def test_stats_track_samples_and_changes():
    g = governor(downgrade_frames=2, upgrade_frames=2)
    g.submit_frame(20.0)
    g.submit_frame(20.0)
    g.submit_frame(10.0)
    g.submit_frame(10.0)
    stats = g.stats()
    assert stats["samples"] == 4
    assert stats["downgrades"] == 1
    assert stats["upgrades"] == 1
    assert stats["resets"] == 2
    assert stats["level"] == 0
