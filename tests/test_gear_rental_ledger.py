import copy
import threading

import pytest

import gear_rental_ledger as gr

T0 = "2026-11-28T09:00:00+00:00"
T1H = "2026-11-28T10:00:00+00:00"
T1D = "2026-11-29T09:00:00+00:00"
T2D = "2026-11-30T09:00:00+00:00"
T3D = "2026-12-01T09:00:00+00:00"


def ledger(**kwargs):
    return gr.GearRentalLedger(**kwargs)


def stocked(**kwargs):
    lg = ledger(**kwargs)
    lg.register_gear(gear_id="sword-1", owner="alice", durability=100)
    lg.credit("bob", 1000)
    return lg


def test_register_gear_validates_and_reports_state():
    lg = ledger()
    gear = lg.register_gear(gear_id="sword-1", owner="alice", durability=80)
    assert gear.gear_id == "sword-1"
    assert gear.owner == "alice"
    assert gear.durability == 80
    assert gear.max_durability == 100
    assert gear.status == "available"
    assert lg.gear("sword-1") == gear
    assert lg.stats()["registered"] == 1

    with pytest.raises(gr.RentalError) as exc:
        lg.register_gear(gear_id="sword-1", owner="bob")
    assert exc.value.code == "GEAR_DUPLICATE"
    for durability in (0, 101):
        with pytest.raises(gr.RentalError) as exc:
            lg.register_gear(gear_id=f"sword-{durability}", owner="alice",
                             durability=durability)
        assert exc.value.code == "GEAR_INVALID"
    with pytest.raises(gr.RentalError) as exc:
        lg.register_gear(gear_id="  ", owner="alice")
    assert exc.value.code == "GEAR_INVALID"
    with pytest.raises(gr.RentalError) as exc:
        lg.gear("sword-404")
    assert exc.value.code == "GEAR_UNKNOWN"
    assert lg.stats()["registered"] == 1


def test_quote_multiplies_daily_rent_and_deposit():
    lg = stocked()
    quote = lg.quote(gear_id="sword-1", days=3)
    assert quote.gear_id == "sword-1"
    assert quote.days == 3
    assert quote.rent_total == 150
    assert quote.deposit_total == 200
    assert lg.quote(gear_id="sword-1", days=1).rent_total == 50
    for days in (0, -2):
        with pytest.raises(gr.RentalError) as exc:
            lg.quote(gear_id="sword-1", days=days)
        assert exc.value.code == "GEAR_INVALID"
    with pytest.raises(gr.RentalError) as exc:
        lg.quote(gear_id="sword-404", days=1)
    assert exc.value.code == "GEAR_UNKNOWN"


def test_rent_escrows_deposit_and_prepays_rent():
    lg = stocked()
    lease = lg.rent(request_id="req-1", gear_id="sword-1", renter="bob",
                    days=3, now=T0)
    assert lease.lease_id == "req-1"
    assert lease.gear_id == "sword-1"
    assert lease.renter == "bob"
    assert lease.owner == "alice"
    assert lease.days == 3
    assert lease.rented_at == T0
    assert lease.due_at == T3D
    assert lease.deposit == 200
    assert lease.rent_paid == 150
    assert lease.renewal_count == 0
    assert lease.status == "active"
    assert lg.balance("bob") == 650
    assert lg.balance("alice") == 150
    assert lg.gear("sword-1").status == "rented"
    assert lg.lease("req-1") == lease
    assert lg.active_leases() == ("req-1",)
    assert lg.stats()["rented"] == 1
    assert lg.stats()["rent_collected"] == 150


