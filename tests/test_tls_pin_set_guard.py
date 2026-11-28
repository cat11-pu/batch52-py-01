import copy

import pytest

import tls_pin_set_guard as pin

PIN_A = "aa" * 32
PIN_B = "bb" * 32
PIN_C = "cc" * 32
PIN_D = "dd" * 32
HOST = "api.example.com"
NOW = 1_800_000_000


def guard(**overrides):
    params = dict(mode="enforce")
    params.update(overrides)
    return pin.TlsPinSetGuard(**params)


def add(g, pins, version=1, host=HOST, not_before=NOW, not_after=NOW + 86400,
        backup=False):
    g.add_pin_set(host=host, version=version, pins=pins,
                  not_before=not_before, not_after=not_after, backup=backup)


def verify(g, chain, host=HOST, now=NOW):
    return g.verify_chain(host=host, spki_sha256=chain, now=now)


def test_verify_allows_when_first_chain_entry_matches():
    g = guard()
    add(g, [PIN_A, PIN_B])
    out = verify(g, [PIN_A])
    assert out["allowed"] is True
    assert out["reason"] == "pin_match"
    assert out["matched_version"] == 1
    assert out["mode"] == "enforce"


def test_verify_allows_when_later_chain_entry_matches():
    g = guard()
    add(g, [PIN_A, PIN_B])
    out = verify(g, [PIN_C, PIN_B, PIN_D])
    assert out["allowed"] is True
    assert out["matched_version"] == 1


def test_verify_denies_unknown_pin():
    g = guard()
    add(g, [PIN_A, PIN_B])
    out = verify(g, [PIN_C, PIN_D])
    assert out["allowed"] is False
    assert out["reason"] == "pin_mismatch"
    assert out["matched_version"] is None
    assert out["mode"] == "enforce"


def test_unknown_host_raises_no_policy():
    g = guard()
    with pytest.raises(pin.TlsPinError) as exc:
        verify(g, [PIN_A], host="nope.example.com")
    assert exc.value.code == "TLS_NO_POLICY"


def test_pins_normalized_for_colons_and_case():
    g = guard()
    colon = ":".join(PIN_A[index:index + 2] for index in range(0, 64, 2))
    add(g, [colon.upper()])
    assert tuple(g.pin_sets(HOST)[0]["pins"]) == (PIN_A,)
    assert verify(g, [PIN_A.upper()])["allowed"] is True
    assert verify(g, [colon])["allowed"] is True


def test_invalid_presented_pin_rejected():
    g = guard()
    add(g, [PIN_A])
    for bad in ["zz" * 32, "abc", ""]:
        with pytest.raises(pin.TlsPinError) as exc:
            verify(g, [bad])
        assert exc.value.code == "TLS_PIN"


def test_add_pin_set_rejects_empty_set():
    g = guard()
    with pytest.raises(pin.TlsPinError) as exc:
        add(g, [])
    assert exc.value.code == "TLS_SET_EMPTY"
    assert g.pin_sets(HOST) == []


def test_add_pin_set_rejects_bad_window():
    g = guard()
    for not_before, not_after in [(NOW, NOW), (NOW + 10, NOW)]:
        with pytest.raises(pin.TlsPinError) as exc:
            add(g, [PIN_A], not_before=not_before, not_after=not_after)
        assert exc.value.code == "TLS_WINDOW"
    assert g.pin_sets(HOST) == []


def test_add_pin_set_rejects_duplicate_version():
    g = guard()
    add(g, [PIN_A], version=1)
    with pytest.raises(pin.TlsPinError) as exc:
        add(g, [PIN_B], version=1)
    assert exc.value.code == "TLS_VERSION"
    assert tuple(g.pin_sets(HOST)[0]["pins"]) == (PIN_A,)


def test_pin_sets_sorted_and_current_version():
    g = guard()
    add(g, [PIN_A], version=1)
    add(g, [PIN_B], version=2, backup=True)
    add(g, [PIN_C], version=3, backup=True)
    sets = g.pin_sets(HOST)
    assert [item["version"] for item in sets] == [1, 2, 3]
    assert [item["backup"] for item in sets] == [False, True, True]
    assert g.current_version(HOST) == 1


def test_promote_backup_swaps_current():
    g = guard()
    add(g, [PIN_A], version=1)
    add(g, [PIN_B], version=2, backup=True)
    g.promote_backup(host=HOST, version=2,
                     not_before=NOW + 1000, not_after=NOW + 2000)
    assert g.current_version(HOST) == 2
    assert [(item["version"], item["backup"]) for item in g.pin_sets(HOST)] == [
        (1, True), (2, False)]
    assert verify(g, [PIN_B])["allowed"] is True
    assert verify(g, [PIN_A])["allowed"] is False


def test_denials_recorded_in_stats_and_violations():
    g = guard()
    add(g, [PIN_A])
    verify(g, [PIN_C])
    verify(g, [PIN_D])
    assert g.stats() == {"evaluations": 2, "allowed": 0, "denied": 2}
    assert len(g.violations(HOST)) == 2
    assert g.violations("other.example.com") == []


def test_allows_do_not_record_violations():
    g = guard()
    add(g, [PIN_A])
    assert verify(g, [PIN_A])["allowed"] is True
    assert g.stats() == {"evaluations": 1, "allowed": 1, "denied": 0}
    assert g.violations() == []


def test_snapshot_roundtrip_detached():
    g = guard()
    add(g, [PIN_A, PIN_B])
    verify(g, [PIN_C])
    snap = g.snapshot()
    assert set(snap) == {"version", "hosts", "modes", "violations", "stats"}
    pristine = copy.deepcopy(snap)
    snap["hosts"].clear()
    snap["stats"]["evaluations"] = 999
    assert g.current_version(HOST) == 1
    assert g.stats()["evaluations"] == 1

    clone = guard()
    clone.restore(pristine)
    assert clone.current_version(HOST) == 1
    assert clone.stats() == {"evaluations": 1, "allowed": 0, "denied": 1}
    assert verify(clone, [PIN_B])["allowed"] is True


def test_restore_rejects_malformed_snapshot():
    g = guard()
    add(g, [PIN_A])
    bad_states = [
        None,
        {},
        {"version": 1},
        {"version": 2, "hosts": {}, "modes": {}, "violations": [],
         "stats": {"evaluations": 0, "allowed": 0, "denied": 0}},
        {"version": 1, "hosts": [], "modes": {}, "violations": [], "stats": {}},
    ]
    for bad in bad_states:
        with pytest.raises(pin.TlsPinError) as exc:
            g.restore(bad)
        assert exc.value.code == "TLS_SNAPSHOT"
    assert g.current_version(HOST) == 1
    assert verify(g, [PIN_A])["allowed"] is True
