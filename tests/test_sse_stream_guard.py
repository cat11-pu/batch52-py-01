import copy

import pytest

import sse_stream_guard as sse

NOW = 1_800_000_000


def guard(**overrides):
    params = dict(buffer_limit=1024, max_streams_per_account=4)
    params.update(overrides)
    return sse.SseStreamGuard(**params)


def subscribe(g, sid="s1", account="alice", channel="room",
              expires_in=60, now=NOW):
    return g.subscribe(sid=sid, account=account, channel=channel,
                       token_expires_at=now + expires_in, now=now)


def publish_many(g, values, channel="room"):
    return [g.publish(channel=channel, data=value) for value in values]


def test_publish_assigns_monotonic_sequences_per_channel():
    g = guard()
    assert g.publish(channel="room", data="a") == 1
    assert g.publish(channel="room", data="b") == 2
    assert g.publish(channel="lobby", data="c") == 1
    assert g.latest_seq("room") == 2
    assert g.latest_seq("lobby") == 1


def test_subscribe_starts_at_next_sequence():
    g = guard()
    g.publish(channel="room", data="a")
    out = subscribe(g)
    assert out["sid"] == "s1"
    assert out["account"] == "alice"
    assert out["channel"] == "room"
    assert out["next_seq"] == 2
    assert g.active("s1") is True
    assert g.token_state("s1", now=NOW) == "active"


def test_resume_replays_events_after_last_id():
    g = guard()
    publish_many(g, ["a", "b", "c"])
    subscribe(g)
    out = g.resume(sid="s1", last_id="1", now=NOW)
    assert [event["seq"] for event in out["events"]] == [2, 3]
    assert [event["data"] for event in out["events"]] == ["b", "c"]
    assert out["gap"] is False


def test_resume_at_latest_returns_nothing():
    g = guard()
    publish_many(g, ["a", "b", "c"])
    subscribe(g)
    out = g.resume(sid="s1", last_id="3", now=NOW)
    assert out["events"] == []
    assert out["gap"] is False


def test_resume_rejects_malformed_last_id():
    g = guard()
    publish_many(g, ["a", "b"])
    subscribe(g)
    for bad in ["", "abc", "-3", "2.5"]:
        with pytest.raises(sse.SseStreamError) as exc:
            g.resume(sid="s1", last_id=bad, now=NOW)
        assert exc.value.code == "SSE_LAST_ID"


def test_buffer_evicts_oldest_beyond_limit():
    g = guard(buffer_limit=3)
    publish_many(g, ["a", "b", "c", "d", "e"])
    assert g.buffered("room") == 3
    assert g.oldest_seq("room") == 3
    assert g.latest_seq("room") == 5


def test_poll_walks_cursor_and_counts_deliveries():
    g = guard()
    subscribe(g)
    publish_many(g, ["a", "b"])
    assert [event["data"] for event in g.poll(sid="s1", now=NOW)] == ["a", "b"]
    assert g.poll(sid="s1", now=NOW) == []
    g.publish(channel="room", data="c")
    assert [event["data"] for event in g.poll(sid="s1", now=NOW)] == ["c"]
    assert g.stats() == {"published": 3, "delivered": 3,
                         "resumed": 0, "closed": 0}


def test_stream_limit_per_account():
    g = guard(max_streams_per_account=2)
    subscribe(g, sid="s1")
    subscribe(g, sid="s2")
    with pytest.raises(sse.SseStreamError) as exc:
        subscribe(g, sid="s3")
    assert exc.value.code == "SSE_LIMIT"
    subscribe(g, sid="s4", account="bob")
    assert g.active("s4") is True


def test_duplicate_sid_is_rejected():
    g = guard()
    subscribe(g, sid="s1")
    with pytest.raises(sse.SseStreamError) as exc:
        subscribe(g, sid="s1")
    assert exc.value.code == "SSE_EXISTS"


def test_close_is_idempotent_and_blocks_polling():
    g = guard()
    subscribe(g, sid="s1")
    assert g.close(sid="s1") is True
    assert g.close(sid="s1") is False
    assert g.active("s1") is False
    with pytest.raises(sse.SseStreamError) as exc:
        g.poll(sid="s1", now=NOW)
    assert exc.value.code == "SSE_CLOSED"


def test_token_expiry_closes_after_pending_events():
    g = guard()
    subscribe(g, sid="s1", expires_in=60)
    publish_many(g, ["a", "b"])
    events = g.poll(sid="s1", now=NOW + 120)
    assert [event["data"] for event in events] == ["a", "b"]
    assert g.active("s1") is False
    with pytest.raises(sse.SseStreamError) as exc:
        g.poll(sid="s1", now=NOW + 121)
    assert exc.value.code == "SSE_CLOSED"


def test_refresh_token_keeps_stream_alive():
    g = guard()
    subscribe(g, sid="s1", expires_in=10)
    g.publish(channel="room", data="a")
    g.refresh_token(sid="s1", token_expires_at=NOW + 600, now=NOW + 9)
    assert g.token_state("s1", now=NOW + 11) == "active"
    assert [event["data"] for event in g.poll(sid="s1", now=NOW + 11)] == ["a"]
    assert g.active("s1") is True


def test_streams_hold_independent_cursors():
    g = guard()
    subscribe(g, sid="s1")
    subscribe(g, sid="s2")
    g.publish(channel="room", data="a")
    assert len(g.poll(sid="s1", now=NOW)) == 1
    assert len(g.poll(sid="s2", now=NOW)) == 1
    g.close(sid="s1")
    g.publish(channel="room", data="b")
    assert [event["data"] for event in g.poll(sid="s2", now=NOW)] == ["b"]
    with pytest.raises(sse.SseStreamError) as exc:
        g.poll(sid="s1", now=NOW)
    assert exc.value.code == "SSE_CLOSED"


def test_snapshot_roundtrip_detached():
    g = guard()
    publish_many(g, ["a", "b"])
    subscribe(g, sid="s1")
    snap = g.snapshot()
    assert set(snap) == {"version", "channels", "streams", "stats"}
    pristine = copy.deepcopy(snap)
    snap["channels"].clear()
    snap["stats"]["published"] = 999
    assert g.buffered("room") == 2
    assert g.stats()["published"] == 2

    clone = guard()
    clone.restore(pristine)
    assert clone.buffered("room") == 2
    assert clone.active("s1") is True
    assert clone.stats()["published"] == 2
    assert clone.poll(sid="s1", now=NOW) == []


def test_restore_rejects_malformed_snapshot():
    g = guard()
    publish_many(g, ["a", "b"])
    subscribe(g, sid="s1")
    bad_states = [
        None,
        {},
        {"version": 1},
        {"version": 2, "channels": {}, "streams": {},
         "stats": {"published": 0, "delivered": 0, "resumed": 0, "closed": 0}},
        {"version": 1, "channels": [], "streams": {}, "stats": {}},
    ]
    for bad in bad_states:
        with pytest.raises(sse.SseStreamError) as exc:
            g.restore(bad)
        assert exc.value.code == "SSE_SNAPSHOT"
    assert g.buffered("room") == 2
    assert g.active("s1") is True
