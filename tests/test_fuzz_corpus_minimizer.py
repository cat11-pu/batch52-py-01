import copy
import hashlib
import threading

import pytest

import fuzz_corpus_minimizer as fm


def sha(tag):
    return hashlib.sha256(tag.encode()).hexdigest()


A = sha("a")
B = sha("b")
C = sha("c")
D = sha("d")


def minimizer(**kwargs):
    return fm.CorpusMinimizer(**kwargs)


def seed(ev, entries):
    for tag, edges, crash, first_seen in entries:
        ev.add_sample(sha(tag), edges, crash=crash, first_seen=first_seen)


def test_add_sample_normalizes_edges_and_lists_sorted():
    ev = minimizer()
    sample = ev.add_sample(A, [3, 1, 3, 2])
    assert sample == fm.Sample(A, (1, 2, 3), False, False)
    ev.add_sample(B, [5])
    assert [item.sha for item in ev.samples()] == sorted([A, B])
    assert ev.coverage() == (1, 2, 3, 5)
    assert ev.stats()["samples"] == 2


def test_add_sample_rejects_invalid_duplicate_and_edges():
    ev = minimizer()
    for bad_sha in ("xyz", "g" * 64, 123, ""):
        with pytest.raises(fm.FuzzError) as refused:
            ev.add_sample(bad_sha, [1])
        assert refused.value.code == "FUZZ_SAMPLE_INVALID"
    ev.add_sample(A, [1])
    with pytest.raises(fm.FuzzError) as duplicate:
        ev.add_sample(A, [2])
    assert duplicate.value.code == "FUZZ_DUPLICATE_SAMPLE"
    for bad_edges in ([1, "2"], [1, -1], None, "abc", [1, 2.5]):
        with pytest.raises(fm.FuzzError) as refused:
            ev.add_sample(B, bad_edges)
        assert refused.value.code == "FUZZ_EDGE_INVALID"
    assert [item.sha for item in ev.samples()] == [A]


def test_add_sample_enforces_sample_capacity():
    ev = minimizer(max_samples=2)
    ev.add_sample(A, [1])
    ev.add_sample(B, [2])
    with pytest.raises(fm.FuzzError) as refused:
        ev.add_sample(C, [3])
    assert refused.value.code == "FUZZ_CAPACITY_EXCEEDED"
    assert len(ev.samples()) == 2


def test_add_sample_enforces_per_sample_edge_limit():
    ev = minimizer(max_edges_per_sample=2)
    with pytest.raises(fm.FuzzError) as refused:
        ev.add_sample(A, [1, 2, 3])
    assert refused.value.code == "FUZZ_EDGE_LIMIT"
    ev.add_sample(A, [4, 4, 4])
    assert ev.samples()[0].edges == (4,)
    with pytest.raises(fm.FuzzError) as bad_total:
        ev.minimize([1, -1])
    assert bad_total.value.code == "FUZZ_EDGE_INVALID"


def test_minimize_covers_all_edges_and_drops_redundant():
    ev = minimizer()
    seed(ev, [("a", [1, 2, 3], False, False),
              ("b", [1, 2], False, False),
              ("c", [4], False, False)])
    outcome = ev.minimize([1, 2, 3, 4])
    assert sorted(outcome.selected) == sorted([A, C])
    assert outcome.dropped == (B,)
    assert outcome.uncovered == ()
    assert outcome.complete is True
    assert outcome.stopped_reason == "DONE"
    assert ev.result() == outcome.selected
    assert ev.stats() == {"samples": 3, "minimizations": 1, "selected": 2,
                          "dropped": 1, "coverage": 4, "restores": 0}


def test_minimize_reports_uncovered_edges():
    ev = minimizer()
    seed(ev, [("a", [1, 2, 3], False, False),
              ("b", [1, 2], False, False),
              ("c", [4], False, False)])
    outcome = ev.minimize([1, 2, 3, 4, 5])
    assert outcome.uncovered == (5,)
    assert outcome.complete is False
    assert outcome.stopped_reason == "DONE"


def test_explain_reports_selection_and_drop_reasons():
    ev = minimizer()
    seed(ev, [("a", [1, 2, 3], False, False),
              ("b", [1, 2], False, False),
              ("c", [4], False, False)])
    ev.minimize([1, 2, 3, 4])
    assert ev.explain(A) == "SELECTED_COVERAGE"
    assert ev.explain(B) == "DROPPED_COVERED"
    with pytest.raises(fm.FuzzError) as refused:
        ev.explain(D)
    assert refused.value.code == "FUZZ_UNKNOWN_SAMPLE"


