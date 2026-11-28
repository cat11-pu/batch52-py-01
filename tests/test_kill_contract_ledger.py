import copy
import threading

import pytest

import kill_contract_ledger as kc

T0 = "2026-11-28T09:00:00+00:00"
T60 = "2026-11-28T09:01:00+00:00"
T120 = "2026-11-28T09:02:00+00:00"
T601 = "2026-11-28T09:10:01+00:00"
T720 = "2026-11-28T09:12:00+00:00"

TARGET = "char-0007"


def ledger(**kwargs):
    return kc.KillContractLedger(**kwargs)


def publish(lg, cid="ct-1", issuer="alice", target=TARGET, amount=300, now=T0):
    return lg.publish(contract_id=cid, issuer=issuer, target_id=target,
                      amount=amount, now=now)


def evidence(kill_id="kill-1"):
    return {"kill_id": kill_id, "server_tick": 4815162}


def test_publish_escrows_bounty_and_exposes_contract():
    lg = ledger()
    out = publish(lg)
    assert out.contract_id == "ct-1"
    assert out.issuer == "alice"
    assert out.target_id == TARGET
    assert out.amount == 300
    assert out.created_at == T0
    assert out.expires_at == "2026-11-28T09:10:00+00:00"
    assert out.status == "open"
    assert lg.contract("ct-1") == out
    assert lg.escrow_balance("alice") == 300
    assert lg.total_bounty(TARGET) == 300
    assert lg.stats() == {"published": 1, "claimed": 0, "revoked": 0,
                          "expired": 0, "refunded_total": 0, "escrow_total": 300}


def test_publish_stacks_on_same_target_below_cap():
    lg = ledger()
    publish(lg, cid="ct-1", amount=300, now=T0)
    publish(lg, cid="ct-2", amount=200, now=T60)
    assert lg.total_bounty(TARGET) == 500
    assert lg.escrow_balance("alice") == 500
    rows = lg.open_contracts(TARGET)
    assert [row.contract_id for row in rows] == ["ct-1", "ct-2"]
    assert [row.amount for row in rows] == [300, 200]
    assert lg.open_contracts("char-9999") == ()


def test_publish_rejects_duplicate_and_invalid_amount():
    lg = ledger()
    publish(lg)
    with pytest.raises(kc.KillContractError) as exc:
        publish(lg)
    assert exc.value.code == "CONTRACT_DUPLICATE"

    for kwargs in (dict(issuer="alice", amount=0),
                   dict(issuer="alice", amount=-50),
                   dict(issuer="   ", amount=100)):
        with pytest.raises(kc.KillContractError) as exc:
            publish(lg, "ct-x", **kwargs)
        assert exc.value.code == "CONTRACT_INVALID"
    assert lg.stats()["published"] == 1
    assert lg.stats()["escrow_total"] == 300


def test_claim_requires_kill_evidence():
    lg = ledger()
    publish(lg)
    for bad in ({}, None, {"kill_id": ""}):
        with pytest.raises(kc.KillContractError) as exc:
            lg.claim(contract_id="ct-1", killer_id="bob", team={"bob": 10},
                     evidence=bad, now=T60)
        assert exc.value.code == "CLAIM_EVIDENCE_MISSING"
    assert lg.contract("ct-1").status == "open"
    assert lg.escrow_balance("alice") == 300


def test_claim_rejects_invalid_team():
    lg = ledger()
    publish(lg)
    for team in ({}, {"bob": 0}, {"carol": 5}, None):
        with pytest.raises(kc.KillContractError) as exc:
            lg.claim(contract_id="ct-1", killer_id="bob", team=team,
                     evidence=evidence(), now=T60)
        assert exc.value.code == "CLAIM_INVALID"
    assert lg.contract("ct-1").status == "open"


def test_claim_after_window_is_rejected():
    lg = ledger()
    publish(lg)
    with pytest.raises(kc.KillContractError) as exc:
        lg.claim(contract_id="ct-1", killer_id="bob", team={"bob": 10},
                 evidence=evidence(), now=T601)
    assert exc.value.code == "CONTRACT_EXPIRED"


def test_claim_debits_escrow_and_splits_by_damage():
    lg = ledger()
    publish(lg, amount=900)
    out = lg.claim(contract_id="ct-1", killer_id="bob",
                   team={"bob": 2, "ann": 1}, evidence=evidence(), now=T60)
    assert out.total == 900
    assert out.target_id == TARGET
    assert out.claimed_at == T60
    assert out.shares == (("bob", 600), ("ann", 300))
    assert sum(amount for _, amount in out.shares) == out.total
    assert lg.contract("ct-1").status == "claimed"
    assert lg.escrow_balance("alice") == 0
    assert lg.total_bounty(TARGET) == 0
    assert lg.stats()["claimed"] == 1
    assert lg.stats()["escrow_total"] == 0


def test_last_hit_gets_minimum_share():
    lg = ledger()
    publish(lg, amount=90)
    out = lg.claim(contract_id="ct-1", killer_id="bob",
                   team={"ann": 9, "bob": 1}, evidence=evidence(), now=T60)
    assert out.total == 90
    assert out.shares == (("ann", 80), ("bob", 10))
    assert sum(amount for _, amount in out.shares) == out.total


