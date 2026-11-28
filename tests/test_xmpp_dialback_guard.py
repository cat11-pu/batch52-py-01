import copy
import threading

import pytest

import xmpp_dialback_guard as xg

NOW = "2026-11-28T09:00:00+00:00"
LATER = "2026-11-28T09:01:00+00:00"
PEER = "a.example"
OTHER = "c.example"
LOCAL = "b.example"


def guard(**kwargs):
    kwargs.setdefault("local_domain", LOCAL)
    return xg.XmppDialbackGuard(**kwargs)


def opened(stream_id="s1", peer=PEER, **kwargs):
    g = guard(**kwargs)
    g.register_domain_key(peer, "key-for-" + peer)
    g.open_stream(stream_id=stream_id, from_domain=peer, to_domain=LOCAL, now=NOW)
    return g


def verified(stream_id="s1", peer=PEER, **kwargs):
    g = opened(stream_id, peer, **kwargs)
    out = g.verify_dialback(stream_id=stream_id, from_domain=peer,
                            to_domain=LOCAL,
                            key=g.expected_key(peer, LOCAL, stream_id),
                            now=LATER)
    assert out.accepted is True
    return g


def test_open_stream_registers_opening_stream():
    g = guard()
    info = g.open_stream(stream_id="s1", from_domain=PEER, to_domain=LOCAL, now=NOW)
    assert isinstance(info, xg.StreamInfo)
    assert (info.local_domain, info.remote_domain, info.stream_id) == (LOCAL, PEER, "s1")
    assert info.state == "opening"
    assert info.authorized is False
    assert info.bytes_in == 0
    assert info.opened_at == NOW
    assert g.stream_state("s1", PEER) == "opening"
    assert g.stats()["streams_opened"] == 1


def test_open_stream_rejects_duplicate_stream_id():
    g = opened()
    with pytest.raises(xg.DialbackError) as exc:
        g.open_stream(stream_id="s1", from_domain=PEER, to_domain=LOCAL, now=LATER)
    assert exc.value.code == "XM_STREAM_DUPLICATE"
    assert len(g.streams_for(PEER)) == 1
    assert g.stats()["streams_opened"] == 1


def test_open_stream_rejects_foreign_domain_and_blank_id():
    g = guard()
    with pytest.raises(xg.DialbackError) as exc:
        g.open_stream(stream_id="s1", from_domain=PEER, to_domain=OTHER, now=NOW)
    assert exc.value.code == "XM_DOMAIN_MISMATCH"
    with pytest.raises(xg.DialbackError) as blank:
        g.open_stream(stream_id="   ", from_domain=PEER, to_domain=LOCAL, now=NOW)
    assert blank.value.code == "XM_REQUEST_INVALID"
    assert g.streams_for(PEER) == []
    assert g.stats()["streams_opened"] == 0


def test_streams_isolated_by_peer_with_same_stream_id():
    g = guard()
    g.register_domain_key(PEER, "key-for-" + PEER)
    g.register_domain_key(OTHER, "key-for-" + OTHER)
    g.open_stream(stream_id="s1", from_domain=PEER, to_domain=LOCAL, now=NOW)
    g.open_stream(stream_id="s1", from_domain=OTHER, to_domain=LOCAL, now=NOW)
    assert g.record_bytes(stream_id="s1", remote_domain=PEER, count=40) == 40
    assert g.record_bytes(stream_id="s1", remote_domain=OTHER, count=7) == 7
    assert g.record_bytes(stream_id="s1", remote_domain=PEER, count=2) == 42
    rows = {info.remote_domain: info.bytes_in for info in g.streams_for(PEER)}
    assert rows == {PEER: 42}
    assert g.streams_for(OTHER)[0].bytes_in == 7
    with pytest.raises(xg.DialbackError) as exc:
        g.record_bytes(stream_id="s1", remote_domain=PEER, count=0)
    assert exc.value.code == "XM_BYTE_COUNT_INVALID"
    assert g.stats()["bytes_in"] == 49


def test_expected_key_is_stable_hex_and_requires_known_domain():
    g = guard()
    g.register_domain_key(PEER, "key-for-" + PEER)
    first = g.expected_key(PEER, LOCAL, "s1")
    second = g.expected_key(PEER, LOCAL, "s1")
    assert first == second
    assert len(first) == 64
    assert first == first.lower()
    int(first, 16)
    with pytest.raises(xg.DialbackError) as exc:
        g.expected_key("z.example", LOCAL, "s1")
    assert exc.value.code == "XM_UNKNOWN_DOMAIN"


def test_verify_dialback_accepts_matching_key():
    g = opened()
    out = g.verify_dialback(stream_id="s1", from_domain=PEER, to_domain=LOCAL,
                            key=g.expected_key(PEER, LOCAL, "s1"), now=LATER)
    assert out.accepted is True
    assert out.code == "XM_DIALBACK_OK"
    assert out.state == "verified"
    assert out.reason == ""
    assert g.stream_state("s1", PEER) == "verified"
    assert g.streams_for(PEER)[0].authorized is True
    assert g.stats()["verified"] == 1
    assert g.stats()["bad_keys"] == 0


def test_verify_dialback_rejects_bad_key():
    g = opened()
    out = g.verify_dialback(stream_id="s1", from_domain=PEER, to_domain=LOCAL,
                            key="0" * 64, now=LATER)
    assert out.accepted is False
    assert out.code == "XM_DIALBACK_BAD_KEY"
    assert out.state == "opening"
    assert out.reason != ""
    assert g.stream_state("s1", PEER) == "opening"
    assert g.streams_for(PEER)[0].authorized is False
    assert g.stats()["bad_keys"] == 1
    assert g.stats()["verified"] == 0


