import copy
import threading

import pytest

import sysrq_trigger_guard as sg

T0 = 1000.0


def guard(**kwargs):
    return sg.SysrqTriggerGuard(**kwargs)


def armed(**kwargs):
    g = sg.SysrqTriggerGuard(**kwargs)
    g.set_emergency_enabled(True, subject="ops")
    for category in sg.CATEGORIES:
        g.configure_category(category, enabled=True, subject="ops")
    return g


def test_character_category_mapping_is_fixed():
    g = guard()
    assert sg.CATEGORIES == ("sync", "remount", "terminate", "dump", "reboot")
    assert [g.category_of(ch) for ch in "su"] == ["sync", "remount"]
    assert [g.category_of(ch) for ch in "ei"] == ["terminate", "terminate"]
    assert [g.category_of(ch) for ch in "cmtwl"] == ["dump"] * 5
    assert [g.category_of(ch) for ch in "bo"] == ["reboot", "reboot"]
    assert g.category_of("U") == "remount"
    for bad in ("q", "1", "%"):
        with pytest.raises(sg.SysrqError) as exc:
            g.category_of(bad)
        assert exc.value.code == sg.CODE_UNKNOWN_CHAR
    for bad in ("", "ss", None, 7):
        with pytest.raises(sg.SysrqError) as exc:
            g.category_of(bad)
        assert exc.value.code == sg.CODE_INVALID_REQUEST


def test_configure_category_reports_effective_settings():
    g = guard()
    g.set_emergency_enabled(True, subject="ops")
    cfg = g.configure_category("sync", enabled=True, min_interval=5, subject="ops")
    assert cfg == {"category": "sync", "enabled": True, "min_interval": 5.0,
                   "require_ticket": True}
    reboot = g.configure_category("reboot", enabled=True, subject="ops")
    assert reboot["require_ticket"] is False
    loosened = g.configure_category("remount", enabled=False,
                                    require_ticket=False, subject="ops")
    assert loosened["require_ticket"] is False
    with pytest.raises(sg.SysrqError) as exc:
        g.configure_category("power", enabled=True, subject="ops")
    assert exc.value.code == sg.CODE_UNKNOWN_CATEGORY
    for bad in (dict(enabled="yes"), dict(enabled=True, min_interval=-1),
                dict(enabled=True, min_interval="soon")):
        with pytest.raises(sg.SysrqError) as exc:
            g.configure_category("sync", subject="ops", **bad)
        assert exc.value.code == sg.CODE_INVALID_REQUEST


def test_master_switch_off_refuses_every_trigger():
    g = guard()
    g.configure_category("sync", enabled=True, subject="ops")
    out = g.trigger("s", subject="ops", ticket="CHG-1", now=T0)
    assert out.accepted is False
    assert out.executed is False
    assert out.code == sg.CODE_EMERGENCY_OFF
    assert out.category == "sync"
    assert out.audit_seq == 1
    assert g.emergency_enabled() is False
    assert g.stats()["accepted"] == 0
    assert g.stats()["refused_emergency"] == 1


def test_disabled_category_refuses_and_takes_precedence():
    g = armed()
    g.configure_category("sync", enabled=False, subject="ops")
    g.configure_category("remount", enabled=False, min_interval=600, subject="ops")
    out = g.trigger("s", subject="ops", now=T0)
    assert out.code == sg.CODE_CATEGORY_DISABLED
    assert out.executed is False
    second = g.trigger("u", subject="ops", now=T0)
    assert second.code == sg.CODE_CATEGORY_DISABLED
    assert g.stats()["refused_category"] == 2
    assert g.audit_records()[-1].code == sg.CODE_CATEGORY_DISABLED


