import pytest

import dnp3_secure_auth_guard as dg

KEY = b"shared-secret"
MASTER = "master-1"


def guard(**kwargs):
    return dg.Dnp3SecureAuthGuard(key=KEY, **kwargs)


def signed(master=MASTER, function_code=dg.FUNC_OPERATE, seq=1, key=KEY):
    return dg.Dnp3SecureAuthGuard.compute_mac(key, master, function_code, seq)


def test_requires_auth_for_select_before_operate():
    g = guard()
    assert g.requires_auth(dg.FUNC_SELECT_BEFORE_OPERATE) is True


def test_requires_auth_false_for_read():
    g = guard()
    assert g.requires_auth(dg.FUNC_READ) is False


def test_requires_auth_flags_restart_functions():
    g = guard()
    assert g.requires_auth(dg.FUNC_COLD_RESTART) is True
    assert g.requires_auth(dg.FUNC_WARM_RESTART) is True


def test_critical_message_without_mac_is_rejected():
    g = guard()
    result = g.verify(master=MASTER, function_code=dg.FUNC_OPERATE, seq=1)
    assert result.accepted is False
    assert result.reason == "DNP3_AUTH_REQUIRED"
    assert result.authenticated is False
    assert result.critical is True
    assert g.stats()["rejected"] == 1


def test_noncritical_message_needs_no_authentication():
    g = guard()
    result = g.verify(master=MASTER, function_code=dg.FUNC_READ, seq=7)
    assert result.accepted is True
    assert result.reason == "OK"
    assert result.authenticated is False
    assert result.critical is False
    assert g.status(MASTER)["highest"] == 0
    assert g.stats()["accepted"] == 1


def test_valid_mac_accepts_and_advances_window():
    g = guard()
    result = g.verify(master=MASTER, function_code=dg.FUNC_OPERATE, seq=1,
                      mac=signed(seq=1))
    assert result.accepted is True
    assert result.authenticated is True
    assert result.critical is True
    assert g.status(MASTER)["highest"] == 1
    assert g.status(MASTER)["seen"] == 1


def test_duplicate_sequence_is_rejected():
    g = guard()
    assert g.verify(master=MASTER, function_code=dg.FUNC_OPERATE, seq=1,
                    mac=signed(seq=1)).accepted is True
    replay = g.verify(master=MASTER, function_code=dg.FUNC_OPERATE, seq=1,
                      mac=signed(seq=1))
    assert replay.accepted is False
    assert replay.reason == "DNP3_SEQ_REPLAY"
    assert g.stats()["replay"] == 1


def test_in_window_out_of_order_sequence_is_accepted():
    g = guard()
    for seq in (5, 3, 4):
        result = g.verify(master=MASTER, function_code=dg.FUNC_OPERATE,
                          seq=seq, mac=signed(seq=seq))
        assert result.accepted is True
    assert g.status(MASTER)["highest"] == 5
    assert g.status(MASTER)["seen"] == 3
    assert g.stats()["accepted"] == 3


def test_bad_mac_is_rejected_counted_and_alerted():
    g = guard()
    result = g.verify(master=MASTER, function_code=dg.FUNC_OPERATE, seq=1,
                      mac="00" * 32, now=500)
    assert result.accepted is False
    assert result.reason == "DNP3_MAC_INVALID"
    assert g.stats()["mac_failures"] == 1
    alert = g.alerts()[0]
    assert (alert.master, alert.code, alert.seq, alert.at) == (
        MASTER, "DNP3_MAC_INVALID", 1, 500)


