import copy
import threading

import pytest

import treasure_map_dig as tm

T0 = "2026-11-28T09:00:00+00:00"
T60 = "2026-11-28T09:01:00+00:00"
T300 = "2026-11-28T09:05:00+00:00"
T600 = "2026-11-28T09:10:00+00:00"
T3600 = "2026-11-28T10:00:00+00:00"
T7200 = "2026-11-28T11:00:00+00:00"
T86400 = "2026-11-29T09:00:00+00:00"


def digger(**kwargs):
    return tm.TreasureMapDig(**kwargs)


def grant_set(system, map_id, owner="alice", tier=1, now=T0):
    for index in range(4):
        system.grant_fragment(fragment_id=f"{map_id}-f{index}", map_id=map_id,
                              owner=owner, tier=tier, now=now)


def test_grant_fragment_validates_and_registers():
    system = digger()
    fragment = system.grant_fragment(fragment_id="frag-1", map_id="map-a",
                                     owner="alice", tier=2, now=T0)
    assert fragment.fragment_id == "frag-1"
    assert fragment.map_id == "map-a"
    assert fragment.owner == "alice"
    assert fragment.tier == 2
    assert fragment.bound_until is None
    assert system.fragments_for("map-a", "alice") == ("frag-1",)
    assert system.stats()["granted"] == 1

    with pytest.raises(tm.TreasureError) as exc:
        system.grant_fragment(fragment_id="frag-1", map_id="map-a",
                              owner="bob", tier=1, now=T0)
    assert exc.value.code == "DIG_DUPLICATE"

    for tier in (0, 4):
        with pytest.raises(tm.TreasureError) as exc:
            system.grant_fragment(fragment_id=f"frag-t{tier}", map_id="map-a",
                                  owner="alice", tier=tier, now=T0)
        assert exc.value.code == "DIG_INVALID"
    with pytest.raises(tm.TreasureError) as exc:
        system.grant_fragment(fragment_id="  ", map_id="map-a", owner="alice",
                              tier=1, now=T0)
    assert exc.value.code == "DIG_INVALID"
    with pytest.raises(tm.TreasureError) as exc:
        system.map_state("map-404")
    assert exc.value.code == "DIG_UNKNOWN"
    assert system.stats()["granted"] == 1


def test_trade_moves_owner_and_starts_bind_cooldown():
    system = digger()
    system.grant_fragment(fragment_id="frag-1", map_id="map-a", owner="alice",
                          tier=1, now=T0)
    traded = system.trade_fragment(fragment_id="frag-1", from_owner="alice",
                                   to_owner="bob", now=T0)
    assert traded.owner == "bob"
    assert traded.bound_until == T3600
    assert system.fragments_for("map-a", "alice") == ()
    assert system.fragments_for("map-a", "bob") == ("frag-1",)

    with pytest.raises(tm.TreasureError) as exc:
        system.trade_fragment(fragment_id="frag-1", from_owner="bob",
                              to_owner="alice", now=T600)
    assert exc.value.code == "DIG_BOUND"
    with pytest.raises(tm.TreasureError) as exc:
        system.trade_fragment(fragment_id="frag-1", from_owner="carol",
                              to_owner="alice", now=T3600)
    assert exc.value.code == "DIG_INVALID"

    moved = system.trade_fragment(fragment_id="frag-1", from_owner="bob",
                                  to_owner="alice", now=T3600)
    assert moved.owner == "alice"
    assert moved.bound_until == T7200
    assert system.stats()["traded"] == 2