def test_non_urgent_categories_require_ticket():
    g = armed()
    missing = g.trigger("u", subject="ops", now=T0)
    assert missing.code == sg.CODE_TICKET_REQUIRED
    assert missing.executed is False
    blank = g.trigger("u", subject="ops", ticket="   ", now=T0)
    assert blank.code == sg.CODE_TICKET_REQUIRED
    ok = g.trigger("u", subject="ops", ticket="CHG-77", now=T0)
    assert ok.accepted is True
    assert ok.executed is True
    assert ok.code == sg.CODE_ACCEPTED
    assert g.stats()["refused_ticket"] == 2
    assert g.stats()["accepted"] == 1


def test_terminate_and_reboot_need_no_ticket():
    g = armed()
    out = g.trigger("i", subject="ops", now=T0)
    assert out.accepted is True
    assert out.category == "terminate"
    assert g.rate_status("terminate")["require_ticket"] is False


def test_rate_window_blocks_until_interval_elapses():
    g = armed()
    g.configure_category("reboot", enabled=True, min_interval=60, subject="ops")
    first = g.trigger("b", subject="ops", now=T0)
    assert first.accepted is True
    blocked = g.trigger("b", subject="ops", now=T0 + 30)
    assert blocked.code == sg.CODE_RATE_LIMITED
    assert blocked.executed is False
    status = g.rate_status("reboot")
    assert status["last_trigger_at"] == T0
    assert status["next_allowed_at"] == T0 + 60
    allowed = g.trigger("b", subject="ops", now=T0 + 60)
    assert allowed.accepted is True
    assert g.stats()["refused_rate"] == 1


def test_every_attempt_is_audited_in_order():
    g = armed()
    g.configure_category("remount", enabled=False, subject="ops")
    g.trigger("s", subject="ops", ticket="CHG-1", now=T0)
    g.trigger("u", subject="ops", now=T0 + 1)
    rows = g.audit_records()
    assert [row.seq for row in rows] == [1, 2]
    assert [row.code for row in rows] == [sg.CODE_ACCEPTED,
                                          sg.CODE_CATEGORY_DISABLED]
    assert [row.accepted for row in rows] == [True, False]
    assert rows[0].subject == "ops"
    assert rows[0].char == "s"
    assert rows[0].category == "sync"
    assert rows[0].at == T0
    assert rows[1].category == "remount"
    assert rows[1].at == T0 + 1


def test_audit_sink_failure_refuses_and_skips_action():
    def broken(record):
        raise RuntimeError("audit volume is read-only")

    g = armed(audit_sink=broken)
    out = g.trigger("s", subject="ops", ticket="CHG-1", now=T0)
    assert out.accepted is False
    assert out.executed is False
    assert out.code == sg.CODE_AUDIT_UNAVAILABLE
    assert out.audit_seq is None
    assert g.audit_records() == ()
    assert g.stats()["refused_audit"] == 1
    assert g.rate_status("sync")["last_trigger_at"] is None

    g.set_audit_sink(None)
    ok = g.trigger("s", subject="ops", ticket="CHG-1", now=T0)
    assert ok.accepted is True
    assert len(g.audit_records()) == 1


def test_audit_records_limit_returns_recent_window():
    g = armed()
    g.trigger("s", subject="a", ticket="C1", now=T0)
    g.trigger("s", subject="b", ticket="C2", now=T0)
    g.trigger("s", subject="c", ticket="C3", now=T0)
    rows = g.audit_records(limit=2)
    assert [row.subject for row in rows] == ["b", "c"]
    assert [row.seq for row in rows] == [2, 3]
    assert len(g.audit_records(limit=10)) == 3
    assert len(g.audit_records()) == 3
    for bad in (0, -1, "2"):
        with pytest.raises(sg.SysrqError) as exc:
            g.audit_records(limit=bad)
        assert exc.value.code == sg.CODE_INVALID_REQUEST