def test_rent_rejects_busy_gear_poor_renter_and_capacity():
    lg = stocked()
    lg.rent(request_id="req-1", gear_id="sword-1", renter="bob", days=1,
            now=T0)
    with pytest.raises(gr.RentalError) as exc:
        lg.rent(request_id="req-2", gear_id="sword-1", renter="bob", days=1,
                now=T0)
    assert exc.value.code == "GEAR_BUSY"

    lg.register_gear(gear_id="sword-2", owner="alice")
    with pytest.raises(gr.RentalError) as exc:
        lg.rent(request_id="req-3", gear_id="sword-2", renter="alice", days=1,
                now=T0)
    assert exc.value.code == "GEAR_INVALID"

    lg.credit("carol", 100)
    with pytest.raises(gr.RentalError) as exc:
        lg.rent(request_id="req-4", gear_id="sword-2", renter="carol", days=1,
                now=T0)
    assert exc.value.code == "GEAR_INSUFFICIENT"
    assert lg.balance("carol") == 100
    assert lg.gear("sword-2").status == "available"

    for days in (0, -1):
        with pytest.raises(gr.RentalError) as exc:
            lg.rent(request_id="req-5", gear_id="sword-2", renter="bob",
                    days=days, now=T0)
        assert exc.value.code == "GEAR_INVALID"
    with pytest.raises(gr.RentalError) as exc:
        lg.rent(request_id="req-6", gear_id="sword-404", renter="bob", days=1,
                now=T0)
    assert exc.value.code == "GEAR_UNKNOWN"

    tight = ledger(max_leases=1)
    tight.register_gear(gear_id="g-1", owner="alice")
    tight.register_gear(gear_id="g-2", owner="alice")
    tight.credit("bob", 1000)
    tight.credit("carol", 1000)
    tight.rent(request_id="r-1", gear_id="g-1", renter="bob", days=1, now=T0)
    with pytest.raises(gr.RentalError) as exc:
        tight.rent(request_id="r-2", gear_id="g-2", renter="carol", days=1,
                   now=T0)
    assert exc.value.code == "GEAR_CAPACITY"
    assert tight.stats()["rented"] == 1


def test_rent_request_is_idempotent():
    lg = stocked()
    first = lg.rent(request_id="req-1", gear_id="sword-1", renter="bob",
                    days=1, now=T0)
    again = lg.rent(request_id="req-1", gear_id="sword-1", renter="bob",
                    days=1, now=T1H)
    assert again == first
    assert lg.balance("bob") == 750
    assert lg.stats()["rented"] == 1
    assert lg.stats()["rent_collected"] == 50
    assert len(lg.active_leases()) == 1


def test_renew_charges_rent_and_counts_renewals():
    lg = stocked()
    lg.rent(request_id="req-1", gear_id="sword-1", renter="bob", days=1,
            now=T0)
    lease = lg.renew(request_id="ren-1", lease_id="req-1", days=2, now=T0)
    assert lease.renewal_count == 1
    assert lease.rent_paid == 150
    assert lease.days == 1
    assert lease.status == "active"
    assert lg.balance("bob") == 650
    assert lg.balance("alice") == 150

    again = lg.renew(request_id="ren-1", lease_id="req-1", days=2, now=T1H)
    assert again.renewal_count == 1
    assert again.rent_paid == 150
    assert lg.balance("bob") == 650
    assert lg.stats()["renewed"] == 1
    assert lg.stats()["rent_collected"] == 150


def test_renew_rejects_limit_and_short_balance():
    lg = stocked(max_renewals=1)
    lg.rent(request_id="req-1", gear_id="sword-1", renter="bob", days=1,
            now=T0)
    lg.renew(request_id="ren-1", lease_id="req-1", days=1, now=T0)
    with pytest.raises(gr.RentalError) as exc:
        lg.renew(request_id="ren-2", lease_id="req-1", days=1, now=T0)
    assert exc.value.code == "GEAR_RENEWAL_LIMIT"
    assert lg.stats()["renewed"] == 1

    poor = ledger()
    poor.register_gear(gear_id="sword-1", owner="alice")
    poor.credit("dave", 400)
    poor.rent(request_id="req-1", gear_id="sword-1", renter="dave", days=1,
              now=T0)
    assert poor.balance("dave") == 150
    with pytest.raises(gr.RentalError) as exc:
        poor.renew(request_id="ren-1", lease_id="req-1", days=4, now=T0)
    assert exc.value.code == "GEAR_INSUFFICIENT"
    assert poor.balance("dave") == 150
    assert poor.stats()["renewed"] == 0


