import copy
import hashlib

import pytest

import flash_region_guard as tg

BACKUP = tg.FlashRegion("BACKUP", 0x000000, 0x100000, writable=False, protected=False)
BIOS = tg.FlashRegion("BIOS", 0x200000, 0x600000, writable=True, protected=True)
ME = tg.FlashRegion("ME", 0x600000, 0x800000, writable=False, protected=True)
DATA = tg.FlashRegion("DATA", 0x800000, 0x1000000, writable=True, protected=False)
PAYLOAD = bytes(range(256)) * 16


def guard(**kwargs):
    return tg.FlashRegionGuard(**kwargs)


def loaded(**kwargs):
    instance = guard(**kwargs)
    instance.load_regions([DATA, BIOS, BACKUP, ME])
    return instance


def empty_stats(**overrides):
    counters = {"regions": 0, "writes": 0, "check_failures": 0, "unlocks": 0,
                "restored": 0, "readback_failures": 0, "leases": 0, "restores": 0}
    counters.update(overrides)
    return counters


def test_load_regions_sorts_and_exposes_table():
    g = guard()
    loaded_table = g.load_regions([DATA, BIOS, BACKUP, ME])
    assert [region.name for region in loaded_table] == ["BACKUP", "BIOS", "ME", "DATA"]
    assert g.region_table() == loaded_table
    assert g.stats() == empty_stats(regions=4)


def test_load_regions_rejects_malformed_table_atomically():
    g = guard(max_regions=4)
    good = g.load_regions([DATA, BIOS, BACKUP, ME])
    bad_tables = [
        [],
        [tg.FlashRegion("LOW", 0x200000, 0x400000),
         tg.FlashRegion("HIGH", 0x300000, 0x500000)],
        [tg.FlashRegion("ODD", 0x200001, 0x300000)],
        [tg.FlashRegion("BIG", 0x200000, 0x1000001)],
        [tg.FlashRegion("ZERO", 0x200000, 0x200000)],
        [tg.FlashRegion("DUP", 0x200000, 0x300000),
         tg.FlashRegion("DUP", 0x300000, 0x400000)],
        [{"name": "DICT", "start": 0x200000, "end": 0x300000}],
        [tg.FlashRegion("R%d" % index, 0x200000 + index * 0x1000,
                        0x201000 + index * 0x1000) for index in range(5)],
    ]
    for bad in bad_tables:
        with pytest.raises(tg.FlashRegionError) as refused:
            g.load_regions(bad)
        assert refused.value.code == "FREG_TABLE_INVALID"

    assert g.region_table() == good
    assert g.stats()["regions"] == 4


def test_region_for_boundaries():
    g = loaded()
    assert g.region_for(0x0).name == "BACKUP"
    assert g.region_for(0x0FFFFF).name == "BACKUP"
    assert g.region_for(0x100000) is None
    assert g.region_for(0x1FFFFF) is None
    assert g.region_for(0x200000).name == "BIOS"
    assert g.region_for(0x5FFFFF).name == "BIOS"
    assert g.region_for(0x600000).name == "ME"
    assert g.region_for(0xFFFFFF).name == "DATA"

    for bad in (-1, 0x1000000, "0x1000", None):
        with pytest.raises(tg.FlashRegionError) as refused:
            g.region_for(bad)
        assert refused.value.code == "FREG_RANGE_INVALID"


def test_check_region_allows_range_inside_writable_region():
    g = loaded()
    verdict = g.check_region(0x801000, 0x2000)
    assert verdict == tg.RegionCheck(allowed=True, region="DATA", overrun_bytes=0, code=None)
    edge = g.check_region(0x800000, 0x1000)
    assert (edge.allowed, edge.region, edge.overrun_bytes, edge.code) == (
        True, "DATA", 0, None)
    assert g.stats()["check_failures"] == 0


def test_check_region_rejects_start_outside_any_region():
    g = loaded()
    verdict = g.check_region(0x180000, 0x1000)
    assert (verdict.allowed, verdict.region, verdict.overrun_bytes,
            verdict.code) == (False, None, 0, "FREG_OUTSIDE_REGION")
    assert g.stats()["check_failures"] == 1


def test_check_region_rejects_read_only_region():
    g = loaded()
    verdict = g.check_region(0x1000, 0x1000)
    assert (verdict.allowed, verdict.region, verdict.overrun_bytes,
            verdict.code) == (False, "BACKUP", 0, "FREG_REGION_READONLY")
    assert g.stats()["check_failures"] == 1


