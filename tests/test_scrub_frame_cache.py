import pytest

import scrub_frame_cache as sfc

CacheError = sfc.ScrubCacheError
ScrubFrameCache = sfc.ScrubFrameCache


def cache(budget=1_000_000):
    return ScrubFrameCache(budget_bytes=budget)


def test_put_then_frame_at_returns_payload():
    c = cache()
    c.put_frame("stream-a", 1, 1000, True, b"abc")
    assert c.frame_at("stream-a", 1, 1000) == b"abc"
    assert c.cache_size() == 3


def test_keyframe_before_picks_largest_not_after_target():
    c = cache()
    c.put_frame("stream-a", 1, 0, True, b"k0")
    c.put_frame("stream-a", 1, 1000, True, b"k1")
    c.put_frame("stream-a", 1, 2000, True, b"k2")
    assert c.keyframe_before("stream-a", 1, 2500) == 2000


def test_keyframe_before_exact_hit():
    c = cache()
    c.put_frame("stream-a", 1, 0, True, b"k0")
    c.put_frame("stream-a", 1, 2000, True, b"k2")
    assert c.keyframe_before("stream-a", 1, 2000) == 2000


def test_keyframe_before_empty_cache_is_minus_one():
    c = cache()
    assert c.keyframe_before("missing", 0, 500) == -1


def test_request_on_cached_frame_is_ready():
    c = cache()
    c.put_frame("stream-a", 1, 1000, False, b"frame")
    result = c.request("stream-a", 1, 1000, 0)
    assert result.status == "ready"
    assert result.data == b"frame"
    assert result.time_ms == 1000


def test_request_miss_is_queued_as_pending():
    c = cache()
    result = c.request("stream-a", 1, 5000, -1)
    assert result.status == "pending"
    assert result.time_ms == 5000
    assert result.request_id >= 1
    assert c.pending_count() == 1


def test_request_rejects_bad_direction():
    c = cache()
    with pytest.raises(CacheError):
        c.request("stream-a", 1, 0, 2)


def test_request_rejects_negative_time():
    c = cache()
    with pytest.raises(CacheError):
        c.request("stream-a", 1, -1, 0)


def test_request_rejects_empty_stream():
    c = cache()
    with pytest.raises(CacheError):
        c.request("", 1, 0, 0)


def test_complete_promotes_pending_request():
    c = cache()
    pending = c.request("stream-a", 1, 5000, 1)
    done = c.complete(pending.request_id, b"xyz")
    assert done.status == "ready"
    assert c.frame_at("stream-a", 1, 5000) == b"xyz"
    assert c.pending_count() == 0


def test_cancel_removes_pending_request():
    c = cache()
    pending = c.request("stream-a", 1, 5000, 1)
    assert c.cancel(pending.request_id) is True
    assert c.pending_count() == 0
    assert c.cancel(pending.request_id) is False


def test_budget_evicts_least_recently_used_frame():
    c = cache(budget=300)
    c.put_frame("stream-a", 1, 0, True, b"x" * 100)
    c.put_frame("stream-a", 1, 100, False, b"y" * 100)
    c.put_frame("stream-a", 1, 200, False, b"z" * 100)
    assert c.frame_at("stream-a", 1, 0) == b"x" * 100
    c.put_frame("stream-a", 1, 300, False, b"w" * 100)
    assert c.frame_at("stream-a", 1, 100) is None
    assert c.frame_at("stream-a", 1, 0) is not None
    assert c.frame_at("stream-a", 1, 200) is not None


def test_budget_is_respected_after_writes():
    c = cache(budget=250)
    for index in range(5):
        c.put_frame("stream-a", 1, index * 100, False, b"q" * 100)
    assert c.cache_size() <= 250


def test_request_pins_decode_path_frames():
    c = cache(budget=1_000_000)
    c.put_frame("stream-a", 1, 0, True, b"k" * 100)
    c.put_frame("stream-a", 1, 100, False, b"a" * 100)
    c.put_frame("stream-a", 1, 200, False, b"b" * 100)
    result = c.request("stream-a", 1, 200, 1)
    assert result.status == "ready"
    assert c.pinned_count() == 3
    c.set_budget(0)
    assert c.frame_at("stream-a", 1, 0) is not None
    assert c.cache_size() == 300


def test_snapshot_restore_preserves_cached_frames():
    c = cache()
    c.put_frame("stream-a", 1, 0, True, b"aaa")
    c.put_frame("stream-a", 1, 100, False, b"bbb")
    state = c.snapshot()
    clone = ScrubFrameCache()
    clone.restore(state)
    assert clone.frame_at("stream-a", 1, 0) == b"aaa"
    assert clone.frame_at("stream-a", 1, 100) == b"bbb"
    assert clone.cache_size() == 6
