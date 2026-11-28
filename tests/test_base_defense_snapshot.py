import copy
import threading

import pytest

import base_defense_snapshot as bd

BUILDINGS = (
    bd.BuildingState(kind="wall", level=1, hp=100, max_hp=100),
    bd.BuildingState(kind="tower", level=2, hp=120, max_hp=120),
    bd.BuildingState(kind="storage", level=1, hp=80, max_hp=80),
)
STORAGE = {"gold": 6000, "wood": 4000}


def defense(**kwargs):
    return bd.BaseDefenseSnapshot(**kwargs)


def registered(**kwargs):
    d = defense(**kwargs)
    d.register_base(player_id="def-1", buildings=BUILDINGS, storage=STORAGE, now=0.0)
    return d


def test_register_base_creates_version_one_snapshot():
    d = registered()
    snap = d.latest_snapshot("def-1")
    assert snap.version == 1
    assert snap.owner_id == "def-1"
    assert len(snap.buildings) == 3
    assert snap.buildings[1].kind == "tower"
    assert snap.storage == (("gold", 6000), ("wood", 4000))
    assert snap.created_at == 0.0
    assert d.storage_of("def-1") == 10000
    assert d.stats()["bases"] == 1


def test_update_buildings_bumps_version_and_stales_old_snapshot():
    d = registered()
    new_snap = d.update_buildings(
        player_id="def-1",
        buildings=(bd.BuildingState(kind="wall", level=2, hp=200, max_hp=200),),
        now=50.0,
    )
    assert new_snap.version == 2
    assert d.latest_snapshot("def-1").version == 2
    with pytest.raises(bd.DefenseError) as exc:
        d.get_snapshot("def-1", 1)
    assert exc.value.code == "DEFENSE_SNAPSHOT_STALE"
    assert d.get_snapshot("def-1", 2) == new_snap
    assert d.stats()["snapshots"] == 2


def test_get_snapshot_missing_cases():
    d = registered()
    with pytest.raises(bd.DefenseError) as unknown:
        d.get_snapshot("nobody", 1)
    assert unknown.value.code == "DEFENSE_UNKNOWN_BASE"
    with pytest.raises(bd.DefenseError) as missing:
        d.get_snapshot("def-1", 9)
    assert missing.value.code == "DEFENSE_SNAPSHOT_MISSING"


def test_resolve_attack_loots_ratio_and_destroys_buildings():
    d = registered()
    d.start_attack(attacker_id="atk-1", defender_id="def-1",
                   snapshot_version=1, now=100.0)
    result = d.resolve_attack(
        attacker_id="atk-1", defender_id="def-1", snapshot_version=1,
        replay=BUILDINGS, damage={0: 100, 1: 50}, now=101.0,
    )
    assert result.valid is True
    assert result.snapshot_version == 1
    assert result.destroyed == 1
    assert result.loot == 2000
    assert result.storage_left == 8000
    assert result.shield_granted is False
    assert d.storage_of("def-1") == 8000
    assert d.stats()["attacks"] == 1


def test_replay_with_wrong_building_count_is_invalid():
    d = registered()
    result = d.resolve_attack(
        attacker_id="atk-1", defender_id="def-1", snapshot_version=1,
        replay=BUILDINGS[:2], damage={0: 100}, now=101.0,
    )
    assert result.valid is False
    assert result.reason == "REPLAY_MISMATCH"
    assert result.destroyed == 0
    assert result.loot == 0
    assert d.storage_of("def-1") == 10000
    assert d.stats()["invalid_replays"] == 1


def test_resolve_unknown_snapshot_version_is_refused():
    d = registered()
    with pytest.raises(bd.DefenseError) as exc:
        d.resolve_attack(attacker_id="atk-1", defender_id="def-1",
                         snapshot_version=5, replay=BUILDINGS,
                         damage={0: 10}, now=101.0)
    assert exc.value.code == "DEFENSE_SNAPSHOT_MISSING"


def test_self_attack_is_refused():
    d = registered()
    with pytest.raises(bd.DefenseError) as exc:
        d.start_attack(attacker_id="def-1", defender_id="def-1",
                       snapshot_version=1, now=100.0)
    assert exc.value.code == "DEFENSE_SELF_ATTACK"
    assert d.stats()["attacks"] == 0


