import copy
import threading

import pytest

import banquet_feast_planner as bf


def planner(**kwargs):
    return bf.BanquetFeastPlanner(**kwargs)


def opened(**kwargs):
    p = planner(**kwargs)
    p.set_guild_funds("g1", 10000)
    p.open_banquet(guild_id="g1", host_id="gm", now=0.0)
    return p


def test_open_banquet_debits_funds_and_returns_state():
    p = planner()
    p.set_guild_funds("g1", 10000)
    state = p.open_banquet(guild_id="g1", host_id="gm", now=10.0)
    assert state.status == "open"
    assert state.guild_id == "g1"
    assert state.host_id == "gm"
    assert state.cost == 1200
    assert state.started_at == 10.0
    assert state.ends_at == 1810.0
    assert state.slot_count == 6
    assert p.guild_funds("g1") == 8800
    assert p.stats()["opened"] == 1
    assert p.banquet("g1").banquet_id == state.banquet_id


def test_open_twice_is_refused_without_double_charge():
    p = opened()
    with pytest.raises(bf.BanquetError) as exc:
        p.open_banquet(guild_id="g1", host_id="gm", now=100.0)
    assert exc.value.code == "BANQUET_ALREADY_OPEN"
    assert p.guild_funds("g1") == 8800
    assert p.stats()["opened"] == 1


def test_open_requires_enough_funds():
    p = planner()
    p.set_guild_funds("g1", 500)
    with pytest.raises(bf.BanquetError) as exc:
        p.open_banquet(guild_id="g1", host_id="gm", now=0.0)
    assert exc.value.code == "BANQUET_INSUFFICIENT_FUNDS"
    assert p.banquet("g1") is None
    assert p.guild_funds("g1") == 500
    assert p.stats()["opened"] == 0


def test_add_dish_fills_slot_and_reports_view():
    p = opened()
    dish = p.add_dish(guild_id="g1", slot_index=2, dish_name="roast", quality=4,
                      contributor="cook", now=20.0)
    assert dish.slot_index == 2
    assert dish.dish_name == "roast"
    assert dish.quality == 4
    assert dish.contributor == "cook"
    view = p.slot_view("g1")
    assert len(view) == 6
    assert view[2] == dish
    assert p.stats()["dishes_added"] == 1


def test_invalid_dish_is_refused():
    p = opened()
    bad_rows = [
        dict(slot_index=6, dish_name="roast", quality=3, contributor="cook"),
        dict(slot_index=-1, dish_name="roast", quality=3, contributor="cook"),
        dict(slot_index=0, dish_name="roast", quality=0, contributor="cook"),
        dict(slot_index=0, dish_name="roast", quality=6, contributor="cook"),
        dict(slot_index=0, dish_name="   ", quality=3, contributor="cook"),
        dict(slot_index=0, dish_name="roast", quality=3, contributor=""),
    ]
    for row in bad_rows:
        with pytest.raises(bf.BanquetError) as exc:
            p.add_dish(guild_id="g1", now=20.0, **row)
        assert exc.value.code == "BANQUET_INVALID_DISH"
    assert p.stats()["dishes_added"] == 0


def test_occupied_slot_refuses_second_dish():
    p = opened()
    p.add_dish(guild_id="g1", slot_index=0, dish_name="roast", quality=3,
               contributor="cook-a", now=20.0)
    with pytest.raises(bf.BanquetError) as exc:
        p.add_dish(guild_id="g1", slot_index=0, dish_name="soup", quality=2,
                   contributor="cook-b", now=21.0)
    assert exc.value.code == "BANQUET_SLOT_TAKEN"
    assert p.slot_view("g1")[0].dish_name == "roast"
    assert p.stats()["dishes_added"] == 1


def test_buff_table_keeps_highest_quality_per_name():
    p = opened()
    p.add_dish(guild_id="g1", slot_index=0, dish_name="roast", quality=2,
               contributor="cook-a", now=20.0)
    p.add_dish(guild_id="g1", slot_index=1, dish_name="roast", quality=4,
               contributor="cook-b", now=21.0)
    p.add_dish(guild_id="g1", slot_index=2, dish_name="soup", quality=3,
               contributor="cook-c", now=22.0)
    assert p.buff_table("g1") == {"roast": 4, "soup": 3}


def test_join_grants_buff_for_chosen_duration():
    p = opened()
    p.add_dish(guild_id="g1", slot_index=0, dish_name="roast", quality=4,
               contributor="cook-a", now=20.0)
    p.add_dish(guild_id="g1", slot_index=1, dish_name="soup", quality=3,
               contributor="cook-b", now=21.0)
    grant = p.join(guild_id="g1", player_id="p1", buff_seconds=600.0, now=100.0)
    assert grant.player_id == "p1"
    assert grant.power == 7
    assert grant.starts_at == 100.0
    assert grant.ends_at == 700.0
    assert p.buff_grant("g1", "p1") == grant
    assert p.buff_remaining("g1", "p1", now=100.0) == 600
    assert p.buff_remaining("g1", "p1", now=400.0) == 300
    assert p.buff_remaining("g1", "p1", now=800.0) == 0
    assert p.stats()["joined"] == 1
    with pytest.raises(bf.BanquetError) as exc:
        p.join(guild_id="g1", player_id="p1", buff_seconds=600.0, now=101.0)
    assert exc.value.code == "BANQUET_ALREADY_JOINED"
    assert p.stats()["joined"] == 1


