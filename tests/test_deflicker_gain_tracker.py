import pytest

import deflicker_gain_tracker as dgt

DeflickerError = dgt.DeflickerError
Tracker = dgt.DeflickerGainTracker


def tracker(**kwargs):
    options = dict(ema_alpha=0.2, min_gain=0.5, max_gain=4.0,
                   fade_window=3, min_pixels=64, black_luma=8.0)
    options.update(kwargs)
    return Tracker(**options)


def test_median_target_over_odd_sample_count():
    t = tracker()
    t.add_frame(0, 100.0, 1000)
    t.add_frame(1, 80.0, 1000)
    t.add_frame(2, 60.0, 1000)
    assert t.target_luma() == pytest.approx(80.0)


def test_median_target_over_even_sample_count():
    t = tracker()
    for index, luma in enumerate([100.0, 80.0, 60.0, 20.0]):
        t.add_frame(index, luma, 1000)
    assert t.target_luma() == pytest.approx(70.0)


def test_samples_are_recorded_in_order():
    t = tracker()
    t.add_frame(0, 100.0, 1000)
    t.add_frame(1, 80.0, 1000)
    t.add_frame(2, 60.0, 1000)
    assert t.samples() == [100.0, 80.0, 60.0]


def test_fixed_target_overrides_median():
    t = tracker()
    t.set_target(120.0)
    t.add_frame(0, 100.0, 1000)
    assert t.target_luma() == pytest.approx(120.0)
    t.clear_target()
    assert t.target_luma() == pytest.approx(100.0)


def test_gain_clamped_to_max_after_many_dark_frames():
    t = tracker()
    t.set_target(120.0)
    t.add_frame(0, 120.0, 1000)
    gain = 0.0
    for index in range(1, 21):
        gain = t.add_frame(index, 10.0, 1000)
    assert 3.9 <= gain <= 4.0


def test_gain_clamped_to_min_after_many_bright_frames():
    t = tracker()
    t.set_target(40.0)
    t.add_frame(0, 40.0, 1000)
    gain = 0.0
    for index in range(1, 21):
        gain = t.add_frame(index, 250.0, 1000)
    assert 0.5 <= gain <= 0.55


def test_dark_frame_after_warmup_is_brightened():
    t = tracker()
    t.set_target(120.0)
    t.add_frame(0, 120.0, 1000)
    gain = 0.0
    for index in range(1, 9):
        gain = t.add_frame(index, 80.0, 1000)
    assert gain > 1.0


def test_bright_frame_after_warmup_is_darkened():
    t = tracker()
    t.set_target(40.0)
    t.add_frame(0, 40.0, 1000)
    gain = 1.0
    for index in range(1, 9):
        gain = t.add_frame(index, 60.0, 1000)
    assert 0.5 <= gain < 1.0


def test_gain_for_frame_returns_recorded_value():
    t = tracker()
    first = t.add_frame(0, 100.0, 1000)
    second = t.add_frame(1, 90.0, 1000)
    assert t.gain_for_frame(0) == pytest.approx(first)
    assert t.gain_for_frame(1) == pytest.approx(second)


def test_stats_counts_valid_frames():
    t = tracker()
    t.add_frame(0, 100.0, 1000)
    t.add_frame(1, 90.0, 1000)
    t.add_frame(2, 80.0, 1000)
    result = t.stats()
    assert result["frames"] == 3
    assert result["corrected"] == 3
    assert result["skipped_fade"] == 0
    assert result["skipped_dark"] == 0
    assert result["skipped_small"] == 0


def test_frame_count_tracks_frames():
    t = tracker()
    assert t.frame_count() == 0
    t.add_frame(0, 100.0, 1000)
    t.add_frame(1, 90.0, 1000)
    assert t.frame_count() == 2


def test_invalid_frame_inputs_rejected():
    t = tracker()
    with pytest.raises(DeflickerError):
        t.add_frame(-1, 100.0, 1000)
    with pytest.raises(DeflickerError):
        t.add_frame(0, -1.0, 1000)
    with pytest.raises(DeflickerError):
        t.add_frame(0, 100.0, -5)


def test_snapshot_restore_continues_gain_state():
    t = tracker()
    t.add_frame(0, 120.0, 1000)
    t.add_frame(1, 100.0, 1000)
    state = t.snapshot()
    clone = Tracker()
    clone.restore(state)
    left = t.add_frame(2, 90.0, 1000)
    right = clone.add_frame(2, 90.0, 1000)
    assert right == pytest.approx(left)


def test_invalid_configuration_rejected():
    with pytest.raises(DeflickerError):
        Tracker(ema_alpha=1.5)
    with pytest.raises(DeflickerError):
        tracker().configure(min_gain=5.0, max_gain=1.0)


def test_reset_clears_samples_and_stats():
    t = tracker()
    t.add_frame(0, 100.0, 1000)
    t.add_frame(1, 90.0, 1000)
    t.reset()
    assert t.frame_count() == 0
    assert t.samples() == []
    result = t.stats()
    assert result["frames"] == 0
    assert result["corrected"] == 0
