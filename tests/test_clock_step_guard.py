import pytest

import clock_step_guard as cg


def reading(wall=1000.0, monotonic=100.0, boot_id="boot-a"):
    return {"wall": wall, "monotonic": monotonic, "boot_id": boot_id}


def test_read_clock_returns_all_three_fields_and_sets_baseline():
    state = reading()
    inst = cg.ClockStepGuard(clock=lambda: dict(state))
    out = inst.read_clock()
    assert out == state
    assert inst.baseline() == state


def test_read_clock_without_source_is_refused():
    inst = cg.ClockStepGuard()
    with pytest.raises(cg.ClockError) as excinfo:
        inst.read_clock()
    assert excinfo.value.code == "CLOCK_SOURCE_MISSING"


def test_check_step_accepts_a_normal_step():
    inst = cg.ClockStepGuard()
    prev = reading()
    cur = reading(wall=1002.0, monotonic=102.0)
    out = inst.check_step(prev, cur)
    assert out["accepted"] is True
    assert out["reason"] == "ok"
    assert out["wall_delta"] == 2.0
    assert inst.trusted() is True


def test_check_step_accepts_a_small_ntp_adjustment():
    inst = cg.ClockStepGuard()
    prev = reading()
    cur = reading(wall=1004.0, monotonic=100.2)
    out = inst.check_step(prev, cur)
    assert out["accepted"] is True
    assert out["wall_delta"] == 4.0


def test_check_step_rejects_a_large_forward_jump():
    inst = cg.ClockStepGuard()
    prev = reading()
    cur = reading(wall=4600.0, monotonic=100.1)
    out = inst.check_step(prev, cur)
    assert out["accepted"] is False
    assert out["reason"] == "step"
    assert inst.trusted() is False


def test_check_step_rejects_a_monotonic_regression():
    inst = cg.ClockStepGuard()
    prev = reading()
    cur = reading(wall=1001.0, monotonic=98.0)
    out = inst.check_step(prev, cur)
    assert out["accepted"] is False
    assert out["reason"] == "rollback"


def test_check_step_rejects_a_malformed_reading():
    inst = cg.ClockStepGuard()
    prev = reading()
    broken = {"wall": "soon", "monotonic": 100.0, "boot_id": "boot-a"}
    with pytest.raises(cg.ClockError) as excinfo:
        inst.check_step(prev, broken)
    assert excinfo.value.code == "CLOCK_READING_INVALID"
    with pytest.raises(cg.ClockError) as excinfo:
        inst.check_step(prev, {"wall": 1001.0})
    assert excinfo.value.code == "CLOCK_READING_INVALID"


def test_reanchor_rejects_unknown_source():
    inst = cg.ClockStepGuard(clock=reading)
    assert inst.sources() == ("manual", "ntp", "snapshot")
    with pytest.raises(cg.ClockError) as excinfo:
        inst.reanchor("carrier-pigeon")
    assert excinfo.value.code == "CLOCK_SOURCE_INVALID"


def test_reanchor_restores_trust_and_moves_baseline():
    state = reading()
    inst = cg.ClockStepGuard(clock=lambda: dict(state))
    prev = inst.read_clock()
    state["wall"] = 4600.0
    state["monotonic"] = 100.1
    verdict = inst.check_step(prev, dict(state))
    assert verdict["accepted"] is False
    assert inst.trusted() is False
    assert inst.reanchor("ntp") == 2
    assert inst.trusted() is True
    assert inst.baseline()["wall"] == 4600.0


def test_audit_stamp_is_refused_while_untrusted():
    state = reading()
    inst = cg.ClockStepGuard(clock=lambda: dict(state))
    prev = inst.read_clock()
    state["wall"] = 4600.0
    state["monotonic"] = 100.1
    inst.check_step(prev, dict(state))
    with pytest.raises(cg.ClockError) as excinfo:
        inst.audit_stamp()
    assert excinfo.value.code == "CLOCK_NOT_TRUSTED"


def test_audit_stamp_returns_wall_time_and_increasing_seq():
    state = reading()
    inst = cg.ClockStepGuard(clock=lambda: dict(state))
    prev = inst.read_clock()
    state["wall"] = 1002.0
    state["monotonic"] = 102.0
    assert inst.check_step(prev, dict(state))["accepted"] is True
    first = inst.audit_stamp()
    assert first["wall"] == 1002.0
    second = inst.audit_stamp()
    assert second["seq"] == first["seq"] + 1
    assert inst.stats()["stamps"] == 2


def test_cert_valid_uses_the_trusted_wall_clock():
    inst = cg.ClockStepGuard(clock=reading)
    inst.read_clock()
    assert inst.cert_valid(900.0, 1100.0) is True
    assert inst.cert_valid(1000.0, 1000.0) is True
    assert inst.cert_valid(1100.0, 1300.0) is False


def test_cert_valid_refuses_untrusted_clock_and_bad_range():
    state = reading()
    inst = cg.ClockStepGuard(clock=lambda: dict(state))
    prev = inst.read_clock()
    state["wall"] = 4600.0
    state["monotonic"] = 100.1
    inst.check_step(prev, dict(state))
    with pytest.raises(cg.ClockError) as excinfo:
        inst.cert_valid(1000.0, 2000.0)
    assert excinfo.value.code == "CLOCK_NOT_TRUSTED"
    inst.reanchor("manual")
    with pytest.raises(cg.ClockError) as excinfo:
        inst.cert_valid(2000.0, 1000.0)
    assert excinfo.value.code == "CLOCK_RANGE_INVALID"


def test_snapshot_restore_roundtrip():
    state = reading()
    inst = cg.ClockStepGuard(clock=lambda: dict(state))
    inst.read_clock()
    snap = inst.snapshot()
    assert set(snap) == {"baseline", "trusted", "segment", "seq", "stats"}
    clone_state = reading(wall=5000.0, monotonic=900.0, boot_id="boot-b")
    clone = cg.ClockStepGuard(clock=lambda: dict(clone_state))
    clone.restore(snap)
    assert clone.baseline() == inst.baseline()
    assert clone.trusted() is True
    assert clone.stats() == inst.stats()
    assert clone.audit_stamp()["wall"] == 1000.0


def test_restore_rejects_malformed_state():
    inst = cg.ClockStepGuard(clock=reading)
    inst.read_clock()
    good_stats = {"accepted": 0, "rejected": 0, "reanchors": 0, "stamps": 0}
    bad_states = [
        None,
        {},
        {"baseline": [], "trusted": True, "segment": 1, "seq": 0, "stats": good_stats},
        {"baseline": {"wall": "soon"}, "trusted": True, "segment": 1, "seq": 0,
         "stats": good_stats},
        {"baseline": None, "trusted": True, "segment": 1, "seq": 0,
         "stats": {"accepted": 0}},
    ]
    for bad in bad_states:
        with pytest.raises(cg.ClockError) as excinfo:
            inst.restore(bad)
        assert excinfo.value.code == "CLOCK_SNAPSHOT_INVALID"
    assert inst.baseline()["wall"] == 1000.0
