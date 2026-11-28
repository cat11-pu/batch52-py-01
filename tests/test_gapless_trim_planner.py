import pytest

import gapless_trim_planner as gtp

GaplessError = gtp.GaplessError
Planner = gtp.GaplessTrimPlanner


def planner(**kwargs):
    options = dict(encoder_delay=0, padding=0, sample_rate=44100)
    options.update(kwargs)
    return Planner(**options)


def test_plan_default_window_excludes_delay_and_padding():
    p = planner(encoder_delay=1024, padding=576, sample_rate=44100)
    result = p.plan(48000)
    assert result.start_sample == 1024
    assert result.end_sample == 47424
    assert result.output_samples == 46400


def test_plan_zero_delay_and_padding_keeps_everything():
    result = planner().plan(1000)
    assert (result.start_sample, result.end_sample) == (0, 1000)
    assert result.output_samples == 1000


def test_plan_explicit_trim_inside_window():
    result = planner().plan(1000, trim=(100, 900))
    assert (result.start_sample, result.end_sample) == (100, 900)
    assert result.output_samples == 800


def test_plan_clamps_trim_start_to_encoder_delay():
    result = planner(encoder_delay=1024).plan(4000, trim=(0, 4000))
    assert result.start_sample == 1024
    assert result.end_sample == 4000
    assert result.output_samples == 2976


def test_plan_empty_window_collapses_to_zero():
    result = planner(encoder_delay=1024).plan(1000, trim=(0, 500))
    assert result.output_samples == 0


def test_plan_rejects_negative_decoded_samples():
    with pytest.raises(GaplessError):
        planner().plan(-1)


def test_plan_rejects_reversed_trim():
    with pytest.raises(GaplessError):
        planner().plan(1000, trim=(900, 100))


def test_plan_rejects_trim_beyond_decoded_length():
    with pytest.raises(GaplessError):
        planner().plan(1000, trim=(0, 2000))


def test_rebase_rejects_non_increasing_timestamps():
    p = planner()
    with pytest.raises(GaplessError):
        p.rebase([5, 5])
    with pytest.raises(GaplessError):
        p.rebase([10, 5])
    with pytest.raises(GaplessError):
        p.rebase([])


def test_declared_delay_returns_known_value():
    p = planner()
    assert p.declared_delay(0) == 0
    assert p.declared_delay(1024) == 1024


def test_split_frames_keeps_partial_tail():
    p = planner()
    assert p.split_frames(1000, 480) == [480, 480, 40]
    assert p.split_frames(960, 480) == [480, 480]
    assert p.split_frames(100, 480) == [100]


def test_split_frames_rejects_bad_frame_size():
    p = planner()
    with pytest.raises(GaplessError):
        p.split_frames(100, 0)
    with pytest.raises(GaplessError):
        p.split_frames(-1, 480)


def test_chain_keeps_segments_contiguous():
    p = planner(encoder_delay=1024, padding=576)
    plans = p.chain([48000, 48000])
    assert len(plans) == 2
    assert plans[0].output_samples == 46400
    assert plans[1].start_sample == 1024
    assert plans[1].output_samples == 46400
    assert plans[1].first_timestamp == (
        plans[0].first_timestamp + plans[0].output_samples
    )


def test_plan_duration_ms_matches_sample_rate():
    result = planner(sample_rate=48000).plan(4800)
    assert result.duration_ms == pytest.approx(100.0)


def test_stats_counts_plans_and_samples():
    p = planner()
    p.plan(1000)
    p.plan(2000)
    result = p.stats()
    assert result["plans"] == 2
    assert result["samples_in"] == 3000
    assert result["samples_out"] == 3000
