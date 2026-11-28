import copy
import threading

import pytest

import steed_stable_ledger as steed

NOW = 1_700_006_400  # midnight UTC, so day arithmetic stays unambiguous


def ledger(**kwargs):
    return steed.SteedStableLedger(**kwargs)


def test_acquire_registers_steed_at_full_stamina():
    stable = ledger()
    view = stable.acquire("st-1", quality=1, now=NOW)
    assert view.steed_id == "st-1"
    assert view.quality == 1
    assert view.stamina == 100
    assert view.max_stamina == 100
    assert view.exp_total == 0
    assert view.mounted is False
    assert view.feed_ready_at == 0
    assert view.trains_today == 0
    assert [row.steed_id for row in stable.stable()] == ["st-1"]
    assert stable.stats()["acquired"] == 1


def test_acquire_beyond_stable_capacity_is_refused():
    stable = ledger(max_steeds=1)
    stable.acquire("st-1", now=NOW)
    with pytest.raises(steed.SteedError) as exc:
        stable.acquire("st-2", now=NOW)
    assert exc.value.code == "STEED_STABLE_FULL"
    assert [row.steed_id for row in stable.stable()] == ["st-1"]
    assert stable.stats()["acquired"] == 1


def test_acquire_rejects_invalid_arguments_and_duplicates():
    stable = ledger()
    stable.acquire("st-1", now=NOW)
    with pytest.raises(steed.SteedError) as exc:
        stable.acquire("st-1", now=NOW)
    assert exc.value.code == "STEED_ALREADY_EXISTS"
    bad_calls = [
        dict(steed_id="", quality=1, now=NOW),
        dict(steed_id="st-2", quality=0, now=NOW),
        dict(steed_id="st-2", quality=6, now=NOW),
        dict(steed_id="st-2", quality=1, stamina=-1, now=NOW),
        dict(steed_id="st-2", quality=1, stamina=101, now=NOW),
    ]
    for kwargs in bad_calls:
        with pytest.raises(steed.SteedError) as exc:
            stable.acquire(**kwargs)
        assert exc.value.code == "STEED_INVALID_REQUEST"
    assert [row.steed_id for row in stable.stable()] == ["st-1"]
    assert stable.stats()["acquired"] == 1


def test_mount_and_dismount_toggle_state():
    stable = ledger()
    stable.acquire("st-1", now=NOW)
    assert stable.mount("st-1", now=NOW) is True
    assert stable.steed_view("st-1").mounted is True
    with pytest.raises(steed.SteedError) as exc:
        stable.mount("st-1", now=NOW)
    assert exc.value.code == "STEED_ALREADY_MOUNTED"
    assert stable.dismount("st-1") is True
    assert stable.steed_view("st-1").mounted is False
    assert stable.dismount("st-1") is False
    assert stable.stats()["mounted"] == 1
    assert stable.stats()["dismounted"] == 1


def test_mount_with_empty_stamina_is_refused():
    stable = ledger()
    stable.acquire("st-1", stamina=0, now=NOW)
    with pytest.raises(steed.SteedError) as exc:
        stable.mount("st-1", now=NOW)
    assert exc.value.code == "STEED_EXHAUSTED"
    assert stable.steed_view("st-1").mounted is False
    assert stable.stats()["mounted"] == 0


def test_ride_tick_converts_seconds_into_distance_and_stamina():
    stable = ledger()
    stable.acquire("st-1", quality=2, now=NOW)
    stable.mount("st-1", now=NOW)
    out = stable.ride_tick("st-1", 5, now=NOW + 1)
    assert out.steed_id == "st-1"
    assert out.distance == 50
    assert out.stamina_left == 95
    assert out.mounted is True
    assert stable.steed_view("st-1").stamina == 95
    assert stable.stats()["ridden_seconds"] == 5


def test_ride_tick_requires_a_mounted_steed():
    stable = ledger()
    stable.acquire("st-1", now=NOW)
    with pytest.raises(steed.SteedError) as exc:
        stable.ride_tick("st-1", 1, now=NOW)
    assert exc.value.code == "STEED_NOT_MOUNTED"
    stable.mount("st-1", now=NOW)
    with pytest.raises(steed.SteedError) as exc:
        stable.ride_tick("st-1", 0, now=NOW)
    assert exc.value.code == "STEED_INVALID_REQUEST"
    assert stable.stats()["ridden_seconds"] == 0


def test_feed_restores_stamina_and_never_passes_the_cap():
    stable = ledger()
    stable.acquire("st-1", stamina=90, now=NOW)
    view = stable.feed("st-1", 3, now=NOW)
    assert view.stamina == 100
    assert view.feed_ready_at == NOW + 60

    other = ledger()
    other.acquire("st-1", stamina=50, now=NOW)
    assert other.feed("st-1", 1, now=NOW).stamina == 60
    for quality in (0, 4):
        with pytest.raises(steed.SteedError) as exc:
            other.feed("st-1", quality, now=NOW + 600)
        assert exc.value.code == "STEED_INVALID_REQUEST"
    assert other.stats()["feed"] == 1


