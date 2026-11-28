import pytest

import reflink_clone_guard as rg


def guard(**kwargs):
    return rg.ReflinkCloneGuard(**kwargs)


def prepared(**kwargs):
    g = guard(**kwargs)
    g.register_filesystem("fs1", "/data")
    g.register_filesystem("fs2", "/data/archive")
    g.register_tenant("tenant-a")
    g.register_tenant("tenant-b")
    return g


def test_register_filesystem_and_longest_prefix_lookup():
    g = prepared()
    assert g.filesystem_of("/data/a/tenant_a.db") == "fs1"
    assert g.filesystem_of("/data/archive/x/y.db") == "fs2"
    with pytest.raises(rg.ReflinkError) as boundary:
        g.filesystem_of("/database/x.db")
    assert boundary.value.code == "REFLINK_NO_FILESYSTEM"
    with pytest.raises(rg.ReflinkError) as relative:
        g.filesystem_of("data/x.db")
    assert relative.value.code == "REFLINK_INVALID_PATH"
    with pytest.raises(rg.ReflinkError) as duplicate:
        g.register_filesystem("fs1", "/mnt/other")
    assert duplicate.value.code == "REFLINK_FILESYSTEM_EXISTS"
    with pytest.raises(rg.ReflinkError) as overlap:
        g.register_filesystem("fs3", "/data/a")
    assert overlap.value.code == "REFLINK_FILESYSTEM_OVERLAP"
    with pytest.raises(rg.ReflinkError) as bad_mount:
        g.register_filesystem("fs4", "/data/cache/")
    assert bad_mount.value.code == "REFLINK_INVALID_PATH"


def test_register_tenant_validates_names_and_quota():
    g = prepared()
    assert g.register_tenant("tenant-c", quota=800) == "tenant-c"
    with pytest.raises(rg.ReflinkError) as duplicate:
        g.register_tenant("tenant-a")
    assert duplicate.value.code == "REFLINK_TENANT_EXISTS"
    for bad in ("", "Tenant_A", "x" * 33):
        with pytest.raises(rg.ReflinkError) as err:
            g.register_tenant(bad)
        assert err.value.code == "REFLINK_INVALID_TENANT"
    with pytest.raises(rg.ReflinkError) as quota:
        g.register_tenant("tenant-d", quota=0)
    assert quota.value.code == "REFLINK_INVALID_QUOTA"
    assert g.tenant_usage("tenant-c") == {"quota": 800, "shared": 0,
                                          "exclusive": 0, "remaining": 800}
    with pytest.raises(rg.ReflinkError) as unknown:
        g.tenant_usage("tenant-zz")
    assert unknown.value.code == "REFLINK_UNKNOWN_TENANT"


def test_create_file_validates_extents_and_paths():
    g = prepared()
    state = g.create_file("/data/a.db", tenant="tenant-a",
                          extents=[(0, 100), (200, 400)])
    assert state == rg.FileState(
        path="/data/a.db", tenant="tenant-a", filesystem="fs1",
        extents=(rg.Extent(0, 100, False), rg.Extent(200, 400, False)),
        shared_bytes=0, exclusive_bytes=500)
    with pytest.raises(rg.ReflinkError) as duplicate:
        g.create_file("/data/a.db", tenant="tenant-a", extents=[(0, 10)])
    assert duplicate.value.code == "REFLINK_FILE_EXISTS"
    for bad in ([(0, 0)], [(200, 100), (0, 100)], [(0, 100), (50, 100)], []):
        with pytest.raises(rg.ReflinkError) as err:
            g.create_file("/data/bad.db", tenant="tenant-a", extents=bad)
        assert err.value.code == "REFLINK_INVALID_EXTENT"
    with pytest.raises(rg.ReflinkError) as unknown:
        g.create_file("/data/c.db", tenant="ghost", extents=[(0, 10)])
    assert unknown.value.code == "REFLINK_UNKNOWN_TENANT"


def test_create_file_charges_exclusive_quota():
    g = prepared()
    g.create_file("/data/a.db", tenant="tenant-a", extents=[(0, 300), (300, 200)])
    assert g.tenant_usage("tenant-a") == {"quota": 1000, "shared": 0,
                                          "exclusive": 500, "remaining": 500}
    assert g.quota_remaining("tenant-a") == 500
    assert g.shared_bytes("/data/a.db") == 0
    assert g.exclusive_bytes("/data/a.db") == 500
    assert g.tenant_usage("tenant-b") == {"quota": 1000, "shared": 0,
                                          "exclusive": 0, "remaining": 1000}


