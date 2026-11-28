import copy
import threading

import pytest

import marriage_bond_ledger as mb

T0 = "2026-11-28T09:00:00+00:00"
T300 = "2026-11-28T09:05:00+00:00"
T1D = "2026-11-29T09:00:00+00:00"
T8D = "2026-12-06T09:00:00+00:00"
REG = "2026-01-01T00:00:00+00:00"
MARRY = "2026-06-10T12:00:00+00:00"
ANN1 = "2027-06-10T12:00:00+00:00"
ANN1B = "2027-08-01T00:00:00+00:00"
ANN2 = "2028-06-10T12:00:00+00:00"


def ledger(**kwargs):
    return mb.MarriageBondLedger(**kwargs)


def pair_ready(**kwargs):
    lg = ledger(**kwargs)
    for name in ("alice", "bob"):
        lg.register_character(name, T0)
        lg.set_online(name, True, T0)
    lg.grant_ring("alice", 1)
    return lg


def marry(lg, now=T0, proposer="alice", target="bob", proposal_id="p-1"):
    lg.propose(proposal_id=proposal_id, proposer=proposer, target=target,
               now=now)
    return lg.accept_proposal(proposal_id=proposal_id, accepter=target, now=now)


def test_register_character_online_flag_and_rings():
    lg = ledger()
    character = lg.register_character("alice", T0)
    assert character.name == "alice"
    assert character.online is False
    assert character.rings == 0
    assert character.registered_at == T0
    assert lg.stats()["registered"] == 1

    with pytest.raises(mb.MarriageError) as exc:
        lg.register_character("alice", T0)
    assert exc.value.code == "MARRIAGE_DUPLICATE"
    with pytest.raises(mb.MarriageError) as exc:
        lg.register_character("   ", T0)
    assert exc.value.code == "MARRIAGE_INVALID"
    with pytest.raises(mb.MarriageError) as exc:
        lg.set_online("ghost", True, T0)
    assert exc.value.code == "MARRIAGE_UNKNOWN"
    with pytest.raises(mb.MarriageError) as exc:
        lg.rings("ghost")
    assert exc.value.code == "MARRIAGE_UNKNOWN"

    online = lg.set_online("alice", True, T0)
    assert online.online is True
    assert lg.grant_ring("alice", 2) == 2
    assert lg.grant_ring("alice") == 3
    assert lg.rings("alice") == 3
    for count in (0, -1):
        with pytest.raises(mb.MarriageError) as exc:
            lg.grant_ring("alice", count)
        assert exc.value.code == "MARRIAGE_INVALID"


def test_propose_validates_parties_and_offline_proposer():
    lg = pair_ready()
    lg.register_character("carol", T0)
    lg.set_online("carol", True, T0)
    proposal = lg.propose(proposal_id="p-1", proposer="alice", target="bob",
                          now=T0)
    assert proposal.proposal_id == "p-1"
    assert (proposal.proposer, proposal.target) == ("alice", "bob")
    assert proposal.status == "pending"
    assert proposal.created_at == T0
    assert proposal.expires_at == T300
    assert lg.proposal("p-1") == proposal
    assert lg.stats()["proposals"] == 1

    with pytest.raises(mb.MarriageError) as exc:
        lg.propose(proposal_id="p-1", proposer="alice", target="carol", now=T0)
    assert exc.value.code == "MARRIAGE_DUPLICATE"
    with pytest.raises(mb.MarriageError) as exc:
        lg.propose(proposal_id="p-2", proposer="alice", target="alice", now=T0)
    assert exc.value.code == "MARRIAGE_INVALID"
    with pytest.raises(mb.MarriageError) as exc:
        lg.propose(proposal_id="p-3", proposer="alice", target="ghost", now=T0)
    assert exc.value.code == "MARRIAGE_UNKNOWN"
    with pytest.raises(mb.MarriageError) as exc:
        lg.propose(proposal_id="  ", proposer="alice", target="carol", now=T0)
    assert exc.value.code == "MARRIAGE_INVALID"

    lg.set_online("bob", False, T0)
    with pytest.raises(mb.MarriageError) as exc:
        lg.propose(proposal_id="p-4", proposer="bob", target="carol", now=T0)
    assert exc.value.code == "MARRIAGE_OFFLINE"
    assert lg.stats()["proposals"] == 1


