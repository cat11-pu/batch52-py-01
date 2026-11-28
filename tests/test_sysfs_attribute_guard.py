import copy
import threading

import pytest

import sysfs_attribute_guard as sg

DEV = "sda"
SEC = 10 ** 9


def guard(**kwargs):
    return sg.SysfsAttributeGuard(**kwargs)


def spec(path, kind="str", minimum=None, maximum=None, choices=(), write_once=False):
    return sg.AttributeSpec(path=path, kind=kind, minimum=minimum, maximum=maximum,
                            choices=tuple(choices), write_once=write_once)


def define_block(instance):
    return instance.define_class("block", [
        spec("queue_depth", "int", minimum=1, maximum=1024),
        spec("serial", "str"),
        spec("state", "enum", choices=("running", "offline")),
    ])


def prepared(**kwargs):
    instance = guard(**kwargs)
    define_block(instance)
    instance.attach_device(DEV, device_class="block", values={"queue_depth": "32"})
    return instance


def test_define_class_stores_sorted_specs_and_rejects_bad_schema():
    g = guard()
    specs = g.define_class("block", [spec("queue_depth", "int", minimum=1, maximum=1024),
                                     spec("serial", "str")])
    assert specs == (sg.AttributeSpec("queue_depth", "int", 1, 1024, (), False),
                     sg.AttributeSpec("serial", "str", None, None, (), False))
    assert g.class_specs("block") == specs

    with pytest.raises(sg.SysfsError) as duplicate:
        g.define_class("other", [spec("a"), spec("a")])
    assert duplicate.value.code == "SYSFS_SCHEMA_INVALID"

    for bad_specs in ([spec("x", "float")],
                      [spec("x", "int", minimum=10, maximum=5)],
                      [spec("x", "int", maximum=5)],
                      [spec("x", "enum")],
                      []):
        with pytest.raises(sg.SysfsError) as refused:
            g.define_class("other", bad_specs)
        assert refused.value.code == "SYSFS_SCHEMA_INVALID"

    with pytest.raises(sg.SysfsError) as unknown:
        g.class_specs("net")
    assert unknown.value.code == "SYSFS_UNKNOWN_CLASS"
    assert g.stats() == {"classes": 1, "devices": 0, "writes": 0, "refused": 0,
                         "reverts": 0, "restores": 0}


def test_attach_device_seeds_defaults_and_lists_sorted():
    g = guard()
    define_block(g)
    record = g.attach_device("sdb", device_class="block",
                             values={"queue_depth": 128, "state": "offline"})
    assert record == sg.DeviceRecord(
        "sdb", "block",
        (("queue_depth", "128"), ("serial", ""), ("state", "offline")),
        (("queue_depth", 0), ("serial", 0), ("state", 0)))
    g.attach_device(DEV, device_class="block")
    assert [item.device_id for item in g.devices()] == [DEV, "sdb"]
    assert g.device(DEV).values == (("queue_depth", "1"), ("serial", ""),
                                    ("state", "running"))
    assert g.stats() == {"classes": 1, "devices": 2, "writes": 0, "refused": 0,
                         "reverts": 0, "restores": 0}


def test_attach_device_refuses_unknown_class_duplicate_bad_value_and_overflow():
    g = guard(max_devices=2)
    define_block(g)
    with pytest.raises(sg.SysfsError) as unknown_class:
        g.attach_device("sdz", device_class="net")
    assert unknown_class.value.code == "SYSFS_UNKNOWN_CLASS"

    g.attach_device(DEV, device_class="block")
    with pytest.raises(sg.SysfsError) as duplicate:
        g.attach_device(DEV, device_class="block")
    assert duplicate.value.code == "SYSFS_DEVICE_EXISTS"

    with pytest.raises(sg.SysfsError) as bad_value:
        g.attach_device("sdx", device_class="block", values={"queue_depth": 4096})
    assert bad_value.value.code == "SYSFS_VALUE_OUT_OF_RANGE"

    g.attach_device("sdb", device_class="block")
    with pytest.raises(sg.SysfsError) as full:
        g.attach_device("sdc", device_class="block")
    assert full.value.code == "SYSFS_CAPACITY_EXCEEDED"
    assert [item.device_id for item in g.devices()] == [DEV, "sdb"]


def test_temp_write_updates_value_and_records_lease():
    g = prepared()
    out = g.write_attribute(DEV, "queue_depth", 64, mode="temp", now_ns=SEC)
    assert out == sg.WriteResult(DEV, "queue_depth", "32", "64", "temp",
                                 SEC + 300 * SEC)
    assert g.read_attribute(DEV, "queue_depth") == "64"
    assert g.device(DEV).write_counts == (("queue_depth", 1), ("serial", 0), ("state", 0))
    assert g.stats() == {"classes": 1, "devices": 1, "writes": 1, "refused": 0,
                         "reverts": 0, "restores": 0}


