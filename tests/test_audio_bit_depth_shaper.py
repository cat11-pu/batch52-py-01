import pytest

import audio_bit_depth_shaper as shaper


def test_configure_reports_bits_and_lsb():
    unit = shaper.AudioBitDepthShaper()
    unit.configure(bits=24, dither="rect", shaping=0.0)
    assert unit.config() == {"bits": 24, "dither": "rect", "shaping": 0.0}
    assert unit.lsb() == pytest.approx(1.0 / (2 ** 23))
    report = unit.report()
    assert report["bits"] == 24
    assert report["dither"] == "rect"


def test_configure_rejects_out_of_range_bits():
    unit = shaper.AudioBitDepthShaper()
    for value in (7, 25):
        with pytest.raises(shaper.AudioShapeError) as info:
            unit.configure(bits=value)
        assert info.value.code == "SHAPER_BAD_BITS"


def test_configure_rejects_unknown_dither_and_shaping():
    unit = shaper.AudioBitDepthShaper()
    with pytest.raises(shaper.AudioShapeError) as info:
        unit.configure(bits=16, dither="uniform")
    assert info.value.code == "SHAPER_BAD_DITHER"
    with pytest.raises(shaper.AudioShapeError) as info:
        unit.configure(bits=16, shaping=1.0)
    assert info.value.code == "SHAPER_BAD_SHAPING"
    with pytest.raises(shaper.AudioShapeError) as info:
        unit.configure(bits=16, shaping=-0.1)
    assert info.value.code == "SHAPER_BAD_SHAPING"


def test_process_splits_interleaved_channels():
    unit = shaper.AudioBitDepthShaper(bits=16, dither="none", shaping=0.0)
    out = unit.process([0.25, -0.25, 0.5, -0.5], channels=2)
    assert out == [[8192, 16384], [-8192, -16384]]
    assert all(isinstance(value, int) for lane in out for value in lane)


def test_quantize_without_dither_rounds_to_nearest():
    unit = shaper.AudioBitDepthShaper(bits=16, dither="none")
    assert unit.process([0.5, -0.25, 0.001], channels=1) == [[16384, -8192, 33]]


def test_quantize_rounds_half_away_from_zero():
    unit = shaper.AudioBitDepthShaper(bits=8, dither="none")
    out = unit.process([1.5 / 128.0, -1.5 / 128.0], channels=1)
    assert out == [[2, -2]]


def test_error_feedback_applies_within_block():
    unit = shaper.AudioBitDepthShaper(bits=8, dither="none", shaping=0.9)
    out = unit.process([0.0203125, 0.0203125], channels=1)
    assert out == [[3, 2]]


def test_reset_clears_error_and_counters():
    unit = shaper.AudioBitDepthShaper(bits=8, dither="none", shaping=0.5)
    unit.process([0.0203125, 5.0], channels=1)
    unit.reset()
    assert unit.clip_count() == 0
    assert unit.error_state(0) == 0.0
    assert unit.report()["blocks"] == 0
    assert unit.report()["samples"] == 0


def test_process_rejects_unaligned_length():
    unit = shaper.AudioBitDepthShaper(bits=16)
    with pytest.raises(shaper.AudioShapeError) as info:
        unit.process([0.0, 0.0, 0.0, 0.0, 0.0], channels=2)
    assert info.value.code == "SHAPER_BAD_BLOCK"


def test_process_rejects_bad_channel_count():
    unit = shaper.AudioBitDepthShaper(bits=16)
    for value in (0, 9):
        with pytest.raises(shaper.AudioShapeError) as info:
            unit.process([0.0, 0.0], channels=value)
        assert info.value.code == "SHAPER_BAD_CHANNELS"


def test_report_tracks_blocks_and_samples():
    unit = shaper.AudioBitDepthShaper(bits=16, dither="none")
    unit.process([0.0] * 3, channels=1)
    unit.process([0.0] * 2, channels=1)
    report = unit.report()
    assert report["blocks"] == 2
    assert report["samples"] == 5
    assert report["shaping"] == 0.0


def test_silence_without_dither_is_all_zero():
    unit = shaper.AudioBitDepthShaper(bits=16, dither="none")
    assert unit.process([0.0] * 64, channels=1) == [[0] * 64]


def test_silence_with_tpdf_dither_is_not_all_zero():
    unit = shaper.AudioBitDepthShaper(bits=16, dither="tpdf", seed=11)
    lane = unit.process([0.0] * 64, channels=1)[0]
    assert len(lane) == 64
    assert any(value != 0 for value in lane)
    assert max(abs(value) for value in lane) <= 1


def test_full_scale_bounds_by_bits():
    unit = shaper.AudioBitDepthShaper(bits=16, dither="none")
    assert unit.max_amplitude() == 32767
    assert unit.min_amplitude() == -32768
    unit.configure(bits=8)
    assert unit.max_amplitude() == 127
    assert unit.min_amplitude() == -128
    assert unit.lsb() == pytest.approx(1.0 / 128.0)
    assert unit.latency() == 0


def test_seed_makes_dither_reproducible():
    first = shaper.AudioBitDepthShaper(bits=16, dither="tpdf", seed=5)
    second = shaper.AudioBitDepthShaper(bits=16, dither="tpdf", seed=5)
    noise = [0.1, -0.2, 0.3, -0.4] * 8
    assert first.process(noise, channels=1) == second.process(noise, channels=1)
    third = shaper.AudioBitDepthShaper(bits=16, dither="tpdf", seed=6)
    assert len(third.process(noise, channels=1)[0]) == 32
