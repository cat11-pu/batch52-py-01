import pytest

import grain_synthesis_scheduler as gss

GrainError = gss.GrainError
Scheduler = gss.GrainSynthesisScheduler


def grain(**kwargs):
    options = dict(seed=7, tile=32, intensity=0.2, chroma=0.5)
    options.update(kwargs)
    return Scheduler(**options)


def test_frame_grain_shape_and_intensity_range():
    sched = grain(seed=11, tile=16, intensity=0.2)
    values = sched.frame_grain("cam-a", 42, 40, 30)
    assert len(values) == 40 * 30
    assert all(isinstance(v, float) for v in values)
    assert max(abs(v) for v in values) <= 0.2
    assert any(v != 0.0 for v in values)


def test_frame_grain_roughly_zero_mean():
    sched = grain(seed=3, intensity=0.2)
    values = sched.frame_grain("cam-a", 7, 64, 64)
    mean = sum(values) / len(values)
    assert abs(mean) <= 0.1 * 0.2


def test_different_frames_produce_different_grain():
    sched = grain()
    first = sched.frame_grain("cam-a", 999, 24, 24)
    second = sched.frame_grain("cam-a", 1000, 24, 24)
    assert first != second


def test_different_streams_produce_different_grain():
    sched = grain()
    left = sched.frame_grain("cam-a", 5, 24, 24)
    right = sched.frame_grain("cam-b", 5, 24, 24)
    assert left != right


def test_seed_for_stays_in_unsigned_range():
    sched = grain(seed=21)
    value = sched.seed_for("cam-a", 5)
    assert isinstance(value, int)
    assert 0 <= value < 2 ** 64
    assert value != sched.seed_for("cam-a", 6)
    assert value != sched.seed_for("cam-b", 5)


def test_invalid_dimensions_rejected():
    sched = grain()
    with pytest.raises(GrainError):
        sched.frame_grain("cam-a", 0, 0, 10)
    with pytest.raises(GrainError):
        sched.frame_grain("cam-a", 0, 10, -1)
    with pytest.raises(GrainError):
        sched.frame_grain("cam-a", -1, 10, 10)


def test_empty_stream_rejected():
    sched = grain()
    with pytest.raises(GrainError):
        sched.frame_grain("", 0, 10, 10)


def test_chroma_layer_is_separate():
    sched = grain(chroma=0.5)
    luma = sched.frame_grain("cam-a", 12, 32, 32)
    chroma = sched.chroma_grain("cam-a", 12, 32, 32)
    assert len(chroma) == 32 * 32
    assert max(abs(v) for v in chroma) <= 0.5
    assert chroma != luma


def test_chroma_zero_disables_layer():
    sched = grain(chroma=0.0)
    chroma = sched.chroma_grain("cam-a", 3, 16, 16)
    assert len(chroma) == 16 * 16
    assert all(v == 0.0 for v in chroma)


def test_tile_offsets_cover_grid():
    sched = grain(tile=32)
    offsets = sched.tile_offsets(100, 50)
    expected = {
        (0, 0), (32, 0), (64, 0), (96, 0),
        (0, 32), (32, 32), (64, 32), (96, 32),
    }
    assert len(offsets) == 8
    assert set(offsets) == expected
    assert offsets[0] == (0, 0)


def test_tile_offsets_smaller_than_tile():
    sched = grain(tile=64)
    assert sched.tile_offsets(10, 10) == [(0, 0)]


def test_configure_changes_tile_grid():
    sched = grain(tile=64)
    sched.configure(tile=16)
    offsets = sched.tile_offsets(40, 40)
    assert len(offsets) == 9
    assert (16, 0) in offsets
    assert (32, 32) in offsets


def test_luma_plane_length_mismatch_rejected():
    sched = grain()
    with pytest.raises(GrainError):
        sched.frame_grain("cam-a", 1, 4, 4, luma=[10.0] * 15)


def test_stats_counts_renders_and_pixels():
    sched = grain(tile=4)
    sched.frame_grain("cam-a", 0, 8, 8)
    sched.frame_grain("cam-a", 1, 8, 8)
    result = sched.stats()
    assert result["renders"] == 2
    assert result["pixels"] == 128
    assert result["tiles"] == 8


def test_snapshot_restore_keeps_configuration_and_stats():
    sched = grain(seed=9, tile=8, intensity=0.1, chroma=0.25)
    sched.frame_grain("cam-a", 1, 8, 8)
    state = sched.snapshot()
    clone = Scheduler()
    clone.restore(state)
    assert clone.tile_offsets(20, 20) == sched.tile_offsets(20, 20)
    assert clone.stats() == sched.stats()
