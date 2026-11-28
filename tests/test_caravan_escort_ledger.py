import copy
import threading

import pytest

import caravan_escort_ledger as ce

T0 = "2026-11-28T09:00:00+00:00"
T100 = "2026-11-28T09:01:40+00:00"
T301 = "2026-11-28T09:05:01+00:00"
T2400 = "2026-11-28T09:40:00+00:00"
T9000 = "2026-11-28T11:30:00+00:00"

ROUTE = ("gate", "pass", "keep")


def ledger(**kwargs):
    return ce.CaravanEscortLedger(**kwargs)


def create(lg, cid="cv-1", owner="alice", route=ROUTE, durability=100, now=T0):
    return lg.create_caravan(caravan_id=cid, owner=owner, route=list(route),
                             cargo_durability=durability, now=now)


def advance_and_repel(lg, cid, guard_id, now=T0):
    out = lg.advance(cid, now)
    assert lg.record_damage(caravan_id=cid, guard_id=guard_id,
                            amount=out.wave.raider_hp, now=now) == out.wave.raider_hp
    lg.resolve_wave(cid, now)
    return out


def test_create_caravan_withholds_deposit_and_reports_state():
    lg = ledger()
    state = create(lg)
    assert state.caravan_id == "cv-1"
    assert state.owner == "alice"
    assert state.route == ROUTE
    assert state.durability == 100
    assert state.max_durability == 100
    assert state.position == 0
    assert state.status == "escorting"
    assert state.deposit == 100
    assert state.created_at == T0
    assert lg.caravan("cv-1") == state
    assert lg.stats() == {"caravans_created": 1, "waves": 0, "repelled": 0,
                          "damage_applied": 0, "deliveries": 0, "failed": 0,
                          "duplicate_deliveries": 0, "escrow_total": 100}


def test_create_rejects_duplicate_invalid_and_over_capacity():
    lg = ledger()
    create(lg)
    with pytest.raises(ce.CaravanError) as exc:
        create(lg)
    assert exc.value.code == "CARAVAN_DUPLICATE"

    for kwargs in (dict(owner="", route=ROUTE, durability=100),
                   dict(owner="bob", route=(), durability=100),
                   dict(owner="bob", route=("gate",), durability=0)):
        with pytest.raises(ce.CaravanError) as exc:
            create(lg, "cv-x", **kwargs)
        assert exc.value.code == "CARAVAN_INVALID"

    assert lg.stats()["caravans_created"] == 1
    tiny = ledger(max_caravans=1)
    create(tiny, "cv-1")
    with pytest.raises(ce.CaravanError) as exc:
        create(tiny, "cv-2")
    assert exc.value.code == "CARAVAN_CAPACITY_EXCEEDED"
    assert tiny.stats()["caravans_created"] == 1


def test_wave_damage_is_seed_deterministic():
    lg = ledger()
    assert [lg.wave_damage(index) for index in range(3)] == [40, 15, 35]
    assert lg.wave_damage(1) == lg.wave_damage(1)
    other = ledger(seed=7)
    assert other.wave_damage(0) == 20
    assert other.wave_damage(0) != lg.wave_damage(0)
    with pytest.raises(ce.CaravanError) as exc:
        lg.wave_damage(-1)
    assert exc.value.code == "CARAVAN_INVALID"


def test_advance_opens_wave_and_blocks_parallel_advance():
    lg = ledger()
    create(lg)
    results = []
    errors = []
    barrier = threading.Barrier(2)

    def worker():
        try:
            barrier.wait(timeout=5)
            results.append(lg.advance("cv-1", T0))
        except Exception as exc:  # pragma: no cover - aggregated below
            errors.append(getattr(exc, "code", repr(exc)))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(results) == 1
    assert errors == ["CARAVAN_WAVE_OPEN"]
    out = results[0]
    assert out.segment_index == 0
    assert out.wave.raider_hp == 120
    assert out.wave.cargo_damage == 40
    assert out.wave.resolved is False
    assert out.position == 1
    assert out.durability == 100
    assert lg.stats()["waves"] == 1


