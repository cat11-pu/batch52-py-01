import crlf_injection_auditor
from crlf_injection_auditor import (
    CrlfError,
    CrlfInjectionAuditor,
    Finding,
    ScanResult,
)


def test_decode_once_expands_percent_escapes():
    auditor = CrlfInjectionAuditor()
    assert auditor.decode_once("%41%42") == "AB"
    assert auditor.decode_once("%7e") == "~"


def test_decode_once_keeps_invalid_escapes_and_plus():
    auditor = CrlfInjectionAuditor()
    assert auditor.decode_once("100%") == "100%"
    assert auditor.decode_once("%zz") == "%zz"
    assert auditor.decode_once("a+b") == "a+b"


def test_scan_clean_value_passes():
    auditor = CrlfInjectionAuditor()
    result = auditor.scan("plain", "header")
    assert isinstance(result, ScanResult)
    assert result.ok is True
    assert result.codes == ()
    assert result.decoded == "plain"
    assert result.sink == "header"


def test_scan_flags_paired_carriage_return_line_feed():
    auditor = CrlfInjectionAuditor()
    result = auditor.scan("a\r\nb", "header")
    assert result.ok is False
    assert result.codes == ("CRLF_PAIR",)


def test_scan_flags_nul_byte_on_log_sink():
    auditor = CrlfInjectionAuditor()
    result = auditor.scan("a\x00b", "log")
    assert result.ok is False
    assert result.codes == ("CRLF_NUL_BYTE",)


def test_scan_rejects_over_length_value():
    auditor = CrlfInjectionAuditor(max_length=8)
    try:
        auditor.scan("x" * 9, "header")
    except CrlfError as exc:
        assert exc.code == "CRLF_HEADER_TOO_LONG"
    else:
        raise AssertionError("expected CrlfError")
    assert auditor.stats()["length_rejects"] == 1


def test_scan_rejects_unknown_sink():
    auditor = CrlfInjectionAuditor()
    try:
        auditor.scan("x", "body")
    except CrlfError as exc:
        assert exc.code == "CRLF_SINK_INVALID"
    else:
        raise AssertionError("expected CrlfError")


def test_sanitize_header_replaces_line_breaks():
    auditor = CrlfInjectionAuditor()
    assert auditor.sanitize_header("a\r\nb") == "a b"
    assert auditor.sanitize_header("a\nb") == "a b"


def test_sanitize_header_collapses_whitespace():
    auditor = CrlfInjectionAuditor()
    assert auditor.sanitize_header("  a\t b ") == "a b"


def test_fingerprint_shape_and_stability():
    auditor = CrlfInjectionAuditor()
    first = auditor.header_fingerprint("%41")
    second = auditor.header_fingerprint("A")
    other = auditor.header_fingerprint("B")
    assert len(first) == 16
    assert first == first.lower()
    assert all(ch in "0123456789abcdef" for ch in first)
    assert first == second
    assert first != other


def test_finding_list_dedupes_same_source_and_payload():
    auditor = CrlfInjectionAuditor()
    auditor.scan("a\r\nb", "header", "src")
    auditor.scan("a\r\nb", "header", "src")
    entries = auditor.finding_list()
    assert len(entries) == 1
    assert isinstance(entries[0], Finding)
    assert entries[0].source == "src"
    assert entries[0].code == "CRLF_PAIR"
    assert entries[0].count == 2
    assert auditor.stats()["suppressed"] == 1


def test_finding_list_sorted_by_source_and_fingerprint():
    auditor = CrlfInjectionAuditor()
    auditor.scan("a\r\nb", "header", "zeta")
    auditor.scan("c\rd", "header", "alpha")
    entries = auditor.finding_list()
    keys = [(e.source, e.fingerprint) for e in entries]
    assert len(entries) == 2
    assert keys == sorted(keys)


def test_scan_batch_covers_every_item():
    auditor = CrlfInjectionAuditor()
    items = [
        ("s1", "ok", "header"),
        ("s2", "a\r\nb", "header"),
        ("s3", "ok", "log"),
        ("s4", "b\rc", "header"),
        ("s5", "ok", "header"),
        ("s6", "ok", "log"),
    ]
    results = auditor.scan_batch(items)
    assert len(results) == 6
    assert [r.ok for r in results] == [True, False, True, False, True, True]
    stats = auditor.stats()
    assert stats["scans"] == 6
    assert stats["findings"] == 2


def test_snapshot_restore_keeps_findings_and_stats():
    auditor = CrlfInjectionAuditor()
    auditor.scan("a\r\nb", "header", "src")
    auditor.scan("a\r\nb", "header", "src")
    auditor.scan("ok", "log", "src2")
    state = auditor.snapshot()
    fresh = CrlfInjectionAuditor()
    fresh.restore(state)
    assert fresh.finding_list() == auditor.finding_list()
    assert fresh.stats() == auditor.stats()


def test_stats_exposes_fixed_key_set():
    auditor = CrlfInjectionAuditor()
    auditor.scan("ok", "header")
    assert set(auditor.stats()) == {
        "scans", "findings", "suppressed", "length_rejects", "folded",
    }
