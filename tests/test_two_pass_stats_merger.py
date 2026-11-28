import threading

import pytest

import two_pass_stats_merger as tp


def merger(**kwargs):
    return tp.TwoPassStatsMerger(**kwargs)


def entry(qscale=10, bits=1000, complexity=1.0, weight=1.0, scene_cut=False):
    return {"qscale": qscale, "bits": bits, "complexity": complexity,
            "weight": weight, "scene_cut": scene_cut}


def test_add_chunk_rejects_malformed_input():
    inst = merger()
    good = entry()
    bad = [
        ("", 0, [good]),
        ("a", -1, [good]),
        ("a", True, [good]),
        ("a", 0, []),
        ("a", 0, "nope"),
        ("a", 0, [{"qscale": 10, "complexity": 1.0, "weight": 1.0,
                   "scene_cut": False}]),
        ("a", 0, [dict(good, qscale=0)]),
        ("a", 0, [dict(good, bits=-1)]),
        ("a", 0, [dict(good, weight=0)]),
        ("a", 0, [dict(good, scene_cut=1)]),
        ("a", 0, [dict(good, complexity="x")]),
        ("a", 0, [good, "not-a-dict"]),
    ]
    for chunk_id, start_frame, entries in bad:
        with pytest.raises(tp.TwoPassStatsError) as exc:
            inst.add_chunk(chunk_id, start_frame, entries)
        assert exc.value.code == "TP_INVALID_CHUNK"
    assert inst.pending_chunks() == ()


def test_add_chunk_returns_the_accepted_entry_count():
    inst = merger()
    assert inst.add_chunk("a", 0, [entry(11), entry(12), entry(13)]) == 3
    assert inst.add_chunk("b", 10, [entry(21)]) == 1
    assert inst.pending_chunks() == ("a", "b")
    assert inst.stats()["chunks"] == 2


def test_duplicate_chunk_identifier_is_rejected():
    inst = merger()
    inst.add_chunk("a", 0, [entry(11)])
    with pytest.raises(tp.TwoPassStatsError) as exc:
        inst.add_chunk("a", 50, [entry(99)])
    assert exc.value.code == "TP_DUPLICATE_CHUNK"
    assert inst.pending_chunks() == ("a",)
    assert [row.frame for row in inst.merge()] == [0]


def test_merge_remaps_frames_from_start_plus_local_index():
    inst = merger()
    inst.add_chunk("a", 10, [entry(11), entry(12), entry(13)])
    inst.add_chunk("b", 13, [entry(21), entry(22)])
    out = inst.merge()
    assert [(row.frame, row.qscale) for row in out] == [
        (10, 11), (11, 12), (12, 13), (13, 21), (14, 22)]
    assert inst.frame_at(12).qscale == 13
    assert inst.frame_at(41) is None


def test_merge_output_is_ordered_by_global_frame():
    inst = merger()
    inst.add_chunk("a", 0, [entry(11)] * 5)
    inst.add_chunk("b", 5, [entry(21)] * 2)
    inst.add_chunk("c", 7, [entry(31)] * 3)
    out = inst.merge()
    assert [row.frame for row in out] == list(range(10))
    assert all(out[index].frame < out[index + 1].frame
               for index in range(len(out) - 1))
    assert inst.entry_count() == 10


def test_merge_entries_expose_frame_stat_fields():
    inst = merger()
    inst.add_chunk("a", 0, [entry(qscale=7, bits=321, complexity=2.5,
                                  weight=1.5, scene_cut=False)])
    row = inst.merge()[0]
    assert isinstance(row, tp.FrameStat)
    assert (row.frame, row.qscale, row.bits) == (0, 7, 321)
    assert row.complexity == 2.5
    assert row.weight == 1.5
    assert row.scene_cut is False
    assert row.interpolated is False


def test_merge_is_idempotent():
    inst = merger()
    inst.add_chunk("a", 0, [entry(11), entry(12)])
    first = inst.merge()
    second = inst.merge()
    assert first == second
    assert inst.entry_count() == 2
    assert inst.stats()["merges"] == 2
    assert inst.stats()["duplicates"] == 0
    assert inst.stats()["merged"] == 2


