import pytest

import combo_chain_guard as cc


SEGMENTS = (
    cc.ComboSegment(stage=1, name="jab", startup=3, active=2, recovery=5,
                    cancel_open=4, cancel_close=8, damage=10),
    cc.ComboSegment(stage=2, name="jab_jab", startup=2, active=2, recovery=6,
                    cancel_open=3, cancel_close=8, damage=14),
    cc.ComboSegment(stage=3, name="finisher", startup=4, active=2, recovery=4,
                    cancel_open=5, cancel_close=8, damage=20),
)


def guard(**kwargs):
    return cc.ComboChainGuard(SEGMENTS, **kwargs)


def test_start_combo_from_idle_uses_input_frame():
    g = guard()
    out = g.try_chain(0)
    assert (out.success, out.stage, out.reason, out.consumed_frame) == (
        True, 1, "started", 0)
    assert out.multiplier == 100
    assert g.current_stage() == 1
    assert g.current_segment().name == "jab"
    assert g.segment_frame() == 0


def test_cancel_window_edges_are_inclusive():
    g = guard()
    g.try_chain(0)
    g.advance(3)
    assert g.in_cancel_window() is False
    g.advance(1)
    assert g.in_cancel_window() is True
    g.advance(4)
    assert g.in_cancel_window() is True
    g.advance(1)
    assert g.in_cancel_window() is False
    assert g.current_stage() == 1


def test_chain_inside_window_advances_stage():
    g = guard()
    g.try_chain(0)
    g.advance(5)
    out = g.try_chain(5)
    assert (out.success, out.stage, out.reason, out.consumed_frame) == (
        True, 2, "chained", 5)
    assert out.multiplier == 125
    assert g.segment_frame() == 0
    assert g.current_segment().name == "jab_jab"


def test_chain_outside_window_is_rejected():
    g = guard()
    g.try_chain(0)
    g.advance(3)
    out = g.try_chain(3)
    assert (out.success, out.reason, out.stage) == (
        False, "outside_cancel_window", 1)
    assert out.multiplier == 100
    later = g.try_chain(4)
    assert (later.success, later.stage) == (True, 2)


def test_chain_past_last_stage_is_rejected():
    g = guard()
    g.try_chain(0)
    g.advance(4)
    assert g.try_chain(4).stage == 2
    g.advance(3)
    assert g.try_chain(7).stage == 3
    g.advance(5)
    out = g.try_chain(12)
    assert g.current_stage() == 3
    assert (out.success, out.reason, out.stage) == (False, "no_next_stage", 3)


def test_multiplier_is_capped_at_configured_maximum():
    segments = tuple(
        cc.ComboSegment(stage=i, name="s%d" % i, startup=3, active=2,
                        recovery=5, cancel_open=4, cancel_close=8, damage=10)
        for i in range(1, 9))
    g = cc.ComboChainGuard(segments)
    g.try_chain(0)
    for frame in (4, 8, 12, 16, 20, 24, 28):
        g.advance(4)
        assert g.try_chain(frame).success is True
    assert g.current_stage() == 8
    assert g.multiplier() == 250


def test_break_chain_starts_cooldown():
    g = guard(cooldown_frames=30)
    g.try_chain(0)
    remaining = g.break_chain()
    assert remaining == 30
    assert g.current_stage() == 0
    assert g.in_cooldown() is True
    assert g.cooldown_remaining() == 30
    out = g.try_chain(0)
    assert (out.success, out.reason) == (False, "cooldown")


def test_cooldown_expires_after_enough_frames():
    g = guard(cooldown_frames=30)
    g.try_chain(0)
    g.break_chain()
    g.advance(29)
    assert g.in_cooldown() is True
    assert g.cooldown_remaining() == 1
    g.advance(1)
    assert g.in_cooldown() is False
    out = g.try_chain(30)
    assert (out.success, out.reason, out.stage) == (True, "started", 1)


def test_frame_beyond_current_clock_is_rejected():
    g = guard()
    with pytest.raises(cc.ComboError) as caught:
        g.try_chain(1)
    assert caught.value.code == "INPUT_FRAME_INVALID"
    with pytest.raises(cc.ComboError) as caught_negative:
        g.push_input(-1)
    assert caught_negative.value.code == "INPUT_FRAME_INVALID"


def test_push_input_records_buffer_entry():
    g = guard()
    entry = g.push_input(0, "attack")
    assert entry == cc.BufferEntry(frame=0, intent="attack")
    assert g.buffer_snapshot() == (cc.BufferEntry(frame=0, intent="attack"),)


def test_buffer_capacity_drops_oldest_frame():
    g = guard(buffer_capacity=3)
    g.advance(13)
    for frame in (10, 11, 12, 13):
        g.push_input(frame, "attack")
    assert tuple(item.frame for item in g.buffer_snapshot()) == (11, 12, 13)


def test_buffer_entries_expire_by_age():
    g = guard(buffer_max_age=5)
    g.push_input(0, "attack")
    g.advance(6)
    assert g.buffer_snapshot() == ()


def test_hit_settles_damage_with_stage_multiplier():
    g = guard()
    g.try_chain(0)
    g.advance(4)
    g.try_chain(4)
    assert g.register_hit(4) == 0
    g.advance(2)
    assert g.register_hit() == 17
    assert g.settle_damage() == 17


def test_hit_outside_active_window_returns_zero():
    g = guard()
    g.try_chain(0)
    assert g.register_hit(0) == 0
    assert g.register_hit(2) == 0
    g.advance(3)
    assert g.register_hit(3) == 10
    assert g.settle_damage() == 10


def test_snapshot_restore_roundtrip():
    g = guard()
    g.try_chain(0)
    g.advance(4)
    g.try_chain(4)
    g.advance(2)
    g.register_hit()
    g.push_input(6, "attack")
    state = g.snapshot()
    clone = guard()
    clone.restore(state)
    assert clone.current_frame() == 6
    assert clone.current_stage() == 2
    assert clone.settle_damage() == 17
    assert clone.buffer_snapshot() == (cc.BufferEntry(frame=6, intent="attack"),)
    with pytest.raises(cc.ComboError) as caught:
        clone.restore({"frame": "bad"})
    assert caught.value.code == "SNAPSHOT_INVALID"