def test_create_file_refuses_when_quota_short():
    g = prepared()
    g.register_tenant("tenant-small", quota=400)
    with pytest.raises(rg.ReflinkError) as over:
        g.create_file("/data/big.db", tenant="tenant-small", extents=[(0, 500)])
    assert over.value.code == "REFLINK_QUOTA_EXCEEDED"
    with pytest.raises(rg.ReflinkError) as missing:
        g.file_state("/data/big.db")
    assert missing.value.code == "REFLINK_UNKNOWN_FILE"
    assert g.tenant_usage("tenant-small")["exclusive"] == 0


def test_clone_within_tenant_marks_extents_shared():
    g = prepared()
    g.create_file("/data/a.db", tenant="tenant-a", extents=[(0, 300), (300, 200)])
    record = g.clone_file("/data/a.db", "/data/copy.db", tenant="tenant-a")
    assert record == rg.CloneRecord(source="/data/a.db", target="/data/copy.db",
                                    tenant="tenant-a", bytes=500, extents=2)
    target = g.file_state("/data/copy.db")
    assert target.extents == (rg.Extent(0, 300, True), rg.Extent(300, 200, True))
    assert (target.shared_bytes, target.exclusive_bytes) == (500, 0)
    assert g.tenant_usage("tenant-a") == {"quota": 1000, "shared": 500,
                                          "exclusive": 500, "remaining": 0}


def test_clone_rejects_existing_target_and_missing_source():
    g = prepared()
    g.create_file("/data/a.db", tenant="tenant-a", extents=[(0, 200)])
    with pytest.raises(rg.ReflinkError) as exists:
        g.clone_file("/data/a.db", "/data/a.db", tenant="tenant-a")
    assert exists.value.code == "REFLINK_TARGET_EXISTS"
    with pytest.raises(rg.ReflinkError) as missing:
        g.clone_file("/data/ghost.db", "/data/x.db", tenant="tenant-a")
    assert missing.value.code == "REFLINK_UNKNOWN_FILE"
    assert g.stats()["files"] == 1
    assert g.stats()["clones"] == 0


def test_clone_is_all_or_nothing_when_quota_short():
    g = prepared()
    g.register_tenant("tenant-tight", quota=600)
    g.create_file("/data/a.db", tenant="tenant-tight", extents=[(0, 500)])
    with pytest.raises(rg.ReflinkError) as over:
        g.clone_file("/data/a.db", "/data/copy.db", tenant="tenant-tight")
    assert over.value.code == "REFLINK_QUOTA_EXCEEDED"
    assert g.tenant_usage("tenant-tight") == {"quota": 600, "shared": 0,
                                              "exclusive": 500, "remaining": 100}
    with pytest.raises(rg.ReflinkError) as missing:
        g.file_state("/data/copy.db")
    assert missing.value.code == "REFLINK_UNKNOWN_FILE"


def test_write_to_own_exclusive_extent_keeps_counts():
    g = prepared()
    g.create_file("/data/a.db", tenant="tenant-a", extents=[(0, 400)])
    g.clone_file("/data/a.db", "/data/copy.db", tenant="tenant-a")
    before = g.tenant_usage("tenant-a")
    record = g.write_extent("/data/a.db", 0, 400)
    assert record == rg.SplitRecord(path="/data/a.db", start=0, length=400,
                                    shared_delta=0, exclusive_delta=0)
    assert g.tenant_usage("tenant-a") == before
    assert g.exclusive_bytes("/data/a.db") == 400
    assert g.shared_bytes("/data/copy.db") == 400
    assert g.stats()["splits"] == 0


def test_write_extent_validates_range_and_coverage():
    g = prepared()
    g.create_file("/data/a.db", tenant="tenant-a", extents=[(0, 100), (200, 100)])
    with pytest.raises(rg.ReflinkError) as negative:
        g.write_extent("/data/a.db", -1, 10)
    assert negative.value.code == "REFLINK_INVALID_EXTENT"
    with pytest.raises(rg.ReflinkError) as zero:
        g.write_extent("/data/a.db", 0, 0)
    assert zero.value.code == "REFLINK_INVALID_EXTENT"
    with pytest.raises(rg.ReflinkError) as hole:
        g.write_extent("/data/a.db", 50, 200)
    assert hole.value.code == "REFLINK_EXTENT_OUT_OF_RANGE"
    with pytest.raises(rg.ReflinkError) as beyond:
        g.write_extent("/data/a.db", 250, 100)
    assert beyond.value.code == "REFLINK_EXTENT_OUT_OF_RANGE"
    with pytest.raises(rg.ReflinkError) as missing:
        g.write_extent("/data/ghost.db", 0, 10)
    assert missing.value.code == "REFLINK_UNKNOWN_FILE"


