import math

import pytest

import parallax_height_sampler as px


def sampler(**kwargs):
    return px.ParallaxHeightSampler(**kwargs)


def test_step_count_grows_towards_grazing():
    s = sampler()
    assert [s.step_count(c) for c in (1.0, 0.5, 0.25)] == [8, 16, 32]


def test_grazing_fade_is_monotonic():
    s = sampler()
    assert s.fade_for_angle(1.0) == pytest.approx(1.0)
    assert s.fade_for_angle(0.0) == pytest.approx(0.0)
    values = [s.fade_for_angle(c) for c in (1.0, 0.8, 0.6, 0.4, 0.2, 0.0)]
    assert all(values[i] >= values[i + 1] for i in range(len(values) - 1))
    assert all(0.0 <= value <= 1.0 for value in values)


def test_sample_misses_flat_zero_height():
    s = sampler()
    result = s.sample(0.5, 0.5, [0.0] * 64, 8, 8)
    assert result.hit is False
    assert result.steps == 8
    assert result.u == pytest.approx(0.5)
    assert result.v == pytest.approx(0.5)
    assert isinstance(result.mip, int)


def test_sample_hits_flat_full_height_on_first_step():
    s = sampler()
    result = s.sample(0.5, 0.5, [1.0] * 64, 8, 8)
    assert result.hit is True
    assert result.steps == 1
    assert result.u == pytest.approx(0.5)
    assert result.v == pytest.approx(0.50625)
    assert result.faded == pytest.approx(1.0)
    assert result.cached is False


def test_sample_rejects_height_texture_mismatch():
    s = sampler()
    with pytest.raises(px.ParallaxError) as exc:
        s.sample(0.5, 0.5, [0.0] * 10, 8, 8)
    assert exc.value.code == "PARALLAX_TEXTURE_MISMATCH"


def test_sample_rejects_zero_view_direction():
    s = sampler()
    with pytest.raises(px.ParallaxError) as exc:
        s.sample(0.5, 0.5, [0.0] * 64, 8, 8, view_dir=(0.0, 0.0))
    assert exc.value.code == "PARALLAX_INVALID_ARGUMENT"


def test_wrap_uv_handles_wrap_and_clamp():
    s = sampler()
    wrapped = s.wrap_uv(1.2, -0.1)
    assert wrapped[0] == pytest.approx(0.2)
    assert wrapped[1] == pytest.approx(0.9)
    s.set_wrap_mode("clamp")
    clamped = s.wrap_uv(1.2, -0.1)
    assert clamped == (1.0, 0.0)


def test_set_wrap_mode_rejects_unknown_mode():
    s = sampler()
    with pytest.raises(px.ParallaxError) as exc:
        s.set_wrap_mode("mirror")
    assert exc.value.code == "PARALLAX_INVALID_ARGUMENT"
    assert s.wrap_uv(1.2, 0.5)[0] == pytest.approx(0.2)


def test_mip_for_stays_inside_pyramid():
    s = sampler()
    for derivative, distance in ((0.5, 10.0), (4.0, 1.0), (0.01, 100.0)):
        mip = s.mip_for(derivative, distance)
        assert isinstance(mip, int)
        assert 0 <= mip <= 3


def test_set_height_range_validates_order():
    s = sampler()
    s.set_height_range(0.2, 0.8)
    for low, high in ((0.8, 0.2), (-0.1, 0.5), (0.4, 0.4)):
        with pytest.raises(px.ParallaxError) as exc:
            s.set_height_range(low, high)
        assert exc.value.code == "PARALLAX_INVALID_RANGE"


def test_cache_hits_and_invalidates_with_texture_version():
    s = sampler()
    heights = [1.0] * 64
    first = s.sample(0.5, 0.5, heights, 8, 8)
    second = s.sample(0.5, 0.5, heights, 8, 8)
    assert first.cached is False
    assert second.cached is True
    stats = s.stats()
    assert stats["cache_hits"] == 1
    assert stats["cache_misses"] == 1
    old_version = s.texture_version()
    s.invalidate_texture()
    assert s.texture_version() == old_version + 1
    third = s.sample(0.5, 0.5, heights, 8, 8)
    assert third.cached is False
    assert s.stats()["cache_misses"] == 2


def test_cache_entries_are_bounded():
    s = sampler(cache_size=2)
    heights = [1.0] * 64
    for u in (0.1, 0.3, 0.5):
        s.sample(u, 0.5, heights, 8, 8)
    assert s.cache_entries() <= 2


def test_snapshot_restore_roundtrip():
    s = sampler(wrap_mode="clamp")
    s.set_height_range(0.1, 0.9)
    s.invalidate_texture()
    s.sample(0.5, 0.5, [1.0] * 64, 8, 8)
    state = s.snapshot()
    other = sampler()
    other.restore(state)
    assert other.texture_version() == s.texture_version()
    assert other.stats() == s.stats()
    assert other.wrap_uv(1.2, -0.1) == (1.0, 0.0)


def test_invalid_snapshot_leaves_state_untouched():
    s = sampler()
    s.invalidate_texture()
    version = s.texture_version()
    state = s.snapshot()
    state["wrap_mode"] = "mirror"
    with pytest.raises(px.ParallaxError) as exc:
        s.restore(state)
    assert exc.value.code == "PARALLAX_SNAPSHOT_INVALID"
    assert s.texture_version() == version
    assert s.wrap_uv(1.2, 0.5)[0] == pytest.approx(0.2)
    with pytest.raises(px.ParallaxError) as exc:
        s.restore({"version": 1})
    assert exc.value.code == "PARALLAX_SNAPSHOT_INVALID"


def test_invalid_parameters_are_rejected():
    with pytest.raises(px.ParallaxError) as exc:
        sampler(base_steps=0).step_count(1.0)
    assert exc.value.code == "PARALLAX_INVALID_ARGUMENT"
    with pytest.raises(px.ParallaxError) as exc:
        sampler(max_steps=2).step_count(1.0)
    assert exc.value.code == "PARALLAX_INVALID_ARGUMENT"
    with pytest.raises(px.ParallaxError) as exc:
        sampler(min_steps=0).step_count(1.0)
    assert exc.value.code == "PARALLAX_INVALID_ARGUMENT"
    with pytest.raises(px.ParallaxError) as exc:
        sampler(grazing_fade_deg=0.0).fade_for_angle(1.0)
    assert exc.value.code == "PARALLAX_INVALID_ARGUMENT"
    with pytest.raises(px.ParallaxError) as exc:
        sampler(height_scale=0.0).sample(0.5, 0.5, [0.0] * 64, 8, 8)
    assert exc.value.code == "PARALLAX_INVALID_ARGUMENT"
    with pytest.raises(px.ParallaxError) as exc:
        sampler(mip_levels=0).mip_for(1.0, 1.0)
    assert exc.value.code == "PARALLAX_INVALID_ARGUMENT"
    with pytest.raises(px.ParallaxError) as exc:
        sampler(cache_size=-1).sample(0.5, 0.5, [0.0] * 64, 8, 8)
    assert exc.value.code == "PARALLAX_INVALID_ARGUMENT"
    with pytest.raises(px.ParallaxError) as exc:
        sampler(height_range=(0.5, 0.5)).sample(0.5, 0.5, [0.0] * 64, 8, 8)
    assert exc.value.code == "PARALLAX_INVALID_RANGE"
