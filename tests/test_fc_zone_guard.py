import pytest

import fc_zone_guard as fc

I1 = "10:00:00:00:c9:12:34:01"
I2 = "10:00:00:00:c9:12:34:02"
T1 = "50:00:14:40:12:34:56:01"
T2 = "50:00:14:40:12:34:56:02"
T3 = "50:00:14:40:12:34:56:03"


def guard(**kwargs):
    return fc.FcZoneGuard(**kwargs)


def test_register_port_normalizes_wwn():
    g = guard()
    info = g.register_port("10:00:00:00:C9:12:34:01", "initiator")
    assert info == fc.PortInfo(wwn=I1, role="initiator")
    assert g.port_info("10:00:00:00:C9:12:34:01") == fc.PortInfo(wwn=I1, role="initiator")
    assert g.port_info("AA:BB:CC:DD:EE:FF:00:99") is None


def test_register_port_rejects_bad_wwn_and_role():
    g = guard()
    bad_wwns = ["", "10:00:00:00:c9:12:34", "10:00:00:00:c9:12:34:zz",
                "1000000c9123401", "10-00-00-00-c9-12-34-01"]
    for wwn in bad_wwns:
        with pytest.raises(fc.FcError) as exc:
            g.register_port(wwn, "initiator")
        assert exc.value.code == "FC_INVALID_WWN"
    for role in ("host", "", "both "):
        with pytest.raises(fc.FcError) as exc:
            g.register_port(I1, role)
        assert exc.value.code == "FC_INVALID_REQUEST"
    assert g.port_info(I1) is None


def test_add_zone_sorts_and_dedups_members():
    g = guard()
    zone = g.add_zone("z1", [T2, T1, T2])
    assert zone == fc.Zone(name="z1", members=(T1, T2))
    assert g.zone("z1").members == (T1, T2)
    assert g.zone_names() == ("z1",)
    g.add_zone("z2")
    assert g.zone_names() == ("z1", "z2")


def test_add_zone_rejects_duplicate_name():
    g = guard()
    g.add_zone("z1")
    with pytest.raises(fc.FcError) as exc:
        g.add_zone("z1")
    assert exc.value.code == "FC_ZONE_EXISTS"
    assert g.zone_names() == ("z1",)


def test_zone_member_capacity_is_enforced():
    g = guard(max_members_per_zone=2)
    g.add_zone("z1", [T1, T2])
    with pytest.raises(fc.FcError) as exc:
        g.add_member("z1", T3)
    assert exc.value.code == "FC_ZONE_FULL"
    assert g.zone("z1").members == (T1, T2)
    assert g.add_member("z1", T1) == 2


def test_remove_member_and_zone_are_idempotent():
    g = guard()
    g.add_zone("z1", [T1, T2])
    assert g.remove_member("z1", T1) is True
    assert g.remove_member("z1", T1) is False
    assert g.zone("z1").members == (T2,)
    assert g.remove_zone("z1") is True
    assert g.zone_names() == ()
    with pytest.raises(fc.FcError) as exc:
        g.remove_zone("z1")
    assert exc.value.code == "FC_ZONE_NOT_FOUND"


def test_create_zone_set_requires_known_zones():
    g = guard()
    g.add_zone("z1")
    with pytest.raises(fc.FcError) as exc:
        g.create_zone_set("prod", ["z1", "missing"])
    assert exc.value.code == "FC_ZONE_SET_INVALID"
    with pytest.raises(fc.FcError) as exc:
        g.create_zone_set("prod", [])
    assert exc.value.code == "FC_ZONE_SET_INVALID"
    zone_set = g.create_zone_set("prod", ["z1", "z1"])
    assert zone_set == fc.ZoneSet(name="prod", zones=("z1",))


def test_activate_zone_set_is_idempotent():
    g = guard()
    g.add_zone("z1", [I1, T1])
    g.create_zone_set("prod", ["z1"])
    assert g.activate_zone_set("prod") == "prod"
    assert g.active_zone_set() == "prod"
    assert g.stats()["activations"] == 1
    assert g.activate_zone_set("prod") == "prod"
    assert g.stats()["activations"] == 1
    with pytest.raises(fc.FcError) as exc:
        g.activate_zone_set("nope")
    assert exc.value.code == "FC_ZONE_SET_INVALID"