def test_duplicate_frame_averages_complexity_by_weight():
    inst = merger()
    inst.add_chunk("a", 238, [entry(12, complexity=2.0, weight=1.0)] * 3)
    inst.add_chunk("b", 240, [entry(15, complexity=4.0, weight=3.0)] * 3)
    out = inst.merge()
    assert [row.frame for row in out] == [238, 239, 240, 241, 242]
    duplicate = inst.frame_at(240)
    assert duplicate.complexity == pytest.approx(3.5)
    assert duplicate.weight == pytest.approx(4.0)
    assert inst.stats()["duplicates"] == 1


def test_duplicate_frame_keeps_smaller_qscale_and_larger_bits():
    inst = merger()
    inst.add_chunk("a", 0, [entry(qscale=10, bits=1000), entry(qscale=10, bits=1000)])
    inst.add_chunk("b", 1, [entry(qscale=4, bits=1200), entry(qscale=4, bits=900)])
    out = inst.merge()
    assert [(row.frame, row.qscale, row.bits) for row in out] == [
        (0, 10, 1000), (1, 4, 1200), (2, 4, 900)]


def test_merged_ranges_join_overlapping_chunks():
    inst = merger()
    inst.add_chunk("a", 0, [entry(11)] * 4)
    inst.add_chunk("b", 2, [entry(12)] * 4)
    inst.add_chunk("c", 20, [entry(13)] * 2)
    assert inst.merged_ranges() == ((0, 6), (20, 22))


def test_entry_cap_rejects_instead_of_truncating():
    inst = merger(max_entries=3)
    inst.add_chunk("a", 0, [entry(11)] * 4)
    with pytest.raises(tp.TwoPassStatsError) as exc:
        inst.merge()
    assert exc.value.code == "TP_STATS_OVERFLOW"
    assert inst.entry_count() == 0
    assert inst.merged_ranges() == ((0, 4),)


def test_snapshot_roundtrip_preserves_chunks_and_ranges():
    inst = merger()
    inst.add_chunk("a", 0, [entry(11), entry(12), entry(13)])
    inst.add_chunk("b", 3, [entry(21), entry(22), entry(23)])
    expected = inst.merge()
    state = inst.snapshot()

    clone = merger(max_entries=100)
    clone.restore(state)
    assert clone.merged_ranges() == ((0, 6),)
    assert clone.pending_chunks() == ("a", "b")
    assert clone.merge() == expected
    assert clone.stats()["merges"] == 1

    state.pop("chunks")
    assert inst.pending_chunks() == ("a", "b")


def test_restore_rejects_malformed_state_without_mutating():
    inst = merger()
    inst.add_chunk("a", 0, [entry(11)])
    good = inst.snapshot()
    bad_states = [
        None,
        {},
        dict(good, version=2),
        dict(good, chunks="x"),
        dict(good, ranges=[(0,)]),
        dict(good, max_entries=0),
        dict(good, counters={}),
    ]
    for bad in bad_states:
        with pytest.raises(tp.TwoPassStatsError) as exc:
            inst.restore(bad)
        assert exc.value.code == "TP_SNAPSHOT_INVALID"
    assert inst.pending_chunks() == ("a",)
    assert inst.merged_ranges() == ((0, 1),)


def test_drop_chunk_removes_coverage_before_merge():
    inst = merger()
    inst.add_chunk("a", 0, [entry(11), entry(12)])
    inst.add_chunk("b", 2, [entry(21)])
    assert inst.drop_chunk("a") == 2
    assert inst.pending_chunks() == ("b",)
    assert inst.merged_ranges() == ((2, 3),)
    assert [row.frame for row in inst.merge()] == [2]
    assert inst.drop_chunk("a") == 0


def test_concurrent_chunk_registration_produces_one_table():
    inst = merger()
    errors = []

    def worker(index):
        try:
            inst.add_chunk("chunk-%02d" % index, index * 10,
                           [entry(10 + index)] * 10)
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    out = inst.merge()
    assert [row.frame for row in out] == list(range(80))
    assert len({row.frame for row in out}) == 80
    assert inst.merged_ranges() == ((0, 80),)
