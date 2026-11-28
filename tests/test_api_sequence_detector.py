import copy

import pytest

import api_sequence_detector as seq


def event(pid, ts, eid, op, target="*"):
    return seq.Event(pid=pid, ts=ts, event_id=eid, op=op, target=target)


def rule(rule_id="r1", pattern=("create", "write", "delete")):
    return seq.Rule(rule_id=rule_id, pattern=pattern)


def detector(**kwargs):
    return seq.ApiSequenceDetector(**kwargs)


def test_add_rule_returns_index_and_lists_ids():
    det = detector()
    assert det.add_rule(rule("r1", ("open",))) == 0
    assert det.add_rule(rule("r2", ("open", "close"))) == 1
    assert det.rules() == ("r1", "r2")
    assert det.stats()["rules"] == 2


def test_rule_longer_than_limit_is_rejected():
    det = detector(max_rule_len=3)
    with pytest.raises(seq.SequenceError) as exc:
        det.add_rule(rule("r1", ("a", "b", "c", "d")))
    assert exc.value.code == "SEQ_RULE_TOO_LONG"
    assert det.rules() == ()


def test_empty_rule_pattern_is_rejected():
    det = detector()
    with pytest.raises(seq.SequenceError) as exc:
        det.add_rule(rule("r1", ()))
    assert exc.value.code == "SEQ_RULE_INVALID"


def test_complete_chain_in_one_batch_emits_hit():
    det = detector()
    det.add_rule(rule())
    assert det.feed(event(7, 100, "e1", "create")) == ()
    assert det.feed(event(7, 200, "e2", "write")) == ()
    out = det.feed(event(7, 300, "e3", "delete"))
    assert len(out) == 1
    hit = out[0]
    assert (hit.pid, hit.rule_id, hit.first_ts) == (7, "r1", 100)
    assert hit.evidence == ("e1", "e2", "e3")
    assert det.hits(7) == (hit,)


def test_reversed_chain_does_not_hit():
    det = detector()
    det.add_rule(rule())
    for ts, eid, op in ((10, "e1", "delete"), (20, "e2", "write"), (30, "e3", "create")):
        assert det.feed(event(3, ts, eid, op)) == ()
    assert det.hits() == ()


def test_star_wildcard_matches_any_single_op():
    det = detector()
    det.add_rule(rule("r1", ("open", "*", "close")))
    det.feed(event(1, 10, "e1", "open"))
    det.feed(event(1, 20, "e2", "mmap"))
    out = det.feed(event(1, 30, "e3", "close"))
    assert len(out) == 1
    assert out[0].evidence == ("e1", "e2", "e3")


def test_prefix_wildcard_matches_op_family():
    det = detector()
    det.add_rule(rule("r1", ("write*",)))
    out = det.feed(event(1, 10, "e1", "write_file"))
    assert len(out) == 1
    assert out[0].rule_id == "r1"
    assert det.feed(event(1, 20, "e2", "read_file")) == ()


def test_events_from_different_pids_do_not_combine():
    det = detector()
    det.add_rule(rule())
    det.feed(event(1, 10, "e1", "create"))
    det.feed(event(1, 20, "e2", "write"))
    out = det.feed(event(2, 30, "e3", "delete"))
    assert out == ()
    assert len(det.window(1)) == 2
    assert len(det.window(2)) == 1


def test_window_keeps_newest_events_up_to_cap():
    det = detector(max_events_per_pid=3)
    for index in range(5):
        det.feed(event(4, 10 * (index + 1), f"e{index + 1}", "open"))
    win = det.window(4)
    assert tuple(item.event_id for item in win) == ("e3", "e4", "e5")
    assert det.stats()["events"] == 5


def test_unknown_pid_window_and_flush_are_empty():
    det = detector()
    assert det.window(99) == ()
    assert det.flush(99) == ()
    assert det.hits(99) == ()


def test_match_is_pure_and_respects_order():
    det = detector()
    events = (event(1, 10, "e1", "open"), event(1, 20, "e2", "write"))
    assert det.match(rule("r1", ("open", "write")), events) is True
    assert det.match(rule("r2", ("write", "open")), events) is False
    assert det.window(1) == ()


def test_duplicate_rule_id_is_rejected():
    det = detector()
    det.add_rule(rule("r1", ("open",)))
    with pytest.raises(seq.SequenceError) as exc:
        det.add_rule(rule("r1", ("close",)))
    assert exc.value.code == "SEQ_RULE_DUPLICATE"
    assert det.rules() == ("r1",)


def test_same_first_ts_hit_is_reported_once():
    det = detector()
    det.add_rule(rule())
    det.feed(event(5, 100, "e1", "create"))
    det.feed(event(5, 200, "e2", "write"))
    first = det.feed(event(5, 300, "e3", "delete"))
    assert len(first) == 1
    again = det.feed(event(5, 400, "e4", "delete"))
    assert again == ()
    assert len(det.hits(5)) == 1


def test_snapshot_is_detached_and_restore_roundtrips():
    det = detector()
    det.add_rule(rule("r1", ("create",)))
    hit = det.feed(event(1, 50, "e1", "create"))
    assert len(hit) == 1
    state = det.snapshot()
    assert set(state) == {"version", "rules", "windows", "ledger", "stats"}
    pristine = copy.deepcopy(state)

    state["windows"].clear()
    state["stats"]["events"] = 999
    assert len(det.window(1)) == 1
    assert det.stats()["events"] == 1

    clone = seq.ApiSequenceDetector()
    clone.restore(pristine)
    assert clone.rules() == ("r1",)
    assert tuple(item.event_id for item in clone.window(1)) == ("e1",)
    assert len(clone.hits(1)) == 1


def test_restore_rejects_malformed_state_without_touching_live_data():
    det = detector()
    det.add_rule(rule("r1", ("create",)))
    det.feed(event(1, 50, "e1", "create"))
    bad_states = [
        None,
        {},
        {"version": 2, "rules": [], "windows": {}, "ledger": [], "stats": {"events": 0}},
        {"version": 1, "rules": [], "windows": [], "ledger": [], "stats": {"events": 0}},
        {"version": 1, "rules": [], "windows": {}, "ledger": [], "stats": {}},
    ]
    for bad in bad_states:
        with pytest.raises(seq.SequenceError) as exc:
            det.restore(bad)
        assert exc.value.code == "SEQ_SNAPSHOT_INVALID"
    assert det.rules() == ("r1",)
    assert len(det.window(1)) == 1
