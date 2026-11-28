import copy
import threading

import pytest

import protocol_fuzz_sequencer as ps

STATES = ["IDLE", "GREETED", "AUTHED", "LOGGED_IN"]
TRANSITIONS = {
    "IDLE": {"HELLO": "GREETED", "AUTH": "AUTHED"},
    "GREETED": {"AUTH": "AUTHED"},
    "AUTHED": {"LOGIN": "LOGGED_IN"},
    "LOGGED_IN": {"LOGOUT": "IDLE"},
}


def sequencer(**kwargs):
    return ps.ProtocolFuzzSequencer(**kwargs)


def loaded(**kwargs):
    seq = sequencer(**kwargs)
    seq.load_model(STATES, TRANSITIONS, version=1)
    return seq


def test_load_model_reports_states_and_edges():
    seq = sequencer()
    info = seq.load_model(STATES, TRANSITIONS, version=2)
    assert isinstance(info, ps.ModelInfo)
    assert info.version == 2
    assert info.states == tuple(STATES)
    assert info.start_state == "IDLE"
    assert info.edge_count == 5
    assert seq.model().version == 2
    assert seq.stats()["models_loaded"] == 1


def test_load_model_rejects_invalid_definitions():
    seq = loaded()
    bad_models = [
        ([], {}),
        (["IDLE", "IDLE"], {}),
        (["IDLE", " "], {}),
        (["IDLE"], {"IDLE": {"GO": "NOWHERE"}}),
        (["IDLE"], {"IDLE": {"   ": "IDLE"}}),
    ]
    for states, transitions in bad_models:
        with pytest.raises(ps.SequencerError) as exc:
            seq.load_model(states, transitions, version=3)
        assert exc.value.code == "SEQ_MODEL_INVALID"
    with pytest.raises(ps.SequencerError) as version_exc:
        seq.load_model(STATES, TRANSITIONS, version=0)
    assert version_exc.value.code == "SEQ_MODEL_INVALID"
    assert seq.model().version == 1
    assert seq.model().edge_count == 5
    assert seq.stats()["models_loaded"] == 1


def test_next_message_cycles_sorted_messages():
    seq = loaded()
    seq.open_session("s1")
    assert seq.next_message("s1") == "AUTH"
    assert seq.next_message("s1") == "HELLO"
    assert seq.next_message("s1") == "AUTH"
    assert seq.next_message("s1", "GREETED") == "AUTH"
    assert seq.next_message("s1", "LOGGED_IN") == "LOGOUT"


def test_next_message_rejects_unknown_state_and_session():
    seq = loaded()
    seq.open_session("s1")
    with pytest.raises(ps.SequencerError) as exc:
        seq.next_message("s1", "NOPE")
    assert exc.value.code == "SEQ_UNKNOWN_STATE"
    with pytest.raises(ps.SequencerError) as ghost:
        seq.next_message("ghost")
    assert ghost.value.code == "SEQ_SESSION_UNKNOWN"


def test_open_session_validates_id_and_capacity():
    seq = sequencer(max_sessions=2)
    with pytest.raises(ps.SequencerError) as no_model:
        seq.open_session("s1")
    assert no_model.value.code == "SEQ_NO_MODEL"
    seq.load_model(STATES, TRANSITIONS)
    first = seq.open_session("s1")
    assert (first.session_id, first.state, first.messages_sent) == ("s1", "IDLE", 0)
    assert first.connected is True
    assert first.exhausted is False
    with pytest.raises(ps.SequencerError) as dup:
        seq.open_session("s1")
    assert dup.value.code == "SEQ_SESSION_EXISTS"
    seq.open_session("s2")
    with pytest.raises(ps.SequencerError) as full:
        seq.open_session("s3")
    assert full.value.code == "SEQ_SESSION_LIMIT"
    with pytest.raises(ps.SequencerError) as blank:
        seq.open_session("  ")
    assert blank.value.code == "SEQ_SESSION_INVALID"


def test_apply_response_advances_and_covers_edge():
    seq = loaded()
    seq.open_session("s1")
    message = seq.next_message("s1")
    result = seq.apply_response("s1", "IDLE", 200)
    assert result.action == "ADVANCE"
    assert result.from_state == "IDLE"
    assert result.to_state == "AUTHED"
    assert result.message == message
    assert result.code == 200
    assert result.outcome == "response"
    assert seq.session_budget("s1")["messages_sent"] == 1
    cov = seq.coverage()
    assert cov["covered_edges"] == [("IDLE", "AUTH", "AUTHED")]
    assert cov["total_edges"] == 5
    assert cov["ratio"] == 0.2
    assert cov["states_visited"] == ["AUTHED", "IDLE"]


def test_apply_response_stall_keeps_state():
    seq = loaded()
    seq.open_session("s1")
    seq.next_message("s1")
    result = seq.apply_response("s1", "IDLE", 403)
    assert result.action == "STALL"
    assert result.to_state == "IDLE"
    assert seq.stats()["stalls"] == 1
    assert seq.coverage()["covered_edges"] == []
    assert seq.violation("s1") == []


