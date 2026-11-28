import sql_concat_auditor
from sql_concat_auditor import Finding, SqlConcatAuditor


def test_normalize_collapses_inner_whitespace():
    auditor = SqlConcatAuditor()
    assert auditor.normalize_template("SELECT  a\n   FROM t") == "SELECT a FROM t"


def test_normalize_strips_trailing_semicolon():
    auditor = SqlConcatAuditor()
    assert auditor.normalize_template("  SELECT * FROM t ; ") == "SELECT * FROM t"


def test_normalize_keeps_question_placeholders():
    auditor = SqlConcatAuditor()
    template = auditor.normalize_template("SELECT * FROM t WHERE a = ? AND b = ?")
    assert template == "SELECT * FROM t WHERE a = ? AND b = ?"
    assert auditor.placeholder_count(template) == 2


def test_normalize_format_fields_become_placeholders():
    auditor = SqlConcatAuditor()
    template = auditor.normalize_template("SELECT * FROM t WHERE a = {} AND b = {0}")
    assert template == "SELECT * FROM t WHERE a = ? AND b = ?"
    assert auditor.placeholder_count(template) == 2


def test_fingerprint_shape_stability_and_spread():
    auditor = SqlConcatAuditor()
    first = auditor.template_fingerprint("SELECT * FROM a")
    second = auditor.template_fingerprint("SELECT  *  FROM a")
    other = auditor.template_fingerprint("SELECT * FROM b")
    assert len(first) == 16
    assert first == first.lower()
    assert all(ch in "0123456789abcdef" for ch in first)
    assert first == second
    assert first != other


def test_scan_concat_site_emits_one_finding():
    auditor = SqlConcatAuditor()
    result = auditor.scan_file("a.py", 'q = "SELECT * FROM users WHERE id = " + uid')
    assert len(result) == 1
    finding = result[0]
    assert isinstance(finding, Finding)
    assert finding.path == "a.py"
    assert finding.line == 1
    assert finding.kind == "concat"
    assert finding.template == "SELECT * FROM users WHERE id = ?"
    assert finding.fingerprint == auditor.template_fingerprint(finding.template)


def test_scan_fstring_site_marks_field_as_placeholder():
    auditor = SqlConcatAuditor()
    result = auditor.scan_file("b.py", 'q = f"SELECT * FROM t WHERE id = {uid}"')
    assert len(result) == 1
    assert result[0].kind == "fstring"
    assert result[0].template == "SELECT * FROM t WHERE id = ?"
    assert auditor.placeholder_count(result[0].template) == 1


def test_scan_format_call_site_marks_fields():
    auditor = SqlConcatAuditor()
    result = auditor.scan_file(
        "c.py", 'cur.execute("SELECT * FROM t WHERE a = {}".format(a))')
    assert len(result) == 1
    assert result[0].kind == "format"
    assert result[0].template == "SELECT * FROM t WHERE a = ?"


def test_scan_parameterized_statement_keeps_single_placeholder():
    auditor = SqlConcatAuditor()
    result = auditor.scan_file(
        "d.py", 'cur.execute("SELECT * FROM t WHERE a = ?", (a,))')
    assert len(result) == 1
    assert result[0].kind == "param"
    assert result[0].template == "SELECT * FROM t WHERE a = ?"
    assert auditor.placeholder_count(result[0].template) == 1


def test_scan_skips_comments_and_non_sql_lines():
    text = "\n".join([
        '# SELECT * FROM t WHERE a = " + x',
        'print("hello")',
        'note = "not sql here"',
        'q = "SELECT id FROM t"',
    ])
    auditor = SqlConcatAuditor()
    result = auditor.scan_file("e.py", text)
    assert len(result) == 1
    assert result[0].line == 4
    assert result[0].template == "SELECT id FROM t"


def test_rescan_of_same_site_is_suppressed():
    auditor = SqlConcatAuditor()
    text = 'q = "SELECT * FROM t WHERE a = ?"'
    assert len(auditor.scan_file("f.py", text)) == 1
    assert auditor.scan_file("f.py", text) == []
    assert len(auditor.findings()) == 1
    assert auditor.stats()["duplicates_suppressed"] == 1


def test_whitelisted_template_produces_no_finding():
    auditor = SqlConcatAuditor()
    auditor.allow_template("SELECT * FROM t WHERE a = ?")
    assert auditor.is_whitelisted("SELECT  *  FROM t WHERE a = ?") is True
    result = auditor.scan_file(
        "g.py", 'cur.execute("SELECT * FROM t WHERE a = ?", (a,))')
    assert result == []
    assert auditor.findings() == []
    assert auditor.stats()["whitelisted"] == 1


def test_findings_sorted_by_path_then_line():
    auditor = SqlConcatAuditor()
    auditor.scan_file("b.py", 'q = "SELECT * FROM b"')
    auditor.scan_file("a.py", '\n'.join([
        'q = "SELECT * FROM a1"',
        'q = "SELECT * FROM a2"',
    ]))
    pairs = [(f.path, f.line) for f in auditor.findings()]
    assert pairs == [("a.py", 1), ("a.py", 2), ("b.py", 1)]


def test_scan_many_counts_each_file():
    auditor = SqlConcatAuditor()
    files = {
        "one.py": 'q = "SELECT * FROM t1"',
        "two.py": 'q = "SELECT * FROM t2"',
        "three.py": 'q = "SELECT * FROM t3"',
        "four.py": 'q = "SELECT * FROM t4"',
    }
    counts = auditor.scan_many(files)
    assert counts == {"one.py": 1, "two.py": 1, "three.py": 1, "four.py": 1}
    assert len(auditor.findings()) == 4
    assert auditor.stats()["files_scanned"] == 4


def test_snapshot_restore_roundtrip():
    auditor = SqlConcatAuditor()
    auditor.allow_template("SELECT * FROM keep WHERE id = ?")
    auditor.scan_file("h.py", 'q = "SELECT * FROM h WHERE id = " + uid')
    auditor.scan_file("h.py", 'q = "SELECT * FROM h WHERE id = " + uid')
    state = auditor.snapshot()
    fresh = SqlConcatAuditor()
    fresh.restore(state)
    assert fresh.findings() == auditor.findings()
    assert fresh.stats() == auditor.stats()
    assert fresh.is_whitelisted("SELECT * FROM keep WHERE id = ?") is True
