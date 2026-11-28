import copy

import pytest

import ssdp_discovery_guard as ssdp

NOW = 1_800_000_000
SEARCH = (
    "M-SEARCH * HTTP/1.1\r\n"
    "HOST: 239.255.255.250:1900\r\n"
    'MAN: "ssdp:discover"\r\n'
    "MX: 3\r\n"
    "ST: ssdp:all\r\n\r\n"
)
USN_A = "uuid:aaa::urn:schemas-upnp-org:device:MediaRenderer:1"
USN_B = "uuid:bbb::urn:schemas-upnp-org:device:MediaServer:1"
ST_A = "urn:schemas-upnp-org:device:MediaRenderer:1"
ST_B = "urn:schemas-upnp-org:device:MediaServer:1"
LOC_A = "http://192.168.1.20:49152/desc.xml"
LOC_B = "http://192.168.1.21:49152/desc.xml"


def guard(**overrides):
    params = dict(subnets=("192.168.0.0/16", "10.0.0.0/8"),
                  schemes=("http",), age_cap=1800, limit=3, window=10,
                  cache_cap=256)
    params.update(overrides)
    return ssdp.SsdpDiscoveryGuard(**params)


def register(g, usn=USN_A, st=ST_A, location=LOC_A, max_age=1800,
             src="192.168.1.20", now=NOW):
    return g.register_response(usn=usn, st=st, location=location,
                               max_age=max_age, src=src, now=now)


def test_parse_search_returns_fields():
    g = guard()
    out = g.parse_search(src="192.168.1.9", raw=SEARCH)
    assert out["mx"] == 3
    assert out["st"] == "ssdp:all"
    assert out["man"] == "ssdp:discover"
    assert out["host"] == "239.255.255.250:1900"


def test_parse_search_rejects_bad_mx():
    g = guard()
    for mx in ["0", "6", "many"]:
        raw = SEARCH.replace("MX: 3", "MX: " + mx)
        with pytest.raises(ssdp.SsdpGuardError) as exc:
            g.parse_search(src="192.168.1.9", raw=raw)
        assert exc.value.code == "SSDP_SEARCH"


def test_parse_search_rejects_bad_man():
    g = guard()
    raw = SEARCH.replace('MAN: "ssdp:discover"', 'MAN: "ssdp:discoverx"')
    with pytest.raises(ssdp.SsdpGuardError) as exc:
        g.parse_search(src="192.168.1.9", raw=raw)
    assert exc.value.code == "SSDP_SEARCH"


def test_parse_search_rejects_missing_st():
    g = guard()
    for raw in [SEARCH.replace("ST: ssdp:all\r\n", ""),
                SEARCH.replace("ST: ssdp:all", "ST:   ")]:
        with pytest.raises(ssdp.SsdpGuardError) as exc:
            g.parse_search(src="192.168.1.9", raw=raw)
        assert exc.value.code == "SSDP_SEARCH"


def test_allow_search_rate_limits_per_source():
    g = guard(limit=3, window=10)
    for _ in range(3):
        g.allow_search(src="192.168.1.9", now=NOW)
    with pytest.raises(ssdp.SsdpGuardError) as exc:
        g.allow_search(src="192.168.1.9", now=NOW + 1)
    assert exc.value.code == "SSDP_RATE"
    assert g.stats()["rate_limited"] == 1
    assert g.stats()["searches"] == 3


def test_allow_search_window_slides():
    g = guard(limit=3, window=10)
    for _ in range(3):
        g.allow_search(src="192.168.1.9", now=NOW)
    with pytest.raises(ssdp.SsdpGuardError):
        g.allow_search(src="192.168.1.9", now=NOW + 1)
    g.allow_search(src="192.168.1.9", now=NOW + 20)
    assert g.stats()["searches"] == 4


def test_register_response_caches_device():
    g = guard()
    out = register(g)
    assert out["max_age"] == 1800
    rows = g.devices(NOW)
    assert len(rows) == 1
    assert rows[0]["usn"] == USN_A
    assert rows[0]["st"] == ST_A
    assert rows[0]["location"] == LOC_A
    assert rows[0]["max_age"] == 1800
    assert g.cache_size() == 1


def test_register_response_dedupes_by_usn_and_st():
    g = guard()
    register(g, max_age=1800)
    register(g, location=LOC_B, max_age=600)
    assert g.cache_size() == 1
    rows = g.devices(NOW)
    assert len(rows) == 1
    assert rows[0]["location"] == LOC_B
    assert rows[0]["max_age"] == 600


def test_expire_cache_removes_stale_entries():
    g = guard()
    register(g, max_age=60)
    assert len(g.devices(NOW + 59)) == 1
    assert len(g.devices(NOW + 60)) == 0
    assert g.expire_cache(NOW + 60) == 1
    assert g.cache_size() == 0
    assert len(g.devices(NOW + 60)) == 0


def test_max_age_capped_by_config():
    g = guard(age_cap=1800)
    register(g, max_age=99999)
    assert g.devices(NOW)[0]["max_age"] == 1800
    assert len(g.devices(NOW + 1799)) == 1
    assert len(g.devices(NOW + 1800)) == 0


def test_devices_sorted_and_filter_expired():
    g = guard()
    register(g, usn=USN_B, st=ST_B, location=LOC_B, max_age=60,
             src="192.168.1.21")
    register(g, usn=USN_A, st=ST_A, location=LOC_A, max_age=600)
    assert [row["usn"] for row in g.devices(NOW)] == [USN_A, USN_B]
    assert [row["usn"] for row in g.devices(NOW + 100)] == [USN_A]


def test_register_response_rejects_bad_max_age():
    g = guard()
    for max_age in [0, -5]:
        with pytest.raises(ssdp.SsdpGuardError) as exc:
            register(g, max_age=max_age)
        assert exc.value.code == "SSDP_MAXAGE"
    assert g.cache_size() == 0


def test_stats_count_each_stage():
    g = guard(limit=3, window=10)
    for _ in range(3):
        g.allow_search(src="192.168.1.9", now=NOW)
    with pytest.raises(ssdp.SsdpGuardError):
        g.allow_search(src="192.168.1.9", now=NOW + 1)
    register(g, max_age=60)
    register(g, usn=USN_B, st=ST_B, location=LOC_B, max_age=600,
             src="192.168.1.21")
    g.expire_cache(NOW + 60)
    assert g.stats() == {"searches": 3, "rate_limited": 1,
                         "registered": 2, "expired": 1}


def test_snapshot_roundtrip_detached():
    g = guard()
    register(g)
    snap = g.snapshot()
    assert set(snap) == {"version", "cache", "search_log", "stats"}
    pristine = copy.deepcopy(snap)
    snap["cache"].clear()
    snap["stats"]["registered"] = 999
    assert g.cache_size() == 1
    assert g.stats()["registered"] == 1

    clone = guard()
    clone.restore(pristine)
    assert clone.cache_size() == 1
    assert clone.stats()["registered"] == 1
    assert [row["usn"] for row in clone.devices(NOW)] == [USN_A]


def test_restore_rejects_malformed_snapshot():
    g = guard()
    register(g)
    bad_states = [
        None,
        {},
        {"version": 1},
        {"version": 2, "cache": {}, "search_log": [],
         "stats": {"searches": 0, "rate_limited": 0,
                   "registered": 0, "expired": 0}},
        {"version": 1, "cache": [], "search_log": [], "stats": {}},
    ]
    for bad in bad_states:
        with pytest.raises(ssdp.SsdpGuardError) as exc:
            g.restore(bad)
        assert exc.value.code == "SSDP_SNAPSHOT"
    assert g.cache_size() == 1
