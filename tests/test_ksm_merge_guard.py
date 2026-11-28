import copy
import threading

import pytest

import ksm_merge_guard as kg

TENANT = "acme"
PAGE = kg.PAGE_SIZE


def guard(**kwargs):
    return kg.KsmMergeGuard(**kwargs)


def prepared(**kwargs):
    instance = guard(**kwargs)
    instance.register_tenant(TENANT)
    return instance


def empty_stats(**overrides):
    counters = {"tenants": 1, "inserts": 0, "merges": 0, "refused": 0, "splits": 0,
                "writes": 0, "shared_pages": 0, "saved_bytes": 0, "restores": 0}
    counters.update(overrides)
    return counters


def test_register_tenant_defaults_and_sorted_listing():
    g = guard()
    state = g.register_tenant(TENANT)
    assert state == kg.TenantState(tenant=TENANT, merging=True, pages=0, shared_pages=0,
                                   exclusive_pages=0, saved_bytes=0)
    g.register_tenant("beta")
    assert g.tenants() == ("acme", "beta")
    assert g.tenant_state(TENANT) == state
    assert g.stats() == empty_stats(tenants=2)


def test_register_tenant_rejects_invalid_duplicate_and_capacity():
    g = guard(max_tenants=2)
    g.register_tenant(TENANT)
    with pytest.raises(kg.KsmError) as duplicate:
        g.register_tenant(TENANT)
    assert duplicate.value.code == "KSM_TENANT_EXISTS"

    for bad in ("", "   ", "acme/1", "a" * 65, None, 7):
        with pytest.raises(kg.KsmError) as refused:
            g.register_tenant(bad)
        assert refused.value.code == "KSM_TENANT_INVALID"

    g.register_tenant("beta")
    with pytest.raises(kg.KsmError) as full:
        g.register_tenant("gamma")
    assert full.value.code == "KSM_CAPACITY_EXCEEDED"
    assert g.tenants() == ("acme", "beta")


def test_tenant_scoped_calls_require_registered_tenant():
    g = guard()
    calls = (
        lambda: g.tenant_state(TENANT),
        lambda: g.pages(TENANT),
        lambda: g.page(TENANT, 0),
        lambda: g.set_merging(TENANT, False),
        lambda: g.merge_key(TENANT, content=b"alpha", protection="rw"),
        lambda: g.merge_page(TENANT, 0, content=b"alpha", protection="rw"),
        lambda: g.unmerge_page(TENANT, 0),
        lambda: g.handle_write(TENANT, 0),
    )
    for call in calls:
        with pytest.raises(kg.KsmError) as refused:
            call()
        assert refused.value.code == "KSM_UNKNOWN_TENANT"
    assert g.tenants() == ()


def test_merge_key_canonicalizes_protection_and_vma_flags():
    g = prepared()
    first = g.merge_key(TENANT, content=b"secret", protection="wr",
                        vma_flags=("stack", "anon"))
    second = g.merge_key(TENANT, content=b"secret", protection="rw",
                         vma_flags=("anon", "stack", "anon"))
    assert first == second
    assert (first.tenant, first.protection, first.vma_flags) == (TENANT, "rw", ("anon", "stack"))
    assert len(first.digest) == 64

    narrower = g.merge_key(TENANT, content=b"secret", protection="r",
                           vma_flags=("anon", "stack"))
    assert narrower != first
    assert narrower.digest == first.digest

    other = g.merge_key(TENANT, content=b"other", protection="rw",
                        vma_flags=("anon", "stack"))
    assert other.digest != first.digest

    for kwargs in ({"content": "secret", "protection": "rw"},
                   {"content": b"secret", "protection": ""},
                   {"content": b"secret", "protection": "q"},
                   {"content": b"secret", "protection": "rw", "vma_flags": ("bogus",)}):
        with pytest.raises(kg.KsmError) as refused:
            g.merge_key(TENANT, **kwargs)
        assert refused.value.code == "KSM_REQUEST_INVALID"