def test_invalid_subject_and_character_raise_without_audit():
    g = armed()
    for subject in ("", "   ", None):
        with pytest.raises(sg.SysrqError) as exc:
            g.trigger("s", subject=subject, ticket="C1", now=T0)
        assert exc.value.code == sg.CODE_INVALID_REQUEST
    with pytest.raises(sg.SysrqError) as exc:
        g.trigger("q", subject="ops", now=T0)
    assert exc.value.code == sg.CODE_UNKNOWN_CHAR
    with pytest.raises(sg.SysrqError) as exc:
        g.trigger("ss", subject="ops", now=T0)
    assert exc.value.code == sg.CODE_INVALID_REQUEST
    with pytest.raises(sg.SysrqError) as exc:
        g.trigger("s", subject="ops", ticket=5, now=T0)
    assert exc.value.code == sg.CODE_INVALID_REQUEST
    assert g.audit_records() == ()
    assert g.stats()["accepted"] == 0


def test_master_switch_outranks_category_state():
    g = guard()
    g.configure_category("sync", enabled=False, subject="ops")
    out = g.trigger("s", subject="ops", now=T0)
    assert out.code == sg.CODE_EMERGENCY_OFF
    assert g.stats()["refused_category"] == 0
    assert g.stats()["refused_emergency"] == 1


def test_snapshot_is_detached_and_restore_roundtrips():
    g = armed()
    g.configure_category("sync", enabled=True, min_interval=30, subject="ops")
    g.trigger("s", subject="ops", ticket="C1", now=T0)
    state = g.snapshot()
    assert {"version", "emergency", "categories", "audit", "stats"} <= set(state)
    pristine = copy.deepcopy(state)
    state["categories"]["sync"]["enabled"] = False
    state["stats"]["accepted"] = 99
    assert g.stats()["accepted"] == 1
    assert g.rate_status("sync")["enabled"] is True

    clone = guard()
    clone.restore(pristine)
    assert clone.emergency_enabled() is True
    assert clone.rate_status("sync")["last_trigger_at"] == T0
    assert clone.rate_status("sync")["min_interval"] == 30
    assert [row.code for row in clone.audit_records()] == [sg.CODE_ACCEPTED]
    blocked = clone.trigger("s", subject="ops", ticket="C2", now=T0 + 5)
    assert blocked.code == sg.CODE_RATE_LIMITED
    assert clone.stats()["refused_rate"] == 1


def test_restore_rejects_malformed_state_without_touching_data():
    g = armed()
    g.trigger("s", subject="ops", ticket="C1", now=T0)
    good = g.snapshot()

    bad_states = [None, {}]
    trimmed = copy.deepcopy(good)
    trimmed.pop("audit")
    bad_states.append(trimmed)
    future = copy.deepcopy(good)
    future["version"] = 2
    bad_states.append(future)
    missing_category = copy.deepcopy(good)
    missing_category["categories"].pop("dump")
    bad_states.append(missing_category)
    missing_field = copy.deepcopy(good)
    missing_field["categories"]["sync"].pop("enabled")
    bad_states.append(missing_field)
    broken_audit = copy.deepcopy(good)
    broken_audit["audit"] = "nope"
    bad_states.append(broken_audit)
    broken_switch = copy.deepcopy(good)
    broken_switch["emergency"] = "yes"
    bad_states.append(broken_switch)

    for bad in bad_states:
        with pytest.raises(sg.SysrqError) as exc:
            g.restore(bad)
        assert exc.value.code == sg.CODE_SNAPSHOT_INVALID

    assert g.stats()["accepted"] == 1
    assert g.rate_status("sync")["last_trigger_at"] == T0
    assert len(g.audit_records()) == 1


def test_concurrent_triggers_admit_only_one_per_window():
    g = armed()
    g.configure_category("sync", enabled=True, min_interval=3600, subject="ops")
    barrier = threading.Barrier(8)
    results = []
    errors = []

    def worker(index):
        try:
            barrier.wait(timeout=5)
            results.append(g.trigger("s", subject=f"w{index}",
                                     ticket=f"C{index}", now=T0))
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(results) == 8
    assert len([r for r in results if r.accepted]) == 1
    assert g.stats()["refused_rate"] == 7
    rows = g.audit_records()
    assert [row.seq for row in rows] == list(range(1, 9))
