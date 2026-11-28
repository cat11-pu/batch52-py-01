import copy
import threading

import pytest

import l2tp_tunnel_guard as lg

AVPS = {
    "SCCRQ": {"Message Type": "SCCRQ", "Host Name": "lac1",
              "Assigned Tunnel ID": "101"},
    "SCCCN": {"Message Type": "SCCCN"},
    "ICRQ": {"Message Type": "ICRQ", "Assigned Session ID": "201",
             "Call Serial Number": "7"},
    "ICRP": {"Message Type": "ICRP", "Assigned Session ID": "201"},
    "HELLO": {"Message Type": "HELLO"},
    "StopCCN": {"Message Type": "StopCCN", "Result Code": "1"},
}


def guard(**kwargs):
    return lg.L2tpTunnelGuard(**kwargs)


def begun(tunnel_id=1, **kwargs):
    g = guard(**kwargs)
    g.begin_tunnel(tunnel_id=tunnel_id, peer_tunnel_id=100 + tunnel_id,
                   peer_host="198.51.100.7")
    return g


def established(tunnel_id=1, **kwargs):
    g = begun(tunnel_id, **kwargs)
    g.accept_control(tunnel_id=tunnel_id, msg_type="SCCRQ", ns=0, nr=0,
                     avps=AVPS["SCCRQ"])
    g.accept_control(tunnel_id=tunnel_id, msg_type="SCCCN", ns=1, nr=1,
                     avps=AVPS["SCCCN"])
    return g


def test_begin_tunnel_registers_idle_tunnel():
    g = guard()
    info = g.begin_tunnel(tunnel_id=1, peer_tunnel_id=101, peer_host="198.51.100.7")
    assert isinstance(info, lg.TunnelState)
    assert info.tunnel_id == 1
    assert info.peer_tunnel_id == 101
    assert info.state == "idle"
    assert info.expected_ns == 0
    assert info.sessions == ()
    assert g.tunnel_state(1) == "idle"
    assert g.stats()["tunnels_opened"] == 1


def test_begin_tunnel_rejects_duplicate_and_bad_ids():
    g = begun()
    with pytest.raises(lg.L2tpError) as exc:
        g.begin_tunnel(tunnel_id=1, peer_tunnel_id=555, peer_host="198.51.100.9")
    assert exc.value.code == "L2TP_TUNNEL_EXISTS"
    with pytest.raises(lg.L2tpError) as bad:
        g.begin_tunnel(tunnel_id=0, peer_tunnel_id=555, peer_host="198.51.100.9")
    assert bad.value.code == "L2TP_INVALID_ID"
    assert g.stats()["tunnels_opened"] == 1


def test_required_avps_table_matches_control_types():
    g = guard()
    assert g.required_avps("SCCRQ") == ("Message Type", "Host Name",
                                        "Assigned Tunnel ID")
    assert g.required_avps("ICRQ") == ("Message Type", "Assigned Session ID",
                                       "Call Serial Number")
    assert g.required_avps("ICRP") == ("Message Type", "Assigned Session ID")
    assert g.required_avps("HELLO") == ("Message Type",)
    with pytest.raises(lg.L2tpError) as exc:
        g.required_avps("ICCN2")
    assert exc.value.code == "L2TP_BAD_MESSAGE_TYPE"


def test_control_message_missing_mandatory_avp_rejected():
    g = begun()
    with pytest.raises(lg.L2tpError) as exc:
        g.accept_control(tunnel_id=1, msg_type="SCCRQ", ns=0, nr=0,
                         avps={"Message Type": "SCCRQ"})
    assert exc.value.code == "L2TP_MISSING_AVP"
    assert "Host Name" in str(exc.value.detail)
    out = g.accept_control(tunnel_id=1, msg_type="SCCRQ", ns=0, nr=0,
                           avps=AVPS["SCCRQ"])
    assert out.accepted is True
    assert g.stats()["control_accepted"] == 1


def test_control_message_rejects_unknown_type():
    g = begun()
    with pytest.raises(lg.L2tpError) as exc:
        g.accept_control(tunnel_id=1, msg_type="ICRQ2", ns=0, nr=0,
                         avps={"Message Type": "ICRQ2"})
    assert exc.value.code == "L2TP_BAD_MESSAGE_TYPE"
    with pytest.raises(lg.L2tpError) as ghost:
        g.accept_control(tunnel_id=77, msg_type="HELLO", ns=0, nr=0,
                         avps=AVPS["HELLO"])
    assert ghost.value.code == "L2TP_TUNNEL_UNKNOWN"


def test_in_order_ns_advances_expected_and_acks():
    g = begun()
    first = g.accept_control(tunnel_id=1, msg_type="SCCRQ", ns=0, nr=0,
                             avps=AVPS["SCCRQ"])
    assert first.tunnel_id == 1
    assert first.msg_type == "SCCRQ"
    assert first.ns == 0
    assert first.accepted is True
    assert first.code == "L2TP_ACK"
    assert first.nr == 1
    assert first.expected_ns == 1

    second = g.accept_control(tunnel_id=1, msg_type="SCCCN", ns=1, nr=1,
                              avps=AVPS["SCCCN"])
    assert second.nr == 2
    assert second.expected_ns == 2
    assert g.stats()["control_accepted"] == 2


def test_tunnel_becomes_established_after_scccn():
    g = established()
    assert g.tunnel_state(1) == "established"
    assert g.stats()["tunnels_opened"] == 1