def test_int_attribute_rejects_values_outside_declared_domain():
    g = prepared()
    for bad in ("0", "1025", "abc", "", "1.5", -3):
        with pytest.raises(sg.SysfsError) as refused:
            g.write_attribute(DEV, "queue_depth", bad)
        assert refused.value.code == "SYSFS_VALUE_OUT_OF_RANGE"
    assert g.read_attribute(DEV, "queue_depth") == "32"
    assert g.stats()["refused"] == 6
    assert g.stats()["writes"] == 0
    assert g.device(DEV).write_counts == (("queue_depth", 0), ("serial", 0), ("state", 0))


def test_enum_and_string_attributes_validate_their_own_domain():
    g = prepared()
    with pytest.raises(sg.SysfsError) as enum_bad:
        g.write_attribute(DEV, "state", "degraded")
    assert enum_bad.value.code == "SYSFS_VALUE_INVALID"

    out = g.write_attribute(DEV, "state", "offline")
    assert (out.previous, out.written) == ("running", "offline")

    with pytest.raises(sg.SysfsError) as str_spaces:
        g.write_attribute(DEV, "serial", "SN 001")
    assert str_spaces.value.code == "SYSFS_VALUE_INVALID"

    with pytest.raises(sg.SysfsError) as str_long:
        g.write_attribute(DEV, "serial", "S" * 65)
    assert str_long.value.code == "SYSFS_VALUE_INVALID"

    assert g.write_attribute(DEV, "serial", "S" * 64).written == "S" * 64


def test_write_refuses_unknown_targets_and_unknown_mode():
    g = prepared()
    with pytest.raises(sg.SysfsError) as unknown_device:
        g.write_attribute("sdz", "queue_depth", 64)
    assert unknown_device.value.code == "SYSFS_UNKNOWN_DEVICE"

    with pytest.raises(sg.SysfsError) as unknown_attribute:
        g.write_attribute(DEV, "rotational", "0")
    assert unknown_attribute.value.code == "SYSFS_UNKNOWN_ATTRIBUTE"

    with pytest.raises(sg.SysfsError) as bad_mode:
        g.write_attribute(DEV, "queue_depth", 64, mode="sticky")
    assert bad_mode.value.code == "SYSFS_MODE_INVALID"

    with pytest.raises(sg.SysfsError) as unknown_read:
        g.read_attribute(DEV, "rotational")
    assert unknown_read.value.code == "SYSFS_UNKNOWN_ATTRIBUTE"
    assert g.stats()["refused"] == 3


def test_expire_leases_restores_the_original_value_once():
    g = prepared()
    g.write_attribute(DEV, "queue_depth", 64, mode="temp", now_ns=0)
    assert g.expire_leases(300 * SEC - 1) == 0
    assert g.read_attribute(DEV, "queue_depth") == "64"
    assert g.expire_leases(300 * SEC) == 1
    assert g.read_attribute(DEV, "queue_depth") == "32"
    assert g.pending_restores() == ()
    assert g.expire_leases(400 * SEC) == 0
    assert g.stats()["reverts"] == 1


def test_second_temp_write_keeps_the_first_original_as_restore_target():
    g = prepared()
    g.write_attribute(DEV, "queue_depth", 64, mode="temp", now_ns=0)
    out = g.write_attribute(DEV, "queue_depth", 96, mode="temp", now_ns=SEC)
    assert out.previous == "64"
    assert out.lease_deadline_ns == SEC + 300 * SEC

    pending = g.pending_restores()
    assert len(pending) == 1
    assert (pending[0].target_value, pending[0].deadline_ns,
            pending[0].reason) == ("32", SEC + 300 * SEC, "lease")

    g.expire_leases(SEC + 300 * SEC)
    assert g.read_attribute(DEV, "queue_depth") == "32"
    assert g.stats()["reverts"] == 1


def test_persistent_write_is_not_rolled_back_by_lease_expiry():
    g = prepared()
    out = g.write_attribute(DEV, "queue_depth", 200, mode="persistent", now_ns=0)
    assert out.mode == "persistent"
    assert out.lease_deadline_ns is None
    assert g.pending_restores() == ()
    assert g.expire_leases(10 ** 13) == 0
    assert g.read_attribute(DEV, "queue_depth") == "200"
    assert g.stats()["reverts"] == 0


