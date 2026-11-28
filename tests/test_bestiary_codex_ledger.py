import copy
import threading

import pytest

import bestiary_codex_ledger as bc

E0 = "2026-11-28T10:00:00+00:00"
E5 = "2026-11-28T10:00:05+00:00"
E10 = "2026-11-28T10:00:10+00:00"


def ledger(**kwargs):
    return bc.BestiaryCodexLedger(**kwargs)


def stocked(**kwargs):
    lg = ledger(**kwargs)
    lg.register_species(species_id="wolf", region="r1")
    lg.register_species(species_id="bear", region="r1")
    lg.register_species(species_id="fox", region="r1")
    lg.register_species(species_id="kraken", region="r2", capturable=False)
    return lg


def kill(lg, species_id, *, account="acc-1", character="c-1", engage=E0,
         damage=40, team=(), now=E5, season=None):
    return lg.kill(account_id=account, character_id=character,
                   species_id=species_id, engage_at=engage, damage=damage,
                   team=team, now=now, season=season)


def test_register_species_validates_id_region_and_duplicates():
    lg = ledger()
    out = lg.register_species(species_id="wolf", region="r1")
    assert out.species_id == "wolf"
    assert out.region == "r1"
    assert out.capturable is True
    assert lg.register_species(species_id="kraken", region="r2",
                               capturable=False).capturable is False

    with pytest.raises(bc.CodexError) as exc:
        lg.register_species(species_id="wolf", region="r1")
    assert exc.value.code == "SPECIES_DUPLICATE"

    for kwargs in (dict(species_id="Wolf", region="r1"),
                   dict(species_id="", region="r1"),
                   dict(species_id="1-wolf", region="r1"),
                   dict(species_id="wolf-2", region="r9")):
        with pytest.raises(bc.CodexError) as exc:
            lg.register_species(**kwargs)
        assert exc.value.code == "SPECIES_INVALID"
    assert lg.stats()["species_registered"] == 2


def test_sighting_creates_first_tier_entry():
    lg = stocked()
    entry = lg.sighting(account_id="acc-1", character_id="c-1",
                        species_id="wolf", now=E0)
    assert entry.species_id == "wolf"
    assert entry.tier == 1
    assert entry.kills == 0
    assert entry.captures == 0
    assert entry.first_seen_at == E0

    again = lg.sighting(account_id="acc-1", character_id="c-2",
                        species_id="wolf", now=E10)
    assert again.tier == 1
    assert again.first_seen_at == E0
    assert lg.stats()["sightings"] == 2
    assert lg.stats()["kills_recorded"] == 0


def test_kill_upgrades_tier_and_counts_each_kill():
    lg = stocked()
    lg.sighting(account_id="acc-1", character_id="c-1", species_id="wolf", now=E0)
    first = kill(lg, "wolf", damage=40)
    assert first.entry.tier == 2
    assert first.entry.kills == 1
    second = kill(lg, "wolf", damage=30, engage=E5, now=E10)
    assert second.entry.tier == 2
    assert second.entry.kills == 2
    assert lg.entry("acc-1", "wolf").kills == 2
    assert lg.stats()["kills_recorded"] == 2


def test_capture_reaches_top_tier_and_later_kill_does_not_downgrade():
    lg = stocked()
    kill(lg, "wolf")
    captured = lg.capture(account_id="acc-1", character_id="c-1",
                          species_id="wolf", now=E10)
    assert captured.tier == 3
    assert captured.captures == 1
    assert captured.kills == 1

    later = kill(lg, "wolf", engage=E10, now=E10)
    assert later.entry.tier == 3
    assert later.entry.kills == 2
    assert later.entry.captures == 1
    assert lg.stats()["captures"] == 1


def test_codex_is_shared_by_all_characters_of_one_account():
    lg = stocked()
    lg.sighting(account_id="acc-1", character_id="c-1", species_id="bear", now=E0)
    result = kill(lg, "bear", character="c-2", damage=10)
    assert result.entry.tier == 2
    assert [entry.species_id for entry in lg.codex("acc-1")] == ["bear"]
    assert lg.codex("acc-1")[0].kills == 1
    assert lg.entry("acc-2", "bear") is None
    assert lg.codex("acc-2") == ()


def test_team_kill_credits_every_participant_account():
    lg = stocked()
    mate = bc.Participant(account_id="acc-2", character_id="dave",
                          engage_at=E0, damage=30)
    out = kill(lg, "kraken", character="carol", engage=E5, damage=50,
               team=(mate,), now=E5)
    assert out.participants == ("carol", "dave")
    assert out.first_kill is False
    assert out.first_kill_holder == "dave"
    assert lg.entry("acc-1", "kraken").kills == 1
    assert lg.entry("acc-2", "kraken").kills == 1
    assert lg.first_kill_holder("kraken") == "dave"


def test_first_kill_goes_to_earliest_engage_time():
    lg = stocked()
    mate = bc.Participant(account_id="acc-2", character_id="dave",
                          engage_at=E5, damage=30)
    out = kill(lg, "wolf", character="carol", engage=E0, damage=50,
               team=(mate,), now=E5)
    assert out.first_kill is True
    assert out.first_kill_holder == "carol"
    assert lg.first_kill_holder("wolf") == "carol"

    again = kill(lg, "wolf", character="dave", account="acc-2", engage=E10,
                 damage=20, now=E10)
    assert again.first_kill is False
    assert again.first_kill_holder == "carol"
    assert lg.entry("acc-2", "wolf").kills == 1


