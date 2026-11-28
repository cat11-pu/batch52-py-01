import copy
import threading

import pytest

import gear_insurance_claim as gear

NOW = 1_700_000_000
TERM = 30
MARKET = 400


def guard(**kwargs):
    return gear.GearInsuranceClaim(**kwargs)


def insured(**kwargs):
    book = guard(**kwargs)
    book.insure("acc-1", "gear-1", market_value=MARKET, term_days=TERM, now=NOW)
    return book


def test_insure_books_the_value_and_the_premium():
    book = guard()
    policy = book.insure("acc-1", "gear-1", market_value=MARKET,
                         term_days=TERM, now=NOW)
    assert policy.policy_id == "acc-1:gear-1:%d" % NOW
    assert policy.account == "acc-1"
    assert policy.gear_id == "gear-1"
    assert policy.insured_value == MARKET
    assert policy.premium == 12
    assert policy.starts_at == NOW
    assert policy.expires_at == NOW + TERM * 86400
    assert policy.status == gear.POLICY_ACTIVE
    assert book.stats()["insured"] == 1
    assert [row.gear_id for row in book.policies("acc-1")] == ["gear-1"]


def test_insure_rejects_invalid_arguments():
    book = guard()
    bad_calls = [
        dict(account="", gear_id="gear-1", market_value=MARKET, term_days=TERM),
        dict(account="acc-1", gear_id="", market_value=MARKET, term_days=TERM),
        dict(account="acc-1", gear_id="gear-1", market_value=0, term_days=TERM),
        dict(account="acc-1", gear_id="gear-1", market_value=MARKET, term_days=0),
        dict(account="acc-1", gear_id="gear-1", market_value=MARKET, term_days=91),
        dict(account="acc-1", gear_id="gear-1", market_value=MARKET, term_days=-1),
    ]
    for kwargs in bad_calls:
        with pytest.raises(gear.GearError) as exc:
            book.insure(now=NOW, **kwargs)
        assert exc.value.code == "GEAR_INVALID_REQUEST"
    assert book.policies("acc-1") == []
    assert book.stats()["insured"] == 0


def test_insure_beyond_the_policy_cap_is_refused():
    book = guard(max_policies_per_account=2)
    book.insure("acc-1", "gear-1", market_value=MARKET, term_days=TERM, now=NOW)
    book.insure("acc-1", "gear-2", market_value=MARKET, term_days=TERM, now=NOW)
    with pytest.raises(gear.GearError) as exc:
        book.insure("acc-1", "gear-3", market_value=MARKET, term_days=TERM, now=NOW)
    assert exc.value.code == "GEAR_POLICY_LIMIT"
    assert [row.gear_id for row in book.policies("acc-1")] == ["gear-1", "gear-2"]


def test_insure_rejects_a_second_policy_for_the_same_gear():
    book = insured()
    with pytest.raises(gear.GearError) as exc:
        book.insure("acc-1", "gear-1", market_value=900, term_days=TERM, now=NOW + 10)
    assert exc.value.code == "GEAR_ALREADY_INSURED"
    assert len(book.policies("acc-1")) == 1
    assert book.policy_view("acc-1", "gear-1").insured_value == MARKET


def test_cancel_refunds_the_premium_and_closes_the_policy():
    book = insured()
    assert book.cancel("acc-1", "gear-1", now=NOW + 10) == 12
    assert book.policy_view("acc-1", "gear-1").status == gear.POLICY_CANCELLED
    assert book.stats()["cancelled"] == 1
    with pytest.raises(gear.GearError) as exc:
        book.cancel("acc-1", "gear-9", now=NOW + 10)
    assert exc.value.code == "GEAR_NO_POLICY"
    with pytest.raises(gear.GearError) as exc:
        book.cancel("acc-1", "gear-1", now=NOW + 20)
    assert exc.value.code == "GEAR_NO_POLICY"
    assert book.stats()["cancelled"] == 1


def test_claim_without_a_policy_is_refused():
    book = guard()
    with pytest.raises(gear.GearError) as exc:
        book.claim("acc-1", "gear-9", lost_at=NOW + 10, now=NOW + 20,
                   evidence="screenshot")
    assert exc.value.code == "GEAR_NO_POLICY"
    assert book.stats()["claims"] == 0


def test_claim_requires_evidence_and_a_known_cause():
    book = insured()
    with pytest.raises(gear.GearError) as exc:
        book.claim("acc-1", "gear-1", lost_at=NOW + 10, now=NOW + 20, evidence="")
    assert exc.value.code == "GEAR_EVIDENCE_MISSING"
    with pytest.raises(gear.GearError) as exc:
        book.claim("acc-1", "gear-1", lost_at=NOW + 10, now=NOW + 20,
                   evidence="ticket-1", cause="theft")
    assert exc.value.code == "GEAR_INVALID_REQUEST"
    assert book.stats()["claims"] == 0


def test_claim_requires_the_loss_to_land_inside_the_policy_window():
    book = insured()
    with pytest.raises(gear.GearError) as exc:
        book.claim("acc-1", "gear-1", lost_at=NOW - 1, now=NOW + 10,
                   evidence="screenshot")
    assert exc.value.code == "GEAR_LOST_OUTSIDE_POLICY"
    with pytest.raises(gear.GearError) as exc:
        book.claim("acc-1", "gear-1", lost_at=NOW + TERM * 86400 + 1, now=NOW + 10,
                   evidence="screenshot")
    assert exc.value.code == "GEAR_LOST_OUTSIDE_POLICY"
    assert book.stats()["claims"] == 0


