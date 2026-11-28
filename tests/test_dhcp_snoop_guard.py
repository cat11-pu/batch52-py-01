import threading

import pytest

import dhcp_snoop_guard as dg

M1 = "00:11:22:33:44:01"
M2 = "00:11:22:33:44:02"
M3 = "00:11:22:33:44:03"


def guard(**kwargs):
    return dg.DhcpSnoopGuard(**kwargs)


def test_trusted_port_membership_is_configurable():
    g = guard(trusted_ports=[24, 25])
    assert g.is_trusted(24) is True
    assert g.is_trusted(1) is False
    g.set_trusted(1, True)
    assert g.is_trusted(1) is True
    g.set_trusted(24, False)
    assert g.is_trusted(24) is False
    assert g.stats()["trusted_ports"] == 2


def test_offer_on_untrusted_port_is_dropped():
    g = guard(trusted_ports=[24])
    verdict = g.process(port=1, vlan=10, mac=M1, msg_type="OFFER",
                        ip="10.0.0.5", lease=600, now=100)
    assert verdict.action == "drop"
    assert verdict.reason == "DHCP_UNTRUSTED_SERVER"
    assert verdict.binding is None
    assert g.stats()["dropped"] == 1
    assert g.lookup(M1, 10) is None


def test_ack_on_untrusted_port_is_dropped_without_learning():
    g = guard(trusted_ports=[24])
    verdict = g.process(port=2, vlan=10, mac=M1, msg_type="ACK",
                        ip="10.0.0.5", lease=600, now=100)
    assert verdict.action == "drop"
    assert verdict.reason == "DHCP_UNTRUSTED_SERVER"
    assert g.bindings() == []
    assert g.stats()["learned"] == 0


def test_client_discover_is_forwarded_with_relay_option():
    g = guard(trusted_ports=[24], circuit_id="sw9/gi0/3")
    verdict = g.process(port=3, vlan=10, mac=M1, msg_type="DISCOVER", now=500)
    assert verdict.action == "forward"
    assert verdict.reason == "OK"
    assert verdict.option82 == {"circuit_id": "sw9/gi0/3"}


def test_ack_on_trusted_port_learns_binding_fields():
    g = guard(trusted_ports=[24], lease_ttl=3600)
    verdict = g.process(port=24, vlan=10, mac=M1, msg_type="ACK",
                        ip="10.0.0.7", lease=600, now=1000)
    binding = verdict.binding
    assert binding.mac == M1
    assert binding.vlan == 10
    assert binding.ip == "10.0.0.7"
    assert binding.port == 24
    assert binding.lease == 600
    assert binding.learned_at == 1000
    assert binding.expires_at == 1600
    assert binding.source == "dynamic"
    assert g.stats()["learned"] == 1


def test_lookup_is_scoped_by_mac_and_vlan():
    g = guard(trusted_ports=[24])
    g.process(port=24, vlan=10, mac=M1, msg_type="ACK",
              ip="10.0.0.7", lease=600, now=1000)
    assert g.lookup(M1, 10).ip == "10.0.0.7"
    assert g.lookup(M1, 20) is None
    assert g.lookup(M2, 10) is None


def test_static_binding_is_never_expiring_and_wins():
    g = guard(trusted_ports=[24])
    static = g.add_static(port=5, vlan=10, mac=M2, ip="10.0.0.9")
    assert static.source == "static"
    assert static.expires_at == 0
    assert g.check_ip(M2, 10, "10.0.0.9") is True
    assert g.check_ip(M2, 10, "10.0.0.10") is False
    assert g.lookup(M2, 10).source == "static"


def test_dynamic_capacity_evicts_oldest_learned():
    g = guard(trusted_ports=[24], max_bindings=2)
    for index in range(3):
        g.process(port=24, vlan=10, mac=f"00:00:00:00:00:0{index}",
                  msg_type="ACK", ip=f"10.0.0.{index}", lease=600,
                  now=100 + index)
    assert [row.mac for row in g.bindings()] == [
        "00:00:00:00:00:01", "00:00:00:00:00:02"]
    assert g.lookup("00:00:00:00:00:00", 10) is None
    assert g.stats()["evicted"] == 1


