import copy
import threading

import pytest

import sqli_taint_guard as sg


def guard(**kwargs):
    return sg.SqliTaintGuard(**kwargs)


def test_register_source_and_mark_value_is_idempotent():
    g = guard()
    spec = g.register_source("login.username", kind="request")
    assert isinstance(spec, sg.SourceSpec)
    assert (spec.source_id, spec.kind, spec.taint_ids) == (
        "login.username", "request", ())
    first = g.mark_value("login.username", "admin' --")
    second = g.mark_value("login.username", "admin' --")
    assert first == second == "taint-1"
    assert g.sources() == (sg.SourceSpec("login.username", "request", ("taint-1",)),)
    assert g.stats() == {"sources": 1, "taints": 1, "scans": 0, "findings": 0,
                         "persisted": 0, "statements": 0}
    with pytest.raises(sg.SqliGuardError) as exc:
        g.mark_value("login.missing", "x")
    assert exc.value.code == "SOURCE_UNKNOWN"


def test_analyze_query_reports_placeholders_words_and_literals():
    g = guard()
    sql = "SELECT id, name FROM users WHERE id = ? AND name = 'O''Brien'"
    report = g.analyze_query(sql)
    assert report.placeholders == 1
    assert report.literals == ("O'Brien",)
    assert report.words == ("SELECT", "ID", "NAME", "FROM", "USERS",
                            "WHERE", "ID", "AND", "NAME")
    with pytest.raises(sg.SqliGuardError) as exc:
        g.analyze_query("SELECT * FROM t WHERE a = 'unterminated")
    assert exc.value.code == "QUERY_INVALID"
    with pytest.raises(sg.SqliGuardError) as exc2:
        g.analyze_query("")
    assert exc2.value.code == "QUERY_INVALID"


def test_clean_query_with_literal_keywords_is_safe():
    g = guard()
    out = g.scan_query("SELECT id FROM users WHERE name = 'a UNION SELECT b'")
    assert out.safe is True
    assert out.findings == ()
    assert g.stats()["scans"] == 1
    assert g.stats()["findings"] == 0


def test_tainted_value_in_query_is_reported():
    g = guard()
    g.register_source("search.q")
    g.mark_value("search.q", "1 OR 1=1")
    sql = "SELECT id FROM users WHERE id = 1 OR 1=1"
    out = g.scan_query(sql)
    assert out.safe is False
    assert [(f.code, f.position, f.fragment) for f in out.findings] == [
        ("TAINT_CONCAT", sql.index("1 OR 1=1"), "1 OR 1=1")]
    assert g.stats()["findings"] == 1


def test_comment_markers_outside_literals_are_reported():
    g = guard()
    cases = [
        ("SELECT id FROM users WHERE name = 'admin' -- x", "--"),
        ("SELECT id FROM users WHERE a = 1 # tail", "#"),
        ("SELECT 1 /* note */", "/*"),
    ]
    for sql, marker in cases:
        out = g.scan_query(sql)
        assert [f.code for f in out.findings] == ["COMMENT_STRIPPED"]
        assert out.findings[0].position == sql.index(marker)
        assert out.findings[0].fragment == marker
    assert g.stats()["scans"] == 3


def test_union_select_injection_is_reported():
    g = guard()
    sql = "SELECT id FROM users WHERE id = ? UNION SELECT name FROM secrets"
    out = g.scan_query(sql)
    assert [f.code for f in out.findings] == ["UNION_INJECTION"]
    assert out.findings[0].position == sql.index("UNION")
    assert out.findings[0].fragment == "UNION"


def test_stacked_query_and_position_ordering():
    g = guard()
    sql = "SELECT 1; SELECT 2 UNION SELECT 3"
    out = g.scan_query(sql)
    assert [(f.code, f.position) for f in out.findings] == [
        ("STACKED_QUERY", sql.index(";")),
        ("UNION_INJECTION", sql.index("UNION")),
    ]
    trailing = g.scan_query("SELECT 1;")
    assert trailing.safe is True


def test_backslash_escaped_quote_is_reported():
    g = guard()
    sql = "SELECT id FROM users WHERE name = 'O\\'Brien'"
    out = g.scan_query(sql)
    assert [f.code for f in out.findings] == ["ESCAPE_BYPASS"]
    assert out.findings[0].position == sql.index("\\")
    assert out.findings[0].fragment == "\\'"
    assert g.stats()["scans"] == 1


def test_findings_are_sequential_and_bounded():
    g = guard(max_findings=3)
    sql = "SELECT * FROM t WHERE a = 1; SELECT 1"
    for _ in range(5):
        out = g.scan_query(sql)
        assert out.safe is False
    entries = g.findings()
    assert [entry["seq"] for entry in entries] == [3, 4, 5]
    assert [entry["code"] for entry in entries] == ["STACKED_QUERY"] * 3
    assert all(entry["position"] == sql.index(";") for entry in entries)
    assert g.stats()["scans"] == 5
    assert g.stats()["findings"] == 5


def test_identifier_validation_accepts_only_allowlisted_names():
    g = guard()
    g.allow_identifier("table", "users")
    g.allow_identifier("column", "id")
    g.allow_identifier("column", "display_name")
    assert g.validate_identifier("table", "users") == "users"
    assert g.validate_identifier("column", "display_name") == "display_name"
    for bad in ["users; DROP TABLE x", "1users", "user name", ""]:
        with pytest.raises(sg.SqliGuardError) as exc:
            g.validate_identifier("table", bad)
        assert exc.value.code == "IDENTIFIER_INVALID"
    with pytest.raises(sg.SqliGuardError) as exc2:
        g.validate_identifier("column", "password")
    assert exc2.value.code == "IDENTIFIER_NOT_ALLOWED"
    with pytest.raises(sg.SqliGuardError) as exc3:
        g.validate_identifier("schema", "users")
    assert exc3.value.code == "IDENTIFIER_INVALID"


