import copy
import threading

import pytest

import mqueue_quota_guard as mq

T0 = 500.0


def guard(**kwargs):
    return mq.MqueueQuotaGuard(**kwargs)


def opened(g, namespace="ns1", name="/jobs", **kwargs):
    return g.open_queue(namespace, name, create=True, now=T0, **kwargs)


def test_open_create_and_quota_status():
    g = guard(max_queues_per_namespace=3, max_messages_per_queue=5)
    first = opened(g)
    assert first.namespace == "ns1"
    assert first.name == "/jobs"
    info = g.queue_info("ns1", "/jobs")
    assert info.depth == 0
    assert info.max_messages == 5
    assert info.open_handles == 1
    assert info.notification_id is None
    assert info.created_at == T0
    second = g.open_queue("ns1", "/jobs", now=T0 + 1)
    assert second.handle_id != first.handle_id
    assert g.queue_info("ns1", "/jobs").open_handles == 2
    assert g.list_queues("ns1") == ("/jobs",)
    assert g.quota_status("ns1") == {
        "namespace": "ns1",
        "queues_used": 1,
        "queues_max": 3,
        "messages_used": 0,
        "message_max_per_queue": 5,
    }
    assert g.quota_status("ns9") == {
        "namespace": "ns9",
        "queues_used": 0,
        "queues_max": 3,
        "messages_used": 0,
        "message_max_per_queue": 5,
    }


def test_name_and_namespace_validation():
    g = guard()
    for bad in ("", "a", "/", "/a/b", "/a/", "/a b"):
        with pytest.raises(mq.MqueueError) as exc:
            g.open_queue("ns1", bad, create=True, now=T0)
        assert exc.value.code == mq.CODE_INVALID_NAME
    for bad_namespace in ("", "   ", None):
        with pytest.raises(mq.MqueueError) as exc:
            g.open_queue(bad_namespace, "/jobs", create=True, now=T0)
        assert exc.value.code == mq.CODE_INVALID_REQUEST
    assert g.list_queues("ns1") == ()


def test_open_missing_queue_without_create_fails():
    g = guard()
    with pytest.raises(mq.MqueueError) as exc:
        g.open_queue("ns1", "/missing")
    assert exc.value.code == mq.CODE_NOT_FOUND
    handle = g.open_queue("ns1", "/missing", create=True, now=T0)
    assert handle.name == "/missing"
    assert g.list_queues("ns1") == ("/missing",)


def test_send_and_receive_in_arrival_order():
    g = guard()
    handle = opened(g)
    assert g.send(handle, b"one", now=T0) == 1
    assert g.send(handle, b"two", now=T0) == 2
    assert g.send(handle, b"three", now=T0) == 3
    assert g.queue_info("ns1", "/jobs").depth == 3
    assert g.quota_status("ns1")["messages_used"] == 3
    assert g.receive(handle) == b"one"
    assert g.receive(handle) == b"two"
    assert g.receive(handle) == b"three"
    assert g.queue_info("ns1", "/jobs").depth == 0
    assert g.stats()["sent"] == 3
    assert g.stats()["received"] == 3


def test_message_size_limit_is_exact():
    g = guard(max_message_bytes=8)
    handle = opened(g)
    assert g.send(handle, b"x" * 8, now=T0) == 1
    with pytest.raises(mq.MqueueError) as exc:
        g.send(handle, b"x" * 9, now=T0)
    assert exc.value.code == mq.CODE_MESSAGE_TOO_BIG
    assert g.queue_info("ns1", "/jobs").depth == 1
    assert g.quota_status("ns1")["messages_used"] == 1
    with pytest.raises(mq.MqueueError) as exc:
        g.send(handle, "not-bytes", now=T0)
    assert exc.value.code == mq.CODE_INVALID_REQUEST


def test_receive_on_empty_queue_and_unknown_handle():
    g = guard()
    handle = opened(g)
    with pytest.raises(mq.MqueueError) as exc:
        g.receive(handle)
    assert exc.value.code == mq.CODE_EMPTY
    ghost = mq.QueueHandle(handle_id="h-999", namespace="ns1", name="/jobs")
    with pytest.raises(mq.MqueueError) as exc:
        g.receive(ghost)
    assert exc.value.code == mq.CODE_BAD_HANDLE
    with pytest.raises(mq.MqueueError) as exc:
        g.send(ghost, b"payload", now=T0)
    assert exc.value.code == mq.CODE_BAD_HANDLE


