import pytest

import lockdown_mode_guard as lm


def guard(**kwargs):
    return lm.LockdownModeGuard(**kwargs)


def escalated(reason="change window"):
    inst = guard()
    inst.set_level(lm.LEVEL_INTEGRITY, reason)
    return inst


def test_fresh_guard_starts_at_none_and_allows_every_feature():
    inst = guard()
    assert inst.level() == lm.LEVEL_NONE
    assert inst.feature_allowed("kexec") is True
    assert inst.feature_allowed("tracefs") is True
    assert inst.features_for(lm.LEVEL_NONE) == tuple(sorted(lm.FEATURES))
    assert inst.stats()["denials"] == 0


def test_rank_of_orders_levels_and_rejects_unknown_value():
    assert lm.rank_of(lm.LEVEL_NONE) == 0
    assert lm.rank_of(lm.LEVEL_INTEGRITY) == 1
    assert lm.rank_of(lm.LEVEL_CONFIDENTIALITY) == 2
    with pytest.raises(lm.LockdownError) as excinfo:
        lm.rank_of("paranoid")
    assert excinfo.value.code == "LOCKDOWN_LEVEL_INVALID"


def test_set_level_escalation_returns_level_and_writes_audit():
    inst = guard()
    assert inst.set_level(lm.LEVEL_INTEGRITY, "change window 4711") == lm.LEVEL_INTEGRITY
    assert inst.level() == lm.LEVEL_INTEGRITY
    entry = inst.audit_log()[-1]
    assert entry["event"] == "set_level"
    assert entry["from"] == lm.LEVEL_NONE
    assert entry["to"] == lm.LEVEL_INTEGRITY
    assert entry["reason"] == "change window 4711"
    assert inst.stats()["escalations"] == 1


def test_repeating_the_current_level_is_idempotent():
    inst = escalated()
    before = len(inst.audit_log())
    assert inst.set_level(lm.LEVEL_INTEGRITY, "repeat") == lm.LEVEL_INTEGRITY
    assert len(inst.audit_log()) == before
    assert inst.stats()["escalations"] == 1


def test_set_level_rejects_unknown_level_and_keeps_state():
    inst = escalated()
    with pytest.raises(lm.LockdownError) as excinfo:
        inst.set_level("paranoid", "typo")
    assert excinfo.value.code == "LOCKDOWN_LEVEL_INVALID"
    assert inst.level() == lm.LEVEL_INTEGRITY


def test_set_level_requires_a_non_empty_reason():
    inst = guard()
    for reason in ("", "   ", None):
        with pytest.raises(lm.LockdownError) as excinfo:
            inst.set_level(lm.LEVEL_INTEGRITY, reason)
        assert excinfo.value.code == "LOCKDOWN_REASON_REQUIRED"
    assert inst.level() == lm.LEVEL_NONE


def test_integrity_blocks_kernel_write_features():
    inst = escalated()
    for feature in ("kexec", "hibernate", "dev_mem", "ioport"):
        assert inst.feature_allowed(feature) is False
    assert inst.feature_allowed("module_load") is True
    assert inst.feature_allowed("vfs_read") is True


def test_unknown_feature_name_is_rejected():
    inst = escalated()
    with pytest.raises(lm.LockdownError) as excinfo:
        inst.feature_allowed("raw_pci")
    assert excinfo.value.code == "LOCKDOWN_FEATURE_UNKNOWN"


def test_denials_are_audited_and_counted():
    inst = escalated()
    leaked = inst.audit_log()
    leaked.append({"event": "forged"})
    assert all(item["event"] != "forged" for item in inst.audit_log())
    assert inst.feature_allowed("kexec") is False
    last = inst.audit_log()[-1]
    assert last["event"] == "deny"
    assert last["feature"] == "kexec"
    assert inst.stats()["denials"] == 1


def test_reconcile_without_boot_param_follows_config():
    inst = guard()
    assert inst.reconcile("", lm.LEVEL_INTEGRITY) == lm.LEVEL_INTEGRITY
    assert inst.level() == lm.LEVEL_INTEGRITY


def test_reconcile_rejects_invalid_values_without_side_effects():
    inst = guard()
    with pytest.raises(lm.LockdownError) as excinfo:
        inst.reconcile(lm.LEVEL_INTEGRITY, "paranoid")
    assert excinfo.value.code == "LOCKDOWN_LEVEL_INVALID"
    assert inst.level() == lm.LEVEL_NONE
    assert inst.conflicts() == ()


def test_reconcile_needs_at_least_one_source():
    inst = guard()
    for boot, config in ((None, None), ("", "   ")):
        with pytest.raises(lm.LockdownError) as excinfo:
            inst.reconcile(boot, config)
        assert excinfo.value.code == "LOCKDOWN_LEVEL_INVALID"


def test_audit_log_drops_oldest_entries_beyond_capacity():
    inst = guard(max_audit_entries=3)
    inst.set_level(lm.LEVEL_INTEGRITY, "first")
    for _ in range(3):
        inst.feature_allowed("kexec")
    log = inst.audit_log()
    assert len(log) == 3
    assert [item["event"] for item in log] == ["deny", "deny", "deny"]


def test_snapshot_restore_carries_level_audit_and_counters():
    inst = escalated()
    inst.feature_allowed("kexec")
    state = inst.snapshot()
    assert set(state) == {"level", "audit", "conflicts", "stats"}
    clone = guard()
    clone.restore(state)
    assert clone.level() == lm.LEVEL_INTEGRITY
    assert clone.feature_allowed("module_load") is True
    assert clone.audit_log() == inst.audit_log()
    assert clone.stats()["denials"] == inst.stats()["denials"]
    state["audit"].clear()
    state["level"] = lm.LEVEL_NONE
    assert clone.level() == lm.LEVEL_INTEGRITY
    assert clone.audit_log() != []


def test_restore_rejects_malformed_snapshot_without_touching_live_state():
    inst = escalated()
    bad_states = [
        None,
        {},
        {"level": lm.LEVEL_INTEGRITY},
        {"level": "paranoid", "audit": [], "conflicts": [], "stats": {}},
        {"level": lm.LEVEL_INTEGRITY, "audit": "nope", "conflicts": [], "stats": {}},
        {"level": lm.LEVEL_INTEGRITY, "audit": [], "conflicts": [],
         "stats": {"denials": 0}},
    ]
    for bad in bad_states:
        with pytest.raises(lm.LockdownError) as excinfo:
            inst.restore(bad)
        assert excinfo.value.code == "LOCKDOWN_SNAPSHOT_INVALID"
    assert inst.level() == lm.LEVEL_INTEGRITY
