import copy
import threading

import pytest

import expedition_dispatch_ledger as ed

T0 = "2026-11-28T09:00:00+00:00"
T300 = "2026-11-28T09:05:00+00:00"
T600 = "2026-11-28T09:10:00+00:00"
T900 = "2026-11-28T09:15:00+00:00"
T3600 = "2026-11-28T10:00:00+00:00"


def ledger(**kwargs):
    return ed.ExpeditionDispatchLedger(**kwargs)


def dispatch(lg, mid="exp-1", party=("alice",), duration=600, reward=300, now=T0):
    return lg.dispatch(mission_id=mid, party=list(party),
                       duration_seconds=duration, reward=reward, now=now)


def test_dispatch_registers_running_mission_and_fatigue():
    lg = ledger()
    mission = dispatch(lg)
    assert mission.mission_id == "exp-1"
    assert mission.party == ("alice",)
    assert mission.duration_seconds == 600
    assert mission.reward == 300
    assert mission.dispatched_at == T0
    assert mission.completes_at == T600
    assert mission.status == "running"
    assert mission.success_chance == 80
    assert mission.roll == 6
    assert lg.mission("exp-1") == mission
    assert lg.active_missions() == ("exp-1",)
    assert lg.hero_busy("alice") is True
    assert lg.hero_busy("bob") is False
    assert lg.fatigue("alice") == 4
    assert lg.fatigue("bob") == 0
    assert lg.stats() == {"dispatched": 1, "succeeded": 0, "failed": 0,
                          "recalled": 0, "reward_paid": 0,
                          "recall_reward_paid": 0, "rest_points": 0}


def test_dispatch_rejects_duplicate_and_malformed_requests():
    lg = ledger()
    dispatch(lg)
    with pytest.raises(ed.ExpeditionError) as exc:
        dispatch(lg)
    assert exc.value.code == "EXPEDITION_DUPLICATE"

    bad_requests = [
        dict(mid="   ", party=["bob"]),
        dict(mid="exp-x", party=[]),
        dict(mid="exp-x", party=["bob", "bob"]),
        dict(mid="exp-x", party=[""]),
        dict(mid="exp-x", party=["bob"], duration=0),
        dict(mid="exp-x", party=["bob"], duration=7201),
        dict(mid="exp-x", party=["bob"], reward=0),
    ]
    for kwargs in bad_requests:
        with pytest.raises(ed.ExpeditionError) as exc:
            dispatch(lg, **kwargs)
        assert exc.value.code == "EXPEDITION_INVALID"

    assert lg.stats()["dispatched"] == 1
    assert lg.active_missions() == ("exp-1",)
    assert lg.hero_busy("bob") is False
    assert lg.fatigue("bob") == 0


def test_dispatch_rejects_busy_hero_and_active_capacity():
    lg = ledger()
    dispatch(lg)
    with pytest.raises(ed.ExpeditionError) as exc:
        dispatch(lg, mid="exp-2", party=["alice", "bob"])
    assert exc.value.code == "EXPEDITION_HERO_BUSY"
    assert lg.hero_busy("bob") is False

    tight = ledger(max_active=1)
    dispatch(tight)
    with pytest.raises(ed.ExpeditionError) as exc:
        dispatch(tight, mid="exp-2", party=["bob"])
    assert exc.value.code == "EXPEDITION_CAPACITY"
    assert tight.active_missions() == ("exp-1",)
    assert tight.stats()["dispatched"] == 1


def test_mission_roll_is_seeded_and_identifier_bound():
    lg = ledger()
    assert lg.mission_roll("exp-1") == 6
    assert lg.mission_roll("exp-1") == 6
    assert lg.mission_roll("doom") == 93
    assert lg.mission_roll("exp-2") != lg.mission_roll("exp-1")
    other = ledger(seed=7)
    assert other.mission_roll("exp-1") == 29
    assert other.mission_roll("exp-1") != lg.mission_roll("exp-1")
    with pytest.raises(ed.ExpeditionError) as exc:
        lg.success_chance("exp-404")
    assert exc.value.code == "EXPEDITION_UNKNOWN"


