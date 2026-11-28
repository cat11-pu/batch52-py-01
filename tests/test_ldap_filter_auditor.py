import ldap_filter_auditor
from ldap_filter_auditor import (
    AuditEntry,
    AuditResult,
    LdapFilterAuditor,
    LdapFilterError,
)


def test_escape_filter_value_escapes_wildcard():
    auditor = LdapFilterAuditor()
    assert auditor.escape_filter_value("a*b") == "a\\2ab"


def test_escape_filter_value_leaves_plain_text_alone():
    auditor = LdapFilterAuditor()
    assert auditor.escape_filter_value("ann") == "ann"
    assert auditor.escape_filter_value("ann.lee") == "ann.lee"


def test_build_filter_substitutes_single_slot():
    auditor = LdapFilterAuditor()
    assert auditor.build_filter("(uid={uid})", {"uid": "ann"}) == "(uid=ann)"


def test_build_filter_substitutes_several_slots():
    auditor = LdapFilterAuditor()
    built = auditor.build_filter(
        "(&(uid={uid})(cn={cn}))", {"uid": "ann", "cn": "ops"})
    assert built == "(&(uid=ann)(cn=ops))"
    assert auditor.stats()["built"] == 1


def test_build_filter_rejects_missing_value():
    auditor = LdapFilterAuditor()
    try:
        auditor.build_filter("(uid={uid})", {})
    except LdapFilterError as exc:
        assert exc.code == "LDAP_MISSING_VALUE"
        assert exc.detail == "uid"
    else:
        raise AssertionError("expected LdapFilterError")


def test_build_filter_enforces_depth_budget():
    auditor = LdapFilterAuditor(max_depth=3)
    ok = "(&(a=1)(|(b=2)(c=3)))"
    assert auditor.depth_of(ok) == 3
    assert auditor.build_filter(ok, {}) == ok
    too_deep = "(&(a=1)(|(b=2)(&(c=3)(d=4))))"
    try:
        auditor.build_filter(too_deep, {})
    except LdapFilterError as exc:
        assert exc.code == "LDAP_DEPTH_EXCEEDED"
    else:
        raise AssertionError("expected LdapFilterError")


def test_build_filter_enforces_item_budget():
    auditor = LdapFilterAuditor(max_items=2)
    assert auditor.item_count("(&(a=1)(b=2))") == 2
    try:
        auditor.build_filter("(&(a=1)(b=2)(c=3))", {})
    except LdapFilterError as exc:
        assert exc.code == "LDAP_ITEMS_EXCEEDED"
    else:
        raise AssertionError("expected LdapFilterError")


def test_fingerprint_shape_and_stability():
    auditor = LdapFilterAuditor()
    first = auditor.filter_fingerprint("(&(a=1)(b=2))")
    second = auditor.filter_fingerprint("(&(a=1)(b=2))")
    other = auditor.filter_fingerprint("(&(a=1)(b=3))")
    assert len(first) == 16
    assert first == first.lower()
    assert all(ch in "0123456789abcdef" for ch in first)
    assert first == second
    assert first != other


def test_audit_reports_depth_and_items():
    auditor = LdapFilterAuditor()
    result = auditor.audit_expression("(&(a=1)(|(b=2)(c=3)))")
    assert isinstance(result, AuditResult)
    assert result.ok is True
    assert result.depth == 3
    assert result.items == 2
    assert result.codes == ()


def test_audit_flags_unbalanced_parens():
    auditor = LdapFilterAuditor()
    result = auditor.audit_expression("(&(a=1)")
    assert result.ok is False
    assert "LDAP_UNBALANCED_PARENS" in result.codes


def test_audit_rejects_empty_expression():
    auditor = LdapFilterAuditor()
    result = auditor.audit_expression("")
    assert result.ok is False
    assert result.codes == ("LDAP_EMPTY_FILTER",)


def test_violations_dedupe_and_count():
    auditor = LdapFilterAuditor()
    auditor.audit_expression("(&(a=1)")
    auditor.audit_expression("(&(a=1)")
    entries = auditor.violations()
    assert len(entries) == 1
    assert isinstance(entries[0], AuditEntry)
    assert entries[0].code == "LDAP_UNBALANCED_PARENS"
    assert entries[0].count == 2
    assert auditor.stats()["suppressed"] == 1


def test_violations_are_sorted():
    auditor = LdapFilterAuditor()
    auditor.audit_expression("(&(a=1)")
    auditor.audit_expression("(|(b=2)")
    entries = auditor.violations()
    keys = [(e.fingerprint, e.code) for e in entries]
    assert len(entries) == 2
    assert keys == sorted(keys)


def test_audit_batch_covers_every_expression():
    auditor = LdapFilterAuditor()
    expressions = [
        "(&(a=1)(b=2))",
        "(&(a=1)",
        "(uid=ann)",
        "(|(b=2)",
        "(|(a=1)(b=2))",
        "",
    ]
    results = auditor.audit_batch(expressions)
    assert len(results) == 6
    assert [r.ok for r in results] == [True, False, True, False, True, False]
    stats = auditor.stats()
    assert set(stats) == {"audits", "built", "escaped", "violations", "suppressed"}
    assert stats["audits"] == 6
    assert stats["violations"] == 3


def test_snapshot_restore_keeps_violations_and_stats():
    auditor = LdapFilterAuditor()
    auditor.build_filter("(uid={uid})", {"uid": "ann"})
    auditor.audit_expression("(&(a=1)")
    auditor.audit_expression("(&(a=1)")
    state = auditor.snapshot()
    fresh = LdapFilterAuditor()
    fresh.restore(state)
    assert fresh.violations() == auditor.violations()
    assert fresh.stats() == auditor.stats()