def test_unlink_releases_quota_and_checks_owner():
    g = prepared()
    g.create_file("/data/a.db", tenant="tenant-a", extents=[(0, 400)])
    g.clone_file("/data/a.db", "/data/copy.db", tenant="tenant-a")
    assert g.unlink("/data/copy.db", tenant="tenant-a") == 400
    assert g.tenant_usage("tenant-a") == {"quota": 1000, "shared": 0,
                                          "exclusive": 400, "remaining": 600}
    with pytest.raises(rg.ReflinkError) as mismatch:
        g.unlink("/data/a.db", tenant="tenant-b")
    assert mismatch.value.code == "REFLINK_TENANT_MISMATCH"
    with pytest.raises(rg.ReflinkError) as missing:
        g.unlink("/data/ghost.db", tenant="tenant-a")
    assert missing.value.code == "REFLINK_UNKNOWN_FILE"
    assert g.stats()["unlinks"] == 1
    with pytest.raises(rg.ReflinkError) as gone:
        g.shared_bytes("/data/copy.db")
    assert gone.value.code == "REFLINK_UNKNOWN_FILE"


def test_file_count_cap_is_hard():
    g = prepared(max_files=2)
    g.create_file("/data/one.db", tenant="tenant-a", extents=[(0, 10)])
    g.create_file("/data/two.db", tenant="tenant-a", extents=[(0, 10)])
    with pytest.raises(rg.ReflinkError) as limit:
        g.create_file("/data/three.db", tenant="tenant-a", extents=[(0, 10)])
    assert limit.value.code == "REFLINK_FILE_LIMIT"
    assert g.stats()["files"] == 2


def test_stats_shape_and_counters():
    g = guard()
    assert g.stats() == {"filesystems": 0, "tenants": 0, "files": 0, "clones": 0,
                         "splits": 0, "unlinks": 0, "refused": 0,
                         "shared_bytes": 0, "exclusive_bytes": 0}
    g = prepared()
    g.create_file("/data/a.db", tenant="tenant-a", extents=[(0, 120)])
    g.clone_file("/data/a.db", "/data/copy.db", tenant="tenant-a")
    assert g.stats() == {"filesystems": 2, "tenants": 2, "files": 2, "clones": 1,
                         "splits": 0, "unlinks": 0, "refused": 0,
                         "shared_bytes": 120, "exclusive_bytes": 120}
    with pytest.raises(rg.ReflinkError):
        g.clone_file("/data/a.db", "/data/copy.db", tenant="tenant-a")
    assert g.stats()["refused"] == 1


def test_snapshot_restore_roundtrip():
    g = prepared()
    g.create_file("/data/a.db", tenant="tenant-a", extents=[(0, 300)])
    g.clone_file("/data/a.db", "/data/copy.db", tenant="tenant-a")
    saved = g.snapshot()
    assert saved["version"] == 1
    clone = guard()
    clone.restore(saved)
    assert clone.filesystem_of("/data/archive/x") == "fs2"
    assert clone.file_state("/data/copy.db") == g.file_state("/data/copy.db")
    assert clone.tenant_usage("tenant-a") == g.tenant_usage("tenant-a")
    assert clone.stats() == g.stats()
    assert clone.unlink("/data/copy.db", tenant="tenant-a") == 300
    assert clone.tenant_usage("tenant-a")["remaining"] == 700
    saved["files"].clear()
    assert clone.file_state("/data/a.db").shared_bytes == 0


def test_restore_rejects_malformed_state():
    g = prepared()
    g.create_file("/data/a.db", tenant="tenant-a", extents=[(0, 100)])
    for bad in ({"version": 2},
                {"version": 1, "filesystems": {"fs1": "/data"}, "files": {}},
                {"version": 1, "filesystems": {"fs1": "/data"},
                 "tenants": {"tenant-a": {"quota": 1000, "shared": 0, "exclusive": 0}},
                 "files": {"/data/x.db": {"tenant": "ghost", "filesystem": "fs1",
                                          "extents": [[0, 10, False]]}}}):
        with pytest.raises(rg.ReflinkError) as err:
            g.restore(bad)
        assert err.value.code == "REFLINK_SNAPSHOT_INVALID"
    assert g.file_state("/data/a.db").exclusive_bytes == 100
    assert g.restore(g.snapshot()) is None
    assert g.file_state("/data/a.db").exclusive_bytes == 100
