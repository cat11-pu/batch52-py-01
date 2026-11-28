import copy
import threading

import pytest

import phishing_kit_clusterer as pk


def page(**overrides):
    base = {
        "form_fields": ["User", "pass"],
        "resources": ["/login/app.js"],
        "icon_hash": "AB12CD",
        "cert_sans": ["WWW.Example.COM"],
    }
    base.update(overrides)
    return base


def fp(form_fields=("user", "pass"), resources=("/login/app.js",),
       icon_hash="ab12cd", cert_sans=("www.example.com",)):
    return pk.KitFingerprint(tuple(form_fields), tuple(resources), icon_hash,
                             tuple(cert_sans))


def clustered():
    c = pk.PhishingKitClusterer()
    c.assign(fp())
    return c


def test_extract_normalizes_page():
    c = pk.PhishingKitClusterer()
    result = c.extract(page(
        form_fields=["User ", "pass", "user"],
        resources=["//Assets//Login/?v=1", "/a/b/#frag"],
        icon_hash=" AB12CD ",
        cert_sans=["B.Example.com", "a.example.com", "B.EXAMPLE.COM"],
    ))
    assert isinstance(result, pk.KitFingerprint)
    assert result.form_fields == ("user", "pass")
    assert result.resources == ("/assets/login", "/a/b")
    assert result.icon_hash == "ab12cd"
    assert result.cert_sans == ("a.example.com", "b.example.com")
    assert c.stats()["pages_extracted"] == 1


def test_extract_rejects_invalid_page():
    c = pk.PhishingKitClusterer()
    bad_pages = [
        None,
        {},
        page(form_fields="user"),
        page(form_fields=["user", "   "]),
        page(resources=["/a", 3]),
        page(icon_hash=""),
        page(cert_sans=["ok.example", ""]),
    ]
    for bad in bad_pages:
        with pytest.raises(pk.KitError) as exc:
            c.extract(bad)
        assert exc.value.code == "PHISH_PAGE_INVALID"
    assert c.stats()["pages_extracted"] == 0


def test_similarity_identical_and_disjoint():
    c = pk.PhishingKitClusterer()
    assert c.similarity(fp(), fp()) == 1.0
    other = fp(form_fields=("otp", "pin"))
    assert c.similarity(fp(), other) == 0.6
    assert c.similarity(other, fp()) == 0.6


def test_similarity_rejects_bad_inputs():
    c = pk.PhishingKitClusterer()
    for bad in (None, "fingerprint", {"form_fields": []}, 42):
        with pytest.raises(pk.KitError) as exc:
            c.similarity(fp(), bad)
        assert exc.value.code == "PHISH_INPUT_INVALID"


def test_digest_stable_and_icon_sensitive():
    c = pk.PhishingKitClusterer()
    first = c.fingerprint_digest(fp())
    second = c.fingerprint_digest(fp())
    assert first == second
    assert len(first) == 16
    int(first, 16)
    assert c.fingerprint_digest(fp(icon_hash="dead01")) != first


def test_assign_creates_sequential_kits():
    c = pk.PhishingKitClusterer()
    first = c.assign(fp())
    assert isinstance(first, pk.Assignment)
    assert first.kit_id == "kit-0001"
    assert first.created is True
    assert first.cached is False
    assert first.similarity == 0.0
    second = c.assign(fp(icon_hash="dead01"))
    assert second.kit_id == "kit-0002"
    assert second.created is True
    assert c.stats()["kits_created"] == 2
    assert c.stats()["assigned"] == 2


def test_assign_same_fingerprint_twice_reuses_kit():
    c = pk.PhishingKitClusterer()
    first = c.assign(fp())
    second = c.assign(fp())
    assert second.kit_id == first.kit_id
    assert second.created is False
    assert second.cached is True
    assert second.similarity == 1.0
    assert len(c.kits()) == 1
    assert c.stats()["cache_hits"] == 1
    assert c.stats()["kits_created"] == 1


def test_assign_joins_near_duplicate_kit():
    c = pk.PhishingKitClusterer()
    first = c.assign(fp())
    near = fp(cert_sans=("www.example.com", "api.example.com"))
    second = c.assign(near)
    assert second.kit_id == first.kit_id
    assert second.created is False
    assert second.cached is False
    assert second.similarity == 0.95
    assert len(c.kits()) == 1