def test_failure_budget_locks_master_until_unlocked():
    g = guard(max_failures=3)
    for _ in range(3):
        g.verify(master=MASTER, function_code=dg.FUNC_OPERATE, seq=1,
                 mac="00" * 32)
    assert g.locked(MASTER) is True
    blocked = g.verify(master=MASTER, function_code=dg.FUNC_OPERATE, seq=1,
                       mac=signed(seq=1))
    assert blocked.accepted is False
    assert blocked.reason == "DNP3_MASTER_LOCKED"
    assert g.unlock(MASTER) is True
    assert g.locked(MASTER) is False
    assert g.verify(master=MASTER, function_code=dg.FUNC_OPERATE, seq=1,
                    mac=signed(seq=1)).accepted is True


def test_update_key_switches_current_generation():
    g = guard()
    assert g.current_key_id() == "key-1"
    assert g.update_key(b"rotated-secret") == "key-2"
    assert g.current_key_id() == "key-2"
    rotated = dg.Dnp3SecureAuthGuard.compute_mac(
        b"rotated-secret", MASTER, dg.FUNC_OPERATE, 1)
    assert g.verify(master=MASTER, function_code=dg.FUNC_OPERATE, seq=1,
                    mac=rotated).accepted is True
    assert g.stats()["key_updates"] == 1


def test_unknown_key_generation_is_rejected():
    g = guard()
    g.update_key(b"rotated-secret")
    with pytest.raises(dg.Dnp3AuthError) as exc:
        g.verify(master=MASTER, function_code=dg.FUNC_OPERATE, seq=1,
                 mac=signed(seq=1), key_id="key-9")
    assert exc.value.code == "DNP3_UNKNOWN_KEY"


def test_status_reports_window_state():
    g = guard()
    assert g.status("idle-master") == {"highest": 0, "seen": 0,
                                       "failures": 0, "locked": False}
    g.verify(master=MASTER, function_code=dg.FUNC_OPERATE, seq=1,
             mac=signed(seq=1))
    g.verify(master=MASTER, function_code=dg.FUNC_OPERATE, seq=2,
             mac=signed(seq=2))
    g.verify(master=MASTER, function_code=dg.FUNC_OPERATE, seq=2,
             mac=signed(seq=2))
    assert g.status(MASTER)["highest"] == 2
    assert g.status(MASTER)["seen"] == 2
    assert g.status(MASTER)["failures"] == 0


def test_stats_count_accepted_and_rejected_paths():
    g = guard()
    g.verify(master=MASTER, function_code=dg.FUNC_READ, seq=1)
    g.verify(master=MASTER, function_code=dg.FUNC_OPERATE, seq=1)
    g.verify(master=MASTER, function_code=dg.FUNC_OPERATE, seq=1,
             mac=signed(seq=1))
    g.verify(master=MASTER, function_code=dg.FUNC_OPERATE, seq=1,
             mac=signed(seq=1))
    stats = g.stats()
    assert stats["accepted"] == 2
    assert stats["rejected"] == 2
    assert stats["mac_failures"] == 0
    assert stats["replay"] == 1
    assert stats["locked_masters"] == 0
    assert stats["key_updates"] == 0


def test_snapshot_restore_roundtrip_and_malformed_state():
    g = guard()
    g.verify(master=MASTER, function_code=dg.FUNC_OPERATE, seq=2,
             mac=signed(seq=2))
    g.verify(master=MASTER, function_code=dg.FUNC_OPERATE, seq=3,
             mac="00" * 32, now=900)
    state = g.snapshot()

    clone = guard()
    clone.restore(state)
    assert clone.status(MASTER)["highest"] == 2
    assert clone.status(MASTER)["failures"] == 1
    assert clone.current_key_id() == "key-1"
    assert [alert.code for alert in clone.alerts()] == ["DNP3_MAC_INVALID"]
    assert clone.stats()["accepted"] == 1
    assert clone.stats()["mac_failures"] == 1

    state["alerts"].clear()
    assert len(g.alerts()) == 1

    with pytest.raises(dg.Dnp3AuthError) as malformed:
        clone.restore({"masters": "broken"})
    assert malformed.value.code == "DNP3_SNAPSHOT_INVALID"
    assert clone.status(MASTER)["highest"] == 2
