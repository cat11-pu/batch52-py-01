import copy
import threading

import pytest

import velocity_anomaly_audit as va


def audit(**kwargs):
    return va.VelocityAnomalyAudit(**kwargs)


def sample(t, x, y=0.0, z=0.0, state="normal", player="p1"):
    return va.Sample(player_id=player, t=t, x=x, y=y, z=z, state=state)


def feed(audit_obj, rows, player="p1"):
    for row in rows:
        audit_obj.ingest(player_id=player, **row)


def test_ingest_records_samples_and_stats():
    a = audit()
    assert a.ingest(player_id="p1", t=0.0, x=0.0, y=0.0, z=0.0) is True
    assert a.ingest(player_id="p1", t=0.5, x=1.0, y=0.0, z=0.0) is True
    assert a.stats()["samples"] == 2
    rows = a.window("p1")
    assert len(rows) == 2
    assert rows[1].x == 1.0
    assert a.score("p1") == 0.0
    assert a.tier("p1") == "none"


def test_compute_speed_uses_horizontal_displacement():
    a = audit()
    first = sample(0.0, 0.0, 0.0, 0.0)
    second = sample(1.0, 3.0, 0.0, 4.0)
    third = sample(2.0, 6.0, 0.0, 8.0)
    assert a.compute_speed(first, second) == 5.0
    assert a.compute_speed(second, third) == 5.0


def test_compute_vertical_speed_is_separate():
    a = audit()
    first = sample(0.0, 0.0, 0.0, 0.0)
    second = sample(2.0, 0.0, -19.0, 0.0)
    assert a.compute_vertical_speed(first, second) == 9.5


def test_three_consecutive_overspeed_samples_make_one_violation():
    a = audit()
    feed(a, [
        dict(t=0.0, x=0.0, y=0.0, z=0.0),
        dict(t=1.0, x=10.0, y=0.0, z=0.0),
        dict(t=2.0, x=20.0, y=0.0, z=0.0),
    ])
    assert a.violation_count("p1") == 0
    feed(a, [dict(t=3.0, x=30.0, y=0.0, z=0.0)])
    assert a.violation_count("p1") == 1
    assert a.score("p1") == 25.0
    assert a.tier("p1") == "warn"
    assert a.violations("p1")[0].speed == 10.0
    assert a.violations("p1")[0].points == 25.0


def test_six_consecutive_overspeed_samples_make_two_violations():
    a = audit()
    feed(a, [dict(t=float(i), x=i * 10.0, y=0.0, z=0.0) for i in range(7)])
    assert a.violation_count("p1") == 2
    assert a.score("p1") == 50.0
    assert a.tier("p1") == "kick"
    assert [v.at for v in a.violations("p1")] == [3.0, 6.0]


def test_normal_samples_do_not_raise_score():
    a = audit()
    feed(a, [dict(t=float(i), x=float(i), y=0.0, z=0.0) for i in range(4)])
    assert a.violations("p1") == ()
    assert a.violation_count("p1") == 0
    assert a.score("p1") == 0.0
    assert a.tier("p1") == "none"


def test_exempt_state_samples_are_not_evaluated():
    a = audit()
    feed(a, [
        dict(t=0.0, x=0.0, y=0.0, z=0.0),
        dict(t=1.0, x=10.0, y=0.0, z=0.0),
        dict(t=2.0, x=20.0, y=0.0, z=0.0),
        dict(t=3.0, x=900.0, y=0.0, z=0.0, state="teleport"),
        dict(t=4.0, x=901.0, y=0.0, z=0.0),
    ])
    assert a.violation_count("p1") == 0
    assert a.score("p1") == 0.0
    assert a.stats()["exempt_samples"] == 1
    assert a.window("p1")[-1].x == 901.0


def test_client_reported_samples_are_rejected():
    a = audit()
    assert a.ingest(player_id="p1", t=0.0, x=0.0, y=0.0, z=0.0,
                    client_report=True) is False
    assert a.stats()["client_rejected"] == 1
    assert a.stats()["samples"] == 0
    assert a.window("p1") == ()


