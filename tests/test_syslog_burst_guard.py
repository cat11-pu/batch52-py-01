import pytest

import syslog_burst_guard as sb


def guard(**kwargs):
    return sb.SyslogBurstGuard(**kwargs)


def test_service_name_and_priority_validation():
    g = guard()
    with pytest.raises(sb.SyslogGuardError) as bad_service:
        g.admit("Bad Service", sb.PRIO_INFO, 0)
    assert bad_service.value.code == "SYSLOG_INVALID_SERVICE"
    with pytest.raises(sb.SyslogGuardError) as long_service:
        g.admit("x" * 65, sb.PRIO_INFO, 0)
    assert long_service.value.code == "SYSLOG_INVALID_SERVICE"
    with pytest.raises(sb.SyslogGuardError) as high:
        g.admit("db", 8, 0)
    assert high.value.code == "SYSLOG_INVALID_PRIORITY"
    with pytest.raises(sb.SyslogGuardError) as low:
        g.admit("db", -1, 0)
    assert low.value.code == "SYSLOG_INVALID_PRIORITY"
    assert g.stats()["services"] == 0


def test_priority_name_mapping():
    g = guard()
    assert tuple(g.priority_name(p) for p in range(8)) == (
        "emergency", "alert", "critical", "error",
        "warning", "notice", "info", "debug")
    with pytest.raises(sb.SyslogGuardError) as err:
        g.priority_name(8)
    assert err.value.code == "SYSLOG_INVALID_PRIORITY"


def test_admit_within_burst_is_admitted():
    g = guard(burst=3, window_seconds=10)
    for expected in (1, 2, 3):
        out = g.admit("db", sb.PRIO_ERR, 4)
        assert out.admitted is True
        assert out.reason == "SYSLOG_ADMITTED"
        assert out.window_used == expected
    assert (out.service, out.priority, out.window_start) == ("db", sb.PRIO_ERR, 0)


def test_burst_exhausted_returns_rate_limited():
    g = guard(burst=2, window_seconds=10)
    g.admit("db", sb.PRIO_ERR, 0)
    g.admit("db", sb.PRIO_ERR, 0)
    out = g.admit("db", sb.PRIO_ERR, 0)
    assert (out.admitted, out.reason) == (False, "SYSLOG_RATE_LIMITED")
    assert out.window_used == 2
    assert g.state("db")["dropped"] == 1
    assert g.stats()["limited"] == 1


def test_window_rollover_restores_quota():
    g = guard(burst=2, window_seconds=10)
    assert g.admit("db", sb.PRIO_ERR, 3).admitted is True
    assert g.admit("db", sb.PRIO_ERR, 3).admitted is True
    assert g.admit("db", sb.PRIO_ERR, 4).admitted is False
    later = g.admit("db", sb.PRIO_ERR, 10)
    assert later.admitted is True
    assert later.window_start == 10
    assert later.window_used == 1
    assert g.state("db")["dropped"] == 0
    assert g.state("db")["suppressed"] is False


def test_windows_align_to_fixed_boundaries():
    g = guard(burst=5, window_seconds=10)
    first = g.admit("db", sb.PRIO_INFO, 25)
    assert (first.window_start, first.window_used) == (20, 1)
    assert g.admit("db", sb.PRIO_INFO, 29).window_used == 2
    rolled = g.admit("db", sb.PRIO_INFO, 30)
    assert (rolled.window_start, rolled.window_used) == (30, 1)


def test_services_are_isolated():
    g = guard(burst=1, window_seconds=10)
    assert g.admit("db", sb.PRIO_ERR, 0).admitted is True
    assert g.admit("api", sb.PRIO_ERR, 0).admitted is True
    assert g.admit("db", sb.PRIO_ERR, 1).admitted is False
    assert g.admit("api", sb.PRIO_ERR, 1).admitted is False
    assert g.services() == ("api", "db")
    assert g.stats()["services"] == 2


def test_suppression_entry_after_drop_threshold():
    g = guard(burst=2, window_seconds=10, suppress_seconds=30)
    g.admit("db", sb.PRIO_ERR, 0)
    g.admit("db", sb.PRIO_ERR, 0)
    assert g.admit("db", sb.PRIO_ERR, 1).reason == "SYSLOG_RATE_LIMITED"
    assert g.state("db")["suppressed"] is False
    assert g.admit("db", sb.PRIO_ERR, 2).reason == "SYSLOG_RATE_LIMITED"
    state = g.state("db")
    assert state["suppressed"] is True
    assert state["suppressed_until"] == 32
    assert g.admit("db", sb.PRIO_ERR, 3).reason == "SYSLOG_SUPPRESSED"
    assert g.state("db")["suppressed_until"] == 32


