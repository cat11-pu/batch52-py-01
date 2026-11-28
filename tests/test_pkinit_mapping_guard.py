import copy
import threading

import pytest

import pkinit_mapping_guard as pkinitmod

T0 = 1_700_000_000
SMARTCARD = "1.3.6.1.4.1.311.20.2.2"


def new_guard(**kwargs):
    return pkinitmod.PkinitMappingGuard(**kwargs)


def make_cert(fingerprint="fp-001", *, tenant="t1", issuer="CN=Corp Issuing CA", serial="0A1B",
              san_upn=None, key_sha1=None, key_sha256=None, not_before=T0 - 100,
              not_after=T0 + 10_000, ekus=(SMARTCARD,)):
    return pkinitmod.Certificate(
        fingerprint=fingerprint,
        tenant=tenant,
        issuer=issuer,
        serial=serial,
        san_upn=san_upn,
        public_key_sha1="a" * 40 if key_sha1 is None else key_sha1,
        public_key_sha256="b" * 64 if key_sha256 is None else key_sha256,
        not_before=not_before,
        not_after=not_after,
        ekus=tuple(ekus),
    )


def test_issuer_serial_mapping_is_used_first():
    guard = new_guard()
    rule = guard.add_strong_mapping("t1", "issuer_serial", "CN=Corp Issuing CA|0A1B", "svc-a")
    assert isinstance(rule, pkinitmod.MappingRule)
    assert (rule.kind, rule.value, rule.account) == ("issuer_serial", "CN=Corp Issuing CA|0A1B", "svc-a")
    result = guard.map_certificate(make_cert(), now=T0)
    assert result.account == "svc-a"
    assert result.matched_by == "issuer_serial"
    assert result.cached is False
    assert result.code == "ok"


def test_public_key_sha1_mapping_is_resolved():
    guard = new_guard()
    guard.add_strong_mapping("t1", "sha1", "c" * 40, "svc-sha1")
    result = guard.map_certificate(make_cert(key_sha1="c" * 40), now=T0)
    assert result.account == "svc-sha1"
    assert result.matched_by == "sha1"
    assert result.code == "ok"


def test_public_key_sha256_mapping_is_resolved():
    guard = new_guard()
    guard.add_strong_mapping("t1", "sha256", "d" * 64, "svc-sha256")
    result = guard.map_certificate(make_cert(key_sha256="d" * 64), now=T0)
    assert result.account == "svc-sha256"
    assert result.matched_by == "sha256"
    assert result.code == "ok"


def test_upn_fallback_applies_when_no_strong_rule_matches():
    guard = new_guard()
    guard.add_upn_mapping("t1", "alice@corp.example", "acct-alice")
    result = guard.map_certificate(make_cert(san_upn="alice@corp.example"), now=T0)
    assert result.account == "acct-alice"
    assert result.matched_by == "upn"
    assert result.code == "ok"


def test_upn_fallback_can_be_disabled_per_tenant():
    guard = new_guard()
    guard.add_upn_mapping("t2", "bob@corp.example", "acct-bob")
    guard.set_tenant_upn_fallback("t2", False)
    hinted = make_cert(tenant="t2", san_upn="bob@corp.example")
    result = guard.map_certificate(hinted, now=T0)
    assert result.account is None
    assert result.matched_by is None
    assert result.code == "no_mapping"
    other = new_guard()
    other.add_upn_mapping("t1", "bob@corp.example", "acct-bob")
    assert other.map_certificate(make_cert(tenant="t1", san_upn="bob@corp.example"),
                                 now=T0).account == "acct-bob"


def test_unmapped_certificate_is_refused():
    guard = new_guard()
    result = guard.map_certificate(make_cert(), now=T0)
    assert result.account is None
    assert result.code == "no_mapping"
    assert result.cached is False


def test_one_account_may_hold_several_certificates():
    guard = new_guard()
    guard.add_strong_mapping("t1", "issuer_serial", "CN=Corp Issuing CA|0A1B", "acct-shared")
    guard.add_strong_mapping("t1", "sha256", "e" * 64, "acct-shared")
    first = make_cert("fp-001")
    second = make_cert("fp-002", issuer="CN=Corp Issuing CA", serial="0A1C", key_sha256="e" * 64)
    assert guard.map_certificate(first, now=T0).account == "acct-shared"
    assert guard.map_certificate(second, now=T0).account == "acct-shared"
    assert guard.stats()["mapped"] == 2


def test_repeated_mapping_is_served_from_the_cache():
    guard = new_guard()
    guard.add_strong_mapping("t1", "issuer_serial", "CN=Corp Issuing CA|0A1B", "svc-a")
    certificate = make_cert()
    assert guard.map_certificate(certificate, now=T0).cached is False
    again = guard.map_certificate(certificate, now=T0 + 1)
    assert again.cached is True
    assert again.account == "svc-a"
    assert again.code == "ok"
    assert guard.stats()["mapped"] == 1
    assert guard.stats()["cached"] == 1