def test_first_page_is_exclusive_then_identical_page_merges():
    g = prepared()
    first = g.merge_page(TENANT, 0x1000, content=b"alpha", protection="rw")
    assert (first.tenant, first.address, first.status, first.group_size,
            first.saved_bytes) == (TENANT, 0x1000, "INSERTED", 1, 0)

    state = g.tenant_state(TENANT)
    assert (state.pages, state.shared_pages, state.exclusive_pages,
            state.saved_bytes) == (1, 0, 1, 0)

    second = g.merge_page(TENANT, 0x2000, content=b"alpha", protection="rw")
    assert (second.status, second.group_size, second.saved_bytes) == ("MERGED", 2, PAGE)
    state = g.tenant_state(TENANT)
    assert (state.pages, state.shared_pages, state.exclusive_pages,
            state.saved_bytes) == (2, 2, 0, PAGE)

    third = g.merge_page(TENANT, 0x3000, content=b"alpha", protection="rw")
    assert (third.status, third.group_size, third.saved_bytes) == ("MERGED", 3, 2 * PAGE)
    state = g.tenant_state(TENANT)
    assert (state.shared_pages, state.exclusive_pages, state.saved_bytes) == (3, 0, 2 * PAGE)

    assert [row.address for row in g.pages(TENANT)] == [0x1000, 0x2000, 0x3000]
    assert all(row.shared for row in g.pages(TENANT))
    assert g.page(TENANT, 0x2000).group_size == 3


def test_different_content_keeps_pages_exclusive():
    g = prepared()
    g.merge_page(TENANT, 0x1000, content=b"alpha", protection="rw")
    outcome = g.merge_page(TENANT, 0x2000, content=b"beta", protection="rw")
    assert (outcome.status, outcome.group_size, outcome.saved_bytes) == ("INSERTED", 1, 0)
    state = g.tenant_state(TENANT)
    assert (state.pages, state.shared_pages, state.exclusive_pages,
            state.saved_bytes) == (2, 0, 2, 0)
    assert g.page(TENANT, 0x1000).shared is False
    assert g.page(TENANT, 0x2000).shared is False


def test_repeated_merge_of_same_address_is_idempotent():
    g = prepared()
    g.merge_page(TENANT, 0x1000, content=b"alpha", protection="rw")
    g.merge_page(TENANT, 0x2000, content=b"alpha", protection="rw")
    again = g.merge_page(TENANT, 0x1000, content=b"alpha", protection="rw")
    assert (again.status, again.group_size, again.saved_bytes) == ("UNCHANGED", 2, PAGE)
    assert g.stats()["inserts"] == 1
    assert g.stats()["merges"] == 1
    assert g.stats()["refused"] == 0
    assert g.tenant_state(TENANT).pages == 2
    assert g.tenant_state(TENANT).saved_bytes == PAGE


def test_merge_same_address_with_different_attributes_conflicts():
    g = prepared()
    g.merge_page(TENANT, 0x1000, content=b"alpha", protection="rw")
    with pytest.raises(kg.KsmError) as other_content:
        g.merge_page(TENANT, 0x1000, content=b"beta", protection="rw")
    assert other_content.value.code == "KSM_PAGE_CONFLICT"

    with pytest.raises(kg.KsmError) as other_protection:
        g.merge_page(TENANT, 0x1000, content=b"alpha", protection="r")
    assert other_protection.value.code == "KSM_PAGE_CONFLICT"

    assert g.stats()["refused"] == 2
    assert g.page(TENANT, 0x1000).digest == g.merge_key(
        TENANT, content=b"alpha", protection="rw").digest
    assert g.tenant_state(TENANT).pages == 1