def test_close_handle_lifetime():
    g = guard()
    first = opened(g)
    second = g.open_queue("ns1", "/jobs", now=T0)
    assert g.close_queue(first) == 1
    assert g.queue_info("ns1", "/jobs").open_handles == 1
    assert g.close_queue(second) == 0
    with pytest.raises(mq.MqueueError) as exc:
        g.close_queue(second)
    assert exc.value.code == mq.CODE_BAD_HANDLE
    with pytest.raises(mq.MqueueError) as exc:
        g.send(first, b"late", now=T0)
    assert exc.value.code == mq.CODE_BAD_HANDLE
    info = g.queue_info("ns1", "/jobs")
    assert info.open_handles == 0
    reopened = g.open_queue("ns1", "/jobs", now=T0)
    assert g.queue_info("ns1", "/jobs").open_handles == 1
    assert g.send(reopened, b"alive", now=T0) == 1


def test_destroy_queue_requires_no_open_handles():
    g = guard()
    handle = opened(g)
    g.send(handle, b"a", now=T0)
    g.send(handle, b"b", now=T0)
    with pytest.raises(mq.MqueueError) as exc:
        g.destroy_queue("ns1", "/jobs")
    assert exc.value.code == mq.CODE_BUSY
    g.close_queue(handle)
    removed = g.destroy_queue("ns1", "/jobs")
    assert removed == {"name": "/jobs", "messages_dropped": 2,
                       "notification_cleared": False}
    assert g.list_queues("ns1") == ()
    assert g.quota_status("ns1")["queues_used"] == 0
    with pytest.raises(mq.MqueueError) as exc:
        g.destroy_queue("ns1", "/jobs")
    assert exc.value.code == mq.CODE_NOT_FOUND
    with pytest.raises(mq.MqueueError) as exc:
        g.send(handle, b"late", now=T0)
    assert exc.value.code == mq.CODE_BAD_HANDLE


def test_queue_count_cap_per_namespace():
    g = guard(max_queues_per_namespace=2)
    first = opened(g, name="/a")
    opened(g, name="/b")
    with pytest.raises(mq.MqueueError) as exc:
        opened(g, name="/c")
    assert exc.value.code == mq.CODE_QUEUE_LIMIT
    assert g.list_queues("ns1") == ("/a", "/b")
    assert g.open_queue("ns2", "/a", create=True, now=T0).namespace == "ns2"
    g.close_queue(first)
    g.destroy_queue("ns1", "/a")
    opened(g, name="/c")
    assert g.list_queues("ns1") == ("/b", "/c")


def test_notification_registration_and_replacement():
    g = guard()
    handle = opened(g)
    first = g.register_notification(handle, lambda *args: None)
    assert first.startswith("n-")
    second = g.register_notification(handle, lambda *args: None)
    assert second != first
    assert g.queue_info("ns1", "/jobs").notification_id == second
    with pytest.raises(mq.MqueueError) as exc:
        g.register_notification(handle, "not-callable")
    assert exc.value.code == mq.CODE_INVALID_REQUEST
    assert g.queue_info("ns1", "/jobs").notification_id == second
    assert g.stats()["notifications"] == 2


def test_destroy_namespace_clears_queues_notifications_handles():
    g = guard(max_queues_per_namespace=4)
    h1 = opened(g, name="/a")
    h2 = opened(g, name="/b")
    other = g.open_queue("ns2", "/a", create=True, now=T0)
    g.register_notification(h1, lambda *args: None)
    g.send(h1, b"payload", now=T0)
    removed = g.destroy_namespace("ns1")
    assert removed == {"queues": 2, "messages": 1, "notifications": 1,
                       "handles": 2}
    assert g.list_queues("ns1") == ()
    assert g.quota_status("ns1")["queues_used"] == 0
    assert g.quota_status("ns1")["messages_used"] == 0
    with pytest.raises(mq.MqueueError) as exc:
        g.send(h2, b"gone", now=T0)
    assert exc.value.code == mq.CODE_BAD_HANDLE
    assert g.list_queues("ns2") == ("/a",)
    assert g.send(other, b"keep", now=T0) == 1
    assert g.destroy_namespace("ns1") == {"queues": 0, "messages": 0,
                                          "notifications": 0, "handles": 0}