def test_check_region_validates_range_arguments():
    g = loaded()
    for start, length in ((-1, 0x1000), (0, 0), (0, -1), ("0", 0x1000),
                          (0x1000, "1"), (0x0FF000, 0x2000)):
        with pytest.raises(tg.FlashRegionError) as refused:
            g.check_region(start, length)
        assert refused.value.code == "FREG_RANGE_INVALID"
    assert g.stats()["check_failures"] == 0


def test_protected_region_requires_ticket_to_write():
    g = loaded()
    with pytest.raises(tg.FlashRegionError) as protected:
        g.begin_write(0x300000, 0x1000)
    assert protected.value.code == "FREG_WRITE_PROTECTED"
    assert g.stats()["check_failures"] == 1

    lease = g.begin_write(0x300000, 0x1000, ticket="WO-123456", now=1000)
    assert (lease.lease_id, lease.start, lease.length, lease.region) == (
        "lease-0001", 0x300000, 0x1000, "BIOS")
    assert g.protection_state()["BIOS"] == "UNPROTECTED"

    receipt = g.commit_write(lease.lease_id, b"\x5a" * 0x1000)
    assert receipt.verified is True
    assert receipt.region == "BIOS"
    assert g.stats()["writes"] == 1


def test_unlock_validates_region_ticket_and_ttl():
    g = loaded()
    with pytest.raises(tg.FlashRegionError) as unknown:
        g.unlock("NOPE", "WO-123456")
    assert unknown.value.code == "FREG_UNKNOWN_REGION"

    with pytest.raises(tg.FlashRegionError) as open_region:
        g.unlock("DATA", "WO-123456")
    assert open_region.value.code == "FREG_REGION_NOT_PROTECTED"

    for bad_ticket in ("123456", "WO-12345", 123456, ""):
        with pytest.raises(tg.FlashRegionError) as ticket:
            g.unlock("BIOS", bad_ticket)
        assert ticket.value.code == "FREG_TICKET_INVALID"

    with pytest.raises(tg.FlashRegionError) as ttl:
        g.unlock("BIOS", "WO-123456", ttl=0)
    assert ttl.value.code == "FREG_UNLOCK_INVALID"

    record = g.unlock("BIOS", "WO-123456", ttl=30, now=200)
    assert (record.region, record.ticket, record.expires_at,
            record.active) == ("BIOS", "WO-123456", 230, True)
    assert g.stats()["unlocks"] == 1


def test_begin_write_enforces_size_and_lease_capacity():
    g = loaded(max_write_bytes=0x2000, max_leases=2)
    with pytest.raises(tg.FlashRegionError) as oversized:
        g.begin_write(0x801000, 0x3000)
    assert oversized.value.code == "FREG_WRITE_TOO_LARGE"

    first = g.begin_write(0x801000, 0x1000)
    second = g.begin_write(0x802000, 0x1000)
    assert (first.lease_id, second.lease_id) == ("lease-0001", "lease-0002")
    assert g.stats()["leases"] == 2

    with pytest.raises(tg.FlashRegionError) as full:
        g.begin_write(0x803000, 0x1000)
    assert full.value.code == "FREG_LEASE_CAPACITY"

    g.commit_write(first.lease_id, b"\x01" * 0x1000)
    assert g.stats()["leases"] == 1
    assert g.begin_write(0x803000, 0x1000).lease_id == "lease-0003"


def test_commit_write_returns_verified_receipt():
    g = loaded()
    lease = g.begin_write(0x801000, 0x1000)
    receipt = g.commit_write(lease.lease_id, PAYLOAD)
    assert receipt == tg.WriteReceipt(lease_id="lease-0001", start=0x801000,
                                      length=0x1000, region="DATA",
                                      sha256=hashlib.sha256(PAYLOAD).hexdigest(),
                                      verified=True)
    assert g.stats()["writes"] == 1
    assert g.stats()["leases"] == 0

    with pytest.raises(tg.FlashRegionError) as consumed:
        g.commit_write(lease.lease_id, PAYLOAD)
    assert consumed.value.code == "FREG_LEASE_UNKNOWN"


