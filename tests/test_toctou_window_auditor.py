import copy
import threading

import pytest

import toctou_window_auditor as tw


def auditor(**kwargs):
    return tw.ToctouWindowAuditor(**kwargs)


def stmt(index, verb, call, path=None):
    return {"index": index, "verb": verb, "call": call, "path": path}


def node(name, statements):
    return {"name": name, "statements": statements}


def write_pair(name, path, base=0):
    return (stmt(base, "check", "os.path.exists", path),
            stmt(base + 1, "write", "open:w", path))


def test_audit_reports_adjacent_write_window():
    ev = auditor()
    windows = ev.audit_function(node("write_cache", [
        stmt(0, "check", "os.path.exists", "/tmp/cache.bin"),
        stmt(1, "write", "open:w", "/tmp/cache.bin"),
    ]))
    assert windows == (tw.Window("write_cache", "/tmp/cache.bin", 0,
                                 "os.path.exists", 1, "open:w", "TOCTOU_WRITE"),)
    assert ev.findings() == windows
    assert ev.audited() == ("write_cache",)
    assert ev.stats() == {"audits": 1, "statements": 2, "windows": 1,
                          "suppressed": 0, "restores": 0}


def test_audit_uses_rule_per_use_verb():
    ev = auditor()
    windows = ev.audit_function(node("cleanup", [
        stmt(0, "check", "os.path.isfile", "/tmp/a"),
        stmt(1, "delete", "os.remove", "/tmp/a"),
        stmt(2, "check", "os.access", "/tmp/b"),
        stmt(3, "rename", "os.rename", "/tmp/b"),
    ]))
    assert [(item.rule_id, item.use_call, item.use_index) for item in windows] == [
        ("TOCTOU_DELETE", "os.remove", 1),
        ("TOCTOU_RENAME", "os.rename", 3),
    ]


def test_rebind_cancels_pending_window():
    ev = auditor()
    windows = ev.audit_function(node("safe", [
        stmt(0, "check", "os.path.exists", "/tmp/a"),
        stmt(1, "rebind", "open:fd", "/tmp/a"),
        stmt(2, "write", "open:w", "/tmp/a"),
    ]))
    assert windows == ()
    assert ev.findings() == ()
    assert ev.track_path("/tmp/a").rebinds == (1,)
    assert ev.stats()["windows"] == 0


def test_track_path_aggregates_checks_uses_and_rebinds():
    ev = auditor()
    ev.audit_function(node("rotate", [
        stmt(0, "check", "os.path.exists", "/tmp/c"),
        stmt(1, "write", "open:w", "/tmp/c"),
        stmt(2, "log", "logging.info"),
        stmt(3, "rebind", "assign:path", "/tmp/c"),
        stmt(4, "check", "os.access", "/tmp/c"),
        stmt(5, "rename", "os.rename", "/tmp/c"),
    ]))
    assert ev.track_path("/tmp/c") == tw.PathTrack("/tmp/c", (0, 4), (1, 5), (3,))
    assert [(item.check_index, item.use_index) for item in ev.findings()] == [(0, 1),
                                                                             (4, 5)]


def test_window_of_returns_window_or_rejects_unknown_index():
    ev = auditor()
    ev.audit_function(node("f", [
        stmt(0, "check", "os.path.exists", "/tmp/x"),
        stmt(1, "write", "open:w", "/tmp/x"),
        stmt(2, "log", "logging.debug"),
    ]))
    window = ev.window_of(0)
    assert window == tw.Window("f", "/tmp/x", 0, "os.path.exists", 1, "open:w",
                               "TOCTOU_WRITE")
    for missing in (1, 2, 99):
        with pytest.raises(tw.AuditError) as refused:
            ev.window_of(missing)
        assert refused.value.code == "AUDIT_WINDOW_UNKNOWN"


def test_audit_rejects_malformed_node_and_statements():
    ev = auditor()
    for bad in (None, {}, {"name": "f"}, {"name": "f", "statements": "nope"},
                {"statements": list(write_pair("f", "/tmp/a"))}):
        with pytest.raises(tw.AuditError) as refused:
            ev.audit_function(bad)
        assert refused.value.code == "AUDIT_NODE_INVALID"

    bad_statements = [
        [stmt(0, "stat", "os.stat", "/tmp/a")],
        [stmt(0, "write", "open:w")],
        [stmt(0, "check", "", "/tmp/a")],
        [stmt(0, "check", "os.path.exists", "/tmp/a"),
         stmt(0, "write", "open:w", "/tmp/a")],
        [stmt(1, "check", "os.path.exists", "/tmp/a")],
    ]
    for statements in bad_statements:
        with pytest.raises(tw.AuditError) as refused:
            ev.audit_function(node("f", statements))
        assert refused.value.code == "AUDIT_STATEMENT_INVALID"
    assert ev.stats()["audits"] == 0


def test_audit_rejects_oversized_node():
    ev = auditor(max_statements=3)
    too_big = node("f", [stmt(0, "check", "os.path.exists", "/tmp/a"),
                         stmt(1, "write", "open:w", "/tmp/a"),
                         stmt(2, "log", "logging.info"),
                         stmt(3, "other", "pass")])
    with pytest.raises(tw.AuditError) as refused:
        ev.audit_function(too_big)
    assert refused.value.code == "AUDIT_NODE_TOO_LARGE"
    assert ev.stats()["audits"] == 0
    assert len(ev.audit_function(node("g", [
        stmt(0, "check", "os.path.exists", "/tmp/b"),
        stmt(1, "write", "open:w", "/tmp/b"),
        stmt(2, "log", "logging.info"),
    ]))) == 1


