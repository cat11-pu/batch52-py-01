import pytest

import path_tracer_sample_budget as pt


def budget(**kwargs):
    return pt.PathTracerBudget(**kwargs)


def test_allocate_splits_budget_exactly():
    alloc = budget().allocate(1000, 1000, budget=1000000)
    assert alloc.width == 1000
    assert alloc.height == 1000
    assert alloc.samples == 1
    assert alloc.total == 1000000
    assert alloc.budget == 1000000
    assert alloc.clamped == "none"


def test_allocate_clamps_to_minimum_samples():
    alloc = budget().allocate(1000, 1000, budget=500000)
    assert alloc.samples == 1
    assert alloc.total == 1000000
    assert alloc.clamped == "min"


def test_allocate_clamps_to_maximum_samples():
    alloc = budget().allocate(100, 100, budget=1000000000)
    assert alloc.samples == 1024
    assert alloc.total == 1024 * 10000
    assert alloc.clamped == "max"


def test_allocate_rejects_invalid_dimensions_or_budget():
    tracer = budget()
    for width, height, amount in ((0, 10, 1000), (10, -1, 1000), (10, 10, -5)):
        with pytest.raises(pt.PathTracerError) as exc:
            tracer.allocate(width, height, budget=amount)
        assert exc.value.code == "PATH_INVALID_ALLOCATION"


def test_seed_for_pixel_is_stable_and_distinct():
    tracer = budget()
    seed = tracer.seed_for_pixel(1, 2, 3)
    assert isinstance(seed, int)
    assert seed >= 0
    assert seed == tracer.seed_for_pixel(1, 2, 3)
    assert tracer.seed_for_pixel(1, 2, 4) != seed
    assert tracer.seed_for_pixel(1, 3, 3) != seed


def test_trace_before_roulette_keeps_weight():
    result = budget().trace_path(depth=2, survival=0.5, roll=0.99, weight=2.0)
    assert result.terminated is False
    assert result.bounces == 2
    assert result.roulette_at is None
    assert result.weight == pytest.approx(2.0)


def test_trace_terminates_when_roll_reaches_survival():
    result = budget().trace_path(depth=8, survival=0.25, roll=0.9)
    assert result.terminated is True
    assert result.bounces == 8
    assert result.roulette_at == 8


def test_trace_survives_when_roll_below_survival():
    result = budget().trace_path(depth=8, survival=0.25, roll=0.1)
    assert result.terminated is False
    assert result.bounces == 8
    assert result.roulette_at == 8


def test_accumulate_uses_weighted_average():
    tracer = budget()
    first = tracer.accumulate(0, 0, 10.0)
    assert first.value == pytest.approx(10.0)
    assert first.samples == 1
    second = tracer.accumulate(0, 0, 20.0, weight=3)
    assert second.value == pytest.approx(17.5)
    assert second.samples == 4


def test_pixels_are_independent_and_start_empty():
    tracer = budget()
    tracer.accumulate(1, 1, 5.0)
    untouched = tracer.pixel(0, 0)
    assert untouched.value == pytest.approx(0.0)
    assert untouched.samples == 0
    touched = tracer.pixel(1, 1)
    assert touched.value == pytest.approx(5.0)
    assert touched.samples == 1


def test_clamp_firefly_caps_bright_samples():
    tracer = budget()
    assert tracer.clamp_firefly(100.0) == pytest.approx(50.0)
    assert tracer.clamp_firefly(50.0) == pytest.approx(50.0)
    assert tracer.clamp_firefly(30.0) == pytest.approx(30.0)
    with pytest.raises(pt.PathTracerError) as exc:
        tracer.clamp_firefly(-1.0)
    assert exc.value.code == "PATH_INVALID_ARGUMENT"


def test_camera_and_scene_changes_reset_buffer():
    tracer = budget()
    tracer.accumulate(0, 0, 10.0)
    assert tracer.set_camera(7) is True
    assert tracer.current_camera() == 7
    assert tracer.pixel(0, 0).samples == 0
    assert tracer.set_camera(7) is False
    tracer.accumulate(0, 0, 3.0)
    assert tracer.set_scene(2) is True
    assert tracer.current_scene() == 2
    assert tracer.pixel(0, 0).samples == 0
    assert tracer.set_scene(2) is False
    assert tracer.stats()["resets"] == 2


def test_snapshot_restore_roundtrip():
    tracer = budget()
    tracer.accumulate(0, 0, 10.0)
    tracer.accumulate(1, 1, 4.0, weight=2)
    tracer.set_camera(3)
    state = tracer.snapshot()
    other = budget()
    other.restore(state)
    assert other.pixel(0, 0) == tracer.pixel(0, 0)
    assert other.pixel(1, 1) == tracer.pixel(1, 1)
    assert other.current_camera() == 3
    assert other.stats() == tracer.stats()


def test_invalid_parameters_are_rejected():
    with pytest.raises(pt.PathTracerError) as exc:
        budget(max_depth=0).trace_path(depth=1)
    assert exc.value.code == "PATH_INVALID_ARGUMENT"
    with pytest.raises(pt.PathTracerError) as exc:
        budget(rr_start_depth=-1).trace_path(depth=1)
    assert exc.value.code == "PATH_INVALID_ARGUMENT"
    with pytest.raises(pt.PathTracerError) as exc:
        budget().trace_path(depth=1, survival=0.0)
    assert exc.value.code == "PATH_INVALID_ARGUMENT"
    with pytest.raises(pt.PathTracerError) as exc:
        budget().trace_path(depth=1, roll=1.0)
    assert exc.value.code == "PATH_INVALID_ARGUMENT"
    with pytest.raises(pt.PathTracerError) as exc:
        budget(firefly_threshold=0.0).clamp_firefly(1.0)
    assert exc.value.code == "PATH_INVALID_ARGUMENT"


def test_invalid_snapshot_leaves_state_untouched():
    tracer = budget()
    tracer.accumulate(0, 0, 5.0)
    state = tracer.snapshot()
    state["camera_id"] = "x"
    with pytest.raises(pt.PathTracerError) as exc:
        tracer.restore(state)
    assert exc.value.code == "PATH_SNAPSHOT_INVALID"
    assert tracer.pixel(0, 0).value == pytest.approx(5.0)
    with pytest.raises(pt.PathTracerError) as exc:
        tracer.restore({"camera_id": 0})
    assert exc.value.code == "PATH_SNAPSHOT_INVALID"
