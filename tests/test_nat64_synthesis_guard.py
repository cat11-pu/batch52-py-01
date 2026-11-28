import threading

import pytest

import nat64_synthesis_guard as ns

WELL_KNOWN = "64:ff9b::/96"
BASE_STATS = {"synthesized": 0, "nodata": 0, "excluded": 0, "bogus": 0,
              "cache_hits": 0, "purged": 0}


def guard(**kwargs):
    return ns.Nat64SynthesisGuard(**kwargs)


def aaaa(prefix_hex, ipv4_hex):
    return f"{prefix_hex}:{ipv4_hex}"


def test_synthesize_embeds_ipv4_into_default_prefix():
    g = guard()
    result = g.synthesize("www.example.com", ["93.184.216.34"], now=100.0)
    assert result.status == "synthesized"
    assert result.name == "www.example.com"
    assert result.answers == ("0064:ff9b:0000:0000:0000:0000:5db8:d822",)
    assert result.prefix == WELL_KNOWN
    assert result.ttl == 300
    assert result.reason == ""
    assert result.cached is False


def test_dnssec_bogus_returns_bogus_without_answers():
    g = guard()
    result = g.synthesize("bad.example.com", ["93.184.216.34"],
                          dnssec_status=ns.DNSSEC_BOGUS, now=0.0)
    assert result.status == "bogus"
    assert result.answers == ()
    assert result.reason == "dnssec_bogus"
    assert g.cache_entries() == 0
    assert g.stats()["bogus"] == 1


def test_excluded_name_returns_excluded():
    g = guard(excluded_suffixes=["blocked.example.com"])
    assert g.is_excluded("blocked.example.com") is True
    assert g.is_excluded("open.example.com") is False
    result = g.synthesize("blocked.example.com", ["93.184.216.34"], now=0.0)
    assert result.status == "excluded"
    assert result.reason == "excluded_suffix"
    assert result.answers == ()
    assert g.cache_entries() == 0
    assert g.stats()["excluded"] == 1


def test_ttl_is_capped_by_configured_limit():
    g = guard(ttl_cap=600)
    capped = g.synthesize("long.example", ["93.184.216.34"], ttl=3600)
    short = g.synthesize("short.example", ["93.184.216.34"], ttl=30)
    assert capped.ttl == 600
    assert short.ttl == 30


def test_cache_hit_returns_cached_result_once():
    g = guard()
    first = g.synthesize("www.example.com", ["93.184.216.34"], ttl=120)
    second = g.synthesize("www.example.com", ["93.184.216.34"], ttl=120)
    assert first.cached is False
    assert second.cached is True
    assert second.answers == first.answers
    assert second.ttl == first.ttl
    assert g.cache_entries() == 1
    assert g.stats()["synthesized"] == 1
    assert g.stats()["cache_hits"] == 1
    third = g.synthesize("other.example.com", ["93.184.216.34"])
    assert third.cached is False
    assert g.stats()["synthesized"] == 2


def test_purge_expired_removes_only_due_entries():
    g = guard()
    g.synthesize("short.example", ["93.184.216.34"], ttl=60, now=0.0)
    g.synthesize("long.example", ["93.184.216.34"], ttl=600, now=0.0)
    assert g.cache_entries() == 2
    assert g.purge_expired(100.0) == 1
    assert g.cache_entries() == 1
    assert g.purge_expired(100.0) == 0
    assert g.stats()["purged"] == 1


def test_multiple_a_records_sorted_by_numeric_value():
    g = guard()
    result = g.synthesize("multi.example", ["8.8.4.4", "1.1.1.1"])
    assert result.answers == (
        "0064:ff9b:0000:0000:0000:0000:0101:0101",
        "0064:ff9b:0000:0000:0000:0000:0808:0404",
    )


def test_prefix_for_new_connections_uses_first_configured():
    g = guard(prefixes=("2001:db8:122::/96", WELL_KNOWN))
    assert g.prefix_for_new_connections() == "2001:db8:122::/96"
    result = g.synthesize("www.example.com", ["93.184.216.34"])
    assert result.prefix == "2001:db8:122::/96"
    assert result.answers == ("2001:0db8:0122:0000:0000:0000:5db8:d822",)