def test_accept_proposal_consumes_ring_and_forms_bond():
    lg = pair_ready()
    bond = marry(lg)
    assert bond.status == "married"
    assert bond.partner_a == "alice"
    assert bond.partner_b == "bob"
    assert bond.married_at == T0
    assert bond.cooling_ends_at is None
    assert bond.dissolve_requester is None
    assert lg.rings("alice") == 0
    assert lg.bond(bond.pair_id) == bond
    assert lg.bond_of("alice") == bond == lg.bond_of("bob")
    assert lg.home_access(bond.pair_id) == ("alice", "bob")
    assert lg.proposal("p-1").status == "accepted"
    assert lg.stats()["accepted"] == 1


def test_accept_after_window_expires_pending_proposal():
    lg = pair_ready()
    lg.propose(proposal_id="p-1", proposer="alice", target="bob", now=T0)
    with pytest.raises(mb.MarriageError) as exc:
        lg.accept_proposal(proposal_id="p-1", accepter="bob", now=T300)
    assert exc.value.code == "MARRIAGE_PROPOSAL_EXPIRED"
    assert lg.proposal("p-1").status == "expired"
    assert lg.rings("alice") == 1
    assert lg.bond_of("bob") is None
    assert lg.stats()["expired"] == 1
    assert lg.stats()["accepted"] == 0

    with pytest.raises(mb.MarriageError) as exc:
        lg.accept_proposal(proposal_id="p-1", accepter="bob", now=T300)
    assert exc.value.code == "MARRIAGE_PROPOSAL_CLOSED"


def test_accept_rejects_wrong_target_offline_target_and_missing_ring():
    lg = pair_ready()
    lg.register_character("carol", T0)
    lg.set_online("carol", True, T0)
    lg.propose(proposal_id="p-1", proposer="alice", target="bob", now=T0)
    with pytest.raises(mb.MarriageError) as exc:
        lg.accept_proposal(proposal_id="p-1", accepter="carol", now=T0)
    assert exc.value.code == "MARRIAGE_NOT_TARGET"

    lg.set_online("bob", False, T0)
    with pytest.raises(mb.MarriageError) as exc:
        lg.accept_proposal(proposal_id="p-1", accepter="bob", now=T0)
    assert exc.value.code == "MARRIAGE_TARGET_OFFLINE"
    assert lg.proposal("p-1").status == "pending"
    assert lg.rings("alice") == 1

    ringless = ledger()
    for name in ("alice", "bob"):
        ringless.register_character(name, T0)
        ringless.set_online(name, True, T0)
    ringless.propose(proposal_id="p-9", proposer="alice", target="bob",
                     now=T0)
    with pytest.raises(mb.MarriageError) as exc:
        ringless.accept_proposal(proposal_id="p-9", accepter="bob", now=T0)
    assert exc.value.code == "MARRIAGE_NO_RING"
    assert ringless.proposal("p-9").status == "pending"
    assert ringless.bond_of("alice") is None
    assert ringless.stats()["accepted"] == 0


def test_married_character_cannot_start_another_proposal():
    lg = pair_ready()
    lg.register_character("carol", T0)
    lg.set_online("carol", True, T0)
    marry(lg)
    with pytest.raises(mb.MarriageError) as exc:
        lg.propose(proposal_id="p-2", proposer="alice", target="carol", now=T0)
    assert exc.value.code == "MARRIAGE_ALREADY_MARRIED"
    with pytest.raises(mb.MarriageError) as exc:
        lg.propose(proposal_id="p-3", proposer="carol", target="bob", now=T0)
    assert exc.value.code == "MARRIAGE_ALREADY_MARRIED"
    assert lg.stats()["proposals"] == 1


def test_shared_assets_accumulate_and_sort():
    lg = pair_ready()
    bond = marry(lg)
    pair_id = bond.pair_id
    assert lg.add_shared_asset(pair_id=pair_id, asset="gold", amount=100) == 100
    assert lg.add_shared_asset(pair_id=pair_id, asset="gold", amount=50) == 150
    assert lg.add_shared_asset(pair_id=pair_id, asset="gem", amount=20) == 20
    assert lg.assets(pair_id) == (("gem", 20), ("gold", 150))
    for amount in (0, -5):
        with pytest.raises(mb.MarriageError) as exc:
            lg.add_shared_asset(pair_id=pair_id, asset="gold", amount=amount)
        assert exc.value.code == "MARRIAGE_INVALID"
    with pytest.raises(mb.MarriageError) as exc:
        lg.add_shared_asset(pair_id=pair_id, asset="   ", amount=10)
    assert exc.value.code == "MARRIAGE_INVALID"
    with pytest.raises(mb.MarriageError) as exc:
        lg.add_shared_asset(pair_id="pair-404", asset="gold", amount=10)
    assert exc.value.code == "MARRIAGE_UNKNOWN"