def test_compose_requires_four_matching_fragments():
    system = digger()
    for index in range(3):
        system.grant_fragment(fragment_id=f"map-a-f{index}", map_id="map-a",
                              owner="alice", tier=1, now=T0)
    with pytest.raises(tm.TreasureError) as exc:
        system.compose("map-a", "alice", T0)
    assert exc.value.code == "DIG_FRAGMENT_INSUFFICIENT"
    assert system.stats()["composed"] == 0

    system.grant_fragment(fragment_id="map-a-f3", map_id="map-a",
                          owner="alice", tier=2, now=T0)
    with pytest.raises(tm.TreasureError) as exc:
        system.compose("map-a", "alice", T0)
    assert exc.value.code == "DIG_MIXED_TIER"

    system.grant_fragment(fragment_id="map-a-f4", map_id="map-a",
                          owner="alice", tier=1, now=T0)
    state = system.compose("map-a", "alice", T0)
    assert state.status == "ready"
    assert system.fragments_for("map-a", "alice") == ("map-a-f3",)
    assert system.stats()["composed"] == 1

    system.grant_fragment(fragment_id="map-a-f5", map_id="map-a",
                          owner="alice", tier=1, now=T0)
    with pytest.raises(tm.TreasureError) as exc:
        system.compose("map-a", "alice", T0)
    assert exc.value.code == "DIG_DUPLICATE"
    with pytest.raises(tm.TreasureError) as exc:
        system.compose("   ", "alice", T0)
    assert exc.value.code == "DIG_INVALID"


def test_compose_claims_seeded_coordinate():
    system = digger()
    grant_set(system, "map-a", tier=2)
    state = system.compose("map-a", "alice", T0)
    assert state.map_id == "map-a"
    assert state.owner == "alice"
    assert state.tier == 2
    assert state.coordinate == system.coordinate_for("map-a")
    assert state.claimed is True
    assert state.first_claim is True
    assert state.status == "ready"
    assert system.map_state("map-a") == state
    assert system.fragments_for("map-a", "alice") == ()
    assert system.stats()["composed"] == 1


def test_coordinate_is_seeded_and_identifier_bound():
    system = digger()
    assert system.coordinate_for("map-a") == (0, 1)
    assert system.coordinate_for("map-b") == (2, 2)
    assert system.coordinate_for("map-a") == (0, 1)
    assert system.coordinate_for("map-a") != system.coordinate_for("map-b")
    other = digger(server_seed=7)
    assert other.coordinate_for("map-a") == (2, 2)
    assert other.coordinate_for("map-a") != system.coordinate_for("map-a")


def test_second_map_on_same_coordinate_is_contested():
    system = digger()
    seen = {}
    for index in range(80):
        map_id = f"map-{index:02d}"
        seen.setdefault(system.coordinate_for(map_id), []).append(map_id)
    pair = next(ids for ids in seen.values() if len(ids) > 1)
    first_id, second_id = pair[0], pair[1]

    grant_set(system, first_id)
    grant_set(system, second_id)
    first = system.compose(first_id, "alice", T0)
    second = system.compose(second_id, "alice", T0)
    assert first.coordinate == second.coordinate
    assert first.claimed is True and first.first_claim is True
    assert second.claimed is False
    assert second.first_claim is False
    assert second.status == "contested"
    assert system.stats()["contested"] == 1
    with pytest.raises(tm.TreasureError) as exc:
        system.start_dig(map_id=second_id, character="alice", now=T0)
    assert exc.value.code == "DIG_CONTESTED"


def test_start_dig_consumes_shovel_and_daily_attempt():
    system = digger()
    grant_set(system, "map-a")
    system.compose("map-a", "alice", T0)
    session = system.start_dig(map_id="map-a", character="alice", now=T0)
    assert session.map_id == "map-a"
    assert session.character == "alice"
    assert session.status == "digging"
    assert session.started_at == T0
    assert session.ready_at == T300
    assert system.shovels_left() == 9
    assert system.daily_remaining("alice", T0) == 2
    assert system.map_state("map-a").status == "digging"


