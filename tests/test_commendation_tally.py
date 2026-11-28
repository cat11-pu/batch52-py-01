import copy
import threading

import pytest

import commendation_tally as ct


def tally(**kwargs):
    return ct.CommendationTally(**kwargs)


def award(t, count, *, target="target", match="m-1", kind="team", start=0.0):
    for index in range(count):
        t.commend(match_id=match, source_id=f"src-{index}", target_id=target,
                  kind=kind, now=start + index)


def test_single_commendation_awards_base_points():
    t = tally()
    record = t.commend(match_id="m-1", source_id="a", target_id="b",
                       kind="team", now=10.0)
    assert record.match_id == "m-1"
    assert record.source_id == "a"
    assert record.target_id == "b"
    assert record.kind == "team"
    assert record.points == 10.0
    assert record.mutual is False
    assert record.at == 10.0
    assert t.honor_points("b") == 10.0
    assert t.honor_points("a") == 0.0
    assert t.honor_level("b") == "bronze"
    assert t.stats()["commendations"] == 1


def test_self_commendation_is_refused():
    t = tally()
    with pytest.raises(ct.CommendationError) as exc:
        t.commend(match_id="m-1", source_id="a", target_id="a", now=0.0)
    assert exc.value.code == "COMMEND_SELF"
    assert t.honor_points("a") == 0.0
    assert t.stats()["commendations"] == 0


def test_duplicate_commendation_in_same_match_is_refused():
    t = tally()
    t.commend(match_id="m-1", source_id="a", target_id="b", now=0.0)
    with pytest.raises(ct.CommendationError) as exc:
        t.commend(match_id="m-1", source_id="a", target_id="b", now=1.0)
    assert exc.value.code == "COMMEND_DUPLICATE"
    assert t.honor_points("b") == 10.0
    assert t.stats()["duplicates_rejected"] == 1


def test_per_match_limit_counts_each_target():
    t = tally()
    for index in range(3):
        t.commend(match_id="m-1", source_id="a", target_id=f"t-{index}",
                  now=float(index))
    with pytest.raises(ct.CommendationError) as exc:
        t.commend(match_id="m-1", source_id="a", target_id="t-3", now=3.0)
    assert exc.value.code == "COMMEND_LIMIT"
    assert t.stats()["commendations"] == 3
    assert t.stats()["limit_rejected"] == 1
    assert t.honor_points("t-3") == 0.0


def test_mutual_commendation_pays_bonus_once():
    t = tally()
    first = t.commend(match_id="m-1", source_id="a", target_id="b", now=0.0)
    second = t.commend(match_id="m-1", source_id="b", target_id="a", now=1.0)
    assert first.mutual is False
    assert second.mutual is True
    assert second.points == 15.0
    assert t.honor_points("a") == 15.0
    assert t.honor_points("b") == 15.0
    assert t.stats()["mutual_bonuses"] == 1


def test_invalid_commendation_input_is_refused():
    t = tally()
    bad_rows = [
        dict(match_id="", source_id="a", target_id="b"),
        dict(match_id="m-1", source_id="   ", target_id="b"),
        dict(match_id="m-1", source_id="a", target_id=""),
        dict(match_id="m-1", source_id="a", target_id="b", kind="random"),
    ]
    for row in bad_rows:
        with pytest.raises(ct.CommendationError) as exc:
            t.commend(now=0.0, **row)
        assert exc.value.code == "COMMEND_INVALID"
    assert t.honor_points("b") == 0.0
    assert t.stats()["commendations"] == 0


def test_honor_levels_follow_point_thresholds():
    t = tally()
    assert t.honor_level("nobody") == "bronze"
    award(t, 2, target="p-silver", match="m-2")
    award(t, 5, target="p-gold", match="m-5")
    award(t, 10, target="p-platinum", match="m-10")
    assert t.honor_points("p-silver") == 20.0
    assert t.honor_level("p-silver") == "silver"
    assert t.honor_level("p-gold") == "gold"
    assert t.honor_level("p-platinum") == "platinum"


