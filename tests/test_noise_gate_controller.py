import pytest

import noise_gate_controller as gate


def controller(**kwargs):
    unit = gate.NoiseGateController()
    unit.set_sample_rate(1000)
    base = dict(threshold_open_db=-30.0, threshold_close_db=-45.0,
                attack_ms=4.0, hold_ms=0.0, release_ms=4.0, lookahead_ms=0.0)
    base.update(kwargs)
    unit.configure(**base)
    return unit


def test_configure_validates_threshold_order():
    unit = gate.NoiseGateController()
    unit.set_sample_rate(1000)
    for open_db, close_db in ((-45.0, -30.0), (-30.0, -30.0)):
        with pytest.raises(gate.GateError) as info:
            unit.configure(threshold_open_db=open_db, threshold_close_db=close_db,
                           attack_ms=1.0, hold_ms=0.0, release_ms=1.0)
        assert info.value.code == "GATE_BAD_THRESHOLDS"


def test_configure_rejects_negative_timings():
    unit = gate.NoiseGateController()
    unit.set_sample_rate(1000)
    for field, value in (("attack_ms", -1.0), ("hold_ms", -0.5), ("release_ms", 2001.0)):
        kwargs = dict(threshold_open_db=-30.0, threshold_close_db=-45.0,
                      attack_ms=1.0, hold_ms=0.0, release_ms=1.0)
        kwargs[field] = value
        with pytest.raises(gate.GateError) as info:
            unit.configure(**kwargs)
        assert info.value.code == "GATE_BAD_TIMING"


def test_configure_rejects_long_lookahead():
    unit = gate.NoiseGateController()
    unit.set_sample_rate(1000)
    for value in (250.0, -1.0):
        with pytest.raises(gate.GateError) as info:
            unit.configure(threshold_open_db=-30.0, threshold_close_db=-45.0,
                           attack_ms=1.0, hold_ms=0.0, release_ms=1.0,
                           lookahead_ms=value)
        assert info.value.code == "GATE_LOOKAHEAD_TOO_LONG"


def test_set_sample_rate_bounds():
    unit = gate.NoiseGateController()
    for value in (999, 192001):
        with pytest.raises(gate.GateError) as info:
            unit.set_sample_rate(value)
        assert info.value.code == "GATE_BAD_RATE"


def test_silence_stays_closed():
    unit = controller()
    out, state = unit.process([0.0] * 32)
    assert out == [0.0] * 32
    assert state == "closed"
    assert unit.gain() == 0.0


def test_loud_signal_opens_gate():
    unit = controller(attack_ms=0.0)
    out, state = unit.process([0.5] * 8)
    assert out == [0.5] * 8
    assert state == "open"
    assert unit.gain() == 1.0


def test_attack_ramp_per_sample():
    unit = controller(attack_ms=4.0, release_ms=10.0)
    block = [0.0] * 3 + [0.5] * 6
    out, state = unit.process(block)
    assert out[0:3] == [0.0, 0.0, 0.0]
    assert out[3] == pytest.approx(0.125)
    assert out[4] == pytest.approx(0.25)
    assert out[5] == pytest.approx(0.375)
    assert out[6] == pytest.approx(0.5)
    assert state == "open"


def test_hysteresis_keeps_open_between_thresholds():
    unit = controller(attack_ms=0.0, release_ms=10.0)
    unit.process([0.5] * 4)
    out, state = unit.process([0.0178] * 4)
    assert state == "open"
    assert all(value == pytest.approx(0.0178) for value in out)


def test_release_ramp_and_close():
    unit = controller(attack_ms=0.0, release_ms=4.0)
    unit.process([0.5] * 4)
    out, state = unit.process([0.005] * 8)
    assert out[0] == pytest.approx(0.00375)
    assert out[1] == pytest.approx(0.0025)
    assert out[2] == pytest.approx(0.00125)
    assert out[3] == 0.0
    assert state == "closed"
    assert unit.gain() == 0.0


def test_gain_and_state_accessors():
    unit = gate.NoiseGateController()
    assert unit.state() == "closed"
    assert unit.gain() == 0.0
    assert unit.state_history() == ["closed"]
    unit.set_sample_rate(1000)
    unit.configure(threshold_open_db=-30.0, threshold_close_db=-45.0,
                   attack_ms=1.0, hold_ms=0.0, release_ms=1.0)
    assert unit.threshold_gap() == pytest.approx(15.0)
    assert unit.max_block() == 1 << 20


def test_reset_returns_to_closed():
    unit = controller(attack_ms=0.0)
    unit.process([0.5] * 4)
    unit.reset()
    assert unit.state() == "closed"
    assert unit.gain() == 0.0
    assert unit.stats()["blocks"] == 0
    assert unit.stats()["samples"] == 0


def test_multichannel_linking_uses_loudest():
    unit = controller(attack_ms=1.0, release_ms=10.0)
    out, state = unit.process([[0.01] * 4, [0.5] * 4])
    assert state == "open"
    assert out[0] == [pytest.approx(0.01)] * 4
    assert out[1] == [pytest.approx(0.5)] * 4


def test_process_rejects_empty_block():
    unit = controller()
    with pytest.raises(gate.GateError) as info:
        unit.process([])
    assert info.value.code == "GATE_EMPTY_BLOCK"


def test_process_rejects_oversized_block():
    unit = controller()
    limit = unit.max_block()
    with pytest.raises(gate.GateError) as info:
        unit.process([0.0] * (limit + 1))
    assert info.value.code == "GATE_BLOCK_TOO_LARGE"


def test_state_history_records_transitions():
    unit = controller(attack_ms=4.0, release_ms=10.0)
    unit.process([0.0] * 4)
    unit.process([0.5] * 8)
    assert unit.state_history() == ["closed", "attacking", "open"]
    unit.reset()
    assert unit.state_history() == ["closed"]
