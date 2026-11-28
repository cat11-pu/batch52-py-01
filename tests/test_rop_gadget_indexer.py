import copy

import pytest

import rop_gadget_indexer as rop


def insn(addr, mnemonic, *operands, encoding=b""):
    return rop.Insn(addr=addr, mnemonic=mnemonic, operands=tuple(operands),
                    encoding=encoding)


def indexer(**kwargs):
    return rop.RopGadgetIndexer(**kwargs)


def test_index_section_counts_ret_terminated_windows():
    idx = indexer()
    added = idx.index_section((insn(0x1000, "pop", "rdi"), insn(0x1001, "ret")),
                              base=0x1000)
    assert added == 2
    assert idx.stats()["entries"] == 2


def test_window_not_ending_in_ret_is_ignored():
    idx = indexer()
    assert idx.index_section((insn(0, "pop", "rdi"), insn(1, "nop"))) == 0
    assert idx.query() == ()


def test_normalize_equates_register_variants():
    idx = indexer()
    left = idx.normalize((insn(0, "pop", "rdi"), insn(1, "ret")))
    right = idx.normalize((insn(0, "pop", "rax"), insn(1, "ret")))
    assert left == right


def test_normalize_keeps_mnemonic_difference():
    idx = indexer()
    left = idx.normalize((insn(0, "pop", "rdi"), insn(1, "ret")))
    right = idx.normalize((insn(0, "push", "rdi"), insn(1, "ret")))
    assert left != right


def test_duplicate_gadget_keeps_lowest_address_and_counts():
    idx = indexer()
    idx.index_section((
        insn(0x100, "pop", "rdi"), insn(0x101, "ret"),
        insn(0x200, "pop", "rdi"), insn(0x201, "ret"),
    ))
    entries = idx.query()
    assert len(entries) == 2
    assert (entries[0].addr, entries[0].count) == (0x100, 2)
    assert (entries[1].addr, entries[1].count) == (0x101, 2)


def test_count_tracks_three_occurrences():
    idx = indexer()
    idx.index_section((
        insn(0, "pop", "rdi"), insn(1, "ret"),
        insn(10, "pop", "rdi"), insn(11, "ret"),
        insn(20, "pop", "rdi"), insn(21, "ret"),
    ))
    entries = idx.query()
    assert entries[0].count == 3
    assert entries[1].count == 3


def test_query_filters_by_effects():
    idx = indexer()
    idx.index_section((insn(0x10, "pop", "rdi"), insn(0x11, "ret")))
    out = idx.query(effects=("pop:rdi",))
    assert len(out) == 1
    assert out[0].effects == frozenset({"pop:rdi", "ret"})
    assert idx.query(effects=("write:mem",)) == ()


def test_query_returns_all_entries_sorted_by_address():
    idx = indexer()
    idx.index_section((insn(0, "pop", "rdi"), insn(1, "ret"),
                       insn(2, "nop"), insn(3, "ret")))
    addrs = tuple(item.addr for item in idx.query())
    assert len(addrs) == 3
    assert addrs == tuple(sorted(addrs))


def test_query_with_absent_effect_is_empty():
    idx = indexer()
    idx.index_section((insn(0, "pop", "rdi"), insn(1, "ret")))
    assert idx.query(effects=("syscall",)) == ()


def test_pagination_splits_entries():
    idx = indexer(page_size=2)
    idx.index_section((insn(0, "pop", "rdi"), insn(1, "ret"),
                       insn(2, "nop"), insn(3, "ret")))
    assert idx.pages() == 2
    assert len(idx.page(0)) == 2
    assert len(idx.page(1)) == 1


def test_section_size_limit_is_enforced():
    idx = indexer(max_insns_per_section=2)
    with pytest.raises(rop.RopIndexError) as exc:
        idx.index_section((insn(0, "pop", "rdi"), insn(1, "nop"), insn(2, "ret")))
    assert exc.value.code == "ROP_SECTION_TOO_LARGE"


def test_invalid_instruction_is_rejected():
    idx = indexer()
    with pytest.raises(rop.RopIndexError) as exc:
        idx.index_section((insn(-1, "ret"),))
    assert exc.value.code == "ROP_INSN_INVALID"
    with pytest.raises(rop.RopIndexError) as exc:
        idx.index_section((insn(0, ""),))
    assert exc.value.code == "ROP_INSN_INVALID"


def test_bad_bytes_unknown_range_raises():
    idx = indexer()
    idx.index_section((insn(0x10, "pop", "rdi", encoding=b"\x5f"),
                       insn(0x11, "ret", encoding=b"\xc3")))
    with pytest.raises(rop.RopIndexError) as exc:
        idx.bad_bytes(0xDEAD, 1)
    assert exc.value.code == "ROP_RANGE_UNKNOWN"


def test_snapshot_is_detached_and_restore_roundtrips():
    idx = indexer()
    idx.index_section((insn(0x100, "pop", "rdi"), insn(0x101, "ret"),
                       insn(0x200, "pop", "rdi"), insn(0x201, "ret")))
    state = idx.snapshot()
    assert set(state) == {"version", "entries", "stats"}
    pristine = copy.deepcopy(state)

    state["entries"].clear()
    state["stats"]["entries"] = 99
    assert len(idx.query()) == 2
    assert idx.stats()["entries"] == 2

    clone = indexer()
    clone.restore(pristine)
    assert len(clone.query()) == 2
    assert (clone.query()[0].addr, clone.query()[0].count) == (0x100, 2)


def test_restore_rejects_malformed_state_without_touching_live_data():
    idx = indexer()
    idx.index_section((insn(0x100, "pop", "rdi"), insn(0x101, "ret")))
    good_stats = {"entries": 2, "repeats": 0, "overflow": 0,
                  "incomplete": False, "sections": 1}
    bad_states = [
        None,
        {},
        {"version": 2, "entries": [], "stats": good_stats},
        {"version": 1, "entries": "nope", "stats": good_stats},
        {"version": 1, "entries": [], "stats": {}},
    ]
    for bad in bad_states:
        with pytest.raises(rop.RopIndexError) as exc:
            idx.restore(bad)
        assert exc.value.code == "ROP_SNAPSHOT_INVALID"
    assert len(idx.query()) == 2
    assert idx.stats()["entries"] == 2
