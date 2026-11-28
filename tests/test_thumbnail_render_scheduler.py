import threading

import pytest

import thumbnail_render_scheduler as trs

Scheduler = trs.ThumbnailRenderScheduler


def test_request_enqueues_task():
    scheduler = Scheduler()
    request_id = scheduler.request("hero", 1, 0)
    assert isinstance(request_id, str)
    assert request_id
    assert scheduler.task(request_id).state == "pending"
    assert scheduler.pending() == [request_id]


def test_get_miss_returns_none():
    scheduler = Scheduler()
    assert scheduler.get("missing", 1) is None
    assert scheduler.stats()["misses"] == 1


def test_complete_then_get_returns_payload():
    scheduler = Scheduler()
    request_id = scheduler.request("hero", 1)
    scheduler.complete(request_id, b"png-bytes")
    assert scheduler.get("hero", 1) == b"png-bytes"
    assert scheduler.task(request_id).state == "done"
    assert scheduler.stats()["hits"] == 1


def test_complete_unknown_request_rejected():
    scheduler = Scheduler()
    with pytest.raises(trs.SchedulerError) as exc:
        scheduler.complete("no-such-request", b"data")
    assert exc.value.code == "SCHED_UNKNOWN_REQUEST"


def test_invalid_request_rejected():
    scheduler = Scheduler()
    bad_calls = [("", 1, 0), ("hero", 0, 0), ("hero", -1, 0)]
    for asset_id, version, priority in bad_calls:
        with pytest.raises(trs.SchedulerError) as exc:
            scheduler.request(asset_id, version, priority)
        assert exc.value.code == "SCHED_INVALID_REQUEST"


def test_priority_orders_queue():
    scheduler = Scheduler()
    low_first = scheduler.request("a", 1, 1)
    urgent = scheduler.request("b", 1, 5)
    low_second = scheduler.request("c", 1, 1)
    assert scheduler.pending() == [urgent, low_first, low_second]


def test_cancel_removes_pending_by_prefix():
    scheduler = Scheduler()
    hero = scheduler.request("hero", 1)
    portrait = scheduler.request("hero_portrait", 1)
    icon = scheduler.request("icon", 1)
    assert scheduler.cancel("hero") == 2
    assert scheduler.pending() == [icon]
    assert scheduler.task(hero).state == "cancelled"
    assert scheduler.task(portrait).state == "cancelled"


def test_cancel_skips_running_request():
    scheduler = Scheduler()
    request_id = scheduler.request("hero", 1)
    scheduler.begin(request_id)
    assert scheduler.pending() == []
    assert scheduler.cancel("hero") == 0
    assert scheduler.task(request_id).state == "running"


def test_cancel_keeps_completed_cache():
    scheduler = Scheduler()
    request_id = scheduler.request("hero", 1)
    scheduler.complete(request_id, b"cached-image")
    assert scheduler.cancel("hero") == 0
    assert scheduler.get("hero", 1) == b"cached-image"


def test_fail_enters_negative_cache_and_allows_retry():
    scheduler = Scheduler()
    first = scheduler.request("hero", 1)
    scheduler.fail(first, "decode-error")
    assert scheduler.get("hero", 1) is None
    second = scheduler.request("hero", 1)
    assert second != first
    assert scheduler.task(second).state == "pending"


def test_retry_limit_exhausted():
    scheduler = Scheduler(max_attempts=3)
    for _ in range(3):
        request_id = scheduler.request("hero", 1)
        scheduler.fail(request_id, "decode-error")
    with pytest.raises(trs.SchedulerError) as exc:
        scheduler.request("hero", 1)
    assert exc.value.code == "SCHED_RETRY_EXHAUSTED"


def test_budget_evicts_least_recently_used():
    scheduler = Scheduler(byte_budget=1000)
    first = scheduler.request("a", 1)
    scheduler.complete(first, b"a" * 100)
    second = scheduler.request("b", 1)
    scheduler.complete(second, b"b" * 100)
    third = scheduler.request("c", 1)
    scheduler.complete(third, b"c" * 100)
    assert scheduler.get("a", 1) == b"a" * 100
    scheduler.set_budget(250)
    assert scheduler.get("a", 1) == b"a" * 100
    assert scheduler.get("b", 1) is None
    assert scheduler.get("c", 1) == b"c" * 100
    assert scheduler.stats()["evictions"] == 1


def test_budget_validation():
    scheduler = Scheduler()
    with pytest.raises(trs.SchedulerError) as exc:
        scheduler.set_budget(0)
    assert exc.value.code == "SCHED_INVALID_BUDGET"


def test_snapshot_restore_and_detached():
    scheduler = Scheduler()
    cached = scheduler.request("a", 1, 2)
    queued = scheduler.request("b", 1, 1)
    scheduler.complete(cached, b"aaa")
    state = scheduler.snapshot()
    assert set(state) == {"version", "byte_budget", "max_attempts",
                          "tasks", "cache", "negative", "stats"}
    clone = Scheduler()
    clone.restore(state)
    assert clone.get("a", 1) == b"aaa"
    assert clone.pending() == [queued]
    assert clone.task(queued).state == "pending"

    state["cache"].clear()
    assert clone.get("a", 1) == b"aaa"


def test_concurrent_distinct_requests_all_queued():
    scheduler = Scheduler()
    request_ids = []
    errors = []

    def worker(index):
        try:
            request_ids.append(scheduler.request(f"asset{index:02d}", 1))
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,))
               for index in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(request_ids) == 20
    assert len(set(request_ids)) == 20
    assert len(scheduler.pending()) == 20