def test_success_chance_tracks_party_fatigue():
    lg = ledger()
    assert lg.preview_chance(["alice"]) == 80
    mission = dispatch(lg)
    assert mission.success_chance == 80
    lg.complete("exp-1", T600)
    assert lg.fatigue("alice") == 4
    assert lg.preview_chance(["alice", "bob"]) == 72
    second = dispatch(lg, mid="exp-2", duration=600, reward=100, now=T600)
    assert second.success_chance == 72
    assert lg.success_chance("exp-2") == 72
    with pytest.raises(ed.ExpeditionError) as exc:
        lg.preview_chance([])
    assert exc.value.code == "EXPEDITION_INVALID"


def test_complete_success_pays_reward_and_releases_party():
    lg = ledger()
    dispatch(lg, party=("alice", "bob"))
    out = lg.complete("exp-1", T600)
    assert out.mission_id == "exp-1"
    assert out.status == "succeeded"
    assert out.reward_paid == 300
    assert out.chance == 80
    assert out.roll == 6
    assert out.duplicate is False
    assert lg.mission("exp-1").status == "succeeded"
    assert lg.hero_busy("alice") is False
    assert lg.hero_busy("bob") is False
    assert lg.active_missions() == ()
    assert lg.stats() == {"dispatched": 1, "succeeded": 1, "failed": 0,
                          "recalled": 0, "reward_paid": 300,
                          "recall_reward_paid": 0, "rest_points": 0}


def test_complete_failure_pays_nothing():
    lg = ledger()
    dispatch(lg, mid="doom", reward=500)
    out = lg.complete("doom", T600)
    assert out.status == "failed"
    assert out.reward_paid == 0
    assert out.roll == 93
    assert lg.mission("doom").status == "failed"
    assert lg.hero_busy("alice") is False
    assert lg.stats()["failed"] == 1
    assert lg.stats()["succeeded"] == 0
    assert lg.stats()["reward_paid"] == 0


def test_complete_waits_for_due_time_and_replays_idempotently():
    lg = ledger()
    dispatch(lg)
    with pytest.raises(ed.ExpeditionError) as exc:
        lg.complete("exp-1", T300)
    assert exc.value.code == "EXPEDITION_NOT_DUE"
    assert lg.mission("exp-1").status == "running"
    assert lg.hero_busy("alice") is True

    first = lg.complete("exp-1", T600)
    again = lg.complete("exp-1", T900)
    assert again.duplicate is True
    assert again.status == first.status == "succeeded"
    assert again.reward_paid == first.reward_paid == 300
    assert lg.stats()["reward_paid"] == 300
    assert lg.stats()["succeeded"] == 1


def test_recall_pays_partial_reward_and_spends_token():
    lg = ledger()
    dispatch(lg, reward=301)
    out = lg.recall("exp-1", T300)
    assert out.mission_id == "exp-1"
    assert out.status == "cancelled"
    assert out.elapsed_seconds == 300
    assert out.reward_paid == 150
    assert out.tokens_left == 1
    assert lg.mission("exp-1").status == "cancelled"
    assert lg.hero_busy("alice") is False
    assert lg.stats()["recalled"] == 1
    assert lg.stats()["recall_reward_paid"] == 150
    assert lg.stats()["reward_paid"] == 0


def test_recall_requires_token_and_running_mission():
    broke = ledger(recall_tokens=0)
    dispatch(broke)
    with pytest.raises(ed.ExpeditionError) as exc:
        broke.recall("exp-1", T300)
    assert exc.value.code == "EXPEDITION_NO_TOKEN"
    assert broke.mission("exp-1").status == "running"
    assert broke.hero_busy("alice") is True

    with pytest.raises(ed.ExpeditionError) as exc:
        broke.recall("exp-404", T300)
    assert exc.value.code == "EXPEDITION_UNKNOWN"

    lg = ledger()
    dispatch(lg)
    lg.complete("exp-1", T600)
    with pytest.raises(ed.ExpeditionError) as exc:
        lg.recall("exp-1", T600)
    assert exc.value.code == "EXPEDITION_NOT_ACTIVE"
    assert lg.stats()["recalled"] == 0


