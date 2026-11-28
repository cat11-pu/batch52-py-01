import copy

import pytest

import udp_reflection_guard as udp

NOW = 1_800_000_000


def guard(**overrides):
    params = dict(ratio=10.0, min_bytes=512,
                  ttl=30, ban_ttl=60, ban_cap=256)
    params.update(overrides)
    return udp.UdpReflectionGuard(**params)


def request(g, service="dns", req_bytes=60, src="192.0.2.10",
            dst="198.51.100.7", sport=53000, dport=53, now=NOW):
    return g.note_request(src=src, dst=dst, sport=sport,
                          dport=dport, service=service,
                          req_bytes=req_bytes, now=now)


def test_constructor_rejects_bad_ratio():
    for bad in [1.0, 0.5, -2.0]:
        with pytest.raises(udp.UdpReflectionError) as exc:
            guard(ratio=bad)
        assert exc.value.code == "UDP_CONFIG"


def test_constructor_rejects_bad_limits():
    with pytest.raises(udp.UdpReflectionError) as exc:
        guard(min_bytes=-1)
    assert exc.value.code == "UDP_CONFIG"
    with pytest.raises(udp.UdpReflectionError) as exc:
        guard(ttl=0)
    assert exc.value.code == "UDP_CONFIG"
    with pytest.raises(udp.UdpReflectionError) as exc:
        guard(ban_cap=0)
    assert exc.value.code == "UDP_CONFIG"


def test_classify_small_response_is_normal():
    g = guard()
    assert g.classify(service="dns", req_bytes=8,
                      resp_bytes=400) == "normal"


def test_classify_ratio_below_threshold_is_normal():
    g = guard()
    assert g.classify(service="dns", req_bytes=100,
                      resp_bytes=600) == "normal"


def test_classify_ratio_at_threshold_is_reflection():
    g = guard()
    assert g.classify(service="dns", req_bytes=100,
                      resp_bytes=1000) == "reflection"
    assert g.classify(service="memcached", req_bytes=50,
                      resp_bytes=499) == "normal"


def test_note_request_issues_unique_tokens():
    g = guard()
    first = request(g)
    second = request(g)
    assert first != second
    assert isinstance(first, str) and first
    assert g.pending_pairs() == 2


def test_note_response_small_pair_not_dropped():
    g = guard()
    token = request(g)
    out = g.note_response(token=token, resp_bytes=400, now=NOW)
    assert out["verdict"] == "normal"
    assert out["drop"] is False
    assert g.pending_pairs() == 0


def test_note_response_amplified_pair_dropped():
    g = guard()
    token = request(g)
    out = g.note_response(token=token, resp_bytes=4000, now=NOW)
    assert out["verdict"] == "reflection"
    assert out["drop"] is True


def test_pair_token_is_single_use():
    g = guard()
    token = request(g)
    g.note_response(token=token, resp_bytes=4000, now=NOW)
    with pytest.raises(udp.UdpReflectionError) as exc:
        g.note_response(token=token, resp_bytes=4000, now=NOW)
    assert exc.value.code == "UDP_PAIR"


def test_expired_pair_is_rejected_and_purged():
    g = guard(ttl=30)
    token = request(g, now=NOW)
    with pytest.raises(udp.UdpReflectionError) as exc:
        g.note_response(token=token, resp_bytes=4000, now=NOW + 31)
    assert exc.value.code == "UDP_PAIR"
    assert g.pending_pairs() == 1
    assert g.expire_pairs(NOW + 31) == 1
    assert g.pending_pairs() == 0
    assert g.expire_pairs(NOW + 31) == 0


def test_unsolicited_large_response_dropped():
    g = guard()
    out = g.note_unsolicited(src="203.0.113.9", dst="192.0.2.10",
                             dport=53000, resp_bytes=4096, now=NOW)
    assert out["verdict"] == "unsolicited"
    assert out["drop"] is True


def test_unsolicited_small_response_allowed():
    g = guard()
    out = g.note_unsolicited(src="203.0.113.9", dst="192.0.2.10",
                             dport=53000, resp_bytes=511, now=NOW)
    assert out["verdict"] == "unsolicited"
    assert out["drop"] is False


def test_stats_count_each_verdict():
    g = guard()
    normal = request(g)
    amplified = request(g, dst="198.51.100.8")
    g.note_response(token=normal, resp_bytes=400, now=NOW)
    g.note_response(token=amplified, resp_bytes=4000, now=NOW)
    g.note_unsolicited(src="203.0.113.9", dst="192.0.2.10",
                       dport=53000, resp_bytes=4096, now=NOW)
    assert g.stats() == {"requests": 2, "responses": 3,
                         "dropped": 2, "allowed": 1}


def test_snapshot_roundtrip_detached():
    g = guard()
    request(g)
    g.note_unsolicited(src="203.0.113.9", dst="192.0.2.10",
                       dport=53000, resp_bytes=4096, now=NOW)
    snap = g.snapshot()
    assert set(snap) == {"version", "pairs", "bans", "stats"}
    pristine = copy.deepcopy(snap)
    snap["pairs"].clear()
    snap["stats"]["requests"] = 999
    assert g.pending_pairs() == 1
    assert g.stats()["requests"] == 1

    clone = guard()
    clone.restore(pristine)
    assert clone.pending_pairs() == 1
    assert clone.stats() == {"requests": 1, "responses": 1,
                             "dropped": 1, "allowed": 0}


def test_restore_rejects_malformed_snapshot():
    g = guard()
    request(g)
    bad_states = [
        None,
        {},
        {"version": 1},
        {"version": 2, "pairs": {}, "bans": {},
         "stats": {"requests": 0, "responses": 0, "dropped": 0, "allowed": 0}},
        {"version": 1, "pairs": [], "bans": {}, "stats": {}},
    ]
    for bad in bad_states:
        with pytest.raises(udp.UdpReflectionError) as exc:
            g.restore(bad)
        assert exc.value.code == "UDP_SNAPSHOT"
    assert g.pending_pairs() == 1