def test_snapshot_is_detached_and_restore_roundtrips():
    g = guard()
    handle = opened(g)
    g.send(handle, b"first", now=T0)
    g.send(handle, b"second", now=T0)
    assert g.receive(handle) == b"first"
    g.register_notification(handle, lambda *args: None)
    state = g.snapshot()
    assert {"version", "queues", "handles", "counters", "stats"} <= set(state)
    pristine = copy.deepcopy(state)
    state["queues"].clear()
    state["stats"]["sent"] = 99
    assert g.stats()["sent"] == 2
    assert g.receive(handle) == b"second"
    assert g.quota_status("ns1")["messages_used"] == 0

    clone = guard()
    clone.restore(pristine)
    assert clone.list_queues("ns1") == ("/jobs",)
    assert clone.queue_info("ns1", "/jobs").depth == 1
    assert clone.queue_info("ns1", "/jobs").notification_id is not None
    assert clone.stats()["received"] == 1
    clone_handle = clone.open_queue("ns1", "/jobs", now=T0)
    assert clone.receive(clone_handle) == b"second"
    assert clone.stats()["received"] == 2


def test_restore_rejects_malformed_state():
    g = guard()
    handle = opened(g)
    g.send(handle, b"payload", now=T0)
    good = g.snapshot()

    bad_states = [None, {}]
    trimmed = copy.deepcopy(good)
    trimmed.pop("handles")
    bad_states.append(trimmed)
    future = copy.deepcopy(good)
    future["version"] = 2
    bad_states.append(future)
    queues_list = copy.deepcopy(good)
    queues_list["queues"] = []
    bad_states.append(queues_list)
    handles_list = copy.deepcopy(good)
    handles_list["handles"] = []
    bad_states.append(handles_list)
    counters_gap = copy.deepcopy(good)
    counters_gap["counters"].pop("handle")
    bad_states.append(counters_gap)
    stats_gap = copy.deepcopy(good)
    stats_gap["stats"].pop("sent")
    bad_states.append(stats_gap)

    for bad in bad_states:
        with pytest.raises(mq.MqueueError) as exc:
            g.restore(bad)
        assert exc.value.code == mq.CODE_SNAPSHOT_INVALID

    assert g.stats()["sent"] == 1
    assert g.queue_info("ns1", "/jobs").depth == 1
    assert g.list_queues("ns1") == ("/jobs",)


def test_stats_track_operations():
    g = guard()
    handle = opened(g)
    g.send(handle, b"a", now=T0)
    g.send(handle, b"b", now=T0)
    assert g.receive(handle) == b"a"
    g.close_queue(handle)
    g.destroy_queue("ns1", "/jobs")
    with pytest.raises(mq.MqueueError):
        g.receive(handle)
    with pytest.raises(mq.MqueueError):
        g.destroy_queue("ns1", "/jobs")
    assert g.stats() == {
        "opened": 1,
        "sent": 2,
        "received": 1,
        "closed": 1,
        "destroyed": 1,
        "namespaces_destroyed": 0,
        "notifications": 0,
        "refused": 2,
    }


def test_concurrent_open_respects_queue_limit():
    g = guard(max_queues_per_namespace=3)
    barrier = threading.Barrier(8)
    successes = []
    failures = []

    def worker(index):
        try:
            barrier.wait(timeout=5)
            successes.append(g.open_queue("ns1", f"/q{index}", create=True,
                                          now=T0))
        except mq.MqueueError as exc:
            failures.append(exc.code)
        except Exception as exc:  # pragma: no cover - reported through failures
            failures.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(successes) == 3
    assert failures == [mq.CODE_QUEUE_LIMIT] * 5
    assert g.quota_status("ns1")["queues_used"] == 3
    assert len(g.list_queues("ns1")) == 3