def test_rest_lowers_fatigue_and_refuses_busy_hero():
    lg = ledger()
    dispatch(lg)
    lg.complete("exp-1", T600)
    assert lg.fatigue("alice") == 4
    assert lg.rest("alice", 3) == 1
    assert lg.rest("alice", 10) == 0
    assert lg.stats()["rest_points"] == 13

    for minutes in (0, -1):
        with pytest.raises(ed.ExpeditionError) as exc:
            lg.rest("alice", minutes)
        assert exc.value.code == "EXPEDITION_INVALID"

    dispatch(lg, mid="exp-2", party=["alice"], now=T600)
    with pytest.raises(ed.ExpeditionError) as exc:
        lg.rest("alice", 5)
    assert exc.value.code == "EXPEDITION_HERO_BUSY"
    assert lg.fatigue("alice") == 4
    assert lg.stats()["rest_points"] == 13


def test_fatigue_is_capped_at_configured_maximum():
    lg = ledger(max_fatigue=5)
    mission = dispatch(lg, duration=3600)
    assert mission.completes_at == T3600
    assert lg.fatigue("alice") == 5
    lg.complete("exp-1", T3600)
    dispatch(lg, mid="exp-2", duration=60, now=T3600)
    assert lg.fatigue("alice") == 5
    assert lg.rest("alice", 10) == 0


def test_snapshot_roundtrip_restores_missions_and_counters():
    lg = ledger()
    dispatch(lg)
    lg.complete("exp-1", T600)
    dispatch(lg, mid="exp-2", party=["bob"], duration=300, reward=120, now=T600)

    state = lg.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "missions", "fatigue", "tokens_left",
                             "stats"}

    state["missions"].clear()
    state["stats"]["dispatched"] = 99
    state["fatigue"]["alice"] = 0
    assert lg.active_missions() == ("exp-2",)
    assert lg.stats()["dispatched"] == 2
    assert lg.fatigue("alice") == 4

    clone = ledger()
    clone.restore(pristine)
    assert clone.mission("exp-1").status == "succeeded"
    assert clone.active_missions() == ("exp-2",)
    assert clone.fatigue("alice") == 4
    assert clone.hero_busy("bob") is True
    assert clone.stats()["reward_paid"] == 300
    assert clone.snapshot()["tokens_left"] == 2


def test_restore_rejects_malformed_state_without_side_effects():
    lg = ledger()
    dispatch(lg)
    bad_states = [
        None,
        {},
        {"version": 2, "missions": [], "fatigue": {}, "tokens_left": 2,
         "stats": {}},
        {"version": 1, "missions": {}, "fatigue": {}, "tokens_left": 2,
         "stats": {}},
        {"version": 1, "missions": [], "fatigue": [], "tokens_left": 2,
         "stats": {}},
        {"version": 1, "missions": [], "fatigue": {}, "tokens_left": 2,
         "stats": {"dispatched": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(ed.ExpeditionError) as exc:
            lg.restore(bad)
        assert exc.value.code == "EXPEDITION_SNAPSHOT_INVALID"

    assert lg.active_missions() == ("exp-1",)
    assert lg.stats()["dispatched"] == 1
    assert lg.fatigue("alice") == 4


def test_concurrent_dispatch_of_same_mission_succeeds_once():
    lg = ledger()
    heroes = [f"hero-{index}" for index in range(8)]
    results = []
    errors = []
    barrier = threading.Barrier(len(heroes))

    def worker(hero):
        try:
            barrier.wait(timeout=5)
            results.append(dispatch(lg, mid="exp-race", party=[hero]))
        except Exception as exc:  # pragma: no cover - collected below
            errors.append(getattr(exc, "code", repr(exc)))

    threads = [threading.Thread(target=worker, args=(hero,)) for hero in heroes]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(results) == 1
    assert errors == ["EXPEDITION_DUPLICATE"] * (len(heroes) - 1)
    assert lg.stats()["dispatched"] == 1
    assert len(lg.active_missions()) == 1
    assert sum(lg.fatigue(hero) for hero in heroes) == 4
