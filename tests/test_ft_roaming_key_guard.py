import json
import threading

import pytest

import ft_roaming_key_guard as fg

STA = "02:00:00:00:00:11"
STA2 = "02:00:00:00:00:12"
MDID = "02:00:00:00:00:02"
SSID = "corp-ft"
RSNXE = "0102"
BSSID = "02:00:00:00:00:aa"
NOW = 1000


def guard(**kwargs):
    kwargs.setdefault("mdid", MDID)
    kwargs.setdefault("r0kh_id", "r0kh-corp")
    kwargs.setdefault("capacity", 8)
    return fg.FtRoamingGuard(**kwargs)


def register(g, sta=STA, now=NOW, pmk="pmk-secret"):
    key = g.derive_pmk_r0(sta_mac=sta, mdid=MDID, ssid=SSID, pmk=pmk)
    return g.register_pmk_r0(sta_mac=sta, pmk_r0=key, mdid=MDID, ssid=SSID,
                             rsnxe=RSNXE, now=now)


def auth(g, sta=STA, now=NOW, target=BSSID, mdid=MDID, ssid=SSID, rsnxe=RSNXE):
    return g.handle_ft_auth(sta_mac=sta, mdid=mdid, ssid=ssid, rsnxe=rsnxe,
                            target_bssid=target, now=now)


def test_derive_pmk_r0_is_deterministic():
    g = guard()
    first = g.derive_pmk_r0(sta_mac=STA, mdid=MDID, ssid=SSID, pmk="pmk-secret")
    second = g.derive_pmk_r0(sta_mac=STA, mdid=MDID, ssid=SSID, pmk="pmk-secret")
    other = g.derive_pmk_r0(sta_mac=STA, mdid=MDID, ssid=SSID, pmk="pmk-other")
    assert isinstance(first, bytes)
    assert len(first) == 32
    assert first == second
    assert first != other


def test_pmk_r0_name_is_stable_hex():
    g = guard()
    name = g.pmk_r0_name(sta_mac=STA, mdid=MDID, ssid=SSID)
    assert name == g.pmk_r0_name(sta_mac=STA, mdid=MDID, ssid=SSID)
    assert len(name) == 64
    assert name == name.lower()
    int(name, 16)
    assert name != g.pmk_r0_name(sta_mac=STA2, mdid=MDID, ssid=SSID)


def test_register_pmk_r0_returns_holder_info():
    g = guard()
    info = register(g)
    assert isinstance(info, fg.HolderInfo)
    assert info.sta_mac == STA
    assert info.pmk_r0_name == g.pmk_r0_name(sta_mac=STA, mdid=MDID, ssid=SSID)
    assert (info.mdid, info.ssid, info.rsnxe) == (MDID, SSID, RSNXE)
    assert (info.created_at, info.last_used_at, info.uses) == (NOW, NOW, 0)
    assert g.holder_for(STA) == info
    assert g.stats()["registered"] == 1


def test_handle_ft_auth_accepted_returns_r1_name():
    g = guard()
    info = register(g)
    out = g.handle_ft_auth(sta_mac=STA, mdid=MDID, ssid=SSID, rsnxe=RSNXE,
                           target_bssid=BSSID, now=NOW + 5)
    assert isinstance(out, fg.FtAuthResult)
    assert out.accepted is True
    assert out.code == "FT_OK"
    assert out.requires_full_auth is False
    assert out.target_bssid == BSSID
    assert out.pmk_r1_name == g.pmk_r1_name(pmk_r0_name=info.pmk_r0_name,
                                            target_bssid=BSSID)
    holder = g.holder_for(STA)
    assert holder.uses == 1
    assert holder.last_used_at == NOW + 5
    assert holder.created_at == NOW
    assert g.stats()["accepted"] == 1


def test_handle_ft_auth_ssid_mismatch_requires_full_auth():
    g = guard()
    register(g)
    out = auth(g, ssid="guest-net")
    assert out.accepted is False
    assert out.code == "FT_SSID_MISMATCH"
    assert out.pmk_r1_name is None
    assert out.requires_full_auth is True
    assert g.holder_for(STA).uses == 0
    assert g.stats()["rejected"] == 1


def test_handle_ft_auth_rsnxe_mismatch_requires_full_auth():
    g = guard()
    register(g)
    out = auth(g, rsnxe="ffff")
    assert out.accepted is False
    assert out.code == "FT_RSNXE_MISMATCH"
    assert out.pmk_r1_name is None
    assert out.requires_full_auth is True
    assert g.stats()["rejected"] == 1