def test_feed_cooldown_follows_server_time():
    stable = ledger()
    stable.acquire("st-1", stamina=50, now=NOW)
    assert stable.feed("st-1", 1, now=NOW).stamina == 60
    with pytest.raises(steed.SteedError) as exc:
        stable.feed("st-1", 2, now=NOW + 30)
    assert exc.value.code == "STEED_FEED_COOLDOWN"
    assert stable.steed_view("st-1").stamina == 60
    assert stable.feed("st-1", 1, now=NOW + 60).stamina == 70
    assert stable.stats()["feed"] == 2


def test_train_grants_decreasing_experience_within_the_day():
    stable = ledger()
    stable.acquire("st-1", now=NOW)
    gained = [stable.train("st-1", now=NOW + index).exp_gained for index in range(5)]
    assert gained == [20, 16, 12, 8, 4]
    final = stable.steed_view("st-1")
    assert final.exp_total == 60
    assert final.trains_today == 5
    assert stable.stats()["train"] == 5


def test_concurrent_training_never_exceeds_the_daily_cap():
    stable = ledger()
    stable.acquire("st-1", now=NOW)
    accepted = []
    refused = []
    errors = []
    barrier = threading.Barrier(8)

    def worker():
        try:
            barrier.wait(timeout=5)
            stable.train("st-1", now=NOW)
            accepted.append(1)
        except steed.SteedError as exc:
            refused.append(exc.code)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(accepted) == 5
    assert refused == ["STEED_TRAIN_CAP"] * 3
    final = stable.steed_view("st-1")
    assert final.trains_today == 5
    assert final.exp_total == 60


def test_training_cap_resets_on_the_next_utc_day():
    stable = ledger()
    stable.acquire("st-1", now=NOW)
    for index in range(5):
        stable.train("st-1", now=NOW + index)
    with pytest.raises(steed.SteedError) as exc:
        stable.train("st-1", now=NOW + 300)
    assert exc.value.code == "STEED_TRAIN_CAP"
    refreshed = stable.train("st-1", now=NOW + 86400)
    assert refreshed.trains_today == 1
    assert refreshed.exp_gained == 20
    assert refreshed.exp_total == 80


def test_release_requires_dismount_then_frees_the_slot():
    stable = ledger(max_steeds=1)
    stable.acquire("st-1", now=NOW)
    stable.mount("st-1", now=NOW)
    with pytest.raises(steed.SteedError) as exc:
        stable.release("st-1")
    assert exc.value.code == "STEED_MOUNTED"
    stable.dismount("st-1")
    refund = stable.release("st-1")
    assert refund == {"feed": 2, "exp": 0}
    assert stable.stable() == []
    with pytest.raises(steed.SteedError) as exc:
        stable.steed_view("st-1")
    assert exc.value.code == "STEED_UNKNOWN"
    stable.acquire("st-2", now=NOW)
    assert [row.steed_id for row in stable.stable()] == ["st-2"]
    assert stable.stats()["released"] == 1


def test_snapshot_is_detached_and_restore_keeps_mount_and_counters():
    stable = ledger()
    stable.acquire("st-1", quality=2, now=NOW)
    stable.acquire("st-2", now=NOW)
    stable.mount("st-1", now=NOW)
    stable.ride_tick("st-1", 5, now=NOW + 1)
    stable.train("st-2", now=NOW)

    state = stable.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "steeds", "mounted", "training", "stats"}

    state["steeds"].clear()
    state["stats"]["acquired"] = 999
    assert stable.steed_view("st-1").stamina == 95
    assert stable.stats()["acquired"] == 2

    clone = ledger()
    clone.restore(pristine)
    assert clone.stats()["restores"] == 1
    first = clone.steed_view("st-1")
    assert first.stamina == 95
    assert first.quality == 2
    assert first.mounted is True
    second = clone.steed_view("st-2")
    assert second.exp_total == 20
    assert second.trains_today == 1
    assert clone.dismount("st-1") is True


def test_unknown_steed_is_refused_by_every_state_changing_call():
    stable = ledger()
    calls = [
        lambda: stable.mount("ghost", now=NOW),
        lambda: stable.ride_tick("ghost", 1, now=NOW),
        lambda: stable.feed("ghost", 1, now=NOW),
        lambda: stable.train("ghost", now=NOW),
        lambda: stable.release("ghost"),
    ]
    for call in calls:
        with pytest.raises(steed.SteedError) as exc:
            call()
        assert exc.value.code == "STEED_UNKNOWN"
    assert stable.stable() == []
    assert stable.stats()["acquired"] == 0