def test_anniversary_gift_paid_once_per_year_after_marriage():
    lg = ledger()
    for name in ("alice", "bob"):
        lg.register_character(name, REG)
        lg.set_online(name, True, REG)
    lg.grant_ring("alice", 1)
    bond = marry(lg, now=MARRY)
    pair_id = bond.pair_id
    assert bond.married_at == MARRY
    assert lg.anniversary(pair_id=pair_id, now=ANN1) == 100
    assert lg.anniversary(pair_id=pair_id, now=ANN1B) == 0
    assert lg.anniversary(pair_id=pair_id, now=ANN2) == 100
    assert lg.stats()["gifts"] == 2


def test_dissolve_enters_cooling_window():
    lg = pair_ready()
    lg.register_character("carol", T0)
    lg.set_online("carol", True, T0)
    bond = marry(lg)
    pair_id = bond.pair_id
    with pytest.raises(mb.MarriageError) as exc:
        lg.dissolve(pair_id=pair_id, requested_by="carol", now=T1D)
    assert exc.value.code == "MARRIAGE_INVALID"
    assert lg.bond(pair_id).status == "married"

    cooling = lg.dissolve(pair_id=pair_id, requested_by="alice", now=T1D)
    assert cooling.status == "cooling"
    assert cooling.cooling_ends_at == T8D
    assert cooling.dissolve_requester == "alice"
    assert lg.stats()["dissolved"] == 1
    with pytest.raises(mb.MarriageError) as exc:
        lg.dissolve(pair_id=pair_id, requested_by="bob", now=T1D)
    assert exc.value.code == "MARRIAGE_ALREADY_COOLING"


def test_dissolve_revokes_shared_home_access():
    lg = pair_ready()
    bond = marry(lg)
    pair_id = bond.pair_id
    assert lg.home_access(pair_id) == ("alice", "bob")
    lg.dissolve(pair_id=pair_id, requested_by="bob", now=T0)
    assert lg.home_access(pair_id) == ()
    assert lg.bond(pair_id).status == "cooling"


def test_revoke_returns_pair_to_married_state():
    lg = pair_ready()
    bond = marry(lg)
    pair_id = bond.pair_id
    lg.dissolve(pair_id=pair_id, requested_by="alice", now=T0)
    restored = lg.revoke_dissolution(pair_id=pair_id, now=T1D)
    assert restored.status == "married"
    assert restored.cooling_ends_at is None
    assert restored.dissolve_requester is None
    assert lg.stats()["revoked"] == 1
    with pytest.raises(mb.MarriageError) as exc:
        lg.revoke_dissolution(pair_id=pair_id, now=T1D)
    assert exc.value.code == "MARRIAGE_NOT_COOLING"

    late = pair_ready()
    late_bond = marry(late)
    late.dissolve(pair_id=late_bond.pair_id, requested_by="alice", now=T0)
    with pytest.raises(mb.MarriageError) as exc:
        late.revoke_dissolution(pair_id=late_bond.pair_id, now=T8D)
    assert exc.value.code == "MARRIAGE_TOO_LATE"


def test_finalize_splits_positive_assets_with_remainder_to_requester():
    lg = pair_ready()
    lg.register_character("carol", T0)
    lg.set_online("carol", True, T0)
    bond = marry(lg)
    pair_id = bond.pair_id
    lg.add_shared_asset(pair_id=pair_id, asset="gold", amount=101)
    lg.add_shared_asset(pair_id=pair_id, asset="gem", amount=20)
    lg.dissolve(pair_id=pair_id, requested_by="alice", now=T0)
    with pytest.raises(mb.MarriageError) as exc:
        lg.finalize_dissolution(pair_id=pair_id, now=T1D)
    assert exc.value.code == "MARRIAGE_COOLING"
    assert lg.bond(pair_id).status == "cooling"

    split = lg.finalize_dissolution(pair_id=pair_id, now=T8D)
    assert split.pair_id == pair_id
    assert split.status == "dissolved"
    assert split.shares == (("alice", 61), ("bob", 60))
    assert lg.bond(pair_id).status == "dissolved"
    assert lg.home_access(pair_id) == ()
    assert lg.bond_of("alice") is None
    assert lg.stats()["finalized"] == 1
    with pytest.raises(mb.MarriageError) as exc:
        lg.add_shared_asset(pair_id=pair_id, asset="gold", amount=5)
    assert exc.value.code == "MARRIAGE_NOT_MARRIED"
    with pytest.raises(mb.MarriageError) as exc:
        lg.propose(proposal_id="p-5", proposer="alice", target="carol", now=T8D)
    assert exc.value.code == "MARRIAGE_COOLDOWN"


