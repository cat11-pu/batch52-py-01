import threading

import pytest

import ecs_privacy_guard as ecs

EMPTY_STATS = {"queries": 0, "forwarded": 0, "stripped": 0, "opt_out": 0,
               "cache_hits": 0, "cache_misses": 0, "invalidated": 0, "purged": 0}


def guard(**kwargs):
    return ecs.EcsPrivacyGuard(**kwargs)


def test_plan_query_forward_truncates_to_default_cap():
    g = guard()
    decision = g.plan_query("Example.COM.", "84.16.20.5")
    assert decision.domain == "example.com"
    assert decision.mode == "forward"
    assert decision.family == "v4"
    assert decision.upstream_ecs == "ip4:84.16.20.0/24"
    assert g.stats()["queries"] == 1
    assert g.stats()["forwarded"] == 1


def test_plan_query_strip_domain_has_no_upstream_ecs():
    g = guard()
    g.set_policy("ads.example", mode=ecs.MODE_STRIP)
    decision = g.plan_query("ads.example", "84.16.20.5")
    assert decision.mode == "strip"
    assert decision.upstream_ecs is None
    assert g.stats()["stripped"] == 1
    assert g.stats()["forwarded"] == 0


def test_plan_query_opt_out_domain_has_no_upstream_ecs():
    g = guard()
    g.set_policy("private.example", mode=ecs.MODE_OPT_OUT)
    decision = g.plan_query("private.example", "84.16.20.5")
    assert decision.mode == "opt_out"
    assert decision.upstream_ecs is None
    assert g.stats() == {"queries": 1, "forwarded": 0, "stripped": 0,
                         "opt_out": 1, "cache_hits": 0, "cache_misses": 0,
                         "invalidated": 0, "purged": 0}


def test_per_domain_cap_overrides_default():
    g = guard()
    g.set_policy("corp.example", mode=ecs.MODE_FORWARD, max_prefix_v4=16)
    decision = g.plan_query("corp.example", "84.16.20.5")
    assert decision.upstream_ecs == "ip4:84.16.0.0/16"
    other = g.plan_query("other.example", "84.16.20.5")
    assert other.upstream_ecs == "ip4:84.16.20.0/24"


def test_ipv6_client_prefix_truncated():
    g = guard()
    decision = g.plan_query("v6.example", "2001:db8:1234:5678::1")
    assert decision.family == "v6"
    assert decision.upstream_ecs == "ip6:2001:db8:1234:5600::/56"


def test_cache_key_uses_truncated_client_network():
    g = guard()
    key = g.cache_key(domain="Example.COM", qtype="a",
                      client_addr="84.16.20.5", scope_prefix=16)
    assert key == "example.com|A|v4|84.16.0.0/16"
    v6_key = g.cache_key(domain="example.com", qtype="aaaa",
                         client_addr="2001:db8:1234:5678::1", scope_prefix=48)
    assert v6_key == "example.com|AAAA|v6|2001:db8:1234::/48"


def test_cache_key_scope_zero_is_shared_across_clients():
    g = guard()
    first = g.cache_key(domain="example.com", qtype="A",
                        client_addr="84.16.20.5", scope_prefix=0)
    second = g.cache_key(domain="example.com", qtype="A",
                         client_addr="93.1.2.3", scope_prefix=0)
    assert first == second == "example.com|A|v4|shared"


def test_strip_domain_cache_key_is_shared():
    g = guard()
    g.set_policy("ads.example", mode=ecs.MODE_STRIP)
    stripped = g.cache_key(domain="ads.example", qtype="A",
                           client_addr="84.16.20.5", scope_prefix=16)
    assert stripped == "ads.example|A|v4|shared"
    forwarded = g.cache_key(domain="example.com", qtype="A",
                            client_addr="84.16.20.5", scope_prefix=16)
    assert forwarded == "example.com|A|v4|84.16.0.0/16"


def test_cache_store_get_expiry_and_counters():
    g = guard()
    g.cache_store("k1", {"answers": ["x"]}, ttl=30, now=0.0)
    assert g.cache_get("k1", now=10.0) == {"answers": ["x"]}
    assert g.cache_get("k1", now=30.0) is None
    assert g.cache_entries() == 0
    assert g.cache_get("k1", now=31.0) is None
    assert g.stats()["cache_hits"] == 1
    assert g.stats()["cache_misses"] == 2
    assert g.purge_expired(100.0) == 0