def test_merge_page_validates_arguments_and_counts_refusals():
    g = prepared()
    bad_requests = (
        dict(address=-1, content=b"alpha", protection="rw"),
        dict(address=0x1000, content="alpha", protection="rw"),
        dict(address=0x1000, content=b"alpha", protection=""),
        dict(address=0x1000, content=b"alpha", protection="zw"),
        dict(address=0x1000, content=b"alpha", protection="rw", vma_flags=("bogus",)),
        dict(address=0x1000, content=b"alpha", protection="rw", can_fork="yes"),
    )
    for request in bad_requests:
        address = request.pop("address")
        with pytest.raises(kg.KsmError) as refused:
            g.merge_page(TENANT, address, **request)
        assert refused.value.code == "KSM_REQUEST_INVALID"

    assert g.stats()["refused"] == len(bad_requests)
    assert g.stats()["inserts"] == 0
    assert g.tenant_state(TENANT).pages == 0


def test_merging_disabled_refuses_merges_until_reenabled():
    g = prepared()
    g.merge_page(TENANT, 0x1000, content=b"alpha", protection="rw")
    disabled = g.set_merging(TENANT, False)
    assert disabled == g.tenant_state(TENANT)
    assert disabled.merging is False

    with pytest.raises(kg.KsmError) as refused:
        g.merge_page(TENANT, 0x2000, content=b"alpha", protection="rw")
    assert refused.value.code == "KSM_MERGING_DISABLED"
    assert g.stats()["refused"] == 1
    assert g.tenant_state(TENANT).pages == 1

    assert g.set_merging(TENANT, True).merging is True
    assert g.merge_page(TENANT, 0x2000, content=b"alpha", protection="rw").status == "MERGED"

    with pytest.raises(kg.KsmError) as bad_flag:
        g.set_merging(TENANT, "yes")
    assert bad_flag.value.code == "KSM_REQUEST_INVALID"


def test_unmerge_page_splits_shared_group():
    g = prepared()
    for address in (0x1000, 0x2000, 0x3000):
        g.merge_page(TENANT, address, content=b"alpha", protection="rw")
    assert g.stats()["shared_pages"] == 3

    outcome = g.unmerge_page(TENANT, 0x2000)
    assert (outcome.tenant, outcome.address, outcome.was_shared) == (TENANT, 0x2000, True)
    assert (outcome.freed_bytes, outcome.saved_bytes) == (PAGE, PAGE)
    with pytest.raises(kg.KsmError) as gone:
        g.page(TENANT, 0x2000)
    assert gone.value.code == "KSM_UNKNOWN_PAGE"

    state = g.tenant_state(TENANT)
    assert (state.pages, state.shared_pages, state.exclusive_pages,
            state.saved_bytes) == (2, 2, 0, PAGE)

    last = g.unmerge_page(TENANT, 0x1000)
    assert (last.was_shared, last.freed_bytes, last.saved_bytes) == (True, PAGE, 0)
    state = g.tenant_state(TENANT)
    assert (state.pages, state.shared_pages, state.exclusive_pages,
            state.saved_bytes) == (1, 0, 1, 0)
    assert g.stats()["splits"] == 2

    with pytest.raises(kg.KsmError) as missing:
        g.unmerge_page(TENANT, 0x9000)
    assert missing.value.code == "KSM_UNKNOWN_PAGE"


def test_handle_write_on_exclusive_page_updates_digest():
    g = prepared()
    g.merge_page(TENANT, 0x1000, content=b"alpha", protection="rw")
    written = g.handle_write(TENANT, 0x1000, content=b"gamma")
    assert (written.status, written.split, written.freed_bytes,
            written.saved_bytes) == ("UPDATED", False, 0, 0)
    assert written.digest == g.merge_key(TENANT, content=b"gamma", protection="rw").digest
    assert g.page(TENANT, 0x1000).digest == written.digest

    quiet = g.handle_write(TENANT, 0x1000)
    assert (quiet.status, quiet.digest) == ("UNCHANGED", written.digest)
    assert g.stats()["writes"] == 2
    assert g.tenant_state(TENANT).exclusive_pages == 1

    with pytest.raises(kg.KsmError) as missing:
        g.handle_write(TENANT, 0x2000, content=b"alpha")
    assert missing.value.code == "KSM_UNKNOWN_PAGE"


