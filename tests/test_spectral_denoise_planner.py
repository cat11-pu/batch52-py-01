import math

import pytest

import spectral_denoise_planner as sp

FFT = 64
HOP = 16


def planner(channels=2, smoothing=0.6):
    inst = sp.SpectralDenoisePlanner(channels=channels, smoothing=smoothing)
    inst.configure(FFT, HOP, 2.0, -18.0)
    return inst


def quiet(frames, channels=2, size=FFT):
    return [[[0.001] * size for _ in range(channels)] for _ in range(frames)]


def block(length, channels=2, value=0.0):
    return [[value] * length for _ in range(channels)]


def test_hann_window_is_periodic_and_raised_cosine():
    win = sp.hann_window(64)
    assert isinstance(win, tuple)
    assert len(win) == 64
    assert win[0] == 0.0
    assert win[32] == pytest.approx(1.0)
    assert all(win[index] < win[index + 1] for index in range(32))
    assert win[1] == pytest.approx(0.5 - 0.5 * math.cos(2 * math.pi / 64))


def test_configure_records_geometry_and_tuning():
    inst = sp.SpectralDenoisePlanner(channels=1, smoothing=0.4)
    inst.configure(128, 32, 1.5, -24.0)
    report = inst.config()
    assert report == {"fft_size": 128, "hop": 32, "over_subtraction": 1.5,
                      "gain_floor_db": -24.0, "channels": 1, "smoothing": 0.4}


def test_configure_rejects_invalid_geometry():
    inst = sp.SpectralDenoisePlanner(channels=2)
    bad = [
        (1000, 250, 2.0, -18.0),
        (32, 8, 2.0, -18.0),
        (64, 96, 2.0, -18.0),
        (64, 24, 2.0, -18.0),
        (64, 0, 2.0, -18.0),
        (64, 16, 0.0, -18.0),
        (64, 16, -1.0, -18.0),
        (64, 16, 2.0, 6.0),
        (64, 16, 2.0, -200.0),
    ]
    for args in bad:
        with pytest.raises(sp.SpectralDenoiseError) as exc:
            inst.configure(*args)
        assert exc.value.code == "SD_INVALID_CONFIG"


def test_estimate_noise_rejects_bad_frame_batches():
    inst = planner()
    bad = [
        [],
        [[[0.0] * 32, [0.0] * 32]],
        quiet(2, channels=1),
        [[0.0] * FFT],
        quiet(1) + [[[0.0] * FFT, [0.0] * FFT, [0.0] * FFT]],
        [[["x"] * FFT, ["x"] * FFT]],
    ]
    for frames in bad:
        with pytest.raises(sp.SpectralDenoiseError) as exc:
            inst.estimate_noise(frames)
        assert exc.value.code == "SD_INVALID_NOISE"


def test_noise_profile_shape_and_channel_bounds():
    inst = planner()
    inst.estimate_noise(quiet(4))
    profile = inst.noise_profile(0)
    assert len(profile) == FFT // 2 + 1
    assert all(value >= 0.0 for value in profile)
    assert len(inst.noise_profile(1)) == FFT // 2 + 1
    for bad in (-1, 2, 7):
        with pytest.raises(sp.SpectralDenoiseError) as exc:
            inst.noise_profile(bad)
        assert exc.value.code == "SD_INVALID_CHANNEL"


def test_process_requires_a_noise_estimate():
    inst = planner()
    with pytest.raises(sp.SpectralDenoiseError) as exc:
        inst.process(block(FFT))
    assert exc.value.code == "SD_NOISE_PROFILE"


def test_process_preserves_channel_count_and_length():
    inst = planner()
    inst.estimate_noise(quiet(4))
    out = inst.process(block(96))
    assert len(out) == 2
    assert len(out[0]) == 96
    assert len(out[1]) == 96


def test_process_silence_stays_silent():
    inst = planner()
    inst.estimate_noise(quiet(4))
    out = inst.process(block(FFT))
    assert max(abs(value) for row in out for value in row) < 1e-6


