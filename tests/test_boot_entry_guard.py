import copy
import threading

import os
import json

import pytest

import boot_entry_guard as beg


def guard(**kwargs):
    return beg.BootEntryGuard(**kwargs)


def test_register_entry_stores_sorted_entries():
    g = guard()
    entry = g.register_entry(2, "rescue", ["quiet"])
    assert (entry.index, entry.title, entry.params) == (2, "rescue", ("quiet",))
    g.register_entry(0, "default", ["root=/dev/sda1", "ro"])
    assert [row.index for row in g.entries()] == [0, 2]
    assert g.entries()[1].title == "rescue"
    assert g.stats() == {"entries": 2, "boots": 0, "successes": 0,
                         "fallback_boots": 0}


def test_duplicate_entry_index_is_rejected():
    g = guard()
    g.register_entry(0, "default")
    with pytest.raises(beg.BootEntryError) as exc:
        g.register_entry(0, "other")
    assert exc.value.code == "BOOT_ENTRY_DUPLICATE"
    assert [row.title for row in g.entries()] == ["default"]


def test_invalid_entry_index_and_title_are_rejected():
    g = guard()
    for index, title in [(-1, "bad"), ("0", "bad"), (1, ""), (1, "   ")]:
        with pytest.raises(beg.BootEntryError) as exc:
            g.register_entry(index, title)
        assert exc.value.code == "BOOT_ENTRY_INVALID"
    assert g.entries() == ()
    assert g.stats()["entries"] == 0


def test_blank_parameter_is_rejected_and_valid_params_keep_order():
    g = guard()
    with pytest.raises(beg.BootEntryError) as exc:
        g.register_entry(0, "default", ["quiet", "  "])
    assert exc.value.code == "BOOT_PARAM_INVALID"
    entry = g.register_entry(0, "default", ["quiet", "root=/dev/sda1", "ro"])
    assert entry.params == ("quiet", "root=/dev/sda1", "ro")
    assert g.validate_params(["quiet", "ro"]) == ("quiet", "ro")


def test_remove_entry_returns_entry_and_rejects_unknown_index():
    g = guard()
    g.register_entry(0, "default")
    g.register_entry(1, "rescue")
    removed = g.remove_entry(1)
    assert (removed.index, removed.title) == (1, "rescue")
    with pytest.raises(beg.BootEntryError) as exc:
        g.remove_entry(1)
    assert exc.value.code == "BOOT_ENTRY_UNKNOWN"
    assert [row.index for row in g.entries()] == [0]


def test_set_next_entry_rejects_unknown_index_without_changing_state():
    g = guard()
    g.register_entry(0, "default")
    with pytest.raises(beg.BootEntryError) as exc:
        g.set_next_entry(5)
    assert exc.value.code == "BOOT_ENTRY_UNKNOWN"
    assert g.next_entry() is None


def test_one_shot_selection_is_reported_by_begin_boot():
    g = guard()
    g.register_entry(0, "default")
    g.register_entry(1, "rescue")
    g.register_entry(2, "new-kernel", ["quiet", "root=/dev/nvme0n1p1"])
    g.set_next_entry(2)
    assert g.next_entry() == 2
    decision = g.begin_boot()
    assert decision.index == 2
    assert decision.source == "one_shot"
    assert decision.params == ("quiet", "root=/dev/nvme0n1p1")
    assert decision.failures == 0
    assert g.stats()["boots"] == 1


def test_begin_boot_without_selection_uses_entry_zero():
    g = guard()
    g.register_entry(1, "rescue")
    g.register_entry(0, "default")
    decision = g.begin_boot()
    assert decision.index == 0
    assert decision.source == "default"
    assert decision.params == ()


def test_begin_boot_without_entries_fails_cleanly():
    g = guard()
    with pytest.raises(beg.BootEntryError) as exc:
        g.begin_boot()
    assert exc.value.code == "BOOT_NO_ENTRY"
    assert g.stats()["boots"] == 0