def test_invalidate_domain_clears_only_that_domain():
    g = guard()
    g.cache_store("a.example|A|v4|shared", "v1", ttl=300, now=0.0)
    g.cache_store("a.example|AAAA|v4|shared", "v2", ttl=300, now=0.0)
    g.cache_store("b.example|A|v4|shared", "v3", ttl=300, now=0.0)
    assert g.invalidate_domain("a.example") == 2
    assert g.cache_entries() == 1
    assert g.cache_get("b.example|A|v4|shared", now=0.0) == "v3"
    assert g.stats()["invalidated"] == 2
    assert g.invalidate_domain("a.example") == 0


def test_policy_lifecycle_set_and_remove():
    g = guard()
    default = g.policy_for("nothing.example")
    assert (default.mode, default.max_prefix_v4, default.max_prefix_v6) == \
        ("forward", 24, 56)
    assert g.set_policy("corp.example", mode=ecs.MODE_FORWARD,
                        max_prefix_v4=20, max_prefix_v6=48) == 0
    policy = g.policy_for("corp.example")
    assert policy.domain == "corp.example"
    assert policy.max_prefix_v4 == 20
    assert policy.max_prefix_v6 == 48
    assert g.remove_policy("corp.example") == 0
    assert g.policy_for("corp.example").max_prefix_v4 == 24
    assert g.remove_policy("never.example") == 0


def test_invalid_policy_and_address_rejected():
    g = guard()
    bad_policies = [
        dict(domain="x.example", mode="cache"),
        dict(domain="x.example", mode="forward", max_prefix_v4=33),
        dict(domain="x.example", mode="forward", max_prefix_v6=129),
        dict(domain="", mode="forward"),
    ]
    for kwargs in bad_policies:
        with pytest.raises(ecs.EcsError) as exc:
            g.set_policy(**kwargs)
        assert exc.value.code == "ECS_INVALID_POLICY"
    assert g.policy_for("x.example").max_prefix_v4 == 24
    with pytest.raises(ecs.EcsError) as exc:
        g.plan_query("x.example", "999.1.1.1")
    assert exc.value.code == "ECS_INVALID_REQUEST"
    assert g.stats() == EMPTY_STATS


def test_snapshot_detached_and_restore_roundtrips():
    g = guard()
    g.set_policy("corp.example", mode=ecs.MODE_STRIP)
    g.cache_store("corp.example|A|v4|shared", {"answers": ()}, ttl=300, now=0.0)
    state = g.snapshot()
    assert set(state) == {"version", "default_policy", "policies", "cache", "stats"}
    assert state["version"] == 1
    state["policies"].clear()
    state["cache"].clear()
    state["stats"]["queries"] = 999
    assert g.cache_entries() == 1
    assert g.policy_for("corp.example").mode == "strip"
    assert g.stats()["queries"] == 0
    clone = guard()
    clone.restore(g.snapshot())
    assert clone.policy_for("corp.example").mode == "strip"
    assert clone.cache_get("corp.example|A|v4|shared", now=10.0) == {"answers": ()}
    assert clone.stats()["queries"] == 0


def test_restore_rejects_malformed_state():
    g = guard()
    g.set_policy("corp.example", mode=ecs.MODE_STRIP)
    good = g.snapshot()
    bad_states = [
        None,
        {},
        dict(good, version=2),
        dict(good, cache=[]),
        dict(good, policies=[]),
        dict(good, stats={"queries": 1}),
    ]
    for bad in bad_states:
        with pytest.raises(ecs.EcsError) as exc:
            g.restore(bad)
        assert exc.value.code == "ECS_SNAPSHOT_INVALID"
    assert g.policy_for("corp.example").mode == "strip"
    assert g.stats() == EMPTY_STATS


def test_concurrent_planning_counts_every_query():
    g = guard()
    errors = []
    barrier = threading.Barrier(16)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            g.plan_query(f"d{index}.example", f"84.16.{index}.1")
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert g.stats()["queries"] == 16
    assert g.stats()["forwarded"] == 16
