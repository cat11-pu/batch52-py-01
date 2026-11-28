import hashlib

import pytest

import dane_tlsa_guard as dane

LEAF = b"leaf-certificate-bytes-for-dane"
OTHER_LEAF = b"other-leaf-certificate-bytes"
SHA256_LEAF = hashlib.sha256(LEAF).hexdigest()
SHA512_LEAF = hashlib.sha512(LEAF).hexdigest()


def guard(**kwargs):
    return dane.DaneTlsaGuard(**kwargs)


def leaf_record(matching=dane.MATCHING_SHA256, data=None, usage=dane.USAGE_DANE_EE,
                selector=dane.SELECTOR_FULL_CERT):
    if data is None:
        data = SHA256_LEAF if matching == dane.MATCHING_SHA256 else SHA512_LEAF
    return dane.TlsaRecord(usage=usage, selector=selector, matching=matching, data=data)


def test_query_name_for_port_and_transport():
    g = guard()
    assert g.query_name("Mail.Example", 443) == "_443._tcp.mail.example"
    assert g.query_name("db.example", 5432, "udp") == "_5432._udp.db.example"


def test_query_name_rejects_bad_port_and_transport():
    g = guard()
    for port, transport in [(0, "tcp"), (70000, "tcp"), (443, "sctp"), (443, "")]:
        with pytest.raises(dane.DaneError) as exc:
            g.query_name("mail.example", port, transport)
        assert exc.value.code == "DANE_QUERY_INVALID"


def test_parse_record_text_roundtrip():
    record = dane.parse_record(f"3 0 1 {SHA256_LEAF}")
    assert record == dane.TlsaRecord(3, 0, 1, SHA256_LEAF)
    upper = dane.parse_record(f" 2 1 2 {SHA512_LEAF.upper()} ")
    assert upper == dane.TlsaRecord(2, 1, 2, SHA512_LEAF)


def test_parse_record_rejects_malformed_text():
    bad_texts = [
        "",
        "3 0 1",
        "x 0 1 abcd",
        "3 0 1 xyz",
        "3 0 1 abc",
        "3 0 1 abcd extra",
    ]
    for text in bad_texts:
        with pytest.raises(dane.DaneError) as exc:
            dane.parse_record(text)
        assert exc.value.code == "DANE_RECORD_INVALID"


def test_validate_record_rejects_bad_usage():
    for usage in (-1, 4, 99):
        record = dane.TlsaRecord(usage=usage, selector=0, matching=1, data="abcd")
        with pytest.raises(dane.DaneError) as exc:
            dane.validate_record(record)
        assert exc.value.code == "DANE_RECORD_INVALID"


def test_validate_record_rejects_bad_selector_matching_and_data():
    bad_records = [
        dane.TlsaRecord(usage=3, selector=2, matching=1, data="abcd"),
        dane.TlsaRecord(usage=3, selector=0, matching=3, data="abcd"),
        dane.TlsaRecord(usage=3, selector=0, matching=1, data=""),
        dane.TlsaRecord(usage=3, selector=0, matching=1, data="zzzz"),
    ]
    for record in bad_records:
        with pytest.raises(dane.DaneError) as exc:
            dane.validate_record(record)
        assert exc.value.code == "DANE_RECORD_INVALID"
    assert dane.validate_record(leaf_record()) == leaf_record()


def test_exact_sha256_leaf_record_matches():
    g = guard()
    record = leaf_record()
    result = g.verify(host="mail.example", port=443, records=(record,), chain=(LEAF,))
    assert result.status == "matched"
    assert result.host == "mail.example"
    assert result.port == 443
    assert result.matched_index == 0
    assert result.reason == ""
    assert result.fallback_pkix is False
    assert result.matched_data == SHA256_LEAF
    assert g.stats() == {"verifications": 1, "matched": 1, "rejected": 0,
                         "fallback": 0, "bogus": 0}


def test_sha512_record_matches_same_certificate():
    g = guard()
    record = leaf_record(matching=dane.MATCHING_SHA512)
    result = g.verify(host="mail.example", port=443, records=(record,), chain=(LEAF,))
    assert result.status == "matched"
    assert result.matched_data == SHA512_LEAF
    assert result.matched_index == 0