def test_return_before_due_releases_gear_and_deposit():
    lg = stocked(maintenance_per_point=0)
    lg.rent(request_id="req-1", gear_id="sword-1", renter="bob", days=3,
            now=T0)
    out = lg.return_gear(lease_id="req-1", now=T2D)
    assert out.lease_id == "req-1"
    assert out.status == "returned"
    assert out.elapsed_days == 2
    assert out.overdue_days == 0
    assert out.deposit_returned == 200
    assert out.deposit_forfeited == 0
    assert out.duplicate is False
    assert lg.balance("bob") == 850
    assert lg.gear("sword-1").status == "available"
    assert lg.gear("sword-1").owner == "alice"
    assert lg.lease("req-1").status == "returned"
    assert lg.active_leases() == ()
    assert lg.stats()["returned"] == 1

    with pytest.raises(gr.RentalError) as exc:
        lg.return_gear(lease_id="req-1", now=T3D)
    assert exc.value.code == "GEAR_NOT_ACTIVE"
    with pytest.raises(gr.RentalError) as exc:
        lg.return_gear(lease_id="req-404", now=T3D)
    assert exc.value.code == "GEAR_UNKNOWN"


def test_settle_overdue_confiscates_deposit_and_damages_gear():
    lg = stocked(grace_days=1)
    lg.rent(request_id="req-1", gear_id="sword-1", renter="bob", days=1,
            now=T0)
    assert lg.balance("bob") == 750
    assert lg.balance("alice") == 50

    with pytest.raises(gr.RentalError) as exc:
        lg.settle_overdue(lease_id="req-1", now=T1H)
    assert exc.value.code == "GEAR_NOT_OVERDUE"
    with pytest.raises(gr.RentalError) as exc:
        lg.settle_overdue(lease_id="req-1", now=T1D)
    assert exc.value.code == "GEAR_NOT_OVERDUE"

    out = lg.settle_overdue(lease_id="req-1", now=T3D)
    assert out.lease_id == "req-1"
    assert out.status == "confiscated"
    assert out.deposit_forfeited == 200
    assert out.gear_status == "damaged"
    assert out.duplicate is False
    assert lg.balance("alice") == 250
    assert lg.balance("bob") == 750
    assert lg.gear("sword-1").status == "damaged"
    assert lg.lease("req-1").status == "confiscated"
    assert lg.active_leases() == ()
    assert lg.stats()["confiscated"] == 1


def test_settle_overdue_is_idempotent():
    lg = stocked(grace_days=1)
    lg.rent(request_id="req-1", gear_id="sword-1", renter="bob", days=1,
            now=T0)
    first = lg.settle_overdue(lease_id="req-1", now=T3D)
    again = lg.settle_overdue(lease_id="req-1", now=T3D)
    assert again.duplicate is True
    assert again.status == first.status == "confiscated"
    assert again.deposit_forfeited == first.deposit_forfeited == 200
    assert lg.balance("alice") == 250
    assert lg.stats()["confiscated"] == 1
    with pytest.raises(gr.RentalError) as exc:
        lg.settle_overdue(lease_id="req-404", now=T3D)
    assert exc.value.code == "GEAR_UNKNOWN"


def test_apply_wear_only_on_rented_gear_and_floors_at_zero():
    lg = stocked()
    with pytest.raises(gr.RentalError) as exc:
        lg.apply_wear(gear_id="sword-1", points=10)
    assert exc.value.code == "GEAR_NOT_RENTED"
    lg.rent(request_id="req-1", gear_id="sword-1", renter="bob", days=2,
            now=T0)
    assert lg.apply_wear(gear_id="sword-1", points=30) == 70
    assert lg.apply_wear(gear_id="sword-1", points=90) == 0
    for points in (0, -3):
        with pytest.raises(gr.RentalError) as exc:
            lg.apply_wear(gear_id="sword-1", points=points)
        assert exc.value.code == "GEAR_INVALID"
    with pytest.raises(gr.RentalError) as exc:
        lg.apply_wear(gear_id="sword-404", points=1)
    assert exc.value.code == "GEAR_UNKNOWN"