def test_result_is_empty_before_first_minimize():
    ev = minimizer()
    ev.add_sample(A, [1])
    assert ev.result() == ()
    assert ev.explain(A) == "UNMINIMIZED"
    assert ev.stats()["selected"] == 0
    assert ev.stats()["dropped"] == 0


def test_minimize_is_idempotent():
    ev = minimizer()
    seed(ev, [("a", [1, 2, 3], False, False),
              ("b", [1, 2], False, False),
              ("c", [4], False, False)])
    first = ev.minimize([1, 2, 3, 4])
    second = ev.minimize([1, 2, 3, 4])
    assert second == first
    assert ev.stats()["minimizations"] == 2


def test_minimize_respects_selection_budget():
    ev = minimizer()
    for index, tag in enumerate(("a", "b", "c", "d"), start=1):
        ev.add_sample(sha(tag), [index])
    outcome = ev.minimize([1, 2, 3, 4], max_selected=2)
    assert len(outcome.selected) == 2
    assert len(outcome.dropped) == 2
    assert len(outcome.uncovered) == 2
    assert outcome.complete is False
    assert outcome.stopped_reason == "BUDGET"
    for bad_budget in (-1, "2", 2.5):
        with pytest.raises(fm.FuzzError) as refused:
            ev.minimize([1, 2, 3, 4], max_selected=bad_budget)
        assert refused.value.code == "FUZZ_BUDGET_INVALID"


def test_remove_sample_updates_index_and_coverage():
    ev = minimizer()
    ev.add_sample(A, [1])
    ev.add_sample(B, [2])
    assert ev.remove_sample(A) is True
    assert ev.remove_sample(A) is False
    assert ev.coverage() == (2,)
    outcome = ev.minimize([1, 2])
    assert outcome.selected == (B,)
    assert outcome.uncovered == (1,)
    assert [item.sha for item in ev.samples()] == [B]


def test_minimize_keeps_crash_sample_with_unique_edges():
    ev = minimizer()
    ev.add_sample(A, [1], crash=True)
    ev.add_sample(B, [2])
    ev.add_sample(C, [1])
    outcome = ev.minimize([1, 2])
    assert sorted(outcome.selected) == sorted([A, B])
    assert outcome.dropped == (C,)
    assert outcome.complete is True
    assert ev.stats()["selected"] == 2


def test_minimize_keeps_first_seen_sample_with_unique_edges():
    ev = minimizer()
    ev.add_sample(A, [1], first_seen=True)
    ev.add_sample(B, [2])
    ev.add_sample(C, [1])
    outcome = ev.minimize([1, 2])
    assert sorted(outcome.selected) == sorted([A, B])
    assert outcome.dropped == (C,)


def test_concurrent_adds_share_one_index():
    ev = minimizer()
    errors = []
    barrier = threading.Barrier(8)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            ev.add_sample(sha(f"tag-{index}"), [index, index + 1])
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(ev.samples()) == 8
    assert ev.stats()["samples"] == 8
    assert ev.coverage() == tuple(range(9))
    assert [item.sha for item in ev.samples()] == sorted(item.sha
                                                         for item in ev.samples())


def test_snapshot_restore_and_invalid_state():
    ev = minimizer()
    seed(ev, [("a", [1, 2, 3], False, False),
              ("b", [1, 2], False, False),
              ("c", [4], False, False)])
    ev.minimize([1, 2, 3, 4])

    state = ev.snapshot()
    pristine = copy.deepcopy(state)
    assert set(state) == {"version", "samples", "selected", "dropped", "stats"}
    state["samples"].clear()
    state["stats"]["minimizations"] = 99
    assert ev.stats()["minimizations"] == 1
    assert len(ev.samples()) == 3

    clone = minimizer()
    clone.restore(pristine)
    assert clone.result() == ev.result()
    assert [item.sha for item in clone.samples()] == sorted([A, B, C])
    assert clone.stats()["minimizations"] == 1
    assert clone.stats()["restores"] == 1
    assert clone.explain(B) == "DROPPED_COVERED"

    bad_states = [
        {},
        {"version": 2, "samples": [], "selected": [], "dropped": [], "stats": {}},
        {"version": 1, "samples": [], "selected": [], "dropped": [],
         "stats": {"samples": 0}},
    ]
    for bad in bad_states:
        with pytest.raises(fm.FuzzError) as refused:
            clone.restore(bad)
        assert refused.value.code == "FUZZ_SNAPSHOT_INVALID"
    assert clone.stats()["restores"] == 1
    assert clone.result() == ev.result()
