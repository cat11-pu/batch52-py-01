import pytest

import vlan_tag_guard as vg

M1 = "00:aa:bb:cc:dd:01"


def guard():
    return vg.VlanTagGuard()


def trunk(g, port=1, pvid=10, allowed=(10, 20, 30)):
    return g.configure_port(port, mode="trunk", pvid=pvid, allowed=allowed)


def access(g, port=1, pvid=10, allowed=(10,)):
    return g.configure_port(port, mode="access", pvid=pvid, allowed=allowed)


def test_configure_port_reports_policy():
    g = guard()
    policy = g.configure_port(1, mode="access", pvid=10, allowed=(20, 10, 20))
    assert policy.port == 1
    assert policy.mode == "access"
    assert policy.pvid == 10
    assert policy.allowed == (10, 20)
    assert g.port_config(1).allowed == (10, 20)


def test_configure_port_rejects_invalid_mode_and_vlan():
    g = guard()
    with pytest.raises(vg.VlanTagError) as bad_mode:
        g.configure_port(1, mode="hybrid", pvid=10, allowed=(10,))
    assert bad_mode.value.code == "VLAN_INVALID_CONFIG"
    with pytest.raises(vg.VlanTagError) as bad_pvid:
        g.configure_port(2, mode="trunk", pvid=0, allowed=(10,))
    assert bad_pvid.value.code == "VLAN_INVALID_CONFIG"
    with pytest.raises(vg.VlanTagError) as bad_allowed:
        g.configure_port(3, mode="trunk", pvid=10, allowed=(10, 5000))
    assert bad_allowed.value.code == "VLAN_INVALID_CONFIG"


def test_access_port_rejects_tagged_frame_and_counts_drop():
    g = guard()
    access(g)
    verdict = g.admit_frame(1, (10,))
    assert verdict.action == "drop"
    assert verdict.reason == "VLAN_TAG_UNEXPECTED"
    assert g.stats()["dropped"] == 1
    assert g.stats()["admitted"] == 0


def test_access_port_admits_untagged_into_pvid():
    g = guard()
    access(g)
    verdict = g.admit_frame(1, ())
    assert verdict.action == "forward"
    assert verdict.reason == "OK"
    assert verdict.effective_vlan == 10
    assert verdict.stripped == ()
    assert g.stats()["admitted"] == 1


def test_trunk_admits_single_tag_in_allowed_list():
    g = guard()
    trunk(g)
    verdict = g.admit_frame(1, (20,))
    assert verdict.action == "forward"
    assert verdict.effective_vlan == 20
    assert verdict.stripped == ()


def test_trunk_rejects_single_tag_outside_allowed_list():
    g = guard()
    trunk(g)
    verdict = g.admit_frame(1, (40,))
    assert verdict.action == "drop"
    assert verdict.reason == "VLAN_NOT_ALLOWED"


def test_access_port_rejects_double_tagged_frame():
    g = guard()
    access(g)
    verdict = g.admit_frame(1, (10, 20))
    assert verdict.action == "drop"
    assert verdict.reason == "VLAN_TAG_UNEXPECTED"


def test_trunk_admits_double_tag_with_native_outer():
    g = guard()
    trunk(g, pvid=10, allowed=(10, 20))
    verdict = g.admit_frame(1, (10, 20))
    assert verdict.action == "forward"
    assert verdict.effective_vlan == 20
    assert verdict.stripped == (10,)


def test_trunk_rejects_double_tag_with_non_native_outer():
    g = guard()
    trunk(g, pvid=10, allowed=(20, 30))
    verdict = g.admit_frame(1, (30, 20))
    assert verdict.action == "drop"
    assert verdict.reason == "VLAN_NATIVE_MISMATCH"


def test_trunk_untagged_frame_follows_current_pvid():
    g = guard()
    trunk(g, pvid=10, allowed=(10, 20))
    assert g.set_pvid(1, 20) == 0
    verdict = g.admit_frame(1, ())
    assert verdict.action == "forward"
    assert verdict.effective_vlan == 20
    assert g.stats()["pvid_changes"] == 1


def test_learn_mac_keeps_single_entry_per_mac():
    g = guard()
    trunk(g)
    g.learn_mac(1, M1, 20, now=100)
    g.learn_mac(1, M1, 20, now=200)
    assert g.learned_macs(1) == [(M1, 20)]
    assert g.stats()["learned"] == 2


def test_learn_mac_on_unknown_port_is_rejected():
    g = guard()
    with pytest.raises(vg.VlanTagError) as exc:
        g.learn_mac(9, M1, 20)
    assert exc.value.code == "VLAN_PORT_UNKNOWN"


def test_egress_tags_strip_for_access_port():
    g = guard()
    access(g)
    assert g.egress_tags(1, 10) == ()


def test_egress_tags_tag_only_non_pvid_on_trunk():
    g = guard()
    trunk(g, pvid=10, allowed=(10, 20))
    assert g.egress_tags(1, 20) == (20,)
    assert g.egress_tags(1, 10) == ()


def test_snapshot_restore_roundtrip_and_malformed_state():
    g = guard()
    trunk(g, pvid=10, allowed=(10, 20))
    access(g, port=2, pvid=30, allowed=(30,))
    g.admit_frame(1, (20,))
    g.learn_mac(1, M1, 20)
    g.open_session(1, "sess-1", 20)
    state = g.snapshot()

    clone = guard()
    clone.restore(state)
    assert clone.port_config(2).pvid == 30
    assert clone.learned_macs(1) == [(M1, 20)]
    assert clone.sessions_for(1) == ["sess-1"]
    assert clone.stats()["admitted"] == 1
    assert clone.stats()["sessions"] == 1

    state["ports"].clear()
    assert g.port_config(1).mode == "trunk"

    with pytest.raises(vg.VlanTagError) as malformed:
        clone.restore({"ports": 5})
    assert malformed.value.code == "VLAN_SNAPSHOT_INVALID"
    assert clone.port_config(1).mode == "trunk"
