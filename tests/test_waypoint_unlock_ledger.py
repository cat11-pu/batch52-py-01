import copy
import threading

import pytest

import waypoint_unlock_ledger as wl


def ledger(**kwargs):
    return wl.WaypointUnlockLedger(**kwargs)


def chain_ledger():
    ledger_obj = ledger()
    ledger_obj.register_waypoint(node_id="wp-1", map_id="m1", neighbors=(), cost=100)
    ledger_obj.register_waypoint(node_id="wp-2", map_id="m1", neighbors=("wp-1",), cost=100)
    ledger_obj.register_waypoint(node_id="wp-3", map_id="m1", neighbors=("wp-2",), cost=150)
    return ledger_obj


def unlock(ledger_obj, node_ids, *, account="acc-1", character="char-a",
           now=10.0, funds=1000):
    ledger_obj.credit(account_id=account, amount=funds)
    for node_id in node_ids:
        ledger_obj.discover(account_id=account, character_id=character,
                            node_id=node_id, now=now)
        ledger_obj.activate(account_id=account, character_id=character,
                            node_id=node_id, now=now)


def test_register_waypoint_rejects_duplicates():
    l = ledger()
    waypoint = l.register_waypoint(node_id="wp-1", map_id="m1",
                                   neighbors=(), cost=100)
    assert waypoint.node_id == "wp-1"
    assert waypoint.map_id == "m1"
    assert waypoint.cost == 100
    with pytest.raises(wl.WaypointError) as exc:
        l.register_waypoint(node_id="wp-1", map_id="m2", neighbors=(), cost=1)
    assert exc.value.code == "WAYPOINT_DUPLICATE"
    assert l.stats()["registered"] == 1


def test_discover_requires_registered_node():
    l = chain_ledger()
    with pytest.raises(wl.WaypointError) as exc:
        l.discover(account_id="acc-1", character_id="char-a",
                   node_id="wp-9", now=0.0)
    assert exc.value.code == "WAYPOINT_UNKNOWN"
    l.discover(account_id="acc-1", character_id="char-a", node_id="wp-1", now=1.0)
    assert l.discovered("acc-1") == ("wp-1",)
    assert l.stats()["discovered"] == 1


def test_activate_requires_discovery():
    l = chain_ledger()
    l.credit(account_id="acc-1", amount=500)
    with pytest.raises(wl.WaypointError) as exc:
        l.activate(account_id="acc-1", character_id="char-a",
                   node_id="wp-1", now=1.0)
    assert exc.value.code == "WAYPOINT_NOT_DISCOVERED"
    assert l.funds("acc-1") == 500
    assert l.is_unlocked("acc-1", "wp-1") is False
    assert l.stats()["activations"] == 0


def test_activate_charges_fee_and_binds_account():
    l = chain_ledger()
    l.credit(account_id="acc-1", amount=500)
    l.discover(account_id="acc-1", character_id="char-a", node_id="wp-1", now=1.0)
    record = l.activate(account_id="acc-1", character_id="char-a",
                        node_id="wp-1", now=2.0)
    assert record.node_id == "wp-1"
    assert record.account_id == "acc-1"
    assert record.character_id == "char-a"
    assert record.activated_at == 2.0
    assert record.cost == 100
    assert l.funds("acc-1") == 400
    assert l.is_unlocked("acc-1", "wp-1") is True
    assert l.stats()["activations"] == 1


def test_activate_is_idempotent_per_account():
    l = chain_ledger()
    l.credit(account_id="acc-1", amount=500)
    l.discover(account_id="acc-1", character_id="char-a", node_id="wp-1", now=1.0)
    first = l.activate(account_id="acc-1", character_id="char-a",
                       node_id="wp-1", now=2.0)
    second = l.activate(account_id="acc-1", character_id="char-b",
                        node_id="wp-1", now=3.0)
    assert second == first
    assert l.funds("acc-1") == 400
    assert l.stats()["activations"] == 1


