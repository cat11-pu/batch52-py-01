from datetime import datetime, timedelta, timezone

import pytest

import stat_reforge_guard as sr


TODAY = datetime(2026, 11, 28, 12, 0, tzinfo=timezone(timedelta(hours=8)))
TOMORROW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone(timedelta(hours=8)))


def store(**kwargs):
    return sr.StatReforgeGuard(**kwargs)


def gear(**kwargs):
    g = store(**kwargs)
    g.create_equipment("helm")
    g.grant_shards("helm", 1000)
    return g


def test_create_equipment_defaults():
    g = store()
    stats = g.create_equipment("helm")
    assert stats == ("crit", "haste", "mastery", "versatility")
    assert g.stats_of("helm") == stats
    assert g.locked_slots("helm") == ()
    assert g.shards_of("helm") == 0


def test_lock_and_unlock_updates_locked_slots():
    g = gear()
    assert g.lock("helm", 2) == (2,)
    assert g.lock("helm", 0) == (0, 2)
    assert g.unlock("helm", 0) == (2,)
    assert g.locked_slots("helm") == (2,)


def test_lock_limit_is_enforced():
    g = gear(max_locked=2)
    g.lock("helm", 0)
    g.lock("helm", 1)
    with pytest.raises(sr.ReforgeError) as caught:
        g.lock("helm", 2)
    assert caught.value.code == "LOCK_LIMIT"
    assert g.locked_slots("helm") == (0, 1)


def test_invalid_slot_index_is_rejected():
    g = gear()
    with pytest.raises(sr.ReforgeError) as caught:
        g.lock("helm", 9)
    assert caught.value.code == "INVALID_SLOT"
    with pytest.raises(sr.ReforgeError) as caught_negative:
        g.unlock("helm", -1)
    assert caught_negative.value.code == "INVALID_SLOT"


def test_constructor_rejects_impossible_configuration():
    with pytest.raises(sr.ReforgeError) as caught:
        store(slot_count=0)
    assert caught.value.code == "INVALID_CONFIG"
    with pytest.raises(sr.ReforgeError) as caught_locks:
        store(slot_count=2, max_locked=3)
    assert caught_locks.value.code == "INVALID_CONFIG"


def test_cost_includes_lock_surcharge():
    g = gear()
    assert g.cost_for("helm", TODAY) == 100
    g.lock("helm", 0)
    g.lock("helm", 1)
    assert g.cost_for("helm", TODAY) == 160


def test_cost_increases_after_confirm_within_same_day():
    g = gear()
    assert g.cost_for("helm", TODAY) == 100
    preview = g.preview("helm", at=TODAY, seed=3)
    g.confirm("helm", preview.token)
    assert g.reforge_count_today("helm", TODAY) == 1
    assert g.cost_for("helm", TODAY) == 150


def test_cost_resets_on_next_local_day():
    g = gear()
    assert g.day_key(TODAY) == "2026-11-28"
    preview = g.preview("helm", at=TODAY, seed=3)
    g.confirm("helm", preview.token)
    assert g.cost_for("helm", TODAY) == 150
    assert g.day_key(TOMORROW) == "2026-11-29"
    assert g.reforge_count_today("helm", TOMORROW) == 0
    assert g.cost_for("helm", TOMORROW) == 100


def test_preview_candidates_capped_by_unlocked_slots_and_seeded():
    g = gear()
    wide = g.preview("helm", at=TODAY, seed=5)
    assert len(wide.candidates) == 4
    g.lock("helm", 0)
    g.lock("helm", 3)
    first = g.preview("helm", at=TODAY, seed=5)
    second = g.preview("helm", at=TODAY, seed=5)
    assert len(first.candidates) == 2
    assert first.candidates == second.candidates
    assert first.cost_shards == g.cost_for("helm", TODAY)
    assert first.locked_slots == (0, 3)


def test_rollback_restores_previous_stats():
    g = gear()
    before = g.stats_of("helm")
    preview = g.preview("helm", at=TODAY, seed=4)
    record = g.confirm("helm", preview.token)
    assert record.before == before
    assert g.stats_of("helm") == record.after
    restored = g.rollback("helm")
    assert restored == before
    assert g.stats_of("helm") == before
    with pytest.raises(sr.ReforgeError) as caught:
        g.rollback("helm")
    assert caught.value.code == "NOTHING_TO_ROLLBACK"


def test_confirm_applies_candidates_to_unlocked_slots():
    g = gear()
    g.lock("helm", 1)
    preview = g.preview("helm", at=TODAY, seed=11)
    record = g.confirm("helm", preview.token)
    after = g.stats_of("helm")
    assert record.before == ("crit", "haste", "mastery", "versatility")
    assert after[0] == preview.candidates[0]
    assert after[2] == preview.candidates[1]
    assert after[3] == preview.candidates[2]
    assert record.after == after


def test_confirm_keeps_locked_slot_values():
    g = gear()
    g.lock("helm", 1)
    preview = g.preview("helm", at=TODAY, seed=17)
    g.confirm("helm", preview.token)
    assert g.stats_of("helm")[1] == "haste"


def test_confirm_with_unknown_token_is_rejected():
    g = gear()
    with pytest.raises(sr.ReforgeError) as caught:
        g.confirm("helm", "tk-does-not-exist")
    assert caught.value.code == "TOKEN_UNKNOWN"
    assert g.stats_of("helm") == ("crit", "haste", "mastery", "versatility")


def test_confirm_without_shards_is_rejected():
    g = store()
    g.create_equipment("helm")
    preview = g.preview("helm", at=TODAY, seed=2)
    with pytest.raises(sr.ReforgeError) as caught:
        g.confirm("helm", preview.token)
    assert caught.value.code == "INSUFFICIENT_SHARDS"
    assert g.stats_of("helm") == ("crit", "haste", "mastery", "versatility")
    assert g.shards_of("helm") == 0


def test_snapshot_restore_roundtrip():
    g = gear()
    g.lock("helm", 1)
    preview = g.preview("helm", at=TODAY, seed=9)
    g.confirm("helm", preview.token)
    state = g.snapshot()
    clone = store()
    clone.restore(state)
    assert clone.stats_of("helm") == g.stats_of("helm")
    assert clone.locked_slots("helm") == (1,)
    assert clone.shards_of("helm") == g.shards_of("helm")
    assert clone.cost_for("helm", TODAY) == g.cost_for("helm", TODAY)
    assert clone.history("helm") == g.history("helm")
    with pytest.raises(sr.ReforgeError) as caught:
        clone.restore(["bad"])
    assert caught.value.code == "SNAPSHOT_INVALID"