def test_reaudit_replaces_windows_and_keeps_audit_order():
    ev = auditor()
    ev.audit_function(node("f", list(write_pair("f", "/tmp/f1"))))
    ev.audit_function(node("g", list(write_pair("g", "/tmp/g1"))))
    assert ev.audited() == ("f", "g")
    ev.audit_function(node("f", list(write_pair("f", "/tmp/f2"))))
    assert ev.audited() == ("f", "g")
    assert [(item.function, item.path) for item in ev.findings()] == [
        ("f", "/tmp/f2"), ("g", "/tmp/g1")]
    assert ev.stats()["audits"] == 3
    assert ev.stats()["windows"] == 2


def test_findings_are_sorted_by_function_and_use_index():
    ev = auditor()
    ev.audit_function(node("zeta", [
        stmt(0, "check", "os.path.exists", "/tmp/z"),
        stmt(1, "write", "open:w", "/tmp/z"),
        stmt(2, "check", "os.path.exists", "/tmp/z2"),
        stmt(3, "delete", "os.remove", "/tmp/z2"),
    ]))
    ev.audit_function(node("alpha", list(write_pair("alpha", "/tmp/a"))))
    assert [(item.function, item.use_index) for item in ev.findings()] == [
        ("alpha", 1), ("zeta", 1), ("zeta", 3)]


def test_suppress_removes_matching_finding():
    ev = auditor()
    ev.audit_function(node("f", list(write_pair("f", "/tmp/a"))))
    suppression = ev.suppress("TOCTOU_WRITE", "false positive on tmpfs",
                              approver="alice")
    assert suppression == tw.Suppression("TOCTOU_WRITE", None, None,
                                         "false positive on tmpfs", "alice")
    assert ev.findings() == ()
    assert ev.suppressions() == (suppression,)
    assert ev.stats()["suppressed"] == 1
    assert ev.stats()["windows"] == 1


def test_suppression_is_scoped_to_function():
    ev = auditor()
    ev.audit_function(node("f", list(write_pair("f", "/tmp/a"))))
    ev.audit_function(node("g", list(write_pair("g", "/tmp/b"))))
    ev.suppress("TOCTOU_WRITE", "reviewed", approver="alice", function="f")
    assert [(item.function, item.path) for item in ev.findings()] == [("g", "/tmp/b")]
    assert ev.stats()["suppressed"] == 1


def test_suppression_is_scoped_to_path_and_sorted_by_rule():
    ev = auditor()
    ev.audit_function(node("f", [
        stmt(0, "check", "os.path.exists", "/tmp/a"),
        stmt(1, "write", "open:w", "/tmp/a"),
        stmt(2, "check", "os.path.exists", "/tmp/b"),
        stmt(3, "delete", "os.remove", "/tmp/b"),
    ]))
    ev.suppress("TOCTOU_WRITE", "reviewed", approver="alice", path="/tmp/a")
    ev.suppress("TOCTOU_DELETE", "reviewed", approver="bob", path="/tmp/other")
    assert [item.rule_id for item in ev.findings()] == ["TOCTOU_DELETE"]
    assert [item.rule_id for item in ev.suppressions()] == ["TOCTOU_DELETE",
                                                           "TOCTOU_WRITE"]
    assert [item.reason for item in ev.suppressions()] == ["reviewed", "reviewed"]


def test_concurrent_audits_are_consistent():
    ev = auditor()
    errors = []
    barrier = threading.Barrier(6)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            ev.audit_function(node(f"f{index}",
                                   list(write_pair(f"f{index}", f"/tmp/s{index}"))))
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(ev.findings()) == 6
    assert sorted(item.function for item in ev.findings()) == [f"f{index}"
                                                              for index in range(6)]
    assert ev.stats()["audits"] == 6
    assert ev.stats()["windows"] == 6


def test_snapshot_restore_and_detached_state():
    ev = auditor()
    ev.audit_function(node("f", [
        stmt(0, "check", "os.path.exists", "/tmp/a"),
        stmt(1, "write", "open:w", "/tmp/a"),
        stmt(2, "check", "os.path.exists", "/tmp/b"),
        stmt(3, "delete", "os.remove", "/tmp/b"),
    ]))
    ev.suppress("TOCTOU_WRITE", "reviewed", approver="alice")

    state = ev.snapshot()
    pristine = copy.deepcopy(state)
    assert set(state) == {"version", "audits", "windows", "suppressions", "stats"}
    state["windows"].clear()
    state["stats"]["audits"] = 99
    assert ev.stats()["audits"] == 1
    assert [item.rule_id for item in ev.findings()] == ["TOCTOU_DELETE"]

    clone = auditor()
    clone.restore(pristine)
    assert clone.audited() == ("f",)
    assert [item.rule_id for item in clone.findings()] == ["TOCTOU_DELETE"]
    assert clone.suppressions()[0].approver == "alice"
    assert clone.stats()["audits"] == 1
    assert clone.stats()["suppressed"] == 1
    assert clone.stats()["restores"] == 1


def test_restore_rejects_malformed_state():
    ev = auditor()
    ev.audit_function(node("f", list(write_pair("f", "/tmp/a"))))
    state = ev.snapshot()
    pristine_copy = copy.deepcopy(state)
    ev.restore(pristine_copy)
    assert ev.stats()["restores"] == 1

    bad_states = [
        {},
        {"version": 2, "audits": [], "windows": [], "suppressions": [], "stats": {}},
        {"version": 1, "audits": [], "windows": [], "suppressions": [],
         "stats": {"audits": 0}},
    ]
    for bad in bad_states:
        with pytest.raises(tw.AuditError) as refused:
            ev.restore(bad)
        assert refused.value.code == "AUDIT_SNAPSHOT_INVALID"
    assert ev.stats()["restores"] == 1
    assert len(ev.findings()) == 1