def test_resolve_without_guard_damage_applies_cargo_damage():
    lg = ledger()
    create(lg)
    out = lg.advance("cv-1", T0)
    assert out.wave.raider_hp == 120
    wave = lg.resolve_wave("cv-1", T0)
    assert wave.resolved is True
    assert wave.repelled is False
    assert lg.caravan("cv-1").durability == 60
    assert lg.caravan("cv-1").position == 1
    assert lg.stats()["damage_applied"] == 40
    assert lg.stats()["repelled"] == 0


def test_guard_damage_repels_wave_and_keeps_cargo():
    lg = ledger()
    create(lg)
    out = lg.advance("cv-1", T0)
    assert lg.record_damage(caravan_id="cv-1", guard_id="g1",
                            amount=out.wave.raider_hp, now=T0) == 120
    wave = lg.resolve_wave("cv-1", T0)
    assert wave.repelled is True
    assert lg.caravan("cv-1").durability == 100
    assert lg.stats()["repelled"] == 1
    assert lg.stats()["damage_applied"] == 0


def test_record_damage_rejects_missing_wave_and_bad_amount():
    lg = ledger()
    create(lg)
    with pytest.raises(ce.CaravanError) as exc:
        lg.record_damage(caravan_id="cv-1", guard_id="g1", amount=10, now=T0)
    assert exc.value.code == "CARAVAN_NO_WAVE"

    with pytest.raises(ce.CaravanError) as exc:
        lg.record_damage(caravan_id="cv-404", guard_id="g1", amount=10, now=T0)
    assert exc.value.code == "CARAVAN_UNKNOWN"

    lg.advance("cv-1", T0)
    for amount in (0, -5):
        with pytest.raises(ce.CaravanError) as exc:
            lg.record_damage(caravan_id="cv-1", guard_id="g1", amount=amount, now=T0)
        assert exc.value.code == "CARAVAN_INVALID"
    assert lg.contributions("cv-1") == ()


def test_contributions_are_sorted_by_damage_then_guard():
    lg = ledger()
    create(lg)
    lg.advance("cv-1", T0)
    lg.record_damage(caravan_id="cv-1", guard_id="g2", amount=100, now=T0)
    lg.record_damage(caravan_id="cv-1", guard_id="g1", amount=20, now=T0)
    assert lg.contributions("cv-1") == (("g2", 100), ("g1", 20))
    lg.resolve_wave("cv-1", T0)
    assert lg.caravan("cv-1").durability == 100


def test_deliver_pays_by_remaining_durability_ratio():
    lg = ledger()
    create(lg, durability=120)
    lg.advance("cv-1", T0)
    lg.resolve_wave("cv-1", T0)
    advance_and_repel(lg, "cv-1", "g1", T0)
    advance_and_repel(lg, "cv-1", "g1", T0)

    assert lg.caravan("cv-1").position == 3
    assert lg.caravan("cv-1").durability == 80
    out = lg.deliver("cv-1", T100)
    assert out.status == "delivered"
    assert out.penalty_percent == 0
    assert out.elapsed_seconds == 100
    assert out.payout == 200
    assert out.deposit_returned == 100
    assert out.deposit_forfeited == 0
    assert out.shares == (("g1", 200),)
    assert out.owner_amount == 0
    assert lg.stats()["deliveries"] == 1
    assert lg.stats()["escrow_total"] == 0


def test_deliver_applies_overtime_penalty_per_started_minute():
    lg = ledger()
    create(lg)
    for _ in range(3):
        advance_and_repel(lg, "cv-1", "g1", T0)
    out = lg.deliver("cv-1", T2400)
    assert out.status == "delivered"
    assert out.elapsed_seconds == 2400
    assert out.penalty_percent == 20
    assert out.payout == 240
    assert out.deposit_returned == 100
    assert out.shares == (("g1", 240),)
    assert out.owner_amount == 0


def test_overtime_penalty_caps_at_half():
    lg = ledger()
    create(lg)
    for _ in range(3):
        advance_and_repel(lg, "cv-1", "g1", T0)
    out = lg.deliver("cv-1", T9000)
    assert out.elapsed_seconds == 9000
    assert out.penalty_percent == 50
    assert out.payout == 150