def test_invalidate_cache_forces_a_fresh_lookup():
    guard = new_guard()
    guard.add_strong_mapping("t1", "issuer_serial", "CN=Corp Issuing CA|0A1B", "svc-a")
    certificate = make_cert()
    guard.map_certificate(certificate, now=T0)
    assert guard.invalidate_cache() == 1
    assert guard.invalidate_cache() == 0
    refreshed = guard.map_certificate(certificate, now=T0 + 1)
    assert refreshed.cached is False
    assert refreshed.account == "svc-a"


def test_revoked_certificate_is_refused():
    guard = new_guard()
    guard.add_strong_mapping("t1", "issuer_serial", "CN=Corp Issuing CA|0A1B", "svc-a")
    guard.set_revocation_source(lambda certificate: True)
    result = guard.map_certificate(make_cert(), now=T0)
    assert result.account is None
    assert result.code == "certificate_revoked"
    assert guard.stats()["refused"] == 1


def test_revocation_source_failure_refuses_the_mapping():
    guard = new_guard()
    guard.add_strong_mapping("t1", "issuer_serial", "CN=Corp Issuing CA|0A1B", "svc-a")

    def broken(certificate):
        raise RuntimeError("crl fetch failed")

    guard.set_revocation_source(broken)
    result = guard.map_certificate(make_cert(), now=T0)
    assert result.account is None
    assert result.code == "revocation_unavailable"


def test_snapshot_is_detached_and_restore_roundtrips():
    guard = new_guard(cache_capacity=4)
    guard.add_strong_mapping("t1", "issuer_serial", "CN=Corp Issuing CA|0A1B", "acct-one")
    guard.add_strong_mapping("t1", "sha256", "f" * 64, "acct-two")
    guard.add_upn_mapping("t1", "carol@corp.example", "acct-carol")
    first = make_cert("fp-001")
    second = make_cert("fp-002", issuer="CN=Other CA", serial="9999", key_sha256="f" * 64)
    guard.map_certificate(first, now=T0)
    state = guard.snapshot()
    assert set(state) == {"version", "strong", "upn", "policies", "directory_version",
                          "cache", "stats"}
    pristine = copy.deepcopy(state)
    state["strong"].clear()
    state["stats"]["mapped"] = 99
    assert guard.stats()["mapped"] == 1
    clone = new_guard(cache_capacity=4)
    clone.restore(pristine)
    assert clone.stats()["mapped"] == 1
    assert clone.directory_version() == guard.directory_version()
    assert clone.map_certificate(second, now=T0 + 1).account == "acct-two"
    assert clone.map_certificate(first, now=T0 + 1).cached is True


def test_restore_rejects_malformed_state_without_touching_live_data():
    guard = new_guard()
    guard.add_strong_mapping("t1", "issuer_serial", "CN=Corp Issuing CA|0A1B", "svc-a")
    bad_states = [
        None,
        [],
        {},
        {"version": 1, "strong": [], "upn": {}, "policies": {}, "directory_version": 1,
         "cache": {}, "stats": {}},
        {"version": 1, "strong": "nope", "upn": {}, "policies": {}, "directory_version": 1,
         "cache": {}, "stats": {"mapped": 0, "refused": 0, "cached": 0, "cache_evictions": 0}},
        {"version": 1, "strong": {}, "upn": {}, "policies": {}, "directory_version": 1,
         "cache": {}, "stats": {"mapped": 0}},
    ]
    for bad in bad_states:
        with pytest.raises(pkinitmod.PkinitError) as exc:
            guard.restore(bad)
        assert exc.value.code == "snapshot_invalid"
    assert guard.map_certificate(make_cert(), now=T0).account == "svc-a"


def test_stats_track_mapped_refused_and_cached():
    guard = new_guard()
    guard.add_strong_mapping("t1", "issuer_serial", "CN=Corp Issuing CA|0A1B", "svc-a")
    certificate = make_cert()
    guard.map_certificate(certificate, now=T0)
    guard.map_certificate(certificate, now=T0 + 1)
    guard.map_certificate(make_cert("fp-404", issuer="CN=Unknown", serial="7777"), now=T0 + 2)
    assert guard.stats() == {
        "mapped": 1,
        "refused": 1,
        "cached": 1,
        "cache_evictions": 0,
    }


def test_concurrent_mapping_of_distinct_certificates():
    guard = new_guard()
    certificates = []
    for index in range(10):
        account = "acct-%02d" % index
        serial = "1%03d" % index
        guard.add_strong_mapping("t1", "issuer_serial", "CN=Corp Issuing CA|%s" % serial, account)
        certificates.append(make_cert("fp-%02d" % index, serial=serial))
    results = {}
    errors = []
    barrier = threading.Barrier(10)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            results[index] = guard.map_certificate(certificates[index], now=T0)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(results) == 10
    for index, result in results.items():
        assert result.account == "acct-%02d" % index
        assert result.code == "ok"
    assert guard.stats()["mapped"] == 10