def test_apply_response_server_error_records_violation():
    seq = loaded()
    seq.open_session("s1")
    seq.next_message("s1")
    result = seq.apply_response("s1", "IDLE", 503)
    assert result.action == "ABORT"
    assert result.to_state == "IDLE"
    rows = seq.violation("s1")
    assert len(rows) == 1
    assert rows[0].kind == "SERVER_ERROR"
    assert rows[0].state == "IDLE"
    assert rows[0].code == 503
    assert rows[0].message == "AUTH"
    assert rows[0].index == 1
    assert seq.session_budget("s1")["connected"] is False
    assert seq.stats()["aborts"] == 1
    assert seq.stats()["violations"] == 1


def test_apply_response_requires_pending_message():
    seq = loaded()
    seq.open_session("s1")
    with pytest.raises(ps.SequencerError) as exc:
        seq.apply_response("s1", "IDLE", 200)
    assert exc.value.code == "SEQ_NO_PENDING"
    assert seq.stats()["messages_sent"] == 0


def test_apply_response_rejects_invalid_code_and_outcome():
    seq = loaded()
    seq.open_session("s1")
    seq.next_message("s1")
    for code in (99, 600, "200"):
        with pytest.raises(ps.SequencerError) as exc:
            seq.apply_response("s1", "IDLE", code)
        assert exc.value.code == "SEQ_RESPONSE_INVALID"
    with pytest.raises(ps.SequencerError) as outcome_exc:
        seq.apply_response("s1", "IDLE", 200, outcome="crash")
    assert outcome_exc.value.code == "SEQ_OUTCOME_INVALID"
    assert seq.stats()["messages_sent"] == 0
    assert seq.session_budget("s1")["messages_left"] == 48


def test_message_budget_stops_new_messages():
    seq = loaded(max_messages_per_session=2)
    seq.open_session("s1")
    seq.next_message("s1")
    assert seq.apply_response("s1", "IDLE", 200).action == "ADVANCE"
    seq.next_message("s1", "AUTHED")
    assert seq.apply_response("s1", "AUTHED", 200).action == "ADVANCE"
    with pytest.raises(ps.SequencerError) as exc:
        seq.next_message("s1", "LOGGED_IN")
    assert exc.value.code == "SEQ_MESSAGE_BUDGET"
    budget = seq.session_budget("s1")
    assert budget["messages_sent"] == 2
    assert budget["messages_left"] == 0
    assert budget["exhausted"] is True


def test_session_budget_reports_limits():
    seq = loaded(max_messages_per_session=5, max_reconnects=1)
    seq.open_session("s1")
    budget = seq.session_budget("s1")
    assert set(budget) == {"messages_sent", "messages_left", "reconnects",
                           "reconnects_left", "connected", "exhausted"}
    assert budget["messages_sent"] == 0
    assert budget["messages_left"] == 5
    assert budget["reconnects"] == 0
    assert budget["reconnects_left"] == 1
    assert budget["connected"] is True
    assert budget["exhausted"] is False


def test_snapshot_is_detached_and_restore_roundtrip():
    seq = loaded()
    seq.open_session("s1")
    seq.next_message("s1")
    seq.apply_response("s1", "IDLE", 200)
    seq.open_session("s2")
    state = seq.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "model", "sessions", "counters",
                             "coverage", "sequences"}

    state["sessions"].clear()
    state["counters"]["messages_sent"] = 999
    assert seq.stats()["messages_sent"] == 1
    assert seq.session_budget("s1")["messages_sent"] == 1

    clone = sequencer()
    clone.restore(pristine)
    assert clone.stats()["messages_sent"] == 1
    assert clone.coverage()["ratio"] == 0.2
    assert clone.session_budget("s1")["connected"] is True
    assert clone.session_budget("s2")["messages_sent"] == 0
    assert clone.model().version == 1


def test_restore_rejects_malformed_state():
    seq = loaded()
    bad_states = [
        None,
        {},
        {"version": 1, "model": None, "sessions": {}, "counters": {},
         "coverage": {}, "sequences": {}},
        {"version": 1, "model": {"states": "IDLE"}, "sessions": {},
         "counters": {}, "coverage": {}, "sequences": {}},
        {"version": 1, "model": {"states": ["IDLE"], "transitions": [],
                                 "version": 1},
         "sessions": [], "counters": {}, "coverage": {}, "sequences": {}},
    ]
    for bad in bad_states:
        with pytest.raises(ps.SequencerError) as exc:
            seq.restore(bad)
        assert exc.value.code == "SEQ_SNAPSHOT_INVALID"
    assert seq.model().edge_count == 5
    assert seq.stats()["restores"] == 0


def test_concurrent_sessions_share_model_and_counters():
    seq = loaded()
    errors = []
    barrier = threading.Barrier(6)

    def worker(index):
        try:
            session_id = "c-%02d" % index
            barrier.wait(timeout=5)
            seq.open_session(session_id)
            seq.next_message(session_id)
            if seq.apply_response(session_id, "IDLE", 200).action != "ADVANCE":
                errors.append("no-advance")
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert seq.stats()["sessions_opened"] == 6
    assert seq.stats()["messages_sent"] == 6
    assert seq.coverage()["ratio"] == 0.2
    assert seq.coverage()["states_visited"] == ["AUTHED", "IDLE"]
