import copy
import threading

import pytest

import phys_mem_access_guard as pm

T0 = 1200.0
WINDOW = [(0x10000000, 0x10010000)]


def guard(**kwargs):
    return pm.PhysMemAccessGuard(**kwargs)


def device(g, name="gpu0", ranges=None):
    g.register_device(name, WINDOW if ranges is None else ranges)
    return g


def test_register_device_ranges():
    g = guard()
    stored = g.register_device("gpu0", [(0xFEE00000, 0xFEE01000),
                                        (0xFEC00000, 0xFEC01000)])
    assert stored == 2
    with pytest.raises(pm.PhysMemError) as exc:
        g.register_device("gpu0", [(0xFEE00000, 0xFEE01000)])
    assert exc.value.code == pm.CODE_INVALID_RANGE
    with pytest.raises(pm.PhysMemError) as exc:
        g.register_device("gpu1", [(0x1000, 0x1000)])
    assert exc.value.code == pm.CODE_INVALID_RANGE
    with pytest.raises(pm.PhysMemError) as exc:
        g.register_device("gpu1", [(0x2000, 0x1000)])
    assert exc.value.code == pm.CODE_INVALID_RANGE
    with pytest.raises(pm.PhysMemError) as exc:
        g.register_device("gpu1", [(0x1000, 0x3000), (0x2000, 0x4000)])
    assert exc.value.code == pm.CODE_INVALID_RANGE
    with pytest.raises(pm.PhysMemError) as exc:
        g.register_device("", [(0x1000, 0x2000)])
    assert exc.value.code == pm.CODE_INVALID_REQUEST
    assert g.register_device("gpu1", [(0x1000, 0x2000)]) == 1


def test_map_rejects_unknown_device_and_invalid_arguments():
    g = device(guard())
    with pytest.raises(pm.PhysMemError) as exc:
        g.map_region("nope", 0x10000000, 0x10001000, pid=1)
    assert exc.value.code == pm.CODE_UNKNOWN_DEVICE
    with pytest.raises(pm.PhysMemError) as exc:
        g.map_region("gpu0", 0x10002000, 0x10002000, pid=1)
    assert exc.value.code == pm.CODE_INVALID_REQUEST
    with pytest.raises(pm.PhysMemError) as exc:
        g.map_region("gpu0", 0x10002000, 0x10001000, pid=1)
    assert exc.value.code == pm.CODE_INVALID_REQUEST
    with pytest.raises(pm.PhysMemError) as exc:
        g.map_region("gpu0", 0x10000000, 0x10001000, pid=0)
    assert exc.value.code == pm.CODE_INVALID_REQUEST
    with pytest.raises(pm.PhysMemError) as exc:
        g.map_region("gpu0", "1000", 0x10001000, pid=1)
    assert exc.value.code == pm.CODE_INVALID_REQUEST
    assert g.quota_status(1)["used_bytes"] == 0


def test_map_region_records_mapping_and_quota():
    g = device(guard())
    record = g.map_region("gpu0", 0x10000000, 0x10000400, pid=7, now=T0)
    assert record.mapping_id.startswith("m-")
    assert record.device == "gpu0"
    assert (record.start, record.end, record.size) == (0x10000000,
                                                       0x10000400, 0x400)
    assert record.pid == 7
    assert record.mapped_at == T0
    assert g.quota_status(7) == {
        "pid": 7,
        "used_bytes": 0x400,
        "limit_bytes": 0x400000,
        "remaining_bytes": 0x400000 - 0x400,
        "mappings": 1,
    }
    assert g.list_mappings(7) == (record,)
    assert g.list_mappings() == (record,)


def test_map_region_outside_whitelist_is_refused():
    g = device(guard())
    with pytest.raises(pm.PhysMemError) as exc:
        g.map_region("gpu0", 0x100F0000, 0x100F1000, pid=1)
    assert exc.value.code == pm.CODE_OUT_OF_RANGE
    assert exc.value.detail == 0x1000
    assert g.quota_status(1)["used_bytes"] == 0
    assert g.list_mappings(1) == ()


def test_single_mapping_size_limit():
    g = device(guard(max_map_bytes=0x1000))
    with pytest.raises(pm.PhysMemError) as exc:
        g.map_region("gpu0", 0x10000000, 0x10002000, pid=1)
    assert exc.value.code == pm.CODE_MAP_TOO_LARGE
    assert g.quota_status(1)["used_bytes"] == 0