def test_sample_time_must_strictly_increase():
    a = audit()
    a.ingest(player_id="p1", t=5.0, x=0.0, y=0.0, z=0.0)
    for bad in (5.0, 4.0):
        with pytest.raises(va.AuditError) as exc:
            a.ingest(player_id="p1", t=bad, x=1.0, y=0.0, z=0.0)
        assert exc.value.code == "AUDIT_T_SEQUENCE"
    assert len(a.window("p1")) == 1
    assert a.stats()["samples"] == 1


def test_invalid_sample_is_rejected():
    a = audit()
    bad_rows = [
        dict(player_id="", t=0.0, x=0.0, y=0.0, z=0.0),
        dict(player_id="p1", t=0.0, x=0.0, y=0.0, z=0.0, state="ghost"),
        dict(player_id="p1", t=0.0, x=float("nan"), y=0.0, z=0.0),
    ]
    for row in bad_rows:
        with pytest.raises(va.AuditError) as exc:
            a.ingest(**row)
        assert exc.value.code == "AUDIT_INVALID_SAMPLE"
    assert a.stats()["samples"] == 0


def test_window_capacity_is_fixed():
    a = audit(window_size=3)
    feed(a, [dict(t=float(i), x=float(i), y=0.0, z=0.0) for i in range(5)])
    rows = a.window("p1")
    assert len(rows) == 3
    assert [row.t for row in rows] == [2.0, 3.0, 4.0]
    assert a.stats()["samples"] == 5


def test_online_time_decays_score():
    a = audit()
    feed(a, [dict(t=float(i), x=i * 10.0, y=0.0, z=0.0) for i in range(4)])
    assert a.score("p1") == 25.0
    assert a.add_online_time("p1", 60.0) == 20.0
    assert a.add_online_time("p1", 600.0) == 0.0
    assert a.add_online_time("p1", 60.0) == 0.0
    assert a.stats()["online_seconds"] == 720.0


def test_score_cap_and_enforcement_is_idempotent():
    a = audit()
    feed(a, [dict(t=float(i), x=i * 10.0, y=0.0, z=0.0) for i in range(16)])
    assert a.violation_count("p1") == 5
    assert a.score("p1") == 100.0
    assert a.tier("p1") == "ban"
    assert a.apply_enforcement("p1") == "ban"
    assert a.apply_enforcement("p1") == "ban"
    assert a.stats()["enforcements"] == 1


def test_snapshot_is_detached_and_restore_roundtrips():
    a = audit()
    feed(a, [dict(t=float(i), x=i * 10.0, y=0.0, z=0.0) for i in range(4)])
    state = a.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "players", "stats", "config"}

    state["players"]["p1"]["score"] = 999.0
    state["stats"]["violations"] = 99
    assert a.score("p1") == 25.0
    assert a.stats()["violations"] == 1

    clone = audit()
    clone.restore(pristine)
    assert clone.score("p1") == 25.0
    assert clone.violation_count("p1") == 1
    assert len(clone.window("p1")) == 4
    assert clone.stats()["samples"] == 4


def test_restore_rejects_malformed_state():
    a = audit()
    feed(a, [dict(t=float(i), x=i * 10.0, y=0.0, z=0.0) for i in range(4)])
    bad_states = [
        None,
        {},
        {"version": 2, "players": {}, "stats": {}, "config": {}},
        {"version": 1, "players": [], "stats": {}, "config": {}},
        {"version": 1, "players": {}, "stats": {"samples": 1}, "config": {}},
    ]
    for bad in bad_states:
        with pytest.raises(va.AuditError) as exc:
            a.restore(bad)
        assert exc.value.code == "AUDIT_SNAPSHOT_INVALID"
    assert a.score("p1") == 25.0
    assert a.violation_count("p1") == 1