def test_claim_twice_is_rejected():
    lg = ledger()
    publish(lg)
    lg.claim(contract_id="ct-1", killer_id="bob", team={"bob": 10},
             evidence=evidence(), now=T60)
    with pytest.raises(kc.KillContractError) as exc:
        lg.claim(contract_id="ct-1", killer_id="ann", team={"ann": 10},
                 evidence=evidence("kill-2"), now=T120)
    assert exc.value.code == "CONTRACT_ALREADY_CLAIMED"
    assert lg.escrow_balance("alice") == 0
    assert lg.stats()["claimed"] == 1


def test_revoke_refunds_issuer_and_is_idempotent():
    lg = ledger()
    publish(lg, amount=450)
    assert lg.revoke(contract_id="ct-1", issuer="alice", now=T60) == 450
    assert lg.contract("ct-1").status == "revoked"
    assert lg.escrow_balance("alice") == 0
    assert lg.total_bounty(TARGET) == 0
    assert lg.revoke(contract_id="ct-1", issuer="alice", now=T120) == 0
    assert lg.stats()["revoked"] == 1
    assert lg.stats()["refunded_total"] == 450


def test_revoke_checks_issuer_and_claim_state():
    lg = ledger()
    publish(lg)
    with pytest.raises(kc.KillContractError) as exc:
        lg.revoke(contract_id="ct-1", issuer="bob", now=T60)
    assert exc.value.code == "CONTRACT_FORBIDDEN"
    assert lg.contract("ct-1").status == "open"

    lg.claim(contract_id="ct-1", killer_id="bob", team={"bob": 10},
             evidence=evidence(), now=T120)
    with pytest.raises(kc.KillContractError) as exc:
        lg.revoke(contract_id="ct-1", issuer="alice", now=T120)
    assert exc.value.code == "CONTRACT_NOT_REVOCABLE"


def test_expire_due_refunds_only_due_contracts():
    lg = ledger()
    publish(lg, cid="ct-1", amount=300, now=T0)
    publish(lg, cid="ct-2", amount=200, now=T120)
    assert lg.expire_due(T601) == 300
    assert lg.contract("ct-1").status == "expired"
    assert lg.contract("ct-2").status == "open"
    assert lg.escrow_balance("alice") == 200
    assert lg.expire_due(T601) == 0
    assert lg.expire_due(T720) == 200
    assert lg.contract("ct-2").status == "expired"
    assert lg.escrow_balance("alice") == 0
    assert lg.stats()["expired"] == 2
    assert lg.stats()["refunded_total"] == 500


def test_concurrent_claims_only_one_wins():
    lg = ledger()
    publish(lg, amount=400)
    results = []
    errors = []
    barrier = threading.Barrier(8)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            results.append(lg.claim(contract_id="ct-1", killer_id=f"p{index}",
                                    team={f"p{index}": 10}, evidence=evidence(),
                                    now=T60))
        except Exception as exc:  # pragma: no cover - aggregated below
            errors.append(getattr(exc, "code", repr(exc)))

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(results) == 1
    assert errors == ["CONTRACT_ALREADY_CLAIMED"] * 7
    assert results[0].total == 400
    assert lg.escrow_balance("alice") == 0
    assert lg.stats()["claimed"] == 1


def test_snapshot_roundtrip_and_restore_validation():
    lg = ledger()
    publish(lg, cid="ct-1", amount=300, now=T0)
    publish(lg, cid="ct-2", amount=200, now=T60)
    lg.claim(contract_id="ct-2", killer_id="bob", team={"bob": 1},
             evidence=evidence(), now=T120)

    state = lg.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "contracts", "escrow", "settlements", "stats"}

    state["contracts"].clear()
    state["stats"]["published"] = 99
    assert lg.contract("ct-1").status == "open"
    assert lg.stats()["published"] == 2

    clone = ledger()
    clone.restore(pristine)
    assert clone.contract("ct-1").status == "open"
    assert clone.contract("ct-2").status == "claimed"
    assert clone.escrow_balance("alice") == 300
    assert clone.total_bounty(TARGET) == 300
    assert clone.stats()["claimed"] == 1

    bad_states = [
        None,
        {},
        {"version": 9, "contracts": {}, "escrow": {}, "settlements": {}, "stats": {}},
        {"version": 1, "contracts": [], "escrow": {}, "settlements": {}, "stats": {}},
        {"version": 1, "contracts": {}, "escrow": {}, "settlements": {},
         "stats": {"published": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(kc.KillContractError) as exc:
            clone.restore(bad)
        assert exc.value.code == "CONTRACT_SNAPSHOT_INVALID"
    assert clone.stats()["published"] == 2


def test_target_is_bound_to_canonical_character_id():
    lg = ledger()
    publish(lg, target=TARGET)
    assert lg.total_bounty(TARGET) == 300
    assert lg.total_bounty("Boss") == 0
    for bad_target in ("Boss", "char-07", "char-00070", ""):
        with pytest.raises(kc.KillContractError) as exc:
            publish(lg, f"ct-{len(bad_target)}", target=bad_target)
        assert exc.value.code == "CONTRACT_INVALID"
    assert lg.stats()["published"] == 1