def test_expire_removes_only_matured_dynamic_bindings():
    g = guard(trusted_ports=[24])
    g.process(port=24, vlan=10, mac=M1, msg_type="ACK",
              ip="10.0.0.7", lease=600, now=1000)
    g.add_static(port=5, vlan=10, mac=M3, ip="10.0.0.9")
    assert g.expire(1599) == 0
    assert g.expire(1600) == 1
    assert g.lookup(M1, 10) is None
    assert g.lookup(M3, 10) is not None
    assert g.stats()["expired"] == 1


def test_release_is_idempotent_and_counted_once():
    g = guard(trusted_ports=[24])
    g.process(port=24, vlan=10, mac=M1, msg_type="ACK",
              ip="10.0.0.7", lease=600, now=1000)
    assert g.release(M1, 10) is True
    assert g.release(M1, 10) is False
    assert g.lookup(M1, 10) is None
    assert g.stats()["released"] == 1


def test_rewrite_option82_returns_fresh_mapping():
    g = guard(circuit_id="sw1/1")
    incoming = {}
    options = g.rewrite_option82(incoming)
    assert options == {"circuit_id": "sw1/1"}
    assert incoming == {}


def test_request_with_mismatched_ip_is_dropped():
    g = guard(trusted_ports=[24])
    g.process(port=24, vlan=10, mac=M1, msg_type="ACK",
              ip="10.0.0.7", lease=600, now=1000)
    verdict = g.process(port=3, vlan=10, mac=M1, msg_type="REQUEST",
                        ip="10.0.0.99", now=1100)
    assert verdict.action == "drop"
    assert verdict.reason == "DHCP_BINDING_MISMATCH"
    assert g.stats()["dropped"] == 1


def test_invalid_frame_and_unknown_message_are_rejected():
    g = guard()
    with pytest.raises(dg.DhcpSnoopError) as bad_vlan:
        g.process(port=1, vlan=0, mac=M1, msg_type="DISCOVER")
    assert bad_vlan.value.code == "DHCP_INVALID_FRAME"
    with pytest.raises(dg.DhcpSnoopError) as bad_type:
        g.process(port=1, vlan=10, mac=M1, msg_type="BOGUS")
    assert bad_type.value.code == "DHCP_UNKNOWN_MSG_TYPE"


def test_concurrent_ack_learning_stays_within_capacity():
    g = guard(trusted_ports=[24], max_bindings=8)
    barrier = threading.Barrier(4)
    errors = []

    def worker(base):
        try:
            barrier.wait(timeout=5)
            for slot in range(10):
                g.process(port=24, vlan=10,
                          mac=f"02:00:00:00:{base:02x}:{slot:02x}",
                          msg_type="ACK", ip=f"10.1.{base}.{slot}",
                          lease=600, now=1000 + slot)
        except Exception as exc:  # pragma: no cover - reported via errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(base,))
               for base in range(1, 5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(g.bindings()) == 8
    assert g.stats()["learned"] == 40
    assert sorted(row.mac for row in g.bindings()) == [
        row.mac for row in g.bindings()]


def test_snapshot_restore_roundtrip_and_malformed_state():
    g = guard(trusted_ports=[24], circuit_id="sw3/2")
    g.process(port=24, vlan=10, mac=M1, msg_type="ACK",
              ip="10.0.0.7", lease=600, now=1000)
    g.add_static(port=5, vlan=10, mac=M2, ip="10.0.0.9")
    state = g.snapshot()

    clone = guard()
    clone.restore(state)
    assert clone.is_trusted(24) is True
    assert [row.mac for row in clone.bindings()] == [
        row.mac for row in g.bindings()]
    assert clone.lookup(M1, 10).ip == "10.0.0.7"
    assert clone.stats()["learned"] == 1

    state["bindings"].clear()
    assert len(g.bindings()) == 2

    with pytest.raises(dg.DhcpSnoopError) as malformed:
        clone.restore({"bindings": "not-a-list"})
    assert malformed.value.code == "DHCP_SNAPSHOT_INVALID"
    assert len(clone.bindings()) == 2