def test_pending_restore_listing_and_targeted_completion():
    g = prepared()
    g.attach_device("sdb", device_class="block", values={"queue_depth": "32"})
    g.write_attribute("sdb", "queue_depth", 64, mode="temp", now_ns=0)
    g.write_attribute(DEV, "queue_depth", 96, mode="temp", now_ns=0)

    pending = g.pending_restores()
    assert [(task.device_id, task.path, task.target_value) for task in pending] == [
        (DEV, "queue_depth", "32"), ("sdb", "queue_depth", "32")]

    result = g.complete_restore("sdb", "queue_depth", now_ns=1)
    assert result == sg.RestoreResult("sdb", "queue_depth", "32", "lease")
    assert g.read_attribute("sdb", "queue_depth") == "32"
    assert [task.device_id for task in g.pending_restores()] == [DEV]
    assert g.stats()["restores"] == 1

    with pytest.raises(sg.SysfsError) as missing:
        g.complete_restore("sdb", "queue_depth", now_ns=1)
    assert missing.value.code == "SYSFS_RESTORE_NOT_FOUND"


def test_detach_device_removes_it_and_frees_the_identifier():
    g = prepared()
    assert g.detach_device(DEV) == ()
    assert g.devices() == ()
    with pytest.raises(sg.SysfsError) as gone:
        g.read_attribute(DEV, "queue_depth")
    assert gone.value.code == "SYSFS_UNKNOWN_DEVICE"

    record = g.attach_device(DEV, device_class="block")
    assert record.values == (("queue_depth", "1"), ("serial", ""), ("state", "running"))
    assert record.write_counts == (("queue_depth", 0), ("serial", 0), ("state", 0))


def test_snapshot_is_detached_and_restore_roundtrips():
    g = prepared()
    g.write_attribute(DEV, "queue_depth", 64, mode="temp", now_ns=0)
    state = g.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "classes", "devices", "pending", "stats"}
    assert set(pristine["devices"][DEV]) == {"device_class", "values", "write_counts"}

    state["devices"][DEV]["values"]["queue_depth"] = "999"
    state["pending"].clear()
    assert g.read_attribute(DEV, "queue_depth") == "64"
    assert len(g.pending_restores()) == 1

    clone = guard()
    clone.restore(pristine)
    assert clone.read_attribute(DEV, "queue_depth") == "64"
    assert clone.device(DEV).write_counts == (("queue_depth", 1), ("serial", 0),
                                              ("state", 0))
    assert [(task.device_id, task.target_value) for task in clone.pending_restores()] == [
        (DEV, "32")]
    assert clone.stats()["writes"] == 1
    assert set(clone.stats()) == {"classes", "devices", "writes", "refused",
                                  "reverts", "restores"}


def test_restore_rejects_malformed_state_without_touching_live_data():
    g = prepared()
    g.write_attribute(DEV, "queue_depth", 64, mode="temp", now_ns=0)
    good = g.snapshot()

    bad_states = [None]
    for key in ("version", "classes", "devices", "pending", "stats"):
        broken = copy.deepcopy(good)
        broken.pop(key)
        bad_states.append(broken)

    broken = copy.deepcopy(good)
    broken["version"] = 9
    bad_states.append(broken)

    broken = copy.deepcopy(good)
    broken["devices"][DEV]["values"].pop("serial")
    bad_states.append(broken)

    broken = copy.deepcopy(good)
    broken["pending"].append({"device_id": DEV})
    bad_states.append(broken)

    broken = copy.deepcopy(good)
    broken["stats"].pop("writes")
    bad_states.append(broken)

    for bad in bad_states:
        with pytest.raises(sg.SysfsError) as refused:
            g.restore(bad)
        assert refused.value.code == "SYSFS_SNAPSHOT_INVALID"

    assert g.read_attribute(DEV, "queue_depth") == "64"
    assert len(g.pending_restores()) == 1
    assert g.stats()["writes"] == 1


def test_concurrent_temp_writes_keep_a_single_restore_target():
    g = prepared()
    values = [str(64 + index) for index in range(12)]
    errors = []
    barrier = threading.Barrier(len(values))

    def worker(value):
        try:
            barrier.wait(timeout=5)
            g.write_attribute(DEV, "queue_depth", value, mode="temp", now_ns=1000)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(value,)) for value in values]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert g.read_attribute(DEV, "queue_depth") in values
    assert g.device(DEV).write_counts == (("queue_depth", 12), ("serial", 0), ("state", 0))
    pending = g.pending_restores()
    assert len(pending) == 1
    assert pending[0].target_value == "32"
    assert pending[0].deadline_ns == 1000 + 300 * SEC
    assert g.stats()["writes"] == 12