def test_activate_without_funds_is_refused():
    l = chain_ledger()
    l.credit(account_id="acc-1", amount=50)
    l.discover(account_id="acc-1", character_id="char-a", node_id="wp-1", now=1.0)
    with pytest.raises(wl.WaypointError) as exc:
        l.activate(account_id="acc-1", character_id="char-a",
                   node_id="wp-1", now=2.0)
    assert exc.value.code == "WAYPOINT_NO_FUNDS"
    assert l.funds("acc-1") == 50
    assert l.is_unlocked("acc-1", "wp-1") is False


def test_unlocks_are_shared_across_characters():
    l = chain_ledger()
    unlock(l, ["wp-1", "wp-2"])
    result = l.teleport(account_id="acc-1", character_id="char-b",
                        from_node="wp-1", to_node="wp-2", now=100.0)
    assert result.character_id == "char-b"
    assert result.from_node == "wp-1"
    assert result.to_node == "wp-2"
    assert l.unlocked("acc-1") == ("wp-1", "wp-2")


def test_successful_teleport_starts_cooldown():
    l = chain_ledger()
    unlock(l, ["wp-1", "wp-2"])
    result = l.teleport(account_id="acc-1", character_id="char-a",
                        from_node="wp-1", to_node="wp-2", now=100.0)
    assert result.arrived_at == 100.0
    assert result.cooldown_until == 130.0
    assert result.path == ("wp-1", "wp-2")
    assert l.cooldown_remaining(account_id="acc-1", character_id="char-a",
                                now=100.0) == 30.0
    assert l.stats()["teleports"] == 1


def test_cooldown_blocks_then_releases():
    l = chain_ledger()
    unlock(l, ["wp-1", "wp-2"])
    l.teleport(account_id="acc-1", character_id="char-a",
               from_node="wp-1", to_node="wp-2", now=100.0)
    with pytest.raises(wl.WaypointError) as exc:
        l.teleport(account_id="acc-1", character_id="char-a",
                   from_node="wp-2", to_node="wp-1", now=110.0)
    assert exc.value.code == "WAYPOINT_COOLDOWN"
    assert l.stats()["cooldown_blocks"] == 1
    later = l.teleport(account_id="acc-1", character_id="char-a",
                       from_node="wp-2", to_node="wp-1", now=200.0)
    assert later.cooldown_until == 230.0
    assert l.stats()["teleports"] == 2


def test_teleport_to_same_or_unknown_node_is_refused():
    l = chain_ledger()
    unlock(l, ["wp-1", "wp-2"])
    with pytest.raises(wl.WaypointError) as same:
        l.teleport(account_id="acc-1", character_id="char-a",
                   from_node="wp-1", to_node="wp-1", now=100.0)
    assert same.value.code == "WAYPOINT_SAME_NODE"
    with pytest.raises(wl.WaypointError) as unknown:
        l.teleport(account_id="acc-1", character_id="char-a",
                   from_node="wp-1", to_node="wp-9", now=100.0)
    assert unknown.value.code == "WAYPOINT_UNKNOWN"


def test_combat_lock_and_grace_window():
    l = chain_ledger()
    unlock(l, ["wp-1", "wp-2"])
    l.enter_combat(account_id="acc-1", character_id="char-a", now=100.0)
    with pytest.raises(wl.WaypointError) as fighting:
        l.teleport(account_id="acc-1", character_id="char-a",
                   from_node="wp-1", to_node="wp-2", now=101.0)
    assert fighting.value.code == "WAYPOINT_IN_COMBAT"
    l.leave_combat(account_id="acc-1", character_id="char-a", now=102.0)
    with pytest.raises(wl.WaypointError) as grace:
        l.teleport(account_id="acc-1", character_id="char-a",
                   from_node="wp-1", to_node="wp-2", now=104.0)
    assert grace.value.code == "WAYPOINT_IN_COMBAT"
    allowed = l.teleport(account_id="acc-1", character_id="char-a",
                         from_node="wp-1", to_node="wp-2", now=200.0)
    assert allowed.path == ("wp-1", "wp-2")
    assert l.stats()["combat_blocks"] == 2


