import copy
import threading

import pytest

import playtime_curfew_guard as pc

NOON = "2026-11-28T12:00:00+08:00"
MORNING = "2026-11-28T09:30:00+08:00"
CURFEW_EDGE = "2026-11-28T10:00:00+08:00"
LATE_NIGHT = "2026-11-28T23:00:00+08:00"
NEXT_DAY = "2026-11-29T00:05:00+08:00"
MAINT_A_START = "2026-11-28T09:00:00+08:00"
MAINT_A_END = "2026-11-28T10:00:00+08:00"
MAINT_B_END = "2026-11-28T11:00:00+08:00"
MAINT_C_START = "2026-11-28T12:00:00+08:00"
MAINT_C_END = "2026-11-28T13:00:00+08:00"


def guard(**kwargs):
    kwargs.setdefault("curfew_start", "09:00")
    kwargs.setdefault("curfew_end", "10:00")
    return pc.PlaytimeCurfewGuard(**kwargs)


def beat(lg, seconds, event_id, *, account="acc-1", character="c-1", now=NOON):
    return lg.heartbeat(account_id=account, character_id=character,
                        seconds=seconds, event_id=event_id, now=now)


def test_heartbeat_accumulates_across_characters_of_one_account():
    lg = guard()
    assert beat(lg, 600, "e1", character="c-1") == 600
    assert beat(lg, 300, "e2", character="c-2") == 900
    assert lg.daily_remaining("acc-1", NOON) == 2700
    status = lg.account_status("acc-1", NOON)
    assert status.account_id == "acc-1"
    assert status.day_key == "2026-11-28"
    assert status.played_seconds == 900
    assert status.remaining_seconds == 2700
    assert lg.daily_remaining("acc-2", NOON) == 3600


def test_heartbeat_rejects_invalid_input():
    lg = guard()
    bad_calls = [
        dict(seconds=0, event_id="e1"),
        dict(seconds=-5, event_id="e1"),
        dict(seconds=True, event_id="e1"),
        dict(seconds="600", event_id="e1"),
        dict(seconds=10, event_id=""),
    ]
    for kwargs in bad_calls:
        with pytest.raises(pc.PlaytimeError) as exc:
            lg.heartbeat(account_id="acc-1", character_id="c-1", now=NOON, **kwargs)
        assert exc.value.code == "PLAYTIME_INVALID"

    with pytest.raises(pc.PlaytimeError) as exc:
        lg.heartbeat(account_id="", character_id="c-1", seconds=10,
                     event_id="e1", now=NOON)
    assert exc.value.code == "PLAYTIME_INVALID"
    assert lg.stats()["seconds_counted"] == 0


def test_heartbeat_is_idempotent_per_event_id():
    lg = guard()
    assert beat(lg, 600, "e1") == 600
    assert beat(lg, 600, "e1") == 600
    assert beat(lg, 30, "e2") == 630
    assert lg.daily_remaining("acc-1", NOON) == 2970
    assert lg.stats()["heartbeats"] == 2
    assert lg.stats()["duplicate_events"] == 1
    assert lg.stats()["seconds_counted"] == 630


def test_admit_denies_after_budget_is_exhausted():
    lg = guard(daily_budget_seconds=600)
    beat(lg, 600, "e1")
    out = lg.admit(account_id="acc-1", now=NOON)
    assert out.allowed is False
    assert out.reason == "budget_exhausted"
    assert out.remaining_seconds == 0
    assert out.curfew_active is False
    assert lg.stats()["denied_budget"] == 1


def test_curfew_denial_takes_precedence_over_budget():
    lg = guard(daily_budget_seconds=600)
    beat(lg, 600, "e1", now=MORNING)
    out = lg.admit(account_id="acc-1", now=MORNING)
    assert out.allowed is False
    assert out.reason == "curfew"
    assert out.curfew_active is True
    assert lg.stats()["denied_curfew"] == 1
    assert lg.stats()["denied_budget"] == 0


def test_current_session_may_finish_after_budget_exhausted():
    lg = guard(daily_budget_seconds=600)
    session = lg.begin_session(account_id="acc-1", character_id="c-1",
                               instance_id="inst-1", now=NOON)
    assert session.budget_at_start == 600
    beat(lg, 600, "e1", now="2026-11-28T12:10:00+08:00")
    assert lg.admit(account_id="acc-1", now="2026-11-28T12:20:00+08:00").reason == "budget_exhausted"
    assert lg.end_session(session_id="inst-1", now="2026-11-28T12:40:00+08:00") == 1800
    assert lg.end_session(session_id="inst-1", now="2026-11-28T12:50:00+08:00") == 1800


def test_daily_budget_resets_at_local_midnight():
    lg = guard(daily_budget_seconds=600)
    assert beat(lg, 600, "e1", now=LATE_NIGHT) == 600
    assert lg.daily_remaining("acc-1", LATE_NIGHT) == 0
    assert lg.admit(account_id="acc-1", now=LATE_NIGHT).reason == "budget_exhausted"
    assert beat(lg, 1, "e2", now=NEXT_DAY) == 1
    assert lg.daily_remaining("acc-1", NEXT_DAY) == 599
    assert lg.day_key(LATE_NIGHT) == "2026-11-28"
    assert lg.day_key(NEXT_DAY) == "2026-11-29"