def test_assign_enforces_kit_cap():
    c = pk.PhishingKitClusterer(max_kits=1)
    c.assign(fp())
    with pytest.raises(pk.KitError) as exc:
        c.assign(fp(icon_hash="dead01"))
    assert exc.value.code == "PHISH_KIT_LIMIT"
    assert len(c.kits()) == 1
    assert c.stats()["kits_created"] == 1


def test_merge_combines_members_and_kits():
    c = pk.PhishingKitClusterer()
    c.assign(fp())
    c.assign(fp(icon_hash="dead01"))
    record = c.merge("kit-0002", "kit-0001")
    assert isinstance(record, pk.KitRecord)
    assert record.kit_id == "kit-0001"
    assert record.member_count == 2
    assert record.merged_from == ("kit-0002",)
    assert len(c.kits()) == 1
    assert len(c.members("kit-0001")) == 2
    assert c.stats()["merged"] == 1


def test_merge_unknown_and_self_merge():
    c = clustered()
    with pytest.raises(pk.KitError) as exc:
        c.merge("kit-0001", "kit-9999")
    assert exc.value.code == "PHISH_KIT_UNKNOWN"
    before = c.kit("kit-0001")
    again = c.merge("kit-0001", "kit-0001")
    assert again == before
    assert again.merged_from == ()
    assert len(c.kits()) == 1
    assert c.stats()["merged"] == 0


def test_kits_listing_sorted_with_counts():
    c = pk.PhishingKitClusterer()
    c.assign(fp())
    c.assign(fp(icon_hash="dead01"))
    c.assign(fp(icon_hash="beef02"))
    rows = c.kits()
    assert [row.kit_id for row in rows] == ["kit-0001", "kit-0002", "kit-0003"]
    assert [row.member_count for row in rows] == [1, 1, 1]
    assert all(len(row.members) == 1 for row in rows)
    assert rows[0].merged_from == ()


def test_snapshot_is_detached_and_restore_roundtrip():
    c = pk.PhishingKitClusterer()
    c.assign(fp())
    c.assign(fp(icon_hash="dead01"))
    c.merge("kit-0001", "kit-0002")
    state = c.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "kits", "aliases", "fingerprints",
                             "next_kit", "counters"}

    state["kits"].clear()
    state["counters"]["kits_created"] = 999
    assert len(c.kits()) == 1
    assert c.stats()["kits_created"] == 2

    clone = pk.PhishingKitClusterer()
    clone.restore(pristine)
    assert [row.kit_id for row in clone.kits()] == ["kit-0001"]
    assert clone.kit("kit-0001").member_count == 2
    assert clone.kit("kit-0001").merged_from == ("kit-0002",)
    assert clone.stats()["kits_created"] == 2
    assert clone.stats()["merged"] == 1


def test_restore_rejects_malformed_state():
    c = clustered()
    bad_states = [
        None,
        {},
        {"version": 1, "kits": [], "aliases": {}, "fingerprints": {},
         "next_kit": 1, "counters": {}},
        {"version": 1, "kits": {}, "aliases": [], "fingerprints": {},
         "next_kit": 1, "counters": {}},
        {"version": 1, "kits": {}, "aliases": {}, "fingerprints": {},
         "next_kit": "1", "counters": {}},
        {"version": 1, "kits": {}, "aliases": {}, "fingerprints": {},
         "next_kit": 1, "counters": []},
    ]
    for bad in bad_states:
        with pytest.raises(pk.KitError) as exc:
            c.restore(bad)
        assert exc.value.code == "PHISH_SNAPSHOT_INVALID"
    assert [row.kit_id for row in c.kits()] == ["kit-0001"]
    assert c.stats()["restores"] == 0


def test_concurrent_assign_distinct_fingerprints():
    c = pk.PhishingKitClusterer(max_kits=32)
    errors = []
    barrier = threading.Barrier(8)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            out = c.assign(fp(icon_hash="ic%02d" % index,
                              cert_sans=("s%d.example.com" % index,)))
            if not out.created:
                errors.append("not-created")
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    rows = c.kits()
    assert [row.kit_id for row in rows] == ["kit-%04d" % i for i in range(1, 9)]
    assert c.stats()["kits_created"] == 8
    assert all(row.member_count == 1 for row in rows)