def test_commit_write_rejects_length_mismatch_and_unknown_lease():
    g = loaded()
    lease = g.begin_write(0x801000, 0x1000)
    with pytest.raises(tg.FlashRegionError) as short:
        g.commit_write(lease.lease_id, b"short")
    assert short.value.code == "FREG_LENGTH_MISMATCH"
    assert g.stats()["writes"] == 0
    assert g.stats()["leases"] == 1

    with pytest.raises(tg.FlashRegionError) as wrong_type:
        g.commit_write(lease.lease_id, "text")
    assert wrong_type.value.code == "FREG_REQUEST_INVALID"

    with pytest.raises(tg.FlashRegionError) as unknown:
        g.commit_write("lease-9999", b"\x00" * 0x1000)
    assert unknown.value.code == "FREG_LEASE_UNKNOWN"

    receipt = g.commit_write(lease.lease_id, b"\x00" * 0x1000,
                             readback=b"\x00" * 0x1000)
    assert receipt.verified is True


def test_protection_state_tracks_active_unlock():
    g = loaded()
    assert g.protection_state() == {"BACKUP": "UNPROTECTED", "BIOS": "PROTECTED",
                                    "ME": "PROTECTED", "DATA": "UNPROTECTED"}
    g.unlock("BIOS", "WO-111111", ttl=30, now=100)
    assert g.protection_state()["BIOS"] == "UNPROTECTED"

    second = g.unlock("BIOS", "WO-222222", ttl=90, now=100)
    assert second.expires_at == 190
    assert g.stats()["unlocks"] == 2

    live = g.protection_state()
    live["BIOS"] = "TAMPERED"
    live.clear()
    assert g.protection_state()["BIOS"] == "UNPROTECTED"


def test_snapshot_is_detached_and_restore_roundtrips():
    g = loaded()
    g.unlock("BIOS", "WO-123456", ttl=60, now=1000)
    lease = g.begin_write(0x801000, 0x1000)

    state = g.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "flash_size", "regions", "unlocks",
                             "leases", "stats"}
    state["regions"].clear()
    state["unlocks"].clear()
    state["stats"]["writes"] = 99
    assert len(g.region_table()) == 4
    assert g.protection_state()["BIOS"] == "UNPROTECTED"
    assert g.stats()["writes"] == 0

    clone = guard()
    clone.restore(pristine)
    assert clone.region_table() == g.region_table()
    assert clone.protection_state() == g.protection_state()
    assert clone.stats() == empty_stats(regions=4, unlocks=1, leases=1, restores=1)
    assert clone.commit_write(lease.lease_id, b"\x00" * 0x1000).verified is True


def test_restore_rejects_malformed_state():
    g = loaded()
    g.unlock("BIOS", "WO-123456", ttl=60, now=1000)
    g.begin_write(0x801000, 0x1000)
    good = g.snapshot()
    good_regions = good["regions"]
    good_stats = good["stats"]
    good_unlocks = good["unlocks"]
    good_leases = good["leases"]

    bad_states = [
        None,
        {},
        {"version": 2, "flash_size": 0x1000000, "regions": good_regions,
         "unlocks": good_unlocks, "leases": good_leases, "stats": good_stats},
        {"version": 1, "flash_size": 0x1000000, "regions": [],
         "unlocks": {}, "leases": {}, "stats": good_stats},
        {"version": 1, "flash_size": 0x1000000,
         "regions": [dict(good_regions[0], start=0x200000, end=0x100000)],
         "unlocks": {}, "leases": {}, "stats": good_stats},
        {"version": 1, "flash_size": 0x1000000, "regions": good_regions,
         "unlocks": {"NOPE": {"ticket": "WO-123456", "expires_at": 5}},
         "leases": {}, "stats": good_stats},
        {"version": 1, "flash_size": 0x1000000, "regions": good_regions,
         "unlocks": good_unlocks,
         "leases": {"lease-0001": {"start": -1, "length": 0x1000, "region": "DATA"}},
         "stats": good_stats},
        {"version": 1, "flash_size": 0x1000000, "regions": good_regions,
         "unlocks": good_unlocks, "leases": good_leases,
         "stats": {"writes": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(tg.FlashRegionError) as refused:
            g.restore(bad)
        assert refused.value.code == "FREG_SNAPSHOT_INVALID"

    assert g.region_table() == loaded().region_table()
    assert g.stats()["leases"] == 1
    assert g.stats()["restores"] == 0
