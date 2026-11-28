import copy
import threading

import pytest

import pvp_flag_ledger as pv

T0 = "2026-11-28T09:00:00+00:00"
T30 = "2026-11-28T09:00:30+00:00"
T40 = "2026-11-28T09:00:40+00:00"
T50 = "2026-11-28T09:00:50+00:00"
T59 = "2026-11-28T09:00:59+00:00"
T60 = "2026-11-28T09:01:00+00:00"
T90 = "2026-11-28T09:01:30+00:00"


def ledger(**kwargs):
    return pv.PvpFlagLedger(**kwargs)


def world(lg=None):
    lg = lg or ledger()
    lg.register_player(player_id="alice", faction="red")
    lg.register_player(player_id="bob", faction="blue")
    lg.register_player(player_id="carol", faction="blue")
    return lg


def test_register_player_rejects_duplicate_and_blank_fields():
    lg = ledger()
    lg.register_player(player_id="alice", faction="red")
    with pytest.raises(pv.PvpError) as exc:
        lg.register_player(player_id="alice", faction="blue")
    assert exc.value.code == "PVP_DUPLICATE"
    for kwargs in (dict(player_id="", faction="red"),
                   dict(player_id="dave", faction="")):
        with pytest.raises(pv.PvpError) as exc:
            lg.register_player(**kwargs)
        assert exc.value.code == "PVP_INVALID"


def test_attack_unflagged_enemy_flags_attacker_and_records_dishonor():
    lg = world()
    out = lg.attack(attacker_id="alice", victim_id="bob", now=T0)
    assert out.attacker_id == "alice"
    assert out.victim_id == "bob"
    assert out.flag_expires_at == T60
    assert out.dishonor_added == 5
    assert out.reason == "unflagged_target"

    state = lg.flag_state("alice", T0)
    assert state.flagged is True
    assert state.expires_at == T60
    assert state.source == "self"
    assert lg.flag_state("bob", T0).flagged is False
    assert lg.pending_dishonor("alice") == (5,)
    assert lg.pending_dishonor("bob") == ()


def test_attack_same_faction_is_refused():
    lg = world()
    lg.register_player(player_id="dave", faction="red")
    with pytest.raises(pv.PvpError) as exc:
        lg.attack(attacker_id="alice", victim_id="dave", now=T0)
    assert exc.value.code == "PVP_INVALID"
    assert lg.flag_state("alice", T0).flagged is False
    assert lg.stats()["attacks"] == 0


def test_attack_flagged_enemy_adds_no_dishonor():
    lg = world()
    lg.attack(attacker_id="bob", victim_id="alice", now=T0)
    out = lg.attack(attacker_id="alice", victim_id="bob", now=T30)
    assert out.reason == "flagged_target"
    assert out.dishonor_added == 0
    assert lg.pending_dishonor("alice") == ()
    assert lg.pending_dishonor("bob") == (5,)


def test_flag_expires_at_its_exact_second():
    lg = world()
    lg.attack(attacker_id="alice", victim_id="bob", now=T0)
    assert lg.flag_state("alice", T0).flagged is True
    assert lg.flag_state("alice", T59).flagged is True
    assert lg.flag_state("alice", T60).flagged is False


def test_repeated_attack_renews_flag_from_latest_second():
    lg = world()
    lg.attack(attacker_id="alice", victim_id="bob", now=T0)
    out = lg.attack(attacker_id="alice", victim_id="bob", now=T30)
    assert out.flag_expires_at == T90
    assert lg.flag_state("alice", T60).flagged is True
    assert lg.flag_state("alice", T90).flagged is False


def test_team_flag_propagates_to_members():
    lg = world()
    lg.register_player(player_id="dave", faction="red")
    lg.register_player(player_id="erin", faction="red")
    for player in ("alice", "dave", "erin"):
        lg.join_team(player_id=player, team_id="red-1")

    lg.attack(attacker_id="alice", victim_id="bob", now=T0)
    owner = lg.flag_state("alice", T0)
    assert owner.source == "self"
    for player in ("dave", "erin"):
        state = lg.flag_state(player, T0)
        assert state.flagged is True
        assert state.source == "team"
        assert state.expires_at == T60


def test_team_flag_does_not_touch_outsiders():
    lg = world()
    lg.register_player(player_id="dave", faction="red")
    lg.join_team(player_id="alice", team_id="red-1")
    lg.join_team(player_id="dave", team_id="red-1")
    lg.register_player(player_id="frank", faction="red")
    lg.attack(attacker_id="alice", victim_id="bob", now=T0)
    assert lg.flag_state("dave", T0).flagged is True
    assert lg.flag_state("frank", T0).flagged is False