def test_bypass_returns_a_detached_identical_block():
    inst = planner()
    inst.set_bypass(True)
    source = block(FFT, value=0.25)
    out = inst.process(source)
    assert out == source
    assert out is not source
    assert out[0] is not source[0]
    out[0][0] = -1.0
    assert source[0][0] == 0.25


def test_set_bypass_rejects_non_boolean_values():
    inst = planner()
    for bad in (1, 0, "on", None):
        with pytest.raises(sp.SpectralDenoiseError) as exc:
            inst.set_bypass(bad)
        assert exc.value.code == "SD_INVALID_REQUEST"
    assert inst.is_bypass() is False


def test_reset_and_reconfigure_drop_the_noise_estimate():
    inst = planner()
    inst.set_bypass(True)
    inst.estimate_noise(quiet(2))
    inst.process(block(FFT))
    assert inst.frame_count() == FFT // HOP

    inst.reset()
    assert inst.frame_count() == 0
    assert inst.is_bypass() is True
    assert inst.stats() == {"blocks": 0, "samples": 0, "bypassed": 0}
    with pytest.raises(sp.SpectralDenoiseError) as exc:
        inst.noise_profile(0)
    assert exc.value.code == "SD_NOISE_PROFILE"

    inst.set_bypass(False)
    inst.estimate_noise(quiet(2))
    inst.configure(128, 32, 2.0, -18.0)
    assert inst.frame_count() == 0
    with pytest.raises(sp.SpectralDenoiseError) as exc:
        inst.noise_profile(0)
    assert exc.value.code == "SD_NOISE_PROFILE"


def test_process_rejects_invalid_blocks():
    inst = planner()
    inst.estimate_noise(quiet(4))
    bad = [
        [],
        [[0.0] * FFT],
        [[0.0] * FFT, [0.0] * 32],
        [[0.0] * 16, [0.0] * 16],
        [[0.0] * FFT, ["x"] * FFT],
        "block",
    ]
    for candidate in bad:
        with pytest.raises(sp.SpectralDenoiseError) as exc:
            inst.process(candidate)
        assert exc.value.code == "SD_INVALID_BLOCK"


def test_snapshot_roundtrip_restores_profile_and_geometry():
    inst = planner()
    inst.estimate_noise(quiet(2))
    inst.set_bypass(True)
    inst.process(block(FFT))
    state = inst.snapshot()

    clone = sp.SpectralDenoisePlanner(channels=2)
    clone.restore(state)
    assert clone.config()["fft_size"] == FFT
    assert clone.config()["hop"] == HOP
    assert clone.is_bypass() is True
    assert clone.frame_count() == inst.frame_count()
    assert clone.noise_profile(0) == inst.noise_profile(0)
    assert clone.stats() == inst.stats()

    state.pop("counters")
    state["profile"] = None
    assert inst.stats()["blocks"] == 1
    assert len(inst.noise_profile(0)) == FFT // 2 + 1


def test_restore_rejects_malformed_state_without_mutating():
    inst = planner()
    inst.estimate_noise(quiet(2))
    good = inst.snapshot()
    bad_states = [
        None,
        {},
        dict(good, version=2),
        dict(good, config="x"),
        dict(good, profile=[[0.0]]),
        dict(good, counters={}),
        dict(good, bypass="yes"),
    ]
    for bad in bad_states:
        with pytest.raises(sp.SpectralDenoiseError) as exc:
            inst.restore(bad)
        assert exc.value.code == "SD_SNAPSHOT_INVALID"
    assert inst.config()["fft_size"] == FFT
    assert len(inst.noise_profile(0)) == FFT // 2 + 1
    assert inst.frame_count() == 0


def test_stats_track_blocks_samples_and_bypassed_blocks():
    inst = planner()
    inst.estimate_noise(quiet(2))
    inst.process(block(FFT))
    inst.process(block(FFT * 2))
    inst.set_bypass(True)
    inst.process(block(FFT))
    assert inst.stats() == {"blocks": 3, "samples": FFT * 4, "bypassed": 1}
    assert inst.frame_count() == (FFT * 4) // HOP