def test_build_query_emits_placeholders_for_values():
    g = guard()
    g.allow_identifier("table", "users")
    for column in ("id", "name", "status"):
        g.allow_identifier("column", column)
    stmt = g.build_query(table="users", columns=["id", "name"],
                         where=[("status", "=", "active")])
    assert stmt.sql == "SELECT id, name FROM users WHERE status = ?"
    assert stmt.placeholders == 1
    assert stmt.params == ("active",)
    plain = g.build_query(table="users", columns=["id"])
    assert plain.sql == "SELECT id FROM users"
    assert plain.placeholders == 0
    assert g.stats()["statements"] == 2


def test_build_query_refuses_unknown_parts():
    g = guard()
    g.allow_identifier("table", "users")
    g.allow_identifier("column", "id")
    with pytest.raises(sg.SqliGuardError) as exc:
        g.build_query(table="secrets", columns=["id"])
    assert exc.value.code == "IDENTIFIER_NOT_ALLOWED"
    with pytest.raises(sg.SqliGuardError) as exc2:
        g.build_query(table="users", columns=["password"])
    assert exc2.value.code == "IDENTIFIER_NOT_ALLOWED"
    with pytest.raises(sg.SqliGuardError) as exc3:
        g.build_query(table="users", columns=["id"], where=[("id", "||", "1")])
    assert exc3.value.code == "OPERATOR_INVALID"
    with pytest.raises(sg.SqliGuardError) as exc4:
        g.build_query(table="users; DROP TABLE x", columns=["id"])
    assert exc4.value.code == "IDENTIFIER_INVALID"
    with pytest.raises(sg.SqliGuardError) as exc5:
        g.build_query(table="users", columns=[])
    assert exc5.value.code == "QUERY_INVALID"
    assert g.stats()["statements"] == 0


def test_record_persisted_keeps_value_for_rescan():
    g = guard()
    g.register_source("profile.nickname")
    g.allow_identifier("table", "profiles")
    g.allow_identifier("column", "nickname")
    taint = g.mark_value("profile.nickname", "x' UNION SELECT 1 --")
    record = g.record_persisted("profiles", "nickname", taint)
    assert isinstance(record, sg.PersistedValue)
    assert (record.table, record.column, record.taint_id) == (
        "profiles", "nickname", taint)
    assert record.value == "x' UNION SELECT 1 --"
    assert g.stats()["persisted"] == 1
    with pytest.raises(sg.SqliGuardError) as exc:
        g.record_persisted("profiles", "nickname", "taint-99")
    assert exc.value.code == "TAINT_UNKNOWN"
    with pytest.raises(sg.SqliGuardError) as exc2:
        g.record_persisted("profiles", "avatar", taint)
    assert exc2.value.code == "IDENTIFIER_NOT_ALLOWED"


def test_snapshot_restore_roundtrip_and_malformed_rejection():
    g = guard(max_findings=5)
    g.register_source("s1")
    g.mark_value("s1", "DROP TABLE t")
    sql = "SELECT 1; DROP TABLE t"
    out = g.scan_query(sql)
    assert [(f.code, f.position) for f in out.findings] == [
        ("STACKED_QUERY", sql.index(";")),
        ("TAINT_CONCAT", sql.index("DROP TABLE t")),
    ]
    state = g.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"schema", "sources", "taints", "persisted",
                             "findings", "stats"}

    state["taints"].clear()
    state["stats"]["scans"] = 99
    assert g.stats()["scans"] == 1
    assert g.findings()[-1]["code"] == "TAINT_CONCAT"

    clone = guard(max_findings=5)
    clone.restore(pristine)
    assert clone.sources() == (sg.SourceSpec("s1", "request", ("taint-1",)),)
    assert clone.stats()["scans"] == 1
    assert clone.stats()["findings"] == 2
    assert clone.scan_query("SELECT 2").safe is True

    bad_states = [
        None,
        {},
        {"schema": 1, "sources": "nope", "taints": [], "persisted": [],
         "findings": [], "stats": {}},
        {"schema": 1, "sources": [], "taints": {}, "persisted": [],
         "findings": [], "stats": {}},
        {"schema": 1, "sources": [], "taints": [], "persisted": [],
         "findings": [], "stats": {"sources": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(sg.SqliGuardError) as exc:
            g.restore(bad)
        assert exc.value.code == "SNAPSHOT_INVALID"
    assert g.sources() == (sg.SourceSpec("s1", "request", ("taint-1",)),)
    assert g.stats()["taints"] == 1


def test_concurrent_registration_and_scanning():
    g = guard()
    errors = []
    barrier = threading.Barrier(10)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            g.register_source(f"src-{index:02d}")
            g.mark_value(f"src-{index:02d}", f"value-{index}")
            out = g.scan_query("SELECT id FROM t WHERE id = ?")
            assert out.safe is True
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,))
               for index in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(g.sources()) == 10
    assert g.stats()["scans"] == 10
    assert g.stats()["taints"] == 10
    assert g.stats()["findings"] == 0
