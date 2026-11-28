import copy
import threading

import pytest

import crop_plot_cycle_guard as crop

NOW = 1_700_000_000
GROW = 120
BOOST = 30
WITHER = 180


def guard(**kwargs):
    return crop.CropPlotCycle(**kwargs)


def planted(**kwargs):
    cycle = guard(**kwargs)
    cycle.plant("p1", "wheat", owner="acc-1", now=NOW)
    return cycle


def test_plant_starts_growing_plot_with_booked_maturity():
    cycle = guard()
    view = cycle.plant("p1", "wheat", owner="acc-1", now=NOW)
    assert view.plot_id == "p1"
    assert view.owner == "acc-1"
    assert view.crop == "wheat"
    assert view.state == crop.PLOT_GROWING
    assert view.planted_at == NOW
    assert view.mature_at == NOW + GROW
    assert view.remaining_yield == 10
    assert view.waterings == 0
    assert cycle.stats()["planted"] == 1


def test_plant_beyond_plot_capacity_is_refused():
    cycle = guard(max_plots=2)
    cycle.plant("p1", "wheat", owner="acc-1", now=NOW)
    cycle.plant("p2", "barley", owner="acc-1", now=NOW)
    with pytest.raises(crop.CropPlotError) as exc:
        cycle.plant("p3", "rye", owner="acc-1", now=NOW)
    assert exc.value.code == "CROP_PLOT_LIMIT"
    assert [view.plot_id for view in cycle.plots()] == ["p1", "p2"]
    assert cycle.stats()["planted"] == 2


def test_plant_rejects_invalid_arguments():
    cycle = guard()
    bad_calls = [
        dict(plot_id="", crop="wheat", owner="acc-1", now=NOW),
        dict(plot_id="p1", crop="   ", owner="acc-1", now=NOW),
        dict(plot_id="p1", crop="wheat", owner="", now=NOW),
        dict(plot_id="p1", crop="wheat", owner="acc-1", now=-1),
    ]
    for kwargs in bad_calls:
        with pytest.raises(crop.CropPlotError) as exc:
            cycle.plant(**kwargs)
        assert exc.value.code == "CROP_INVALID_REQUEST"
    assert cycle.plots() == []
    assert cycle.stats()["planted"] == 0


def test_status_turns_mature_exactly_at_booked_time():
    cycle = planted()
    assert cycle.status("p1", now=NOW + GROW - 1).state == crop.PLOT_GROWING
    assert cycle.status("p1", now=NOW).remaining_yield == 10
    mature = cycle.status("p1", now=NOW + GROW)
    assert mature.state == crop.PLOT_MATURE
    assert mature.mature_at == NOW + GROW
    later = cycle.status("p1", now=NOW + GROW + 30)
    assert later.state == crop.PLOT_MATURE
    assert later.remaining_yield == 10


def test_water_pulls_maturity_earlier_and_caps_count():
    cycle = planted()
    first = cycle.water("p1", now=NOW)
    assert first.waterings == 1
    assert first.mature_at == NOW + GROW - BOOST
    second = cycle.water("p1", now=NOW)
    assert second.waterings == 2
    assert second.mature_at == NOW + GROW - 2 * BOOST
    third = cycle.water("p1", now=NOW)
    assert third.waterings == 3
    assert third.mature_at == NOW + GROW - 3 * BOOST
    with pytest.raises(crop.CropPlotError) as exc:
        cycle.water("p1", now=NOW)
    assert exc.value.code == "CROP_WATER_LIMIT"
    assert cycle.status("p1", now=NOW).waterings == 3
    assert cycle.stats()["watered"] == 3


def test_water_after_maturity_is_refused():
    cycle = planted()
    with pytest.raises(crop.CropPlotError) as exc:
        cycle.water("p1", now=NOW + GROW)
    assert exc.value.code == "CROP_PLOT_NOT_GROWING"
    assert cycle.status("p1", now=NOW + GROW).waterings == 0
    assert cycle.stats()["watered"] == 0


def test_harvest_takes_remaining_yield_and_closes_plot():
    cycle = planted()
    out = cycle.harvest("p1", now=NOW + GROW + 20)
    assert out.plot_id == "p1"
    assert out.crop == "wheat"
    assert out.amount == 10
    assert out.state == crop.PLOT_IDLE
    after = cycle.status("p1", now=NOW + GROW + 20)
    assert after.state == crop.PLOT_IDLE
    assert after.remaining_yield == 0
    assert cycle.stats()["harvested"] == 10


def test_harvest_before_maturity_is_refused():
    cycle = planted()
    with pytest.raises(crop.CropPlotError) as exc:
        cycle.harvest("p1", now=NOW + GROW - 1)
    assert exc.value.code == "CROP_PLOT_NOT_MATURE"
    assert cycle.stats()["harvested"] == 0
    assert cycle.status("p1", now=NOW + GROW - 1).remaining_yield == 10


