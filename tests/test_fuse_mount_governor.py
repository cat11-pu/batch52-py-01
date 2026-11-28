import pytest

import fuse_mount_governor as fm


def spec(user="alice", mountpoint="/mnt/share", source="/exports/share",
         options=("ro",), daemon="d-1"):
    return {
        "user": user,
        "mountpoint": mountpoint,
        "source": source,
        "options": list(options),
        "daemon": daemon,
    }


def governor(**kwargs):
    kwargs.setdefault("max_mounts_per_user", 8)
    kwargs.setdefault("probe_timeout", 5.0)
    kwargs.setdefault("allow_other_enabled", False)
    return fm.FuseMountGovernor(**kwargs)


def test_check_options_normalizes_and_forces_default_permissions():
    inst = governor(allow_other_enabled=True)
    out = inst.check_options(["ro", "allow_other", "ro", "  nodev "])
    assert isinstance(out, tuple)
    assert out == ("allow_other", "default_permissions", "nodev", "ro")


def test_check_options_rejects_allow_other_with_allow_root():
    inst = governor(allow_other_enabled=True)
    with pytest.raises(fm.MountError) as excinfo:
        inst.check_options(["allow_other", "allow_root"])
    assert excinfo.value.code == "FUSE_OPTION_CONFLICT"


def test_check_options_rejects_unknown_option():
    inst = governor()
    with pytest.raises(fm.MountError) as excinfo:
        inst.check_options(["ro", "magic_option"])
    assert excinfo.value.code == "FUSE_OPTION_UNKNOWN"


def test_mount_stores_record_and_reports_state():
    inst = governor()
    mount_id = inst.mount(spec())
    assert mount_id == "m-1"
    assert inst.state(mount_id) == "mounted"
    rows = inst.mounts_for("alice")
    assert len(rows) == 1
    assert rows[0]["mount_id"] == mount_id
    assert rows[0]["mountpoint"] == "/mnt/share"
    assert inst.mounts_for("bob") == ()


def test_mount_with_allow_other_requires_system_switch():
    inst = governor(allow_other_enabled=False)
    with pytest.raises(fm.MountError) as excinfo:
        inst.mount(spec(options=("allow_other",)))
    assert excinfo.value.code == "FUSE_ALLOW_OTHER_DISABLED"


def test_mount_rejects_mountpoint_already_in_use():
    inst = governor()
    inst.mount(spec())
    with pytest.raises(fm.MountError) as excinfo:
        inst.mount(spec(user="bob", daemon="d-2"))
    assert excinfo.value.code == "FUSE_MOUNTPOINT_BUSY"


def test_mount_rejects_incomplete_spec():
    inst = governor()
    broken = spec()
    del broken["daemon"]
    with pytest.raises(fm.MountError) as excinfo:
        inst.mount(broken)
    assert excinfo.value.code == "FUSE_SPEC_INVALID"
    with pytest.raises(fm.MountError) as excinfo:
        inst.mount(spec(mountpoint="   "))
    assert excinfo.value.code == "FUSE_SPEC_INVALID"


def test_per_user_mount_limit_is_enforced():
    inst = governor(max_mounts_per_user=2)
    inst.mount(spec(mountpoint="/mnt/a", daemon="d-1"))
    inst.mount(spec(mountpoint="/mnt/b", daemon="d-2"))
    with pytest.raises(fm.MountError) as excinfo:
        inst.mount(spec(mountpoint="/mnt/c", daemon="d-3"))
    assert excinfo.value.code == "FUSE_USER_MOUNT_LIMIT"
    other = inst.mount(spec(user="bob", mountpoint="/mnt/bob", daemon="d-4"))
    assert inst.state(other) == "mounted"


def test_probe_reports_healthy_then_stale_and_rejects_unknown_daemon():
    inst = governor(probe_timeout=5.0)
    inst.mount(spec())
    inst.beat("d-1", 100.0)
    assert inst.probe("d-1", now=103.0) == "healthy"
    assert inst.probe("d-1", now=106.0) == "stale"
    with pytest.raises(fm.MountError) as excinfo:
        inst.probe("d-x", now=103.0)
    assert excinfo.value.code == "FUSE_DAEMON_UNKNOWN"


def test_umount_unknown_mount_is_rejected():
    inst = governor()
    with pytest.raises(fm.MountError) as excinfo:
        inst.umount("m-9")
    assert excinfo.value.code == "FUSE_MOUNT_UNKNOWN"


def test_umount_of_busy_mountpoint_keeps_record():
    inst = governor()
    mount_id = inst.mount(spec())
    inst.mark_busy(mount_id, True)
    with pytest.raises(fm.MountError) as excinfo:
        inst.umount(mount_id)
    assert excinfo.value.code == "FUSE_UMOUNT_BUSY"
    assert inst.state(mount_id) == "mounted"
    assert inst.stats()["busy_rejections"] == 1


def test_lazy_umount_succeeds_on_busy_mountpoint():
    inst = governor()
    mount_id = inst.mount(spec())
    inst.mark_busy(mount_id, True)
    assert inst.umount(mount_id, lazy=True) is True
    assert inst.state(mount_id) == "unmounted"
    assert inst.mounts_for("alice") == ()


def test_sweep_orphans_only_reclaims_stale_mounts():
    inst = governor(probe_timeout=5.0)
    stale = inst.mount(spec(mountpoint="/mnt/old", daemon="d-1"))
    fresh = inst.mount(spec(mountpoint="/mnt/new", daemon="d-2"))
    inst.beat("d-1", 100.0)
    inst.beat("d-2", 200.0)
    reclaimed = inst.sweep_orphans(now=210.0)
    assert reclaimed == (stale,)
    assert inst.state(stale) == "unmounted"
    assert inst.state(fresh) == "mounted"
    assert inst.stats()["sweeps"] == 1


def test_snapshot_restore_roundtrip():
    inst = governor()
    mount_id = inst.mount(spec())
    inst.beat("d-1", 50.0)
    state = inst.snapshot()
    clone = governor()
    clone.restore(state)
    assert clone.state(mount_id) == "mounted"
    assert [row["mount_id"] for row in clone.mounts_for("alice")] == [mount_id]
    assert clone.probe("d-1", now=52.0) == "healthy"
    state["mounts"].clear()
    assert clone.state(mount_id) == "mounted"


def test_restore_rejects_malformed_state():
    inst = governor()
    mount_id = inst.mount(spec())
    bad_states = [
        None,
        {},
        {"mounts": [], "daemons": {}, "stats": {}},
        {"mounts": {}, "daemons": [], "stats": {}},
        {"mounts": {}, "daemons": {},
         "stats": {"mounts": 0, "umounts": 0, "sweeps": 0}},
    ]
    for bad in bad_states:
        with pytest.raises(fm.MountError) as excinfo:
            inst.restore(bad)
        assert excinfo.value.code == "FUSE_SNAPSHOT_INVALID"
    assert inst.state(mount_id) == "mounted"