def test_suppression_expires_at_configured_time():
    g = guard(burst=1, window_seconds=10, suppress_seconds=30)
    assert g.admit("db", sb.PRIO_ERR, 100).admitted is True
    assert g.admit("db", sb.PRIO_ERR, 101).reason == "SYSLOG_RATE_LIMITED"
    assert g.state("db")["suppressed_until"] == 131
    assert g.admit("db", sb.PRIO_ERR, 130).reason == "SYSLOG_SUPPRESSED"
    out = g.admit("db", sb.PRIO_ERR, 131)
    assert out.admitted is True
    assert g.state("db")["suppressed"] is False
    assert g.state("db")["suppressed_until"] is None


def test_state_shape_for_fresh_and_used_service():
    g = guard()
    assert g.state("db") == {"service": "db", "burst": 5, "window_seconds": 10,
                             "window_start": None, "used": 0, "dropped": 0,
                             "dropped_total": 0, "suppressed": False,
                             "suppressed_until": None}
    g.admit("db", sb.PRIO_INFO, 12)
    assert g.state("db") == {"service": "db", "burst": 5, "window_seconds": 10,
                             "window_start": 10, "used": 1, "dropped": 0,
                             "dropped_total": 0, "suppressed": False,
                             "suppressed_until": None}


def test_configure_applies_to_fresh_service():
    g = guard()
    assert g.configure("api", burst=2, window_seconds=5) == {"burst": 2, "window_seconds": 5}
    assert g.admit("api", sb.PRIO_INFO, 0).admitted is True
    assert g.admit("api", sb.PRIO_INFO, 0).admitted is True
    assert g.admit("api", sb.PRIO_INFO, 0).admitted is False
    assert g.state("api")["burst"] == 2
    assert g.state("api")["window_seconds"] == 5
    assert g.stats()["services"] == 1


def test_configure_rejects_bad_values():
    g = guard()
    with pytest.raises(sb.SyslogGuardError) as zero_burst:
        g.configure("api", burst=0)
    assert zero_burst.value.code == "SYSLOG_INVALID_CONFIG"
    with pytest.raises(sb.SyslogGuardError) as zero_window:
        g.configure("api", window_seconds=0)
    assert zero_window.value.code == "SYSLOG_INVALID_CONFIG"
    with pytest.raises(sb.SyslogGuardError) as bad_service:
        g.configure("API", burst=1)
    assert bad_service.value.code == "SYSLOG_INVALID_SERVICE"
    with pytest.raises(sb.SyslogGuardError) as burst:
        sb.SyslogBurstGuard(burst=0)
    assert burst.value.code == "SYSLOG_INVALID_CONFIG"
    with pytest.raises(sb.SyslogGuardError) as suppress:
        sb.SyslogBurstGuard(suppress_seconds=0)
    assert suppress.value.code == "SYSLOG_INVALID_CONFIG"
    assert g.state("api")["burst"] == 5


def test_stats_counters():
    g = guard(burst=2, window_seconds=10, suppress_seconds=5)
    assert g.stats() == {"services": 0, "admitted": 0, "limited": 0,
                         "suppressed_dropped": 0, "summaries": 0}
    g.admit("db", sb.PRIO_ERR, 0)
    g.admit("db", sb.PRIO_ERR, 0)
    g.admit("db", sb.PRIO_ERR, 1)
    g.admit("db", sb.PRIO_ERR, 2)
    g.admit("db", sb.PRIO_ERR, 3)
    assert g.stats() == {"services": 1, "admitted": 2, "limited": 2,
                         "suppressed_dropped": 1, "summaries": 0}


def test_snapshot_restore_roundtrip():
    g = guard(burst=2, window_seconds=10, suppress_seconds=30)
    g.admit("db", sb.PRIO_ERR, 100)
    g.admit("db", sb.PRIO_ERR, 100)
    g.admit("db", sb.PRIO_ERR, 101)
    saved = g.snapshot()
    assert saved["version"] == 1
    clone = guard()
    clone.restore(saved)
    assert clone.stats() == g.stats()
    assert clone.state("db") == g.state("db")
    out = clone.admit("db", sb.PRIO_ERR, 102)
    assert (out.admitted, out.reason) == (False, "SYSLOG_RATE_LIMITED")
    assert clone.state("db")["dropped"] == 2
    assert clone.state("db")["suppressed"] is True
    saved["services"].clear()
    assert clone.state("db")["used"] == 2


def test_restore_rejects_malformed_state():
    g = guard()
    g.admit("db", sb.PRIO_ERR, 0)
    for bad in ({"version": 2}, {"version": 1, "services": {}, "stats": {}}):
        with pytest.raises(sb.SyslogGuardError) as err:
            g.restore(bad)
        assert err.value.code == "SYSLOG_SNAPSHOT_INVALID"
    assert g.state("db")["used"] == 1
    assert g.restore(g.snapshot()) is None
    assert g.state("db")["used"] == 1