def test_process_quota_is_enforced():
    g = device(guard(max_total_bytes_per_process=0x4000))
    g.map_region("gpu0", 0x10000000, 0x10003000, pid=1, now=T0)
    with pytest.raises(pm.PhysMemError) as exc:
        g.map_region("gpu0", 0x10003000, 0x10005000, pid=1, now=T0)
    assert exc.value.code == pm.CODE_QUOTA_EXCEEDED
    info = g.quota_status(1)
    assert info["used_bytes"] == 0x3000
    assert info["remaining_bytes"] == 0x1000
    assert info["mappings"] == 1


def test_unmap_reclaims_quota():
    g = device(guard())
    first = g.map_region("gpu0", 0x10000000, 0x10001000, pid=1, now=T0)
    second = g.map_region("gpu0", 0x10001000, 0x10002000, pid=1, now=T0)
    assert g.quota_status(1)["used_bytes"] == 0x2000
    assert g.unmap_region(first.mapping_id, now=T0 + 1) == 0x1000
    assert g.quota_status(1)["used_bytes"] == 0x1000
    assert g.quota_status(1)["mappings"] == 1
    assert g.unmap_region(second.mapping_id, now=T0 + 2) == 0x1000
    assert g.quota_status(1)["used_bytes"] == 0
    with pytest.raises(pm.PhysMemError) as exc:
        g.unmap_region("m-999", now=T0)
    assert exc.value.code == pm.CODE_UNKNOWN_MAPPING


def test_double_unmap_does_not_reclaim_twice():
    g = device(guard())
    record = g.map_region("gpu0", 0x10000000, 0x10001000, pid=1, now=T0)
    assert g.unmap_region(record.mapping_id) == 0x1000
    with pytest.raises(pm.PhysMemError) as exc:
        g.unmap_region(record.mapping_id)
    assert exc.value.code == pm.CODE_UNKNOWN_MAPPING
    assert g.quota_status(1)["used_bytes"] == 0
    assert g.quota_status(1)["mappings"] == 0
    actions = [row.action for row in g.audit_records()]
    assert actions == ["map", "unmap"]


def test_release_process_reclaims_all_mappings():
    g = device(guard())
    g.map_region("gpu0", 0x10000000, 0x10000800, pid=7, now=T0)
    g.map_region("gpu0", 0x10001000, 0x10001400, pid=7, now=T0)
    g.map_region("gpu0", 0x10002000, 0x10002400, pid=8, now=T0)
    assert g.release_process(7, now=T0 + 1) == 0xC00
    assert g.quota_status(7)["used_bytes"] == 0
    assert g.list_mappings(7) == ()
    assert g.quota_status(8)["used_bytes"] == 0x400
    assert len(g.list_mappings(8)) == 1
    assert g.release_process(7) == 0


def test_overlapping_mapping_of_same_process_is_refused():
    g = device(guard())
    first = g.map_region("gpu0", 0x10000000, 0x10001000, pid=1, now=T0)
    with pytest.raises(pm.PhysMemError) as exc:
        g.map_region("gpu0", 0x10000800, 0x10001800, pid=1, now=T0)
    assert exc.value.code == pm.CODE_ALREADY_MAPPED
    assert g.quota_status(1)["used_bytes"] == 0x1000
    other = g.map_region("gpu0", 0x10000000, 0x10001000, pid=2, now=T0)
    assert other.mapping_id != first.mapping_id
    assert g.quota_status(2)["used_bytes"] == 0x1000


def test_check_range_reports_overflow():
    g = device(guard())
    inside = g.check_range("gpu0", 0x10000000, 0x10001000)
    assert (inside.allowed, inside.code, inside.overflow_bytes) == (
        True, pm.CODE_OK, 0)
    outside = g.check_range("gpu0", 0x100F0000, 0x100F1000)
    assert (outside.allowed, outside.code, outside.overflow_bytes) == (
        False, pm.CODE_OUT_OF_RANGE, 0x1000)
    with pytest.raises(pm.PhysMemError) as exc:
        g.check_range("gpu0", 0x10002000, 0x10001000)
    assert exc.value.code == pm.CODE_INVALID_REQUEST
    with pytest.raises(pm.PhysMemError) as exc:
        g.check_range("nope", 0x10000000, 0x10001000)
    assert exc.value.code == pm.CODE_UNKNOWN_DEVICE