def test_claim_after_the_policy_expired_is_refused():
    book = insured()
    late = NOW + TERM * 86400 + 1
    with pytest.raises(gear.GearError) as exc:
        book.claim("acc-1", "gear-1", lost_at=late - 10, now=late,
                   evidence="screenshot")
    assert exc.value.code == "GEAR_POLICY_EXPIRED"
    assert book.expire_policies(late) == 1
    assert book.expire_policies(late + 1) == 0
    assert book.policy_view("acc-1", "gear-1").status == gear.POLICY_EXPIRED
    assert book.stats()["policies_expired"] == 1
    assert book.stats()["claims"] == 0


def test_concurrent_claims_settle_only_one_payout():
    book = insured()
    approved = []
    refused = []
    errors = []
    barrier = threading.Barrier(8)

    def worker():
        try:
            barrier.wait(timeout=5)
            record = book.claim("acc-1", "gear-1", lost_at=NOW + 10,
                                now=NOW + 20, evidence="witness-log")
            if record.status == gear.CLAIM_APPROVED:
                approved.append(1)
        except gear.GearError as exc:
            refused.append(exc.code)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(approved) == 1
    assert refused == ["GEAR_DUPLICATE_CLAIM"] * 7
    assert book.stats()["claims"] == 1
    assert book.stats()["approved"] == 1


def test_claim_is_settled_once_per_policy():
    book = insured()
    record = book.claim("acc-1", "gear-1", lost_at=NOW + 10, now=NOW + 20,
                        evidence="screenshot")
    assert record.claim_id == "acc-1:gear-1"
    assert record.policy_id == "acc-1:gear-1:%d" % NOW
    assert record.cause == gear.CAUSE_MONSTER
    assert record.status == gear.CLAIM_APPROVED
    assert record.filed_at == NOW + 20
    with pytest.raises(gear.GearError) as exc:
        book.claim("acc-1", "gear-1", lost_at=NOW + 10, now=NOW + 30,
                   evidence="screenshot")
    assert exc.value.code == "GEAR_DUPLICATE_CLAIM"


def test_self_inflicted_loss_goes_to_review_instead_of_paying_out():
    book = insured()
    record = book.claim("acc-1", "gear-1", lost_at=NOW + 10, now=NOW + 20,
                        evidence="clip", cause=gear.CAUSE_SELF_INFLICTED)
    assert record.status == gear.CLAIM_REVIEW
    assert record.payout == 0
    assert book.policy_view("acc-1", "gear-1").status == gear.POLICY_ACTIVE
    assert book.stats()["review"] == 1
    assert book.stats()["approved"] == 0
    with pytest.raises(gear.GearError) as exc:
        book.review("acc-9:gear-9", verdict="approve")
    assert exc.value.code == "GEAR_UNKNOWN_CLAIM"
    with pytest.raises(gear.GearError) as exc:
        book.review(record.claim_id, verdict="approve-all")
    assert exc.value.code == "GEAR_INVALID_REQUEST"
    assert book.stats()["claims"] == 1


def test_review_approval_settles_the_claim_and_is_final():
    book = insured()
    book.claim("acc-1", "gear-1", lost_at=NOW + 10, now=NOW + 20,
               evidence="clip", cause=gear.CAUSE_TRANSFER)
    settled = book.review("acc-1:gear-1", verdict="approve")
    assert settled.status == gear.CLAIM_APPROVED
    assert book.stats()["approved"] == 1
    assert book.stats()["review"] == 0
    with pytest.raises(gear.GearError) as exc:
        book.review("acc-1:gear-1", verdict="approve")
    assert exc.value.code == "GEAR_CLAIM_NOT_REVIEWABLE"


def test_review_denial_is_final_and_blocks_a_second_claim():
    book = insured()
    book.claim("acc-1", "gear-1", lost_at=NOW + 10, now=NOW + 20,
               evidence="clip", cause=gear.CAUSE_TRANSFER)
    denied = book.review("acc-1:gear-1", verdict="deny")
    assert denied.status == gear.CLAIM_DENIED
    assert denied.payout == 0
    assert book.stats()["denied"] == 1
    with pytest.raises(gear.GearError) as exc:
        book.claim("acc-1", "gear-1", lost_at=NOW + 10, now=NOW + 30,
                   evidence="clip")
    assert exc.value.code == "GEAR_CLAIM_DENIED"
    assert book.stats()["claims"] == 1


def test_snapshot_is_detached_and_restore_keeps_policies_and_claims():
    book = guard()
    book.insure("acc-1", "gear-1", market_value=MARKET, term_days=TERM, now=NOW)
    book.insure("acc-1", "gear-2", market_value=900, term_days=TERM, now=NOW)
    book.claim("acc-1", "gear-1", lost_at=NOW + 10, now=NOW + 20,
               evidence="screenshot")

    state = book.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "policies", "claims", "stats"}

    state["policies"].clear()
    state["claims"].clear()
    assert book.policy_view("acc-1", "gear-1").insured_value == MARKET
    assert book.stats()["claims"] == 1

    clone = guard()
    clone.restore(pristine)
    assert clone.stats()["restores"] == 1
    assert [row.gear_id for row in clone.policies("acc-1")] == ["gear-1", "gear-2"]
    assert clone.policy_view("acc-1", "gear-2").insured_value == 900
    with pytest.raises(gear.GearError) as exc:
        clone.claim("acc-1", "gear-1", lost_at=NOW + 10, now=NOW + 30,
                    evidence="screenshot")
    assert exc.value.code == "GEAR_DUPLICATE_CLAIM"