def test_unknown_and_not_cooling_guards():
    lg = pair_ready()
    lg.register_character("carol", T0)
    assert lg.bond_of("carol") is None
    for call in (lambda: lg.bond("pair-404"),
                 lambda: lg.assets("pair-404"),
                 lambda: lg.home_access("pair-404"),
                 lambda: lg.proposal("p-404"),
                 lambda: lg.finalize_dissolution(pair_id="pair-404", now=T0)):
        with pytest.raises(mb.MarriageError) as exc:
            call()
        assert exc.value.code == "MARRIAGE_UNKNOWN"

    bond = marry(lg)
    with pytest.raises(mb.MarriageError) as exc:
        lg.finalize_dissolution(pair_id=bond.pair_id, now=T8D)
    assert exc.value.code == "MARRIAGE_NOT_COOLING"
    with pytest.raises(mb.MarriageError) as exc:
        lg.revoke_dissolution(pair_id=bond.pair_id, now=T8D)
    assert exc.value.code == "MARRIAGE_NOT_COOLING"


def test_snapshot_roundtrip_and_restore_validation():
    lg = pair_ready()
    bond = marry(lg)
    lg.add_shared_asset(pair_id=bond.pair_id, asset="gold", amount=40)
    lg.register_character("carol", T0)
    lg.register_character("dave", T0)
    lg.set_online("carol", True, T0)
    lg.set_online("dave", True, T0)
    lg.grant_ring("carol", 1)
    lg.propose(proposal_id="p-2", proposer="carol", target="dave", now=T0)

    state = lg.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "characters", "proposals", "bonds",
                             "assets", "cooldowns", "stats"}

    state["bonds"].clear()
    state["stats"]["accepted"] = 99
    state["characters"].clear()
    assert lg.bond(bond.pair_id).status == "married"
    assert lg.stats()["accepted"] == 1
    assert lg.rings("alice") == 0

    clone = ledger()
    clone.restore(pristine)
    assert clone.bond(bond.pair_id).status == "married"
    assert clone.home_access(bond.pair_id) == ("alice", "bob")
    assert clone.assets(bond.pair_id) == (("gold", 40),)
    assert clone.proposal("p-2").status == "pending"
    assert clone.rings("alice") == 0
    assert clone.stats()["accepted"] == 1

    bad_states = [
        None,
        {},
        {"version": 2, "characters": {}, "proposals": {}, "bonds": {},
         "assets": {}, "cooldowns": {}, "stats": {}},
        {"version": 1, "characters": [], "proposals": {}, "bonds": {},
         "assets": {}, "cooldowns": {}, "stats": {}},
        {"version": 1, "characters": {}, "proposals": "nope", "bonds": {},
         "assets": {}, "cooldowns": {}, "stats": {}},
        {"version": 1, "characters": {}, "proposals": {}, "bonds": {},
         "assets": {}, "cooldowns": {}, "stats": {"accepted": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(mb.MarriageError) as exc:
            clone.restore(bad)
        assert exc.value.code == "MARRIAGE_SNAPSHOT_INVALID"
    assert clone.bond(bond.pair_id).status == "married"
    assert clone.stats()["accepted"] == 1


def test_concurrent_accept_forms_single_bond_and_spends_one_ring():
    lg = pair_ready()
    lg.propose(proposal_id="p-1", proposer="alice", target="bob", now=T0)
    bonds = []
    errors = []
    barrier = threading.Barrier(8)

    def worker():
        try:
            barrier.wait(timeout=5)
            bonds.append(lg.accept_proposal(proposal_id="p-1",
                                            accepter="bob", now=T0))
        except Exception as exc:  # pragma: no cover - collected below
            errors.append(getattr(exc, "code", repr(exc)))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(bonds) == 1
    assert errors == ["MARRIAGE_PROPOSAL_CLOSED"] * 7
    assert lg.rings("alice") == 0
    assert lg.stats()["accepted"] == 1
    assert lg.bond_of("bob") == bonds[0]