def test_deliver_splits_payout_and_owner_keeps_remainder():
    lg = ledger()
    create(lg, route=("gate", "keep"))
    first = lg.advance("cv-1", T0)
    lg.record_damage(caravan_id="cv-1", guard_id="g1", amount=70, now=T0)
    lg.record_damage(caravan_id="cv-1", guard_id="g2", amount=50, now=T0)
    lg.resolve_wave("cv-1", T0)
    second = lg.advance("cv-1", T0)
    lg.record_damage(caravan_id="cv-1", guard_id="g1",
                     amount=second.wave.raider_hp, now=T0)
    lg.resolve_wave("cv-1", T0)
    assert first.wave.raider_hp == 120
    assert lg.caravan("cv-1").durability == 100

    out = lg.deliver("cv-1", T0)
    assert out.payout == 200
    assert out.shares == (("g1", 139), ("g2", 60))
    assert out.owner_amount == 1
    assert sum(amount for _, amount in out.shares) + out.owner_amount == out.payout


def test_duplicate_deliver_is_idempotent():
    lg = ledger()
    create(lg)
    for _ in range(3):
        advance_and_repel(lg, "cv-1", "g1", T0)
    first = lg.deliver("cv-1", T100)
    second = lg.deliver("cv-1", T2400)
    assert second.duplicate is True
    assert second.status == first.status == "delivered"
    assert second.payout == first.payout == 300
    assert second.elapsed_seconds == first.elapsed_seconds == 100
    assert second.deposit_returned == 100
    assert lg.stats()["deliveries"] == 1
    assert lg.stats()["duplicate_deliveries"] == 1
    assert lg.stats()["escrow_total"] == 0


def test_all_members_offline_beyond_grace_blocks_advance():
    lg = ledger()
    create(lg)
    lg.add_member("cv-1", "bob")
    lg.mark_member_offline(caravan_id="cv-1", member="alice", now=T0)
    lg.mark_member_offline(caravan_id="cv-1", member="bob", now=T0)
    with pytest.raises(ce.CaravanError) as exc:
        lg.advance("cv-1", T301)
    assert exc.value.code == "CARAVAN_MEMBERS_OFFLINE"
    assert lg.caravan("cv-1").position == 0

    lg.mark_member_online(caravan_id="cv-1", member="alice", now=T301)
    out = lg.advance("cv-1", T301)
    assert out.position == 1


def test_snapshot_roundtrip_and_restore_validation():
    lg = ledger()
    create(lg)
    out = lg.advance("cv-1", T0)
    lg.record_damage(caravan_id="cv-1", guard_id="g1",
                     amount=out.wave.raider_hp, now=T0)
    lg.resolve_wave("cv-1", T0)

    state = lg.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "caravans", "contributions", "waves",
                             "pauses", "settlements", "stats"}

    state["caravans"].clear()
    state["stats"]["waves"] = 99
    assert lg.caravan("cv-1").position == 1
    assert lg.stats()["waves"] == 1

    clone = ledger()
    clone.restore(pristine)
    assert clone.caravan("cv-1").position == 1
    assert clone.caravan("cv-1").durability == 100
    assert clone.contributions("cv-1") == (("g1", 120),)
    assert clone.stats()["caravans_created"] == 1
    assert clone.stats()["escrow_total"] == 100

    bad_states = [
        None,
        {},
        {"version": 2, "caravans": {}, "contributions": {}, "waves": {},
         "pauses": [], "settlements": {}, "stats": {}},
        {"version": 1, "caravans": [], "contributions": {}, "waves": {},
         "pauses": [], "settlements": {}, "stats": {}},
        {"version": 1, "caravans": {}, "contributions": {}, "waves": {},
         "pauses": [], "settlements": {}, "stats": {"waves": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(ce.CaravanError) as exc:
            clone.restore(bad)
        assert exc.value.code == "CARAVAN_SNAPSHOT_INVALID"
    assert clone.caravan("cv-1").position == 1
    assert clone.stats()["waves"] == 1