def test_join_after_banquet_end_is_closed():
    p = opened()
    with pytest.raises(bf.BanquetError) as exc:
        p.join(guild_id="g1", player_id="p1", buff_seconds=600.0, now=1800.0)
    assert exc.value.code == "BANQUET_CLOSED"
    assert p.stats()["joined"] == 0


def test_cancel_refunds_by_remaining_minutes_and_is_idempotent():
    p = opened()
    refund = p.cancel(guild_id="g1", now=600.0)
    assert refund == 400
    assert p.guild_funds("g1") == 9200
    assert p.banquet("g1").status == "cancelled"
    assert p.cancel(guild_id="g1", now=700.0) == 0
    assert p.guild_funds("g1") == 9200
    assert p.stats()["cancelled"] == 1


def test_concurrent_add_to_same_slot_succeeds_once():
    p = opened()
    successes = []
    errors = []
    barrier = threading.Barrier(8)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            p.add_dish(guild_id="g1", slot_index=0, dish_name=f"dish-{index}",
                       quality=3, contributor=f"cook-{index}", now=20.0)
            successes.append(index)
        except bf.BanquetError as exc:
            errors.append(exc.code)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(successes) == 1
    assert sorted(errors) == ["BANQUET_SLOT_TAKEN"] * 7
    assert p.stats()["dishes_added"] == 1
    assert p.slot_view("g1")[0].dish_name == f"dish-{successes[0]}"


def test_settle_before_end_is_not_due():
    p = opened()
    with pytest.raises(bf.BanquetError) as exc:
        p.settle(guild_id="g1", now=1799.0)
    assert exc.value.code == "BANQUET_NOT_DUE"
    with pytest.raises(bf.BanquetError) as missing:
        p.settle(guild_id="g9", now=1800.0)
    assert missing.value.code == "BANQUET_UNKNOWN"
    assert p.stats()["settled"] == 0


def test_settle_at_end_pays_contributors_once():
    p = opened()
    p.add_dish(guild_id="g1", slot_index=0, dish_name="roast", quality=3,
               contributor="cook-a", now=20.0)
    p.add_dish(guild_id="g1", slot_index=1, dish_name="soup", quality=2,
               contributor="cook-b", now=21.0)
    p.add_dish(guild_id="g1", slot_index=2, dish_name="wine", quality=5,
               contributor="cook-c", now=22.0)
    result = p.settle(guild_id="g1", now=1800.0)
    assert result.status == "settled"
    assert result.unique_dishes == 3
    assert result.gift_total == 90
    assert p.contributor_gifts("g1", "cook-a") == 1
    assert p.contributor_gifts("g1", "cook-b") == 1
    assert p.contributor_gifts("g1", "cook-c") == 1
    again = p.settle(guild_id="g1", now=1900.0)
    assert again.banquet_id == result.banquet_id
    assert again.gift_total == 90
    assert p.contributor_gifts("g1", "cook-a") == 1
    assert p.stats()["settled"] == 1


def test_snapshot_is_detached_and_restore_roundtrips():
    p = opened()
    p.add_dish(guild_id="g1", slot_index=0, dish_name="roast", quality=4,
               contributor="cook-a", now=20.0)
    state = p.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "banquets", "funds", "sequence", "stats"}

    state["funds"]["g1"] = 1
    state["banquets"].clear()
    assert p.guild_funds("g1") == 8800
    assert p.buff_table("g1") == {"roast": 4}

    clone = planner()
    clone.restore(pristine)
    assert clone.guild_funds("g1") == 8800
    assert clone.buff_table("g1") == {"roast": 4}
    assert clone.slot_view("g1")[0].quality == 4
    assert clone.stats() == p.stats()


def test_restore_rejects_malformed_state():
    p = opened()
    bad_states = [
        None,
        {},
        {"version": 2, "banquets": {}, "funds": {}, "sequence": 0, "stats": {}},
        {"version": 1, "banquets": [], "funds": {}, "sequence": 0, "stats": {}},
        {"version": 1, "banquets": {}, "funds": [], "sequence": 0, "stats": {}},
        {"version": 1, "banquets": {}, "funds": {}, "sequence": 0,
         "stats": {"opened": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(bf.BanquetError) as exc:
            p.restore(bad)
        assert exc.value.code == "BANQUET_SNAPSHOT_INVALID"
    assert p.guild_funds("g1") == 8800
    assert p.banquet("g1").status == "open"