def test_curfew_window_within_one_day_is_enforced():
    lg = guard()
    assert lg.in_curfew(MORNING) is True
    assert lg.in_curfew("2026-11-28T09:00:00+08:00") is True
    out = lg.admit(account_id="acc-1", now=MORNING)
    assert out.allowed is False
    assert out.reason == "curfew"
    assert out.curfew_active is True
    assert out.remaining_seconds == 3600


def test_curfew_window_end_is_exclusive():
    lg = guard()
    assert lg.in_curfew(CURFEW_EDGE) is False
    out = lg.admit(account_id="acc-1", now=CURFEW_EDGE)
    assert out.allowed is True
    assert out.reason == "ok"
    assert out.curfew_active is False
    assert out.remaining_seconds == 3600


def test_register_maintenance_merges_overlapping_windows():
    lg = guard()
    assert lg.register_maintenance(start=MAINT_A_START, end=MAINT_A_END) == 1
    assert lg.register_maintenance(start=MORNING, end=MAINT_B_END) == 1
    assert lg.register_maintenance(start=MAINT_C_START, end=MAINT_C_END) == 2
    with pytest.raises(pc.PlaytimeError) as exc:
        lg.register_maintenance(start=MAINT_C_END, end=MAINT_C_END)
    assert exc.value.code == "PLAYTIME_INVALID"
    with pytest.raises(pc.PlaytimeError) as exc:
        lg.register_maintenance(start=MAINT_C_END, end=MAINT_C_START)
    assert exc.value.code == "PLAYTIME_INVALID"


def test_concurrent_heartbeats_are_all_counted():
    lg = guard()
    errors = []
    barrier = threading.Barrier(16)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            beat(lg, 60, f"e{index}")
        except Exception as exc:  # pragma: no cover - aggregated below
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert lg.daily_remaining("acc-1", NOON) == 3600 - 960
    assert lg.stats()["heartbeats"] == 16
    assert lg.stats()["seconds_counted"] == 960


def test_snapshot_roundtrip_preserves_runtime_state():
    lg = guard()
    beat(lg, 600, "e1")
    lg.begin_session(account_id="acc-1", character_id="c-1",
                     instance_id="inst-1", now=NOON)
    lg.register_maintenance(start=MAINT_A_START, end=MAINT_A_END)

    state = lg.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "accounts", "sessions", "maintenance", "stats"}

    state["accounts"].clear()
    state["stats"]["heartbeats"] = 99
    assert lg.daily_remaining("acc-1", NOON) == 3000
    assert lg.stats()["heartbeats"] == 1

    clone = guard()
    clone.restore(pristine)
    assert clone.daily_remaining("acc-1", NOON) == 3000
    assert clone.account_status("acc-1", NOON).played_seconds == 600
    assert clone.stats()["heartbeats"] == 1
    assert clone.stats()["admitted"] == 1
    assert clone.maintenance_windows() == ((MAINT_A_START, MAINT_A_END),)
    assert clone.end_session(session_id="inst-1", now=NOON) == 0


def test_restore_rejects_malformed_state_without_touching_live_data():
    lg = guard()
    beat(lg, 600, "e1")
    bad_states = [
        None,
        {},
        {"version": 3, "accounts": {}, "sessions": {}, "maintenance": [], "stats": {}},
        {"version": 1, "accounts": [], "sessions": {}, "maintenance": [], "stats": {}},
        {"version": 1, "accounts": {}, "sessions": {}, "maintenance": {},
         "stats": {}},
        {"version": 1, "accounts": {}, "sessions": {}, "maintenance": [],
         "stats": {"heartbeats": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(pc.PlaytimeError) as exc:
            lg.restore(bad)
        assert exc.value.code == "PLAYTIME_SNAPSHOT_INVALID"
    assert lg.daily_remaining("acc-1", NOON) == 3000
    assert lg.stats()["heartbeats"] == 1


def test_stats_track_each_operation_exactly():
    lg = guard(daily_budget_seconds=600)
    beat(lg, 600, "e1")
    beat(lg, 600, "e1")
    lg.admit(account_id="acc-1", now=NOON)
    lg.admit(account_id="acc-1", now=MORNING)
    lg.admit(account_id="acc-2", now=NOON)
    assert lg.stats() == {"heartbeats": 1, "seconds_counted": 600,
                          "duplicate_events": 1, "admitted": 1,
                          "denied_curfew": 1, "denied_budget": 1}


def test_begin_session_denies_with_reason_and_returns_session():
    lg = guard(daily_budget_seconds=600)
    beat(lg, 600, "e1")
    with pytest.raises(pc.PlaytimeError) as exc:
        lg.begin_session(account_id="acc-1", character_id="c-1",
                         instance_id="inst-1", now=NOON)
    assert exc.value.code == "PLAYTIME_DENIED"
    assert exc.value.detail == "budget_exhausted"
    assert lg.stats()["denied_budget"] == 1

    session = lg.begin_session(account_id="acc-2", character_id="c-2",
                               instance_id="inst-2", now=NOON)
    assert session.session_id == "inst-2"
    assert session.account_id == "acc-2"
    assert session.character_id == "c-2"
    assert session.started_at == NOON
    assert session.budget_at_start == 600
