import pytest

import gear_enhance_ledger as ge


def ledger(**kwargs):
    return ge.GearEnhanceLedger(**kwargs)


def gear(led: ge.GearEnhanceLedger, level=0, gold=100000, shards=1000, luck=None):
    led.register_equipment("sword", level=level)
    led.grant_materials("sword", gold=gold, shards=shards)
    if luck is not None:
        led.set_luck("sword", luck)
    return led


def test_preview_reports_mid_band_rate_and_single_downgrade():
    led = gear(ledger(), level=7)
    out = led.preview("sword")
    assert (out.level, out.base_rate, out.effective_rate) == (7, 60, 60)
    assert out.downgrade_steps == 1
    assert out.break_possible is False
    assert (out.gold_cost, out.shard_cost) == (380, 2)
    assert out.pity_count == 0


def test_preview_reports_break_possible_on_top_band():
    led = gear(ledger(), level=12)
    out = led.preview("sword")
    assert (out.level, out.base_rate) == (12, 20)
    assert out.break_possible is True
    assert (out.gold_cost, out.shard_cost) == (580, 3)


def test_success_advances_level_and_resets_pity():
    led = gear(ledger(), level=3)
    out = led.enhance("sword", "req-1", roll=0)
    assert out.success is True
    assert (out.level_before, out.level_after) == (3, 4)
    assert (out.rate, out.forced) == (80, False)
    assert out.pity_after == 0
    assert led.level_of("sword") == 4


def test_failure_in_low_band_keeps_level():
    led = gear(ledger(), level=3)
    out = led.enhance("sword", "req-1", roll=99)
    assert out.success is False
    assert (out.level_before, out.level_after) == (3, 3)
    assert out.pity_after == 1
    assert led.pity_count("sword") == 1


def test_failure_in_mid_band_downgrades_one():
    led = gear(ledger(), level=7)
    out = led.enhance("sword", "req-1", roll=99)
    assert out.success is False
    assert (out.level_before, out.level_after) == (7, 6)
    assert led.level_of("sword") == 6


def test_failure_in_high_band_downgrades_two():
    led = gear(ledger(), level=11)
    out = led.enhance("sword", "req-1", roll=99)
    assert out.success is False
    assert (out.level_before, out.level_after) == (11, 9)
    assert led.level_of("sword") == 9


def test_charm_blocks_mid_band_downgrade_and_is_consumed():
    led = gear(ledger(), level=7)
    led.grant_charm("sword", 1)
    out = led.enhance("sword", "req-1", use_charm=True, roll=99)
    assert out.success is False
    assert out.charm_consumed is True
    assert (out.level_before, out.level_after) == (7, 7)
    assert led.charm_count("sword") == 0
    assert led.is_broken("sword") is False


def test_charm_request_without_charm_is_refused():
    led = gear(ledger(), level=7)
    with pytest.raises(ge.EnhanceError) as caught:
        led.enhance("sword", "req-1", use_charm=True, roll=99)
    assert caught.value.code == "NO_CHARM"
    assert led.level_of("sword") == 7


def test_insufficient_materials_leaves_state_untouched():
    led = ledger()
    led.register_equipment("sword", level=3)
    with pytest.raises(ge.EnhanceError) as caught:
        led.enhance("sword", "req-1", roll=0)
    assert caught.value.code == "INSUFFICIENT_MATERIALS"
    assert led.level_of("sword") == 3
    assert led.history("sword") == ()
    assert led.record_for("req-1") is None


def test_pity_threshold_forces_success():
    led = gear(ledger(pity_threshold=3), level=3)
    for index in range(3):
        out = led.enhance("sword", "req-%d" % index, roll=99)
        assert out.success is False
    assert led.pity_count("sword") == 3
    forced = led.enhance("sword", "req-3", roll=99)
    assert forced.success is True
    assert forced.forced is True
    assert forced.pity_after == 0
    assert led.level_of("sword") == 4


def test_pity_resets_after_success():
    led = gear(ledger(), level=3)
    led.enhance("sword", "req-1", roll=99)
    assert led.pity_count("sword") == 1
    led.enhance("sword", "req-2", roll=0)
    assert led.pity_count("sword") == 0


def test_replayed_request_id_returns_same_record():
    led = gear(ledger(), level=3)
    first = led.enhance("sword", "req-1", roll=99)
    second = led.enhance("sword", "req-1", roll=99)
    assert second == first
    assert len(led.history("sword")) == 1
    assert led.record_for("req-1") == first


def test_luck_bonus_is_added_and_capped():
    led = gear(ledger(), level=7, luck=15)
    assert led.luck_of("sword") == 15
    assert led.preview("sword").effective_rate == 75
    led.set_luck("sword", 999)
    assert led.luck_of("sword") == 20
    assert led.preview("sword").effective_rate == 80


def test_max_level_and_unknown_equipment_are_refused():
    led = gear(ledger(), level=15)
    with pytest.raises(ge.EnhanceError) as caught:
        led.enhance("sword", "req-1", roll=0)
    assert caught.value.code == "LEVEL_MAX"
    with pytest.raises(ge.EnhanceError) as caught_unknown:
        led.level_of("shield")
    assert caught_unknown.value.code == "UNKNOWN_EQUIPMENT"


def test_snapshot_restore_roundtrip():
    led = gear(ledger(), level=7)
    led.grant_charm("sword", 2)
    led.enhance("sword", "req-1", roll=99)
    state = led.snapshot()
    clone = ledger()
    clone.restore(state)
    assert clone.level_of("sword") == 6
    assert clone.pity_count("sword") == 1
    assert clone.charm_count("sword") == 2
    assert clone.inventory("sword") == led.inventory("sword")
    assert len(clone.history("sword")) == 1
    with pytest.raises(ge.EnhanceError) as caught:
        clone.restore({"equipment": "not-a-dict"})
    assert caught.value.code == "SNAPSHOT_INVALID"