def test_hello_keeps_tunnel_established():
    g = established()
    out = g.accept_control(tunnel_id=1, msg_type="HELLO", ns=2, nr=2,
                           avps=AVPS["HELLO"])
    assert out.accepted is True
    assert out.expected_ns == 3
    assert g.tunnel_state(1) == "established"


def test_icrq_requires_established_tunnel():
    g = begun()
    with pytest.raises(lg.L2tpError) as exc:
        g.accept_control(tunnel_id=1, msg_type="ICRQ", ns=0, nr=0,
                         avps=AVPS["ICRQ"])
    assert exc.value.code == "L2TP_TUNNEL_NOT_OPEN"
    assert g.stats()["sessions_opened"] == 0


def test_hidden_avp_roundtrip_with_shared_secret():
    g = guard(shared_secret="s3cr3t")
    vector = "00" * 16
    ciphertext = g.hide_avp(plaintext="Result Code=1", vector_hex=vector)
    assert ciphertext.startswith(vector)
    assert ciphertext != vector + "Result Code=1".encode().hex()
    assert g.restore_hidden(ciphertext) == "Result Code=1"
    other = g.hide_avp(plaintext="Result Code=1", vector_hex="ff" * 16)
    assert other != ciphertext
    assert g.restore_hidden(other) == "Result Code=1"
    assert g.stats()["hidden_restored"] == 2


def test_allocate_ids_from_free_pool():
    g = guard(max_tunnels=4, max_sessions_per_tunnel=3)
    assert g.allocate_tunnel_id() == 1
    assert g.allocate_tunnel_id() == 2
    g.begin_tunnel(tunnel_id=2, peer_tunnel_id=202, peer_host="198.51.100.7")
    assert g.allocate_tunnel_id() == 3

    g.begin_tunnel(tunnel_id=1, peer_tunnel_id=101, peer_host="198.51.100.7")
    g.accept_control(tunnel_id=1, msg_type="SCCRQ", ns=0, nr=0, avps=AVPS["SCCRQ"])
    g.accept_control(tunnel_id=1, msg_type="SCCCN", ns=1, nr=1, avps=AVPS["SCCCN"])
    assert g.allocate_session_id(1) == 1
    assert g.allocate_session_id(1) == 2
    assert g.open_session(tunnel_id=1, session_id=1, call_serial=7) == 1
    assert g.open_session(tunnel_id=1, session_id=2, call_serial=8) == 2
    assert g.sessions_for(1) == [1, 2]
    assert g.allocate_session_id(1) == 3
    assert g.close_session(tunnel_id=1, session_id=1) is True
    assert g.allocate_session_id(1) == 1


def test_open_session_rejects_duplicate_session():
    g = established()
    assert g.open_session(tunnel_id=1, session_id=1, call_serial=7) == 1
    with pytest.raises(lg.L2tpError) as exc:
        g.open_session(tunnel_id=1, session_id=1, call_serial=9)
    assert exc.value.code == "L2TP_SESSION_EXISTS"
    assert g.sessions_for(1) == [1]
    assert g.stats()["sessions_opened"] == 1


def test_close_session_is_idempotent():
    g = established()
    g.open_session(tunnel_id=1, session_id=1, call_serial=7)
    assert g.close_session(tunnel_id=1, session_id=1) is True
    assert g.close_session(tunnel_id=1, session_id=1) is False
    assert g.sessions_for(1) == []
    assert g.stats()["sessions_closed"] == 1


def test_snapshot_restore_continues_sequence_and_sessions():
    g = established()
    g.open_session(tunnel_id=1, session_id=1, call_serial=7)
    state = g.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "tunnels", "sessions", "reserved",
                             "counters"}

    state["tunnels"].clear()
    state["counters"]["control_accepted"] = 999
    assert g.stats()["control_accepted"] == 2
    assert g.sessions_for(1) == [1]

    clone = guard()
    clone.restore(pristine)
    assert clone.tunnel_state(1) == "established"
    assert clone.sessions_for(1) == [1]
    out = clone.accept_control(tunnel_id=1, msg_type="HELLO", ns=2, nr=2,
                               avps=AVPS["HELLO"])
    assert out.accepted is True
    assert out.expected_ns == 3
    assert clone.stats()["control_accepted"] == 3


def test_concurrent_tunnels_keep_independent_sequences():
    g = guard(max_tunnels=8, max_sessions_per_tunnel=4)
    errors = []
    finals = {}
    barrier = threading.Barrier(4)

    def worker(tunnel_id):
        try:
            barrier.wait(timeout=5)
            g.begin_tunnel(tunnel_id=tunnel_id, peer_tunnel_id=100 + tunnel_id,
                           peer_host="198.51.100.7")
            g.accept_control(tunnel_id=tunnel_id, msg_type="SCCRQ", ns=0, nr=0,
                             avps=AVPS["SCCRQ"])
            g.accept_control(tunnel_id=tunnel_id, msg_type="SCCCN", ns=1, nr=1,
                             avps=AVPS["SCCCN"])
            last = None
            for index in range(4):
                last = g.accept_control(tunnel_id=tunnel_id, msg_type="HELLO",
                                        ns=2 + index, nr=2 + index,
                                        avps=AVPS["HELLO"])
            finals[tunnel_id] = last.expected_ns
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(1, 5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert finals == {1: 6, 2: 6, 3: 6, 4: 6}
    assert all(g.tunnel_state(tunnel_id) == "established" for tunnel_id in (1, 2, 3, 4))
    assert g.stats() == {"tunnels_opened": 4, "tunnels_closed": 0,
                         "control_accepted": 24, "control_dropped": 0,
                         "sessions_opened": 0, "sessions_closed": 0,
                         "hidden_restored": 0}
