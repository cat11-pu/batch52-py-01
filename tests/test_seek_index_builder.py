import json
import threading

import pytest

import seek_index_builder as si


def builder(**kwargs):
    return si.SeekIndexBuilder(**kwargs)


def test_add_entry_returns_sorted_insertion_index():
    inst = builder()
    assert inst.add_entry(4000, 8192, 192000, True) == 0
    assert inst.add_entry(0, 0, 0, True) == 0
    assert inst.add_entry(2000, 4096, 96000, True) == 1
    assert [row.time_ms for row in inst.entries()] == [0, 2000, 4000]
    assert inst.entry_count() == 3
    assert inst.duration_ms() == 4000


def test_add_entry_rejects_duplicate_timestamp():
    inst = builder()
    inst.add_entry(1000, 0, 0, True)
    with pytest.raises(si.SeekIndexError) as exc:
        inst.add_entry(1000, 2048, 48000, True)
    assert exc.value.code == "SI_DUPLICATE_TIME"
    assert inst.entry_count() == 1
    assert inst.entries()[0].byte_offset == 0


def test_add_entry_validates_every_field():
    inst = builder()
    bad = [
        (-1, 0, 0, True),
        (1000, -1, 0, True),
        (1000, 0, -1, True),
        (1000, 0, 0, 1),
        (1000, 0, 0, "yes"),
        (True, 0, 0, True),
        (1000.0, 0, 0, True),
    ]
    for args in bad:
        with pytest.raises(si.SeekIndexError) as exc:
            inst.add_entry(*args)
        assert exc.value.code == "SI_INVALID_ENTRY"
    assert inst.entry_count() == 0


def test_locate_returns_the_entry_on_an_exact_hit():
    inst = builder()
    for time_ms, offset in ((0, 0), (2000, 65536), (4000, 131072)):
        inst.add_entry(time_ms, offset, time_ms * 48, True)
    assert inst.locate(0).byte_offset == 0
    hit = inst.locate(2000)
    assert isinstance(hit, si.SeekEntry)
    assert (hit.time_ms, hit.byte_offset, hit.sample_no) == (2000, 65536, 96000)
    assert hit.is_keyframe is True
    assert inst.locate(4000).byte_offset == 131072
    assert inst.stats()["hits"] == 3


def test_locate_on_an_empty_index_returns_none():
    inst = builder()
    assert inst.locate(0) is None
    assert inst.locate(3000) is None
    assert inst.stats()["misses"] == 2


def test_entries_keep_non_keyframes_in_time_order():
    inst = builder()
    inst.add_entry(2000, 4096, 96000, True)
    inst.add_entry(1000, 2048, 48000, False)
    inst.add_entry(0, 0, 0, True)
    rows = inst.entries()
    assert isinstance(rows, tuple)
    assert [row.time_ms for row in rows] == [0, 1000, 2000]
    assert [row.is_keyframe for row in rows] == [True, False, True]


def test_serialize_roundtrip_preserves_version_and_entries():
    inst = builder()
    inst.add_entry(0, 0, 0, True)
    inst.add_entry(2000, 65536, 96000, True)
    inst.add_entry(2500, 70000, 120000, False)
    text = inst.serialize()
    payload = json.loads(text)
    assert payload["version"] == 1
    assert payload["entries"][1]["byte_offset"] == 65536

    clone = builder()
    clone.deserialize(text)
    assert clone.entries() == inst.entries()
    assert clone.entry_count() == 3


def test_deserialize_rejects_broken_payload():
    inst = builder()
    inst.add_entry(1000, 2048, 48000, True)
    bad = [
        "not json",
        "{}",
        '{"version": 2, "entries": []}',
        '{"version": 1, "entries": "x"}',
        '{"version": 1, "entries": [{"time_ms": 0}]}',
        '{"version": 1, "entries": [{"time_ms": 0, "byte_offset": 0, '
        '"sample_no": 0, "is_keyframe": 1}]}',
    ]
    for candidate in bad:
        with pytest.raises(si.SeekIndexError) as exc:
            inst.deserialize(candidate)
        assert exc.value.code == "SI_SERIALIZE_INVALID"
    assert inst.entry_count() == 1
    assert inst.entries()[0].time_ms == 1000


def test_append_live_extends_the_table_in_order():
    inst = builder()
    inst.add_entry(0, 0, 0, True)
    added = inst.append_live([
        {"time_ms": 4000, "byte_offset": 8192, "sample_no": 192000,
         "is_keyframe": True},
        {"time_ms": 5000, "byte_offset": 9000, "sample_no": 240000,
         "is_keyframe": False},
    ])
    assert added == 2
    assert [row.time_ms for row in inst.entries()] == [0, 4000, 5000]
    assert inst.stats()["appends"] == 2


def test_remove_range_drops_entries_and_reports_count():
    inst = builder()
    for time_ms in (0, 1000, 2000, 3000):
        inst.add_entry(time_ms, time_ms * 2, time_ms * 48, True)
    assert inst.remove_range(500, 2500) == 2
    assert [row.time_ms for row in inst.entries()] == [0, 3000]
    assert inst.remove_range(9000, 9500) == 0


def test_entry_cap_evicts_the_oldest_but_keeps_the_first_frame():
    inst = builder(max_entries=3)
    for time_ms in (0, 1000, 2000):
        inst.add_entry(time_ms, time_ms, time_ms * 48, True)
    inst.add_entry(3000, 3000, 144000, True)
    assert [row.time_ms for row in inst.entries()] == [0, 2000, 3000]
    assert inst.entry_count() == 3
    assert inst.stats()["evicted"] == 1


def test_snapshot_roundtrip_restores_table_and_capacity():
    inst = builder(max_entries=5)
    inst.add_entry(0, 0, 0, True)
    inst.add_entry(2000, 65536, 96000, True)
    state = inst.snapshot()
    assert state["max_entries"] == 5

    clone = builder(max_entries=100)
    clone.restore(state)
    assert clone.entries() == inst.entries()
    assert clone.stats() == inst.stats()


def test_restore_rejects_malformed_state_without_mutating():
    inst = builder()
    inst.add_entry(1000, 2048, 48000, True)
    good = inst.snapshot()
    bad_states = [
        None,
        {},
        dict(good, version=2),
        dict(good, entries="x"),
        dict(good, max_entries=0),
        dict(good, counters={}),
    ]
    for bad in bad_states:
        with pytest.raises(si.SeekIndexError) as exc:
            inst.restore(bad)
        assert exc.value.code == "SI_SNAPSHOT_INVALID"
    assert inst.entry_count() == 1
    assert inst.entries()[0].time_ms == 1000


def test_stats_track_inserts_locate_hits_and_misses():
    inst = builder()
    inst.add_entry(0, 0, 0, True)
    inst.add_entry(2000, 4096, 96000, True)
    inst.locate(0)
    inst.locate(2000)
    assert inst.stats() == {"inserts": 2, "appends": 0, "locates": 2,
                            "hits": 2, "misses": 0, "evicted": 0}


def test_concurrent_inserts_keep_the_table_sorted_and_unique():
    inst = builder()
    errors = []

    def worker(index):
        try:
            for step in range(20):
                inst.add_entry(index * 1000 + step * 10, index * 100 + step,
                               step, True)
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    rows = inst.entries()
    assert len(rows) == 120
    assert [row.time_ms for row in rows] == sorted(row.time_ms for row in rows)
    assert len({row.time_ms for row in rows}) == 120
    assert inst.stats()["inserts"] == 120