def test_handle_ft_auth_unknown_sta_requires_full_auth():
    g = guard()
    out = auth(g, sta=STA2)
    assert out.accepted is False
    assert out.code == "FT_UNKNOWN_STA"
    assert out.requires_full_auth is True
    assert out.pmk_r1_name is None
    assert g.holder_for(STA2) is None


def test_derive_pmk_r1_is_deterministic():
    g = guard()
    info = register(g)
    first = g.derive_pmk_r1(pmk_r0_name=info.pmk_r0_name, target_bssid=BSSID)
    second = g.derive_pmk_r1(pmk_r0_name=info.pmk_r0_name, target_bssid=BSSID)
    assert isinstance(first, bytes)
    assert len(first) == 32
    assert first == second


def test_capacity_evicts_least_recently_used():
    g = guard(capacity=2)
    register(g, sta=STA, now=1000)
    register(g, sta=STA2, now=1010)
    touch = g.handle_ft_auth(sta_mac=STA, mdid=MDID, ssid=SSID, rsnxe=RSNXE,
                             target_bssid=BSSID, now=1020)
    assert touch.accepted is True
    register(g, sta="02:00:00:00:00:13", now=1030)
    assert g.holder_for(STA2) is None
    assert g.holder_for(STA) is not None
    assert g.holder_for("02:00:00:00:00:13") is not None
    assert g.stats()["evicted"] == 1


def test_purge_idle_removes_only_stale_holders():
    g = guard(idle_timeout=600)
    register(g, sta=STA, now=1000)
    register(g, sta=STA2, now=1100)
    assert g.purge_idle(now=1500) == 0
    assert g.holder_for(STA) is not None
    assert g.purge_idle(now=1600) == 1
    assert g.holder_for(STA) is None
    assert g.holder_for(STA2) is not None
    assert g.stats()["purged"] == 1


def test_snapshot_omits_raw_key_material():
    g = guard()
    key = g.derive_pmk_r0(sta_mac=STA, mdid=MDID, ssid=SSID, pmk="pmk-secret")
    g.register_pmk_r0(sta_mac=STA, pmk_r0=key, mdid=MDID, ssid=SSID,
                      rsnxe=RSNXE, now=NOW)
    state = g.snapshot()
    assert set(state) == {"version", "holders", "counters"}
    blob = json.dumps(state, sort_keys=True)
    assert key.hex() not in blob
    assert key.hex().upper() not in blob
    assert "pmk-secret" not in blob
    assert key.decode("latin-1") not in blob


def test_restore_roundtrip_keeps_r1_output():
    g = guard()
    key = g.derive_pmk_r0(sta_mac=STA, mdid=MDID, ssid=SSID, pmk="pmk-secret")
    g.register_pmk_r0(sta_mac=STA, pmk_r0=key, mdid=MDID, ssid=SSID,
                      rsnxe=RSNXE, now=NOW)
    before = g.handle_ft_auth(sta_mac=STA, mdid=MDID, ssid=SSID, rsnxe=RSNXE,
                              target_bssid=BSSID, now=NOW + 1)

    clone = guard()
    clone.restore(g.snapshot())
    assert clone.holder_for(STA) is not None
    after = clone.handle_ft_auth(sta_mac=STA, mdid=MDID, ssid=SSID,
                                 rsnxe=RSNXE, target_bssid=BSSID, now=NOW + 2)
    assert after.accepted is True
    assert after.pmk_r1_name == before.pmk_r1_name
    assert clone.stats()["restored"] == 1


def test_stats_track_each_operation():
    g = guard()
    register(g)
    auth(g)
    auth(g, ssid="guest-net")
    auth(g, sta=STA2)
    assert g.stats() == {"registered": 1, "accepted": 1, "rejected": 2,
                         "evicted": 0, "purged": 0, "restored": 0, "flows": 0}


def test_concurrent_same_sta_requests_stay_serialized():
    g = guard()
    register(g)
    errors = []
    barrier = threading.Barrier(8)

    def worker():
        try:
            barrier.wait(timeout=5)
            out = auth(g, now=NOW + 10)
            if out.accepted is not True:
                errors.append(out.code)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert g.holder_for(STA).uses == 8
    assert g.stats()["accepted"] == 8
    assert len(g.snapshot()["holders"]) == 1


def test_holder_for_unknown_sta_returns_none():
    g = guard()
    assert g.holder_for(STA) is None
    register(g, sta=STA2)
    assert g.holder_for(STA) is None
    assert g.holder_for(STA2) is not None
