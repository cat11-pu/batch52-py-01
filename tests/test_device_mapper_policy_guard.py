import pytest

import device_mapper_policy_guard as dm


def two_rows():
    return [
        {"start": 0, "length": 2048, "target": "linear", "params": "/dev/sdb1 0"},
        {"start": 2048, "length": 2048, "target": "striped",
         "params": "2 8 /dev/sdc1 /dev/sdd1"},
    ]


def guard(**kwargs):
    kwargs.setdefault("max_devices_per_tenant", 4)
    return dm.DeviceMapperPolicyGuard(**kwargs)


def registered(**kwargs):
    inst = guard(**kwargs)
    inst.register_device("d0", "t1", 8192)
    return inst


def test_validate_rows_accepts_contiguous_aligned_table():
    inst = guard()
    out = inst.validate_rows(two_rows())
    assert isinstance(out, tuple)
    assert len(out) == 2
    assert [row["start"] for row in out] == [0, 2048]
    assert [row["length"] for row in out] == [2048, 2048]
    assert [row["target"] for row in out] == ["linear", "striped"]


def test_validate_rows_rejects_gap_between_rows():
    inst = guard()
    broken = two_rows()
    broken[1]["start"] = 4096
    with pytest.raises(dm.TableError) as excinfo:
        inst.validate_rows(broken)
    assert excinfo.value.code == "DM_ROW_INVALID"


def test_validate_rows_rejects_unaligned_length():
    inst = guard()
    broken = two_rows()
    broken[1]["length"] = 2044
    with pytest.raises(dm.TableError) as excinfo:
        inst.validate_rows(broken)
    assert excinfo.value.code == "DM_ROW_INVALID"


def test_validate_rows_rejects_missing_field_and_bad_start():
    inst = guard()
    missing = two_rows()
    del missing[0]["params"]
    with pytest.raises(dm.TableError) as excinfo:
        inst.validate_rows(missing)
    assert excinfo.value.code == "DM_ROW_INVALID"
    wrong_start = two_rows()
    wrong_start[0]["start"] = -8
    with pytest.raises(dm.TableError) as excinfo:
        inst.validate_rows(wrong_start)
    assert excinfo.value.code == "DM_ROW_INVALID"


def test_validate_rows_rejects_target_outside_whitelist():
    inst = guard()
    broken = two_rows()
    broken[1]["target"] = "mirror"
    with pytest.raises(dm.TableError) as excinfo:
        inst.validate_rows(broken)
    assert excinfo.value.code == "DM_TARGET_NOT_ALLOWED"


def test_allowed_targets_reports_configured_whitelist():
    inst = guard()
    assert inst.allowed_targets() == dm.DEFAULT_TARGETS
    narrow = guard(allowed_targets=("linear",))
    assert narrow.allowed_targets() == ("linear",)


def test_load_table_requires_registered_device():
    inst = guard()
    with pytest.raises(dm.TableError) as excinfo:
        inst.load_table("d0", two_rows())
    assert excinfo.value.code == "DM_DEVICE_UNKNOWN"


def test_load_table_only_fills_the_inactive_table():
    inst = registered()
    total = inst.load_table("d0", two_rows())
    assert total == 4096
    assert [row["target"] for row in inst.pending_table("d0")] == ["linear", "striped"]
    assert inst.active_table("d0") == ()
    assert inst.state("d0") == "empty"


def test_resume_activates_pending_table():
    inst = registered()
    inst.load_table("d0", two_rows())
    total = inst.resume("d0")
    assert total == 4096
    assert [row["target"] for row in inst.active_table("d0")] == ["linear", "striped"]
    assert inst.pending_table("d0") == ()
    assert inst.state("d0") == "active"


def test_suspend_requires_an_active_table():
    inst = registered()
    with pytest.raises(dm.TableError) as excinfo:
        inst.suspend("d0")
    assert excinfo.value.code == "DM_NO_ACTIVE_TABLE"


def test_active_table_rejects_unknown_device():
    inst = guard()
    with pytest.raises(dm.TableError) as excinfo:
        inst.active_table("d9")
    assert excinfo.value.code == "DM_DEVICE_UNKNOWN"


def test_resume_without_pending_only_clears_suspension():
    inst = registered()
    inst.load_table("d0", two_rows())
    inst.resume("d0")
    inst.suspend("d0")
    assert inst.state("d0") == "suspended"
    inst.resume("d0")
    assert inst.state("d0") == "active"
    assert len(inst.active_table("d0")) == 2


def test_per_tenant_device_cap_and_duplicate_names():
    inst = guard(max_devices_per_tenant=2)
    inst.register_device("d0", "t1", 8192)
    inst.register_device("d1", "t1", 8192)
    with pytest.raises(dm.TableError) as excinfo:
        inst.register_device("d2", "t1", 8192)
    assert excinfo.value.code == "DM_DEVICE_LIMIT"
    with pytest.raises(dm.TableError) as excinfo:
        inst.register_device("d0", "t1", 8192)
    assert excinfo.value.code == "DM_DEVICE_EXISTS"
    inst.register_device("d3", "t2", 8192)
    assert inst.devices_for("t1") == ("d0", "d1")


def test_snapshot_restore_roundtrip():
    inst = registered()
    inst.load_table("d0", two_rows())
    inst.resume("d0")
    state = inst.snapshot()
    assert set(state) == {"devices", "stats"}
    clone = guard()
    clone.restore(state)
    assert clone.active_table("d0") == inst.active_table("d0")
    assert clone.capacity("d0") == 8192
    assert clone.state("d0") == "active"
    state["devices"].clear()
    assert clone.active_table("d0") != ()


def test_restore_rejects_malformed_state():
    inst = registered()
    bad_states = [
        None,
        {},
        {"devices": [], "stats": {}},
        {"devices": {"d0": "nope"}, "stats": {"loads": 0, "suspends": 0,
                                               "resumes": 0, "refusals": 0}},
        {"devices": {}, "stats": {"loads": 0}},
    ]
    for bad in bad_states:
        with pytest.raises(dm.TableError) as excinfo:
            inst.restore(bad)
        assert excinfo.value.code == "DM_SNAPSHOT_INVALID"
    assert inst.state("d0") == "empty"
