import threading

import pytest

import audio_buffer_governor as ab

LADDER = [64, 128, 256, 512]


def governor():
    return ab.AudioBufferGovernor(sample_rate=1000)


def configured(target_ms=128, max_ms=300, dwell=50, ladder=None):
    inst = governor()
    inst.configure(ladder if ladder is not None else list(LADDER),
                   target_ms, max_ms, dwell)
    return inst


def test_configure_clips_ladder_at_latency_cap():
    inst = configured()
    assert inst.allowed_ladder() == (64, 128, 256)
    assert inst.current_frames() == 128
    assert inst.latency_ms() == 128.0
    assert "ladder-clipped" in inst.warnings()
    assert "target-above-cap" not in inst.warnings()


def test_configure_rejects_malformed_arguments():
    inst = configured()
    bad = [
        ([], 128, 300, 50),
        ([128, 64], 128, 300, 50),
        ([128, 128], 128, 300, 50),
        ([0, 128], 128, 300, 50),
        ([64.0, 128], 128, 300, 50),
        ([True, 128], 128, 300, 50),
        ([64, 128], 0, 300, 50),
        ([64, 128], 128, -1, 50),
        ([64, 128], 128, 300, 0),
    ]
    for ladder, target, cap, dwell in bad:
        with pytest.raises(ab.AudioBufferError) as exc:
            inst.configure(ladder, target, cap, dwell)
        assert exc.value.code == "BUF_INVALID_CONFIG"
    assert inst.allowed_ladder() == (64, 128, 256)
    assert inst.current_frames() == 128


def test_ladder_without_any_tier_under_cap_is_rejected():
    inst = governor()
    with pytest.raises(ab.AudioBufferError) as exc:
        inst.configure([512, 1024], 64, 300, 10)
    assert exc.value.code == "BUF_LATENCY_UNREACHABLE"
    assert inst.allowed_ladder() == ()


def test_target_above_cap_warns_and_settles_on_top_tier():
    inst = governor()
    inst.configure([64, 128, 256], 400, 300, 50)
    assert inst.allowed_ladder() == (64, 128, 256)
    assert inst.current_frames() == 256
    assert "target-above-cap" in inst.warnings()


def test_initial_tier_is_first_step_meeting_target_latency():
    inst = governor()
    inst.configure([32, 64, 128, 256], 100, 400, 20)
    assert inst.current_frames() == 128
    assert inst.status()["tier"] == 2


def test_single_underrun_escalates_exactly_one_step():
    inst = configured()
    assert inst.on_callback(True) == 256
    assert inst.current_frames() == 256
    assert inst.stats()["callbacks"] == 1
    assert inst.stats()["underruns"] == 1
    assert inst.stats()["escalations"] == 1
    assert inst.stats()["deescalations"] == 0
    assert inst.is_degraded() is False


def test_escalation_walks_up_the_allowed_ladder():
    inst = configured(target_ms=64, max_ms=300, dwell=10)
    assert inst.current_frames() == 64
    assert inst.on_callback(True) == 128
    assert inst.on_callback(True) == 256
    assert inst.stats()["escalations"] == 2
    assert inst.is_degraded() is False
    assert inst.status()["tier"] == 2


def test_dwell_window_reached_deescalates_one_step():
    inst = configured()
    inst.on_callback(True)
    for _ in range(50):
        inst.on_callback(False)
    assert inst.current_frames() == 128
    assert inst.stats()["deescalations"] == 1
    assert inst.stats()["callbacks"] == 51


def test_stable_callbacks_never_drop_below_lowest_tier():
    inst = configured(target_ms=32, max_ms=300, dwell=10)
    assert inst.current_frames() == 64
    for _ in range(100):
        inst.on_callback(False)
    assert inst.current_frames() == 64
    assert inst.stats()["deescalations"] == 0
    assert inst.stats()["callbacks"] == 100


def test_reset_returns_to_initial_tier_and_zeroes_counters():
    inst = configured()
    inst.on_callback(True)
    inst.on_callback(False)
    inst.reset()
    assert inst.current_frames() == 128
    assert inst.is_degraded() is False
    assert inst.status()["dwell"] == 0
    assert inst.stats() == {"callbacks": 0, "underruns": 0, "escalations": 0,
                            "deescalations": 0, "degraded_events": 0}


def test_on_callback_rejects_non_boolean_underrun():
    inst = configured()
    for bad in (0, 1, "yes", None, [True]):
        with pytest.raises(ab.AudioBufferError) as exc:
            inst.on_callback(bad)
        assert exc.value.code == "BUF_CALLBACK_INVALID"
    assert inst.stats()["callbacks"] == 0


def test_status_reports_tier_dwell_and_latency():
    inst = configured(dwell=8)
    inst.on_callback(True)
    out = inst.status()
    assert out["frames"] == 256
    assert out["tier"] == 2
    assert out["dwell"] == 0
    assert out["dwell_target"] == 8
    assert out["degraded"] is False
    assert out["latency_ms"] == 256.0


def test_snapshot_is_detached_and_restore_roundtrips():
    inst = configured()
    inst.on_callback(True)
    inst.on_callback(True)
    state = inst.snapshot()

    state.pop("counters")
    state["ladder"] = [4096]
    assert inst.stats()["callbacks"] == 2
    assert inst.allowed_ladder() == (64, 128, 256)

    clone = governor()
    clone.restore(inst.snapshot())
    assert clone.allowed_ladder() == (64, 128, 256)
    assert clone.current_frames() == 256
    assert clone.stats() == inst.stats()
    assert clone.status()["dwell_target"] == 50


def test_restore_rejects_malformed_state_without_mutating():
    inst = configured()
    inst.on_callback(True)
    good = inst.snapshot()
    bad_states = [
        None,
        {},
        dict(good, version=2),
        dict(good, ladder="nope"),
        dict(good, ladder=[256, 128]),
        dict(good, counters={}),
        dict(good, frames="256"),
        dict(good, dwell_callbacks=0),
    ]
    for bad in bad_states:
        with pytest.raises(ab.AudioBufferError) as exc:
            inst.restore(bad)
        assert exc.value.code == "BUF_SNAPSHOT_INVALID"
    assert inst.current_frames() == 256
    assert inst.stats()["callbacks"] == 1


def test_concurrent_callbacks_keep_buffer_inside_ladder():
    inst = configured(target_ms=64, max_ms=300, dwell=5)
    errors = []

    def worker(flag):
        try:
            for _ in range(100):
                inst.on_callback(flag)
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index % 2 == 0,))
               for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    report = inst.stats()
    assert report["callbacks"] == 800
    assert report["underruns"] == 400
    assert report["escalations"] <= report["underruns"]
    allowed = inst.allowed_ladder()
    assert inst.current_frames() in allowed
    assert inst.status()["tier"] == allowed.index(inst.current_frames())
