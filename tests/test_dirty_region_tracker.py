import threading

import pytest

import dirty_region_tracker as drt

Rect = drt.Rect


def tracker(width=200, height=200, **kwargs):
    return drt.DirtyRegionTracker(width, height, **kwargs)


def test_flush_returns_single_rect_then_clears():
    reg = tracker()
    reg.add_rect("panel", Rect(10, 20, 30, 40))
    assert reg.flush() == [Rect(10, 20, 30, 40)]
    assert reg.flush() == []
    assert reg.pending_count() == 0


def test_overlapping_rects_merge_to_bounding_box():
    reg = tracker()
    reg.add_rect("a", Rect(0, 0, 10, 10))
    reg.add_rect("b", Rect(5, 5, 10, 10))
    assert reg.flush() == [Rect(0, 0, 15, 15)]


def test_adjacent_rects_merge():
    reg = tracker()
    reg.add_rect("left", Rect(0, 0, 10, 10))
    reg.add_rect("right", Rect(10, 0, 10, 10))
    assert reg.flush() == [Rect(0, 0, 20, 10)]


def test_disjoint_rects_sorted_by_y_then_x():
    reg = tracker()
    reg.add_rect("c", Rect(50, 0, 10, 10))
    reg.add_rect("a", Rect(0, 50, 10, 10))
    reg.add_rect("b", Rect(0, 0, 10, 10))
    assert reg.flush() == [
        Rect(0, 0, 10, 10),
        Rect(50, 0, 10, 10),
        Rect(0, 50, 10, 10),
    ]


def test_duplicate_key_replaces_earlier_rect():
    reg = tracker()
    reg.add_rect("row", Rect(0, 0, 10, 10))
    reg.add_rect("row", Rect(0, 20, 10, 10))
    assert reg.pending_count() == 1
    assert reg.flush() == [Rect(0, 20, 10, 10)]


def test_coverage_uses_union_area():
    reg = tracker(100, 100)
    reg.add_rect("a", Rect(0, 0, 10, 10))
    reg.add_rect("b", Rect(5, 0, 10, 10))
    assert reg.coverage() == pytest.approx(0.015)


def test_scroll_offsets_previously_registered_rects():
    reg = tracker()
    reg.add_rect("row", Rect(0, 10, 20, 5))
    reg.add_scroll(0, -100)
    assert reg.flush() == [Rect(0, -90, 20, 5)]


def test_multiple_scrolls_accumulate():
    reg = tracker()
    reg.add_rect("row", Rect(0, 10, 20, 5))
    reg.add_scroll(0, -30)
    reg.add_scroll(0, -40)
    assert reg.flush() == [Rect(0, -60, 20, 5)]


def test_budget_caps_returned_rect_count():
    reg = tracker(1000, 1000)
    reg.add_rect("a", Rect(0, 0, 10, 10))
    reg.add_rect("b", Rect(400, 0, 10, 10))
    reg.add_rect("c", Rect(0, 400, 10, 10))
    reg.set_budget(2)
    assert reg.budget() == 2
    assert len(reg.flush()) == 2


def test_validation_rejects_bad_inputs():
    with pytest.raises(drt.DirtyRegionError) as exc:
        tracker(0, 100)
    assert exc.value.code == "DIRTY_INVALID_VIEWPORT"

    reg = tracker()
    with pytest.raises(drt.DirtyRegionError) as exc:
        reg.set_budget(0)
    assert exc.value.code == "DIRTY_INVALID_BUDGET"

    with pytest.raises(drt.DirtyRegionError) as exc:
        reg.add_rect("", Rect(0, 0, 10, 10))
    assert exc.value.code == "DIRTY_INVALID_KEY"

    with pytest.raises(drt.DirtyRegionError) as exc:
        reg.add_rect("bad", Rect(0, 0, 0, 10))
    assert exc.value.code == "DIRTY_INVALID_RECT"


def test_stats_counts_frames_and_rects():
    reg = tracker(100, 100)
    reg.add_rect("a", Rect(0, 0, 10, 10))
    reg.add_rect("b", Rect(5, 0, 10, 10))
    reg.flush()
    reg.add_rect("c", Rect(60, 60, 5, 5))
    reg.flush()
    stats = reg.stats()
    assert set(stats) == {"frames", "rects_added", "rects_returned",
                          "merges", "full_redraws"}
    assert stats["frames"] == 2
    assert stats["rects_added"] == 3
    assert stats["rects_returned"] == 2
    assert stats["full_redraws"] == 0


def test_snapshot_restore_preserves_pending():
    reg = tracker()
    reg.add_rect("row", Rect(1, 2, 3, 4))
    state = reg.snapshot()
    assert reg.flush() == [Rect(1, 2, 3, 4)]
    reg.restore(state)
    assert reg.flush() == [Rect(1, 2, 3, 4)]


def test_snapshot_is_detached():
    reg = tracker()
    reg.add_rect("row", Rect(1, 2, 3, 4))
    state = reg.snapshot()
    assert isinstance(state["pending"], list)
    state["pending"].clear()
    assert reg.pending_count() == 1
    assert reg.flush() == [Rect(1, 2, 3, 4)]


def test_restore_rejects_malformed_state():
    reg = tracker(100, 100)
    bad_states = [
        None,
        {},
        {"version": 2, "viewport": [100, 100], "pending": [],
         "scroll": [0, 0], "budget": 8, "stats": {}},
        {"version": 1, "viewport": [100, 100], "pending": "nope",
         "scroll": [0, 0], "budget": 8, "stats": {}},
    ]
    for bad in bad_states:
        with pytest.raises(drt.DirtyRegionError) as exc:
            reg.restore(bad)
        assert exc.value.code == "DIRTY_SNAPSHOT_INVALID"
    assert reg.pending_count() == 0


def test_concurrent_adds_register_every_rect():
    reg = tracker(500, 100)
    errors = []

    def worker(index):
        try:
            reg.add_rect(f"k{index:02d}", Rect(index * 20, 0, 10, 10))
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,))
               for index in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert reg.pending_count() == 12
    assert len(reg.flush()) == 12