def test_steal_takes_a_share_and_leaves_the_rest_to_the_owner():
    cycle = planted()
    first = cycle.steal("p1", "visitor-a", now=NOW + GROW + 10)
    assert first.plot_id == "p1"
    assert first.visitor == "visitor-a"
    assert first.amount == 3
    assert first.remaining_yield == 7
    assert first.state == crop.PLOT_MATURE
    second = cycle.steal("p1", "visitor-b", now=NOW + GROW + 11)
    assert second.amount == 3
    assert second.remaining_yield == 4
    owner_share = cycle.harvest("p1", now=NOW + GROW + 20)
    assert owner_share.amount == 4
    assert cycle.stats()["stolen"] == 6
    assert cycle.stats()["harvested"] == 4


def test_steal_quota_is_limited_per_visitor_and_plot():
    cycle = planted()
    cycle.steal("p1", "visitor-a", now=NOW + GROW + 10)
    cycle.steal("p1", "visitor-a", now=NOW + GROW + 60)
    with pytest.raises(crop.CropPlotError) as exc:
        cycle.steal("p1", "visitor-a", now=NOW + GROW + 90)
    assert exc.value.code == "CROP_STEAL_LIMIT"
    assert cycle.status("p1", now=NOW + GROW + 90).remaining_yield == 4
    assert cycle.stats()["stolen"] == 6


def test_steal_never_exceeds_remaining_yield():
    cycle = planted(max_steals_per_day=5)
    amounts = [
        cycle.steal("p1", "visitor-%d" % index, now=NOW + GROW + 10 + index).amount
        for index in range(4)
    ]
    assert amounts == [3, 3, 3, 1]
    view = cycle.status("p1", now=NOW + GROW + 20)
    assert view.remaining_yield == 0
    assert view.state == crop.PLOT_IDLE
    assert cycle.stats()["stolen"] == 10


def test_steal_on_growing_plot_is_refused():
    cycle = planted()
    with pytest.raises(crop.CropPlotError) as exc:
        cycle.steal("p1", "visitor-a", now=NOW + GROW - 1)
    assert exc.value.code == "CROP_PLOT_NOT_MATURE"
    assert cycle.status("p1", now=NOW + GROW - 1).remaining_yield == 10
    assert cycle.stats()["stolen"] == 0


def test_withered_plot_is_cleared_and_slot_becomes_reusable():
    cycle = planted()
    late = NOW + GROW + WITHER + 5000
    view = cycle.status("p1", now=late)
    assert view.state == crop.PLOT_WITHERED
    assert view.remaining_yield == 0
    with pytest.raises(crop.CropPlotError) as exc:
        cycle.harvest("p1", now=late)
    assert exc.value.code == "CROP_PLOT_WITHERED"
    assert cycle.clear_withered("p1", now=late) is True
    assert cycle.clear_withered("p1", now=late) is False
    assert cycle.status("p1", now=late).state == crop.PLOT_IDLE
    again = cycle.plant("p1", "barley", owner="acc-1", now=late)
    assert again.crop == "barley"
    assert again.remaining_yield == 10
    assert cycle.stats()["cleared"] == 1


def test_concurrent_watering_stops_at_the_hard_cap():
    cycle = planted(max_waterings=3)
    successes = []
    refusals = []
    barrier = threading.Barrier(8)

    def worker():
        try:
            barrier.wait(timeout=5)
            cycle.water("p1", now=NOW)
            successes.append(1)
        except crop.CropPlotError as exc:
            refusals.append(exc.code)
        except Exception as exc:  # pragma: no cover - reported through refusals
            refusals.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(successes) == 3
    assert refusals == ["CROP_WATER_LIMIT"] * 5
    assert cycle.status("p1", now=NOW).waterings == 3
    assert cycle.stats()["watered"] == 3


def test_snapshot_is_detached_and_restore_roundtrips():
    cycle = planted()
    cycle.water("p1", now=NOW)
    cycle.steal("p1", "visitor-a", now=NOW + GROW + 10)
    state = cycle.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "plots", "steals", "stats"}

    state["plots"].clear()
    state["stats"]["stolen"] = 999
    assert cycle.stats()["stolen"] == 3
    assert cycle.status("p1", now=NOW).remaining_yield == 7

    clone = guard()
    clone.restore(pristine)
    assert clone.stats()["stolen"] == 3
    assert clone.stats()["watered"] == 1
    assert clone.status("p1", now=NOW).remaining_yield == 7
    assert clone.status("p1", now=NOW).waterings == 1
    assert clone.harvest("p1", now=NOW + GROW + 20).amount == 7