def test_start_dig_rejects_unready_busy_and_shovelless():
    system = digger()
    with pytest.raises(tm.TreasureError) as exc:
        system.start_dig(map_id="map-a", character="alice", now=T0)
    assert exc.value.code == "DIG_NOT_READY"

    grant_set(system, "map-a")
    system.compose("map-a", "alice", T0)
    system.start_dig(map_id="map-a", character="alice", now=T0)
    with pytest.raises(tm.TreasureError) as exc:
        system.start_dig(map_id="map-a", character="alice", now=T60)
    assert exc.value.code == "DIG_BUSY"
    with pytest.raises(tm.TreasureError) as exc:
        system.start_dig(map_id="map-a", character="   ", now=T60)
    assert exc.value.code == "DIG_INVALID"

    bare = digger(shovels=0)
    grant_set(bare, "map-b")
    bare.compose("map-b", "alice", T0)
    with pytest.raises(tm.TreasureError) as exc:
        bare.start_dig(map_id="map-b", character="alice", now=T0)
    assert exc.value.code == "DIG_NO_SHOVEL"
    assert bare.shovels_left() == 0
    assert bare.map_state("map-b").status == "ready"


def test_daily_limit_blocks_further_digs_until_next_day():
    system = digger(daily_limit=1, shovels=5)
    grant_set(system, "map-a")
    grant_set(system, "map-b")
    system.compose("map-a", "alice", T0)
    system.compose("map-b", "alice", T0)
    system.start_dig(map_id="map-a", character="alice", now=T0)
    result = system.finish_dig(map_id="map-a", now=T300)
    assert result.items == ("gold",)
    assert system.daily_remaining("alice", T300) == 0

    with pytest.raises(tm.TreasureError) as exc:
        system.start_dig(map_id="map-b", character="alice", now=T600)
    assert exc.value.code == "DIG_DAILY_LIMIT"
    assert system.map_state("map-b").status == "ready"
    assert system.shovels_left() == 4

    session = system.start_dig(map_id="map-b", character="alice", now=T86400)
    assert session.ready_at == "2026-11-29T09:05:00+00:00"
    assert system.daily_remaining("alice", T86400) == 0


def test_finish_dig_waits_for_timer_and_reads_loot_table():
    system = digger()
    grant_set(system, "map-a", tier=2)
    system.compose("map-a", "alice", T0)
    system.start_dig(map_id="map-a", character="alice", now=T0)
    with pytest.raises(tm.TreasureError) as exc:
        system.finish_dig(map_id="map-a", now=T60)
    assert exc.value.code == "DIG_NOT_READY"

    result = system.finish_dig(map_id="map-a", now=T300)
    assert result.map_id == "map-a"
    assert result.character == "alice"
    assert result.tier == 2
    assert result.luck == 0
    assert result.items == ("gem", "gold")
    assert system.map_state("map-a").status == "dug"
    assert system.stats()["dug"] == 1
    with pytest.raises(tm.TreasureError) as exc:
        system.finish_dig(map_id="map-a", now=T600)
    assert exc.value.code == "DIG_NOT_DIGGING"


def test_loot_table_lookup():
    system = digger()
    assert system.loot_for(1, 0) == ("gold",)
    assert system.loot_for(1, 9) == ("gold",)
    assert system.loot_for(2, 0) == ("gem", "gold")
    assert system.loot_for(2, 5) == ("gem", "gold", "relic")
    assert system.loot_for(3, 0) == ("gem", "gold", "relic")
    assert system.loot_for(3, 4) == ("gem", "gold", "relic")
    for tier in (0, 4):
        with pytest.raises(tm.TreasureError) as exc:
            system.loot_for(tier, 0)
        assert exc.value.code == "DIG_INVALID"
    with pytest.raises(tm.TreasureError) as exc:
        system.loot_for(1, -1)
    assert exc.value.code == "DIG_INVALID"