def test_snapshot_is_detached_and_restore_roundtrips():
    g = prepared()
    g.merge_page(TENANT, 0x1000, content=b"alpha", protection="rw")
    g.merge_page(TENANT, 0x2000, content=b"alpha", protection="rw")
    g.merge_page(TENANT, 0x3000, content=b"beta", protection="rw")
    g.set_merging(TENANT, False)

    state = g.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "tenants", "stats"}
    assert set(pristine["tenants"][TENANT]) == {"tenant", "merging", "pages"}

    state["tenants"][TENANT]["pages"].clear()
    state["tenants"][TENANT]["merging"] = True
    state["stats"]["inserts"] = 999
    assert g.tenant_state(TENANT).merging is False
    assert g.tenant_state(TENANT).pages == 3
    assert g.stats()["inserts"] == 2

    clone = guard()
    clone.register_tenant("legacy")
    clone.restore(pristine)
    assert clone.tenants() == (TENANT,)
    assert clone.tenant_state(TENANT) == g.tenant_state(TENANT)
    assert [row.address for row in clone.pages(TENANT)] == [0x1000, 0x2000, 0x3000]
    assert clone.page(TENANT, 0x2000).shared is True
    assert clone.page(TENANT, 0x3000).shared is False
    assert clone.stats() == empty_stats(tenants=1, inserts=2, merges=1, shared_pages=2,
                                        saved_bytes=PAGE, restores=1)


def test_restore_rejects_malformed_snapshot():
    g = prepared()
    g.merge_page(TENANT, 0x1000, content=b"alpha", protection="rw")
    good = g.snapshot()
    good_stats = good["stats"]
    good_page = {"address": 0x1000, "digest": "0" * 64, "protection": "rw",
                 "vma_flags": [], "can_fork": True, "locked": False}

    bad_states = [
        None,
        {},
        {"version": 2, "tenants": {}, "stats": good_stats},
        {"version": 1, "tenants": [], "stats": good_stats},
        {"version": 1, "tenants": {TENANT: {"tenant": TENANT, "pages": []}},
         "stats": good_stats},
        {"version": 1, "tenants": {TENANT: {"tenant": TENANT, "merging": "yes",
                                            "pages": []}}, "stats": good_stats},
        {"version": 1, "tenants": {TENANT: {"tenant": TENANT, "merging": True,
                                            "pages": {}}}, "stats": good_stats},
        {"version": 1, "tenants": {TENANT: {"tenant": TENANT, "merging": True,
                                            "pages": [dict(good_page, address=-1)]}},
         "stats": good_stats},
        {"version": 1, "tenants": {TENANT: {"tenant": TENANT, "merging": True,
                                            "pages": [dict(good_page, digest="short")]}},
         "stats": good_stats},
        {"version": 1, "tenants": {TENANT: {"tenant": TENANT, "merging": True,
                                            "pages": [dict(good_page,
                                                           vma_flags=["bogus"])]}},
         "stats": good_stats},
        {"version": 1, "tenants": {}, "stats": {"inserts": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(kg.KsmError) as refused:
            g.restore(bad)
        assert refused.value.code == "KSM_SNAPSHOT_INVALID"

    assert g.tenant_state(TENANT).pages == 1
    assert g.stats()["inserts"] == 1
    assert g.stats()["restores"] == 0


def test_concurrent_merges_keep_shared_accounting_consistent():
    g = prepared()
    contents = [("payload-%d" % index).encode() for index in range(10)]
    rounds = 50
    errors = []

    def worker(slot):
        try:
            for step in range(rounds):
                g.merge_page(TENANT, slot * 100_000 + step,
                             content=contents[step % len(contents)], protection="rw")
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(slot,)) for slot in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    state = g.tenant_state(TENANT)
    assert state.pages == 400
    assert state.shared_pages == 400
    assert state.exclusive_pages == 0
    assert state.saved_bytes == 10 * 39 * PAGE
    assert g.stats()["inserts"] == 10
    assert g.stats()["merges"] == 390
    addresses = [row.address for row in g.pages(TENANT)]
    assert addresses == sorted(addresses)
    assert g.page(TENANT, 7 * 100_000 + 49).group_size == 40