def test_configure_rejects_invalid_prefix():
    g = guard()
    for bad in ("64:ff9b::/80", "not-a-prefix", "64:ff9b::/96/96"):
        with pytest.raises(ns.Nat64Error) as exc:
            g.configure(prefixes=(bad,))
        assert exc.value.code == "NAT64_PREFIX_INVALID"
    with pytest.raises(ns.Nat64Error) as exc:
        g.configure(transition_prefixes=("192.0.2.0/24",))
    assert exc.value.code == "NAT64_PREFIX_INVALID"
    assert g.prefix_for_new_connections() == WELL_KNOWN


def test_synthesize_rejects_invalid_name():
    g = guard()
    for bad in ("", "   ", None):
        with pytest.raises(ns.Nat64Error) as exc:
            g.synthesize(bad, ["93.184.216.34"])
        assert exc.value.code == "NAT64_INVALID_NAME"
    assert g.stats() == BASE_STATS


def test_concurrent_synthesis_caches_single_entry():
    g = guard()
    errors = []
    barrier = threading.Barrier(12)

    def worker():
        try:
            barrier.wait(timeout=5)
            g.synthesize("www.example.com", ["93.184.216.34"], ttl=300, now=0.0)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert g.cache_entries() == 1
    assert g.stats()["synthesized"] == 1
    assert g.stats()["cache_hits"] == 11


def test_stats_count_each_outcome():
    g = guard(excluded_suffixes=["blocked.example"])
    g.synthesize("a.example", ["93.184.216.34"], ttl=60, now=0.0)
    g.synthesize("b.example", ["93.184.216.34"],
                 dnssec_status=ns.DNSSEC_BOGUS, now=0.0)
    g.synthesize("blocked.example", ["93.184.216.34"], now=0.0)
    g.synthesize("d.example", [], now=0.0)
    g.synthesize("a.example", ["93.184.216.34"], ttl=60, now=0.0)
    g.purge_expired(100.0)
    assert g.stats() == {"synthesized": 1, "nodata": 1, "excluded": 1,
                         "bogus": 1, "cache_hits": 1, "purged": 1}


def test_synthesize_many_processes_requests_in_order():
    g = guard()
    results = g.synthesize_many([
        {"name": "one.example", "a_records": ["93.184.216.34"], "ttl": 60},
        {"name": "two.example", "a_records": [],
         "dnssec_status": ns.DNSSEC_INSECURE},
    ], now=0.0)
    assert [row.name for row in results] == ["one.example", "two.example"]
    assert [row.status for row in results] == ["synthesized", "nodata"]
    assert g.stats()["synthesized"] == 1
    assert g.stats()["nodata"] == 1


def test_snapshot_detached_and_restore_roundtrips():
    g = guard()
    g.synthesize("www.example.com", ["93.184.216.34"], ttl=300, now=0.0)
    state = g.snapshot()
    assert set(state) == {"version", "prefixes", "transition_prefixes",
                          "excluded", "cache", "stats"}
    assert state["version"] == 1
    state["excluded"].append("mangled.example")
    state["cache"].clear()
    state["stats"]["synthesized"] = 999
    assert g.cache_entries() == 1
    assert g.stats()["synthesized"] == 1
    assert g.is_excluded("mangled.example") is False
    clone = guard()
    clone.restore(g.snapshot())
    assert clone.cache_entries() == 1
    assert clone.stats() == g.stats()
    cached = clone.synthesize("www.example.com", ["93.184.216.34"], ttl=300, now=0.0)
    assert cached.cached is True
    assert g.stats()["cache_hits"] == 0


def test_restore_rejects_malformed_state():
    g = guard()
    g.synthesize("www.example.com", ["93.184.216.34"], ttl=300, now=0.0)
    good = g.snapshot()
    bad_states = [
        None,
        {},
        dict(good, version=2),
        dict(good, cache=[]),
        dict(good, excluded="nope"),
        dict(good, stats={"synthesized": 1}),
    ]
    for bad in bad_states:
        with pytest.raises(ns.Nat64Error) as exc:
            g.restore(bad)
        assert exc.value.code == "NAT64_SNAPSHOT_INVALID"
    assert g.cache_entries() == 1
    assert g.stats()["synthesized"] == 1