def test_verify_unknown_stream_raises():
    g = guard()
    g.register_domain_key(PEER, "key-for-" + PEER)
    with pytest.raises(xg.DialbackError) as exc:
        g.verify_dialback(stream_id="ghost", from_domain=PEER, to_domain=LOCAL,
                          key=g.expected_key(PEER, LOCAL, "ghost"))
    assert exc.value.code == "XM_STREAM_UNKNOWN"


def test_accept_stanza_after_verification_counts():
    g = verified()
    assert g.accept_stanza(stream_id="s1", remote_domain=PEER,
                           stanza={"kind": "message", "id": "m1"}, now=LATER) == 1
    assert g.accept_stanza(stream_id="s1", remote_domain=PEER,
                           stanza={"kind": "iq", "id": "q1"}, now=LATER) == 2
    assert g.accept_stanza(stream_id="s1", remote_domain=PEER,
                           stanza={"kind": "presence"}, now=LATER) == 3
    assert g.stats()["stanzas_accepted"] == 3


def test_accept_stanza_rejects_unknown_kind():
    g = verified()
    with pytest.raises(xg.DialbackError) as exc:
        g.accept_stanza(stream_id="s1", remote_domain=PEER,
                        stanza={"kind": "chat", "id": "x1"}, now=LATER)
    assert exc.value.code == "XM_STANZA_INVALID"
    with pytest.raises(xg.DialbackError) as missing:
        g.accept_stanza(stream_id="s1", remote_domain=PEER, stanza={}, now=LATER)
    assert missing.value.code == "XM_STANZA_INVALID"
    assert g.stats()["stanzas_accepted"] == 0


def test_close_stream_is_idempotent():
    g = opened()
    assert g.close_stream("s1", PEER) is True
    assert g.stream_state("s1", PEER) == "closed"
    assert g.close_stream("s1", PEER) is False
    assert g.streams_for(PEER) == []
    assert g.stats()["streams_closed"] == 1


def test_peer_stream_cap_counts_only_live_streams():
    g = guard(max_streams_per_peer=2)
    g.register_domain_key(PEER, "key-for-" + PEER)
    g.open_stream(stream_id="s1", from_domain=PEER, to_domain=LOCAL, now=NOW)
    g.open_stream(stream_id="s2", from_domain=PEER, to_domain=LOCAL, now=NOW)
    with pytest.raises(xg.DialbackError) as exc:
        g.open_stream(stream_id="s3", from_domain=PEER, to_domain=LOCAL, now=NOW)
    assert exc.value.code == "XM_STREAM_LIMIT"
    assert [info.stream_id for info in g.streams_for(PEER)] == ["s1", "s2"]
    assert g.close_stream("s1", PEER) is True
    g.open_stream(stream_id="s3", from_domain=PEER, to_domain=LOCAL, now=NOW)
    assert [info.stream_id for info in g.streams_for(PEER)] == ["s2", "s3"]


def test_snapshot_is_detached_and_restore_roundtrips():
    g = opened()
    g.record_bytes(stream_id="s1", remote_domain=PEER, count=40)
    g.open_stream(stream_id="s2", from_domain=PEER, to_domain=LOCAL, now=NOW)
    g.verify_dialback(stream_id="s1", from_domain=PEER, to_domain=LOCAL,
                      key=g.expected_key(PEER, LOCAL, "s1"), now=LATER)
    state = g.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "streams", "keys", "counters"}

    state["streams"].clear()
    state["counters"]["verified"] = 999
    assert g.stats()["verified"] == 1
    assert g.streams_for(PEER)[0].bytes_in == 40

    clone = guard()
    clone.restore(pristine)
    assert clone.stream_state("s1", PEER) == "verified"
    assert [info.stream_id for info in clone.streams_for(PEER)] == ["s1", "s2"]
    assert clone.streams_for(PEER)[0].bytes_in == 40
    assert clone.stats()["bytes_in"] == 40
    assert clone.stats()["verified"] == 1
    assert clone.expected_key(PEER, LOCAL, "s1") == g.expected_key(PEER, LOCAL, "s1")


def test_restore_rejects_malformed_state():
    g = opened()
    bad_states = [
        None,
        {},
        {"version": 2, "streams": [], "keys": {}, "counters": {}},
        {"version": 1, "streams": "nope", "keys": {}, "counters": {}},
        {"version": 1, "streams": [], "keys": [], "counters": {}},
        {"version": 1, "streams": [], "keys": {}, "counters": []},
    ]
    for bad in bad_states:
        with pytest.raises(xg.DialbackError) as exc:
            g.restore(bad)
        assert exc.value.code == "XM_SNAPSHOT_INVALID"
    assert g.stats()["streams_opened"] == 1
    assert g.stream_state("s1", PEER) == "opening"


def test_concurrent_open_and_verify_accounting():
    g = guard(max_streams_per_peer=8)
    g.register_domain_key(PEER, "key-for-" + PEER)
    errors = []
    barrier = threading.Barrier(8)

    def worker(index):
        try:
            stream_id = "c-%02d" % index
            barrier.wait(timeout=5)
            g.open_stream(stream_id=stream_id, from_domain=PEER,
                          to_domain=LOCAL, now=NOW)
            out = g.verify_dialback(stream_id=stream_id, from_domain=PEER,
                                    to_domain=LOCAL,
                                    key=g.expected_key(PEER, LOCAL, stream_id),
                                    now=LATER)
            if out.accepted is not True:
                errors.append(out.code)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    rows = g.streams_for(PEER)
    assert len(rows) == 8
    assert all(row.authorized for row in rows)
    assert g.stats() == {"streams_opened": 8, "streams_closed": 0, "verified": 8,
                         "bad_keys": 0, "stanzas_accepted": 0, "bytes_in": 0}