def test_shield_blocks_attacks_until_expiry():
    d = registered()
    destroyed = d.resolve_attack(
        attacker_id="atk-1", defender_id="def-1", snapshot_version=1,
        replay=BUILDINGS, damage={0: 200, 1: 200, 2: 200}, now=100.0,
    )
    assert destroyed.shield_granted is True
    assert d.shield_remaining("def-1", now=100.0) == 28800
    with pytest.raises(bd.DefenseError) as exc:
        d.start_attack(attacker_id="atk-2", defender_id="def-1",
                       snapshot_version=1, now=200.0)
    assert exc.value.code == "DEFENSE_SHIELDED"
    assert d.shield_remaining("def-1", now=100.0 + 28800.0) == 0
    allowed = d.start_attack(attacker_id="atk-2", defender_id="def-1",
                             snapshot_version=1, now=100.0 + 28801.0)
    assert allowed.version == 1


def test_full_destruction_grants_one_shield():
    d = registered()
    result = d.resolve_attack(
        attacker_id="atk-1", defender_id="def-1", snapshot_version=1,
        replay=BUILDINGS, damage={0: 100, 1: 120, 2: 80}, now=500.0,
    )
    assert result.destroyed == 3
    assert result.shield_granted is True
    assert d.shield_remaining("def-1", now=500.0) == 28800
    assert d.stats()["shields_granted"] == 1


def test_loot_never_exceeds_ratio_of_small_storage():
    d = defense()
    d.register_base(player_id="def-2", buildings=BUILDINGS,
                    storage={"gold": 1000}, now=0.0)
    result = d.resolve_attack(
        attacker_id="atk-1", defender_id="def-2", snapshot_version=1,
        replay=BUILDINGS, damage={0: 10}, now=10.0,
    )
    assert result.valid is True
    assert result.loot == 200
    assert result.storage_left == 800
    assert d.storage_of("def-2") == 800


def test_concurrent_attacks_on_same_snapshot_all_settle():
    d = registered()
    results = []
    errors = []
    barrier = threading.Barrier(6)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            out = d.resolve_attack(
                attacker_id=f"atk-{index}", defender_id="def-1",
                snapshot_version=1, replay=BUILDINGS, damage={0: 5}, now=100.0,
            )
            results.append(out)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(results) == 6
    assert all(row.valid for row in results)
    assert all(row.loot > 0 for row in results)
    assert d.stats()["attacks"] == 6
    assert d.storage_of("def-1") >= 0


def test_invalid_base_registration_is_refused():
    d = defense()
    bad_rows = [
        dict(player_id="", buildings=BUILDINGS, storage={"gold": 1}),
        dict(player_id="def-1", buildings=(), storage={"gold": 1}),
        dict(player_id="def-1", buildings=BUILDINGS, storage={"gold": -1}),
    ]
    for row in bad_rows:
        with pytest.raises(bd.DefenseError) as exc:
            d.register_base(now=0.0, **row)
        assert exc.value.code == "DEFENSE_INVALID_BASE"
    assert d.stats()["bases"] == 0


def test_explicit_shield_grant_is_honored():
    d = registered()
    assert d.grant_shield(player_id="def-1", seconds=100.0, now=50.0) == 100
    assert d.shield_remaining("def-1", now=100.0) == 50
    with pytest.raises(bd.DefenseError) as exc:
        d.start_attack(attacker_id="atk-1", defender_id="def-1",
                       snapshot_version=1, now=120.0)
    assert exc.value.code == "DEFENSE_SHIELDED"
    assert d.stats()["shields_granted"] == 1


def test_snapshot_is_detached_and_restore_roundtrips():
    d = registered()
    d.resolve_attack(attacker_id="atk-1", defender_id="def-1",
                     snapshot_version=1, replay=BUILDINGS,
                     damage={0: 100}, now=100.0)
    state = d.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "bases", "snapshots", "shields",
                             "looted", "stats"}

    state["bases"].clear()
    state["stats"]["attacks"] = 99
    assert d.storage_of("def-1") == 8000
    assert d.stats()["attacks"] == 1

    clone = defense()
    clone.restore(pristine)
    assert clone.storage_of("def-1") == 8000
    assert clone.latest_snapshot("def-1").version == 1
    assert clone.stats()["attacks"] == 1
    assert clone.shield_remaining("def-1", now=100.0) == 0


def test_restore_rejects_malformed_state():
    d = registered()
    bad_states = [
        None,
        {},
        {"version": 2, "bases": {}, "snapshots": {}, "shields": {},
         "looted": {}, "stats": {}},
        {"version": 1, "bases": [], "snapshots": {}, "shields": {},
         "looted": {}, "stats": {}},
        {"version": 1, "bases": {}, "snapshots": [], "shields": {},
         "looted": {}, "stats": {}},
        {"version": 1, "bases": {}, "snapshots": {}, "shields": {},
         "looted": {}, "stats": {"attacks": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(bd.DefenseError) as exc:
            d.restore(bad)
        assert exc.value.code == "DEFENSE_SNAPSHOT_INVALID"
    assert d.storage_of("def-1") == 10000
    assert d.latest_snapshot("def-1").version == 1