def test_capture_of_unknown_species_is_rejected():
    lg = stocked()
    with pytest.raises(bc.CodexError) as exc:
        lg.capture(account_id="acc-1", character_id="c-1",
                   species_id="ghost", now=E0)
    assert exc.value.code == "SPECIES_UNKNOWN"
    with pytest.raises(bc.CodexError) as exc:
        kill(lg, "ghost")
    assert exc.value.code == "SPECIES_UNKNOWN"
    assert lg.codex("acc-1") == ()
    assert lg.stats()["captures"] == 0
    assert lg.stats()["kills_recorded"] == 0


def test_seasonal_codex_is_stored_separately():
    lg = stocked()
    kill(lg, "wolf", season="S2")
    assert lg.entry("acc-1", "wolf").tier == 2
    assert lg.entry("acc-1", "wolf").kills == 1
    assert lg.entry("acc-1", "wolf", season="S2").tier == 2
    assert lg.entry("acc-1", "wolf", season="S2").kills == 1
    assert lg.entry("acc-1", "wolf", season="S3") is None
    assert lg.codex("acc-1", season="S3") == ()
    assert [entry.species_id for entry in lg.codex("acc-1", season="S2")] == ["wolf"]


def test_region_progress_counts_qualified_permanent_species():
    lg = stocked()
    kill(lg, "wolf")
    kill(lg, "bear", engage=E5, now=E10)
    lg.sighting(account_id="acc-1", character_id="c-1", species_id="fox", now=E10)

    progress = lg.region_progress("acc-1", "r1")
    assert progress.region == "r1"
    assert progress.qualified == 2
    assert progress.required == 2
    assert lg.region_progress("acc-1", "r2").qualified == 0


def test_claim_region_pays_once_and_rejects_bad_claims():
    lg = stocked()
    kill(lg, "wolf")
    with pytest.raises(bc.CodexError) as exc:
        lg.claim_region(account_id="acc-1", region="r1", now=E10)
    assert exc.value.code == "REGION_INCOMPLETE"
    with pytest.raises(bc.CodexError) as exc:
        lg.claim_region(account_id="acc-1", region="r9", now=E10)
    assert exc.value.code == "REGION_UNKNOWN"

    kill(lg, "bear", engage=E5, now=E10)
    reward = lg.claim_region(account_id="acc-1", region="r1", now=E10)
    assert reward.region == "r1"
    assert reward.amount == 500
    assert reward.claimed_at == E10
    with pytest.raises(bc.CodexError) as exc:
        lg.claim_region(account_id="acc-1", region="r1", now=E10)
    assert exc.value.code == "REGION_ALREADY_CLAIMED"
    assert lg.stats()["regions_claimed"] == 1


def test_concurrent_kills_count_every_hit_and_award_one_first_kill():
    lg = stocked()
    results = []
    errors = []
    barrier = threading.Barrier(8)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            results.append(kill(lg, "wolf", character=f"c{index}", engage=E5,
                                damage=10, now=E5))
        except Exception as exc:  # pragma: no cover - aggregated below
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(results) == 8
    assert sum(1 for result in results if result.first_kill) == 1
    assert lg.entry("acc-1", "wolf").kills == 8
    assert lg.stats()["kills_recorded"] == 8
    assert lg.stats()["first_kills_awarded"] == 1


def test_snapshot_roundtrip_preserves_codex_and_rewards():
    lg = stocked()
    kill(lg, "wolf")
    kill(lg, "bear", engage=E5, now=E10)
    lg.claim_region(account_id="acc-1", region="r1", now=E10)

    state = lg.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "species", "codex", "first_kills",
                             "rewards", "stats"}

    state["species"].clear()
    state["stats"]["kills_recorded"] = 99
    assert lg.first_kill_holder("wolf") == "c-1"
    assert lg.stats()["kills_recorded"] == 2

    clone = ledger()
    clone.restore(pristine)
    assert clone.first_kill_holder("wolf") == "c-1"
    assert clone.entry("acc-1", "wolf").tier == 2
    assert clone.entry("acc-1", "bear").kills == 1
    assert clone.region_progress("acc-1", "r1").qualified == 2
    assert clone.stats()["regions_claimed"] == 1
    with pytest.raises(bc.CodexError) as exc:
        clone.claim_region(account_id="acc-1", region="r1", now=E10)
    assert exc.value.code == "REGION_ALREADY_CLAIMED"


def test_restore_rejects_malformed_state_without_touching_live_data():
    lg = stocked()
    kill(lg, "wolf")
    bad_states = [
        None,
        {},
        {"version": 5, "species": {}, "codex": {}, "first_kills": {},
         "rewards": {}, "stats": {}},
        {"version": 1, "species": [], "codex": {}, "first_kills": {},
         "rewards": {}, "stats": {}},
        {"version": 1, "species": {}, "codex": {}, "first_kills": {},
         "rewards": {}, "stats": {"kills_recorded": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(bc.CodexError) as exc:
            lg.restore(bad)
        assert exc.value.code == "CODEX_SNAPSHOT_INVALID"
    assert lg.stats()["kills_recorded"] == 1
    assert lg.entry("acc-1", "wolf").kills == 1


def test_stats_track_each_operation_exactly():
    lg = stocked()
    lg.sighting(account_id="acc-1", character_id="c-1", species_id="wolf", now=E0)
    kill(lg, "wolf")
    kill(lg, "bear", engage=E5, now=E10)
    lg.capture(account_id="acc-1", character_id="c-1", species_id="wolf", now=E10)
    assert lg.stats() == {"species_registered": 4, "sightings": 1,
                          "kills_recorded": 2, "captures": 1,
                          "first_kills_awarded": 2, "regions_claimed": 0}