def test_audit_records_capture_map_and_unmap():
    g = device(guard())
    record = g.map_region("gpu0", 0x10000000, 0x10001000, pid=3, now=T0)
    g.unmap_region(record.mapping_id, now=T0 + 1)
    rows = g.audit_records()
    assert [row.action for row in rows] == ["map", "unmap"]
    assert rows[0].mapping_id == record.mapping_id
    assert rows[0].pid == 3
    assert rows[0].device == "gpu0"
    assert (rows[0].start, rows[0].end) == (0x10000000, 0x10001000)
    assert rows[0].at == T0
    assert rows[1].at == T0 + 1
    assert g.audit_records(limit=1) == (rows[1],)
    with pytest.raises(pm.PhysMemError) as exc:
        g.audit_records(limit=0)
    assert exc.value.code == pm.CODE_INVALID_REQUEST


def test_snapshot_is_detached_and_restore_roundtrips():
    g = device(guard())
    first = g.map_region("gpu0", 0x10000000, 0x10001000, pid=1, now=T0)
    second = g.map_region("gpu0", 0x10001000, 0x10002000, pid=1, now=T0)
    g.unmap_region(first.mapping_id, now=T0 + 1)
    state = g.snapshot()
    assert {"version", "devices", "system_ram", "mappings",
            "counters", "stats"} <= set(state)
    pristine = copy.deepcopy(state)
    state["mappings"].clear()
    state["stats"]["mapped_bytes"] = 99
    assert g.quota_status(1)["used_bytes"] == 0x1000
    assert g.stats()["mapped_bytes"] == 0x2000

    clone = guard()
    clone.restore(pristine)
    assert clone.quota_status(1)["used_bytes"] == 0x1000
    assert [row.mapping_id for row in clone.list_mappings(1)] == [
        second.mapping_id]
    assert clone.unmap_region(second.mapping_id) == 0x1000
    assert clone.quota_status(1)["used_bytes"] == 0


def test_restore_rejects_malformed_state():
    g = device(guard())
    g.map_region("gpu0", 0x10000000, 0x10001000, pid=1, now=T0)
    good = g.snapshot()

    bad_states = [None, {}]
    trimmed = copy.deepcopy(good)
    trimmed.pop("mappings")
    bad_states.append(trimmed)
    future = copy.deepcopy(good)
    future["version"] = 2
    bad_states.append(future)
    devices_list = copy.deepcopy(good)
    devices_list["devices"] = []
    bad_states.append(devices_list)
    mappings_text = copy.deepcopy(good)
    mappings_text["mappings"] = "nope"
    bad_states.append(mappings_text)
    ram_dict = copy.deepcopy(good)
    ram_dict["system_ram"] = {}
    bad_states.append(ram_dict)
    stats_gap = copy.deepcopy(good)
    stats_gap["stats"].pop("mapped_bytes")
    bad_states.append(stats_gap)

    for bad in bad_states:
        with pytest.raises(pm.PhysMemError) as exc:
            g.restore(bad)
        assert exc.value.code == pm.CODE_SNAPSHOT_INVALID

    assert g.quota_status(1)["used_bytes"] == 0x1000
    assert len(g.list_mappings(1)) == 1
    assert g.stats()["mapped_bytes"] == 0x1000


def test_concurrent_maps_respect_process_quota():
    g = device(guard(max_total_bytes_per_process=0x4000))
    barrier = threading.Barrier(8)
    successes = []
    refusals = []

    def worker(index):
        base = 0x10000000 + index * 0x1000
        try:
            barrier.wait(timeout=5)
            successes.append(g.map_region("gpu0", base, base + 0x1000,
                                          pid=1, now=T0))
        except pm.PhysMemError as exc:
            refusals.append(exc.code)
        except Exception as exc:  # pragma: no cover - reported through refusals
            refusals.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(successes) == 4
    assert refusals == [pm.CODE_QUOTA_EXCEEDED] * 4
    assert g.quota_status(1)["used_bytes"] == 0x4000
    assert g.quota_status(1)["mappings"] == 4