def test_any_record_in_list_may_match():
    g = guard()
    stale = leaf_record(data=hashlib.sha256(OTHER_LEAF).hexdigest())
    fresh = leaf_record(matching=dane.MATCHING_SHA512)
    result = g.verify(host="mail.example", port=443,
                      records=(stale, fresh), chain=(LEAF,))
    assert result.status == "matched"
    assert result.matched_index == 1


def test_all_records_mismatch_is_rejected():
    g = guard()
    stale = leaf_record(data=hashlib.sha256(OTHER_LEAF).hexdigest())
    result = g.verify(host="mail.example", port=443, records=(stale,), chain=(LEAF,))
    assert result.status == "rejected"
    assert result.reason == "no_match"
    assert result.matched_index == -1
    assert result.fallback_pkix is False
    assert g.stats()["rejected"] == 1


def test_empty_record_list_falls_back_to_pkix():
    g = guard()
    result = g.verify(host="mail.example", port=443, records=(), chain=(LEAF,))
    assert result.status == "fallback"
    assert result.reason == "no_tlsa"
    assert result.fallback_pkix is True
    assert result.matched_index == -1
    assert g.stats()["fallback"] == 1


def test_bogus_dnssec_rejects_without_fallback():
    g = guard()
    result = g.verify(host="mail.example", port=443, records=(leaf_record(),),
                      chain=(LEAF,), dnssec_status=dane.DNSSEC_BOGUS)
    assert result.status == "rejected"
    assert result.reason == "dnssec_bogus"
    assert result.fallback_pkix is False
    assert g.stats()["bogus"] == 1


def test_matched_verify_pins_host_and_counts_stats():
    g = guard()
    record = leaf_record()
    matched = g.verify(host="mail.example", port=443, records=(record,), chain=(LEAF,))
    assert matched.status == "matched"
    assert g.pinned("mail.example", 443) == SHA256_LEAF
    assert g.pin_count() == 1
    stale = leaf_record(data=hashlib.sha256(OTHER_LEAF).hexdigest())
    g.verify(host="mail.example", port=443, records=(stale,), chain=(LEAF,))
    assert g.pinned("mail.example", 443) == SHA256_LEAF
    g.verify(host="mail.example", port=443, records=(), chain=(LEAF,))
    g.verify(host="mail.example", port=443, records=(record,), chain=(LEAF,),
             dnssec_status=dane.DNSSEC_BOGUS)
    assert g.stats() == {"verifications": 4, "matched": 1, "rejected": 2,
                         "fallback": 1, "bogus": 1}
    assert g.clear_pin("mail.example", 443) is True
    assert g.pinned("mail.example", 443) is None
    assert g.clear_pin("mail.example", 443) is False


def test_snapshot_detached_and_restore_roundtrips():
    g = guard()
    g.verify(host="mail.example", port=443, records=(leaf_record(),), chain=(LEAF,))
    state = g.snapshot()
    assert set(state) == {"version", "pins", "stats"}
    assert state["version"] == 1
    state["pins"].clear()
    state["stats"]["matched"] = 999
    assert g.pinned("mail.example", 443) == SHA256_LEAF
    assert g.stats()["matched"] == 1
    clone = guard()
    clone.restore(g.snapshot())
    assert clone.pinned("mail.example", 443) == SHA256_LEAF
    assert clone.stats() == g.stats()


def test_restore_rejects_malformed_state():
    g = guard()
    g.verify(host="mail.example", port=443, records=(leaf_record(),), chain=(LEAF,))
    good = g.snapshot()
    bad_states = [
        None,
        {},
        dict(good, version=2),
        dict(good, pins=[]),
        dict(good, stats={"matched": 1}),
    ]
    for bad in bad_states:
        with pytest.raises(dane.DaneError) as exc:
            g.restore(bad)
        assert exc.value.code == "DANE_SNAPSHOT_INVALID"
    assert g.pinned("mail.example", 443) == SHA256_LEAF
    assert g.stats()["matched"] == 1