def test_sanctuary_clears_flag_and_leaving_keeps_it_clear():
    lg = world()
    lg.attack(attacker_id="alice", victim_id="bob", now=T0)
    assert lg.flag_state("alice", T30).flagged is True

    out = lg.enter_sanctuary(player_id="alice", now=T30)
    assert out.player_id == "alice"
    assert out.cleared_flag is True
    assert lg.flag_state("alice", T30).flagged is False

    lg.leave_sanctuary("alice", T30)
    assert lg.flag_state("alice", T40).flagged is False
    assert lg.stats()["sanctuary_entries"] == 1


def test_settle_dishonor_applies_pending_points_once():
    lg = world()
    for _ in range(4):
        lg.attack(attacker_id="alice", victim_id="bob", now=T0)
    assert lg.pending_dishonor("alice") == (5, 5, 5, 5)
    assert lg.honor_score("alice") == 100
    assert lg.dishonor_rank("alice") == "outlaw"

    assert lg.settle_dishonor(player_id="alice", now=T30) == 20
    assert lg.honor_score("alice") == 80
    assert lg.honor_score("bob") == 100
    assert lg.pending_dishonor("alice") == ()
    assert lg.settle_dishonor(player_id="alice", now=T30) == 0
    assert lg.honor_score("alice") == 80
    assert lg.stats()["settled_points"] == 20
    assert lg.stats()["settled_count"] == 4


def test_dishonor_rank_thresholds():
    lg = world()
    assert lg.dishonor_rank("alice") == "clean"
    lg.attack(attacker_id="alice", victim_id="bob", now=T0)
    assert lg.dishonor_rank("alice") == "marked"
    for _ in range(3):
        lg.attack(attacker_id="alice", victim_id="bob", now=T0)
    assert lg.dishonor_rank("alice") == "outlaw"


def test_concurrent_attacks_record_every_dishonor_point():
    lg = world()
    errors = []
    barrier = threading.Barrier(10)

    def worker():
        try:
            barrier.wait(timeout=5)
            lg.attack(attacker_id="alice", victim_id="bob", now=T0)
        except Exception as exc:  # pragma: no cover - aggregated below
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert sum(lg.pending_dishonor("alice")) == 50
    assert lg.stats()["attacks"] == 10
    assert lg.stats()["dishonor_recorded"] == 50


def test_snapshot_roundtrip_preserves_marks_and_scores():
    lg = world()
    lg.register_player(player_id="dave", faction="red")
    lg.join_team(player_id="alice", team_id="red-1")
    lg.join_team(player_id="dave", team_id="red-1")
    lg.attack(attacker_id="alice", victim_id="bob", now=T0)
    lg.attack(attacker_id="alice", victim_id="bob", now=T30)
    lg.settle_dishonor(player_id="alice", now=T40)

    state = lg.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "players", "flags", "teams",
                             "dishonor", "honor", "stats"}

    state["players"].clear()
    state["stats"]["attacks"] = 99
    assert lg.honor_score("alice") == 95
    assert lg.stats()["attacks"] == 2

    clone = ledger()
    clone.restore(pristine)
    assert clone.honor_score("alice") == 95
    assert clone.flag_state("alice", T40).source == "self"
    assert clone.pending_dishonor("alice") == ()
    assert clone.stats()["attacks"] == 2
    assert clone.stats()["settled_points"] == 10
    assert clone.stats()["settled_count"] == 2


def test_restore_rejects_malformed_state_without_touching_live_data():
    lg = world()
    lg.attack(attacker_id="alice", victim_id="bob", now=T0)
    bad_states = [
        None,
        {},
        {"version": 2, "players": {}, "flags": {}, "teams": {}, "dishonor": {},
         "honor": {}, "stats": {}},
        {"version": 1, "players": [], "flags": {}, "teams": {}, "dishonor": {},
         "honor": {}, "stats": {}},
        {"version": 1, "players": {}, "flags": {}, "teams": {}, "dishonor": {},
         "honor": {}, "stats": {"attacks": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(pv.PvpError) as exc:
            lg.restore(bad)
        assert exc.value.code == "PVP_SNAPSHOT_INVALID"
    assert lg.stats()["attacks"] == 1
    assert lg.pending_dishonor("alice") == (5,)


def test_stats_track_each_operation_exactly():
    lg = world()
    lg.attack(attacker_id="alice", victim_id="bob", now=T0)
    lg.attack(attacker_id="alice", victim_id="bob", now=T30)
    lg.settle_dishonor(player_id="alice", now=T40)
    lg.enter_sanctuary(player_id="bob", now=T50)
    assert lg.stats() == {"attacks": 2, "flag_applied": 2, "dishonor_recorded": 10,
                          "sanctuary_entries": 1, "settled_points": 10,
                          "settled_count": 2}