def test_visible_targets_restricted_to_active_zones():
    g = guard()
    g.register_port(I1, "initiator")
    g.register_port(T1, "target")
    g.register_port(T2, "target")
    g.add_zone("z1", [I1, T1])
    g.add_zone("z2", [T2])
    g.create_zone_set("prod", ["z1", "z2"])
    g.activate_zone_set("prod")
    assert g.visible_targets(I1) == (T1,)
    assert g.visible_targets(T1) == ()
    assert g.visible_targets("10:00:00:00:c9:12:34:99") == ()
    assert g.visible_targets(I1) == (T1,)


def test_rollback_returns_to_previous_zone_set():
    g = guard()
    g.add_zone("z1", [I1, T1])
    g.add_zone("z2", [I2, T2])
    g.create_zone_set("prod", ["z1"])
    g.create_zone_set("dr", ["z2"])
    g.activate_zone_set("prod")
    g.activate_zone_set("dr")
    assert g.active_zone_set() == "dr"
    assert g.rollback() == "prod"
    assert g.active_zone_set() == "prod"
    assert g.stats()["rollbacks"] == 1
    assert g.rollback() is None
    assert g.active_zone_set() == "prod"


def test_lun_mask_narrows_visibility_and_validates():
    g = guard()
    g.register_port(I1, "initiator")
    g.register_port(T1, "target")
    g.add_zone("z1", [I1, T1])
    g.create_zone_set("prod", ["z1"])
    g.activate_zone_set("prod")
    assert g.set_lun_mask(I1, T1, [5, 0, 1, 5]) == (0, 1, 5)
    assert g.lun_mask_for(I1, T1) == (0, 1, 5)
    assert g.visible_targets(I1) == (T1,)
    assert g.set_lun_mask(I1, T1, []) == ()
    assert g.visible_targets(I1) == ()
    for bad in ([256], [-1], ["0"]):
        with pytest.raises(fc.FcError) as exc:
            g.set_lun_mask(I1, T1, bad)
        assert exc.value.code == "FC_LUN_MASK_INVALID"


def test_default_zone_allow_exposes_unzoned_targets():
    g = guard()
    g.register_port(I1, "initiator")
    g.register_port(I2, "initiator")
    g.register_port(T1, "target")
    g.register_port(T3, "target")
    g.add_zone("z1", [I1, T1])
    g.create_zone_set("prod", ["z1"])
    g.activate_zone_set("prod")
    g.set_default_zone("allow")
    assert g.visible_targets(I2) == (T3,)
    assert g.visible_targets(I1) == (T1,)


def test_reboot_keeps_active_zone_set():
    g = guard()
    g.register_port(I1, "initiator")
    g.register_port(T1, "target")
    g.add_zone("z1", [I1, T1])
    g.create_zone_set("prod", ["z1"])
    g.activate_zone_set("prod")
    g.reboot()
    assert g.stats()["reboots"] == 1
    assert g.active_zone_set() == "prod"
    assert g.zone_names() == ("z1",)
    assert g.visible_targets(I1) == (T1,)


def test_snapshot_detached_and_restore_roundtrips():
    g = guard()
    g.register_port(I1, "initiator")
    g.register_port(T1, "target")
    g.add_zone("z1", [I1, T1])
    g.create_zone_set("prod", ["z1"])
    g.activate_zone_set("prod")
    g.set_lun_mask(I1, T1, [0, 1])
    state = g.snapshot()
    assert set(state) == {"version", "ports", "zones", "zone_sets", "active",
                          "history", "lun_masks", "default_zone", "stats"}
    assert state["version"] == 1
    state["zones"].clear()
    state["zone_sets"].clear()
    state["lun_masks"].clear()
    state["stats"]["activations"] = 99
    assert g.active_zone_set() == "prod"
    assert g.visible_targets(I1) == (T1,)
    assert g.stats()["activations"] == 1
    clone = guard()
    clone.restore(g.snapshot())
    assert clone.active_zone_set() == "prod"
    assert clone.visible_targets(I1) == (T1,)
    assert clone.lun_mask_for(I1, T1) == (0, 1)
    assert clone.stats() == g.stats()


def test_restore_rejects_malformed_state():
    g = guard()
    g.add_zone("z1", [I1, T1])
    g.create_zone_set("prod", ["z1"])
    g.activate_zone_set("prod")
    good = g.snapshot()
    bad_states = [
        None,
        {},
        dict(good, version=2),
        dict(good, zones=[]),
        dict(good, active=7),
        dict(good, stats={"activations": 1}),
    ]
    for bad in bad_states:
        with pytest.raises(fc.FcError) as exc:
            g.restore(bad)
        assert exc.value.code == "FC_SNAPSHOT_INVALID"
    assert g.active_zone_set() == "prod"
    assert g.zone_names() == ("z1",)