def test_fallback_order_filters_missing_entries_and_dedupes():
    g = guard(fallback_chain=(9, 0, 1, 0))
    g.register_entry(0, "default")
    g.register_entry(1, "rescue")
    assert g.fallback_order() == (0, 1)
    assert guard(fallback_chain=(3, 2)).fallback_order() == ()


def test_mark_success_requires_a_pending_boot_and_updates_history():
    g = guard()
    g.register_entry(0, "default")
    with pytest.raises(beg.BootEntryError) as exc:
        g.mark_success()
    assert exc.value.code == "BOOT_STATE_INVALID"
    g.begin_boot()
    assert g.history() == ({"index": 0, "source": "default", "outcome": "pending"},)
    g.mark_success()
    assert g.history() == ({"index": 0, "source": "default", "outcome": "success"},)
    assert g.failures() == 0
    assert g.stats()["successes"] == 1


def test_environment_file_is_written_before_return_and_reloaded(tmp_path):
    path = tmp_path / "grubenv.json"
    g = guard(env_path=str(path))
    g.register_entry(0, "default")
    g.register_entry(1, "rescue")
    g.register_entry(2, "new-kernel")
    g.set_next_entry(2)
    assert path.exists()
    assert path.stat().st_size > 0
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["next_entry"] == 2
    leftovers = [name for name in os.listdir(tmp_path) if ".tmp" in name]
    assert leftovers == []
    clone = guard(env_path=str(path))
    assert [row.index for row in clone.entries()] == [0, 1, 2]
    assert clone.next_entry() == 2
    assert clone.begin_boot().index == 2


def test_snapshot_is_detached_and_restore_roundtrips():
    g = guard()
    g.register_entry(0, "default")
    g.register_entry(1, "rescue")
    g.set_next_entry(1)
    g.begin_boot()
    state = g.snapshot()
    assert set(state) == {"version", "entries", "next_entry", "failures",
                          "history", "stats"}
    saved = copy.deepcopy(state)
    state["entries"].clear()
    state["stats"]["boots"] = 99
    assert g.stats()["boots"] == 1
    clone = guard()
    clone.restore(saved)
    assert [row.index for row in clone.entries()] == [0, 1]
    assert clone.next_entry() == 1
    assert clone.history()[0]["outcome"] == "pending"
    assert clone.stats()["boots"] == 1


def test_restore_rejects_malformed_state_without_touching_live_data():
    g = guard()
    g.register_entry(0, "default")
    g.set_next_entry(0)
    bad_states = [
        None,
        {},
        {"version": 1},
        {"version": 1, "entries": [], "next_entry": None, "failures": 0,
         "history": [], "stats": {"entries": 1, "boots": 0,
                                  "successes": 0, "fallback_boots": 0}},
        {"version": 1, "entries": {}, "next_entry": None, "failures": 0,
         "history": [], "stats": {}},
    ]
    for bad in bad_states:
        with pytest.raises(beg.BootEntryError) as exc:
            g.restore(bad)
        assert exc.value.code == "BOOT_SNAPSHOT_INVALID"
    assert [row.index for row in g.entries()] == [0]
    assert g.next_entry() == 0


def test_concurrent_registration_and_selection_is_lossless():
    g = guard()
    g.register_entry(0, "default")
    errors = []
    barrier = threading.Barrier(8)

    def register(index):
        try:
            barrier.wait(timeout=5)
            g.register_entry(index, f"entry-{index}")
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    def select():
        try:
            barrier.wait(timeout=5)
            g.set_next_entry(1)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=register, args=(index,))
               for index in range(1, 7)]
    threads += [threading.Thread(target=select), threading.Thread(target=select)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert errors == []
    assert [row.index for row in g.entries()] == list(range(7))
    assert g.next_entry() == 1
    assert g.stats()["entries"] == 7