def test_interrupt_refunds_attempt_and_restores_ready_state():
    system = digger()
    grant_set(system, "map-a")
    system.compose("map-a", "alice", T0)
    system.start_dig(map_id="map-a", character="alice", now=T0)
    assert system.daily_remaining("alice", T0) == 2

    session = system.interrupt(map_id="map-a", now=T60)
    assert session.status == "cancelled"
    assert system.daily_remaining("alice", T0) == 3
    assert system.map_state("map-a").status == "ready"
    assert system.stats()["interrupted"] == 1

    with pytest.raises(tm.TreasureError) as exc:
        system.interrupt(map_id="map-a", now=T120)
    assert exc.value.code == "DIG_NOT_DIGGING"

    retry = system.start_dig(map_id="map-a", character="alice", now=T120)
    assert retry.status == "digging"
    assert system.daily_remaining("alice", T120) == 2


def test_luck_changes_dig_output():
    system = digger()
    system.set_luck("alice", 5)
    system.bind_account("alice", "alice")
    assert system.daily_remaining("alice", T0) == 3
    with pytest.raises(tm.TreasureError) as exc:
        system.set_luck("alice", -1)
    assert exc.value.code == "DIG_INVALID"
    grant_set(system, "map-a", tier=2)
    system.compose("map-a", "alice", T0)
    system.start_dig(map_id="map-a", character="alice", now=T0)
    result = system.finish_dig(map_id="map-a", now=T300)
    assert result.luck == 5
    assert result.items == ("gem", "gold", "relic")


def test_snapshot_roundtrip_and_restore_validation():
    system = digger()
    grant_set(system, "map-a")
    system.compose("map-a", "alice", T0)
    grant_set(system, "map-b")
    system.start_dig(map_id="map-a", character="alice", now=T0)

    state = system.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "fragments", "maps", "accounts",
                             "luck", "daily", "shovels", "stats"}

    state["maps"].clear()
    state["shovels"] = 99
    state["stats"]["composed"] = 99
    assert system.map_state("map-a").status == "digging"
    assert system.shovels_left() == 9
    assert system.stats()["composed"] == 1

    clone = digger()
    clone.restore(pristine)
    assert clone.map_state("map-a").status == "digging"
    assert clone.shovels_left() == 9
    assert clone.daily_remaining("alice", T0) == 2
    assert clone.fragments_for("map-b", "alice") == ("map-b-f0", "map-b-f1",
                                                    "map-b-f2", "map-b-f3")
    result = clone.finish_dig(map_id="map-a", now=T300)
    assert result.items == ("gold",)

    bad_states = [
        None,
        {},
        {"version": 2, "fragments": [], "maps": {}, "accounts": {}, "luck": {},
         "daily": {}, "shovels": 10, "stats": {}},
        {"version": 1, "fragments": {}, "maps": {}, "accounts": {}, "luck": {},
         "daily": {}, "shovels": 10, "stats": {}},
        {"version": 1, "fragments": [], "maps": [], "accounts": {}, "luck": {},
         "daily": {}, "shovels": 10, "stats": {}},
        {"version": 1, "fragments": [], "maps": {}, "accounts": {}, "luck": {},
         "daily": {}, "shovels": 10, "stats": {"granted": 4}},
    ]
    for bad in bad_states:
        with pytest.raises(tm.TreasureError) as exc:
            clone.restore(bad)
        assert exc.value.code == "DIG_SNAPSHOT_INVALID"
    assert clone.map_state("map-a").status == "digging"


def test_concurrent_start_dig_on_same_map_wins_once():
    system = digger()
    grant_set(system, "map-a")
    system.compose("map-a", "alice", T0)
    started = []
    errors = []
    barrier = threading.Barrier(8)

    def worker():
        try:
            barrier.wait(timeout=5)
            started.append(system.start_dig(map_id="map-a",
                                            character="alice", now=T0))
        except Exception as exc:  # pragma: no cover - collected below
            errors.append(getattr(exc, "code", repr(exc)))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(started) == 1
    assert errors == ["DIG_BUSY"] * 7
    assert system.shovels_left() == 9
    assert system.daily_remaining("alice", T0) == 2
    assert system.map_state("map-a").status == "digging"