def test_concurrent_rent_of_same_gear_succeeds_once():
    lg = ledger()
    lg.register_gear(gear_id="sword-1", owner="alice")
    renters = [f"renter-{index}" for index in range(8)]
    for renter in renters:
        lg.credit(renter, 1000)
    leases = []
    errors = []
    barrier = threading.Barrier(len(renters))

    def worker(renter):
        try:
            barrier.wait(timeout=5)
            leases.append(lg.rent(request_id=f"req-{renter}", gear_id="sword-1",
                                  renter=renter, days=1, now=T0))
        except Exception as exc:  # pragma: no cover - collected below
            errors.append(getattr(exc, "code", repr(exc)))

    threads = [threading.Thread(target=worker, args=(renter,))
               for renter in renters]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(leases) == 1
    assert errors == ["GEAR_BUSY"] * (len(renters) - 1)
    assert lg.gear("sword-1").status == "rented"
    assert lg.stats()["rented"] == 1
    assert sum(lg.balance(renter) for renter in renters) == 8000 - 250


def test_concurrent_rent_of_distinct_gears_all_succeed():
    lg = ledger()
    renters = [f"renter-{index}" for index in range(6)]
    for renter in renters:
        lg.register_gear(gear_id=f"gear-{renter}", owner="alice")
        lg.credit(renter, 1000)
    leases = []
    errors = []
    barrier = threading.Barrier(len(renters))

    def worker(renter):
        try:
            barrier.wait(timeout=5)
            leases.append(lg.rent(request_id=f"req-{renter}",
                                  gear_id=f"gear-{renter}", renter=renter,
                                  days=1, now=T0))
        except Exception as exc:  # pragma: no cover - collected below
            errors.append(getattr(exc, "code", repr(exc)))

    threads = [threading.Thread(target=worker, args=(renter,))
               for renter in renters]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(leases) == len(renters)
    assert lg.stats()["rented"] == len(renters)
    assert len(lg.active_leases()) == len(renters)
    assert all(lg.balance(renter) == 750 for renter in renters)


def test_snapshot_roundtrip_and_restore_validation():
    lg = stocked()
    lg.rent(request_id="req-1", gear_id="sword-1", renter="bob", days=3,
            now=T0)

    state = lg.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "gears", "leases", "balances",
                             "requests", "stats"}

    state["leases"].clear()
    state["balances"]["bob"] = 0
    state["stats"]["rented"] = 99
    assert lg.lease("req-1").status == "active"
    assert lg.balance("bob") == 650
    assert lg.stats()["rented"] == 1

    clone = ledger()
    clone.restore(pristine)
    assert clone.lease("req-1").status == "active"
    assert clone.balance("bob") == 650
    assert clone.balance("alice") == 150
    assert clone.gear("sword-1").status == "rented"
    assert clone.active_leases() == ("req-1",)
    assert clone.stats()["rented"] == 1
    assert clone.return_gear(lease_id="req-1", now=T1D).status == "returned"


def test_restore_rejects_malformed_state_without_side_effects():
    lg = stocked()
    lg.rent(request_id="req-1", gear_id="sword-1", renter="bob", days=2,
            now=T0)
    bad_states = [
        None,
        {},
        {"version": 2, "gears": {}, "leases": {}, "balances": {},
         "requests": {}, "stats": {}},
        {"version": 1, "gears": [], "leases": {}, "balances": {},
         "requests": {}, "stats": {}},
        {"version": 1, "gears": {}, "leases": [], "balances": {},
         "requests": {}, "stats": {}},
        {"version": 1, "gears": {}, "leases": {}, "balances": {},
         "requests": {}, "stats": {"rented": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(gr.RentalError) as exc:
            lg.restore(bad)
        assert exc.value.code == "GEAR_SNAPSHOT_INVALID"
    assert lg.lease("req-1").status == "active"
    assert lg.balance("bob") == 650
    assert lg.stats()["rented"] == 1