def test_week_roll_decays_once_per_week():
    t = tally()
    t.commend(match_id="m-1", source_id="a", target_id="b", now=0.0)
    t.commend(match_id="m-1", source_id="b", target_id="a", now=1.0)
    assert t.honor_points("a") == 15.0
    assert t.roll_week(now="2026-11-04T00:00:00+00:00") == 0
    assert t.honor_points("a") == 15.0
    assert t.roll_week(now="2026-11-11T00:00:00+00:00") == 1
    assert t.honor_points("a") == 7.5
    assert t.roll_week(now="2026-11-12T00:00:00+00:00") == 0
    assert t.honor_points("a") == 7.5
    assert t.stats()["weeks_rolled"] == 1


def test_penalty_floors_at_zero_and_demotes():
    t = tally()
    award(t, 2, target="p1", match="m-1")
    assert t.honor_level("p1") == "silver"
    assert t.apply_penalty(player_id="p1", points=5.0) == 15.0
    assert t.honor_level("p1") == "bronze"
    assert t.apply_penalty(player_id="p1", points=100.0) == 0.0
    assert t.honor_level("p1") == "bronze"
    assert t.stats()["penalties"] == 2


def test_history_returns_received_records_in_order():
    t = tally()
    t.commend(match_id="m-1", source_id="a", target_id="b", now=5.0)
    t.commend(match_id="m-1", source_id="c", target_id="b", now=7.0)
    rows = t.history("b")
    assert len(rows) == 2
    assert [row.source_id for row in rows] == ["a", "c"]
    assert [row.points for row in rows] == [10.0, 10.0]
    assert t.history("a") == ()


def test_same_target_in_another_match_is_accepted():
    t = tally()
    t.commend(match_id="m-1", source_id="a", target_id="b", now=0.0)
    t.commend(match_id="m-2", source_id="a", target_id="b", now=60.0)
    assert len(t.history("b")) == 2
    assert t.stats()["commendations"] == 2
    assert t.stats()["duplicates_rejected"] == 0


def test_concurrent_duplicate_commendation_counts_once():
    t = tally()
    successes = []
    errors = []
    barrier = threading.Barrier(8)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            t.commend(match_id="m-1", source_id="a", target_id="b", now=0.0)
            successes.append(index)
        except ct.CommendationError as exc:
            errors.append(exc.code)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(successes) == 1
    assert sorted(errors) == ["COMMEND_DUPLICATE"] * 7
    assert t.honor_points("b") == 10.0
    assert t.stats()["commendations"] == 1


def test_concurrent_distinct_sources_all_count():
    t = tally()
    errors = []
    barrier = threading.Barrier(8)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            t.commend(match_id="m-1", source_id=f"src-{index}",
                      target_id="b", now=float(index))
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert t.honor_points("b") == 80.0
    assert t.stats()["commendations"] == 8


def test_snapshot_is_detached_and_restore_roundtrips():
    t = tally()
    t.commend(match_id="m-1", source_id="a", target_id="b", now=0.0)
    t.commend(match_id="m-1", source_id="b", target_id="a", now=1.0)
    state = t.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "points", "history", "seen",
                             "pair_streak", "week", "stats"}

    state["points"]["a"] = 999.0
    state["stats"]["commendations"] = 99
    assert t.honor_points("a") == 15.0
    assert t.stats()["commendations"] == 2

    clone = tally()
    clone.restore(pristine)
    assert clone.honor_points("a") == 15.0
    assert clone.honor_points("b") == 15.0
    assert len(clone.history("b")) == 1
    assert clone.stats()["commendations"] == 2


def test_restore_rejects_malformed_state():
    t = tally()
    t.commend(match_id="m-1", source_id="a", target_id="b", now=0.0)
    bad_states = [
        None,
        {},
        {"version": 2, "points": {}, "history": {}, "seen": [],
         "pair_streak": {}, "week": None, "stats": {}},
        {"version": 1, "points": [], "history": {}, "seen": [],
         "pair_streak": {}, "week": None, "stats": {}},
        {"version": 1, "points": {}, "history": [], "seen": [],
         "pair_streak": {}, "week": None, "stats": {}},
        {"version": 1, "points": {}, "history": {}, "seen": [],
         "pair_streak": {}, "week": None, "stats": {"commendations": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(ct.CommendationError) as exc:
            t.restore(bad)
        assert exc.value.code == "COMMEND_SNAPSHOT_INVALID"
    assert t.honor_points("b") == 10.0
    assert t.stats()["commendations"] == 1