def test_teleport_requires_connected_unlocked_path():
    l = chain_ledger()
    unlock(l, ["wp-1", "wp-3"])
    with pytest.raises(wl.WaypointError) as blocked:
        l.teleport(account_id="acc-1", character_id="char-a",
                   from_node="wp-1", to_node="wp-3", now=100.0)
    assert blocked.value.code == "WAYPOINT_NO_PATH"
    l.discover(account_id="acc-1", character_id="char-a", node_id="wp-2", now=120.0)
    l.activate(account_id="acc-1", character_id="char-a", node_id="wp-2", now=121.0)
    result = l.teleport(account_id="acc-1", character_id="char-a",
                        from_node="wp-1", to_node="wp-3", now=200.0)
    assert result.path == ("wp-1", "wp-2", "wp-3")


def test_cooldown_is_tracked_per_character():
    l = chain_ledger()
    unlock(l, ["wp-1", "wp-2"])
    l.teleport(account_id="acc-1", character_id="char-a",
               from_node="wp-1", to_node="wp-2", now=100.0)
    second = l.teleport(account_id="acc-1", character_id="char-b",
                        from_node="wp-1", to_node="wp-2", now=101.0)
    assert second.cooldown_until == 131.0
    assert l.cooldown_remaining(account_id="acc-1", character_id="char-a",
                                now=101.0) == 29.0
    assert l.cooldown_remaining(account_id="acc-1", character_id="char-b",
                                now=101.0) == 30.0
    assert l.stats()["teleports"] == 2


def test_concurrent_activation_charges_once():
    l = chain_ledger()
    l.credit(account_id="acc-1", amount=500)
    for character in ("char-a", "char-b"):
        l.discover(account_id="acc-1", character_id=character,
                   node_id="wp-1", now=1.0)
    records = []
    errors = []
    barrier = threading.Barrier(2)

    def worker(character):
        try:
            barrier.wait(timeout=5)
            records.append(l.activate(account_id="acc-1", character_id=character,
                                      node_id="wp-1", now=2.0))
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(name,))
               for name in ("char-a", "char-b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(records) == 2
    assert {row.node_id for row in records} == {"wp-1"}
    assert l.funds("acc-1") == 400
    assert l.stats()["activations"] == 1


def test_snapshot_is_detached_and_restore_roundtrips():
    l = chain_ledger()
    unlock(l, ["wp-1", "wp-2"])
    l.teleport(account_id="acc-1", character_id="char-a",
               from_node="wp-1", to_node="wp-2", now=100.0)
    state = l.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "waypoints", "unlocked", "discovered",
                             "funds", "cooldowns", "combat", "stats"}

    state["unlocked"].clear()
    state["funds"]["acc-1"] = 1
    assert l.unlocked("acc-1") == ("wp-1", "wp-2")
    assert l.funds("acc-1") == 800

    clone = ledger()
    clone.restore(pristine)
    assert clone.unlocked("acc-1") == ("wp-1", "wp-2")
    assert clone.funds("acc-1") == 800
    assert clone.cooldown_remaining(account_id="acc-1", character_id="char-a",
                                    now=100.0) == 30.0
    assert clone.stats()["teleports"] == 1

    bad_states = [
        None,
        {},
        {"version": 2, "waypoints": {}, "unlocked": {}, "discovered": {},
         "funds": {}, "cooldowns": {}, "combat": {}, "stats": {}},
        {"version": 1, "waypoints": [], "unlocked": {}, "discovered": {},
         "funds": {}, "cooldowns": {}, "combat": {}, "stats": {}},
        {"version": 1, "waypoints": {}, "unlocked": [], "discovered": {},
         "funds": {}, "cooldowns": {}, "combat": {}, "stats": {}},
        {"version": 1, "waypoints": {}, "unlocked": {}, "discovered": {},
         "funds": {}, "cooldowns": {}, "combat": {}, "stats": {"teleports": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(wl.WaypointError) as exc:
            l.restore(bad)
        assert exc.value.code == "WAYPOINT_SNAPSHOT_INVALID"
    assert l.unlocked("acc-1") == ("wp-1", "wp-2")
