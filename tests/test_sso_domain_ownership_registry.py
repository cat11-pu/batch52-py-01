from datetime import datetime, timedelta

import pytest

import sso_domain_ownership_registry as dr

NOW = "2026-11-28T09:00:00+00:00"
DOMAIN = "example.com"


def at(seconds):
    return (datetime.fromisoformat(NOW) + timedelta(seconds=seconds)).isoformat()


def registry(**kwargs):
    return dr.DomainOwnershipRegistry(**kwargs)


def challenge(reg, *, tenant="t-acme", domain=DOMAIN, now=NOW):
    return reg.start_verification(tenant=tenant, domain=domain, now=now)


def verify(reg, holder, *, tenant="t-acme", domain=DOMAIN, value=None, now=NOW):
    return reg.verify_domain(
        tenant=tenant,
        domain=domain,
        challenge_id=holder.challenge_id,
        txt_records=[holder.expected_value if value is None else value],
        now=now,
    )


def verified(reg, *, tenant="t-acme", domain=DOMAIN, now=NOW):
    holder = challenge(reg, tenant=tenant, domain=domain, now=now)
    return verify(reg, holder, tenant=tenant, domain=domain, now=now)


def test_start_verification_normalises_domain_and_expires():
    reg = registry()
    holder = challenge(reg, domain="  Example.COM.  ")
    assert holder.domain == "example.com"
    assert holder.tenant == "t-acme"
    assert holder.expected_value.startswith("gsb-verify-")
    assert len(holder.expected_value) == len("gsb-verify-") + 24
    assert holder.expires_at == at(900)
    assert holder.consumed is False
    for bad in ("", "bad domain", "exa_mple.com", "-dash.com", "a" * 64 + ".com", "exämple.com"):
        with pytest.raises(dr.DomainOwnershipError) as exc:
            challenge(reg, domain=bad)
        assert exc.value.code == "DOMAIN_INVALID"
    assert reg.stats()["challenges_issued"] == 1


def test_verify_writes_ownership_and_review_due():
    reg = registry()
    holder = challenge(reg)
    record = verify(reg, holder, value=holder.expected_value)
    assert record.state == "verified"
    assert record.verified_at == NOW
    assert record.review_due_at == at(2592000)
    assert record.grace_until is None
    assert record.released_at is None
    assert reg.ownership_for(DOMAIN) == "t-acme"
    assert len(reg.history_for(DOMAIN)) == 1
    assert reg.stats()["verified"] == 1


def test_txt_mismatch_keeps_challenge_usable():
    reg = registry()
    holder = challenge(reg)
    for records in ([], ["gsb-verify-deadbeef"], ["v=spf1 -all"], [holder.expected_value + "x"]):
        with pytest.raises(dr.DomainOwnershipError) as exc:
            reg.verify_domain(tenant="t-acme", domain=DOMAIN,
                              challenge_id=holder.challenge_id,
                              txt_records=records, now=NOW)
        assert exc.value.code == "DOMAIN_TXT_MISMATCH"
    assert reg.stats()["mismatched"] == 4
    record = verify(reg, holder)
    assert record.state == "verified"


def test_unknown_or_foreign_challenge_is_rejected():
    reg = registry()
    holder = challenge(reg)
    cases = [
        dict(tenant="t-acme", domain="other.com", challenge_id=holder.challenge_id),
        dict(tenant="t-other", domain=DOMAIN, challenge_id=holder.challenge_id),
        dict(tenant="t-acme", domain=DOMAIN, challenge_id="ch-9999"),
    ]
    for case in cases:
        with pytest.raises(dr.DomainOwnershipError) as exc:
            reg.verify_domain(txt_records=[holder.expected_value], now=NOW, **case)
        assert exc.value.code == "DOMAIN_CHALLENGE_UNKNOWN"


def test_challenge_is_single_use():
    reg = registry()
    holder = challenge(reg)
    verify(reg, holder)
    with pytest.raises(dr.DomainOwnershipError) as exc:
        verify(reg, holder, now=at(1))
    assert exc.value.code == "DOMAIN_CHALLENGE_CONSUMED"


def test_expired_challenge_is_rejected():
    reg = registry()
    holder = challenge(reg)
    with pytest.raises(dr.DomainOwnershipError) as exc:
        verify(reg, holder, now=at(901))
    assert exc.value.code == "DOMAIN_CHALLENGE_EXPIRED"


def test_failure_limit_enters_cooldown():
    reg = registry(attempt_limit=2, cooldown_seconds=600)
    holder = challenge(reg)
    with pytest.raises(dr.DomainOwnershipError) as exc:
        verify(reg, holder, value="gsb-verify-wrong")
    assert exc.value.code == "DOMAIN_TXT_MISMATCH"
    with pytest.raises(dr.DomainOwnershipError) as exc:
        verify(reg, holder, value="gsb-verify-wrong")
    assert exc.value.code == "DOMAIN_COOLDOWN"
    assert reg.is_cooling_down(DOMAIN, now=NOW) is True
    with pytest.raises(dr.DomainOwnershipError) as exc:
        challenge(reg)
    assert exc.value.code == "DOMAIN_COOLDOWN"
    assert reg.is_cooling_down(DOMAIN, now=at(600)) is False
    fresh = challenge(reg, now=at(600))
    assert fresh.consumed is False


def test_release_removes_routing_but_keeps_history():
    reg = registry()
    verified(reg)
    with pytest.raises(dr.DomainOwnershipError) as exc:
        reg.release_domain(tenant="t-other", domain=DOMAIN, now=NOW)
    assert exc.value.code == "DOMAIN_NOT_OWNER"
    assert reg.release_domain(tenant="t-acme", domain=DOMAIN, now=at(60)) == 1
    assert reg.ownership_for(DOMAIN) is None
    with pytest.raises(dr.DomainOwnershipError) as exc:
        reg.release_domain(tenant="t-acme", domain=DOMAIN, now=at(120))
    assert exc.value.code == "DOMAIN_NOT_OWNER"
    history = reg.history_for(DOMAIN)
    assert len(history) == 1
    assert history[0].state == "released"
    assert history[0].released_at == at(60)
    assert reg.stats()["released"] == 1


def test_released_domain_requires_fresh_txt_verification():
    reg = registry()
    original = challenge(reg)
    verify(reg, original)
    reg.release_domain(tenant="t-acme", domain=DOMAIN, now=at(60))
    with pytest.raises(dr.DomainOwnershipError) as exc:
        verify(reg, original, now=at(120))
    assert exc.value.code == "DOMAIN_CHALLENGE_CONSUMED"
    fresh = challenge(reg, now=at(120))
    record = verify(reg, fresh, now=at(120))
    assert record.verified_at == at(120)
    assert reg.ownership_for(DOMAIN) == "t-acme"
    history = reg.history_for(DOMAIN)
    assert [row.state for row in history] == ["released", "verified"]


def test_renew_extends_review_deadline():
    reg = registry()
    verified(reg, now=NOW)
    renewed = reg.renew_domain(tenant="t-acme", domain=DOMAIN, now=at(86400))
    assert renewed.review_due_at == at(86400 + 2592000)
    assert reg.stats()["renewed"] == 1
    with pytest.raises(dr.DomainOwnershipError) as exc:
        reg.renew_domain(tenant="t-other", domain=DOMAIN, now=at(86401))
    assert exc.value.code == "DOMAIN_NOT_OWNER"


def test_missing_txt_enters_grace_but_keeps_routing():
    reg = registry()
    verified(reg)
    record = reg.mark_record_missing(domain=DOMAIN, now=NOW)
    assert record.state == "grace"
    assert record.grace_until == at(604800)
    assert reg.ownership_for(DOMAIN) == "t-acme"
    again = reg.mark_record_missing(domain=DOMAIN, now=at(3600))
    assert again.grace_until == at(604800)
    assert reg.stats()["grace_entered"] == 1


def test_domain_state_and_tenant_inventory():
    reg = registry()
    verified(reg, domain="a.example")
    verified(reg, domain="b.example")
    verified(reg, tenant="t-other", domain="c.example")
    state = reg.domain_state("b.example")
    assert set(state) == {"domain", "state", "tenant", "verified_at", "review_due_at",
                          "grace_until", "attempt_failures", "cooling_down_until"}
    assert state["state"] == "verified"
    assert state["tenant"] == "t-acme"
    assert state["attempt_failures"] == 0
    assert reg.records_for_tenant("t-acme") == ["a.example", "b.example"]
    assert reg.records_for_tenant("t-other") == ["c.example"]
    assert reg.domain_state("unknown.example")["state"] == "unverified"
    assert reg.domain_state("unknown.example")["tenant"] is None


def test_tenant_domain_cap_is_enforced():
    reg = registry(max_domains_per_tenant=2)
    verified(reg, domain="a.example")
    verified(reg, domain="b.example")
    with pytest.raises(dr.DomainOwnershipError) as exc:
        challenge(reg, domain="c.example")
    assert exc.value.code == "DOMAIN_CAPACITY_EXCEEDED"


def test_stats_count_each_outcome_once():
    reg = registry()
    holder = challenge(reg)
    verify(reg, holder)
    second = challenge(reg, domain="other.example")
    with pytest.raises(dr.DomainOwnershipError) as exc:
        verify(reg, second, domain="other.example", value="gsb-verify-nope")
    assert exc.value.code == "DOMAIN_TXT_MISMATCH"
    reg.release_domain(tenant="t-acme", domain=DOMAIN, now=at(60))
    assert reg.stats() == {"challenges_issued": 2, "verified": 1, "contested": 0,
                           "mismatched": 1, "released": 1, "renewed": 0,
                           "grace_entered": 0, "resolved": 0}


def test_snapshot_restore_roundtrip_and_validation():
    reg = registry()
    holder = challenge(reg)
    verify(reg, holder)
    state = reg.snapshot()
    assert set(state) == {"version", "records", "challenges", "failures",
                          "cooldowns", "stats"}
    clone = registry()
    clone.restore(state)
    assert clone.ownership_for(DOMAIN) == "t-acme"
    assert len(clone.history_for(DOMAIN)) == 1
    state["records"].clear()
    assert clone.ownership_for(DOMAIN) == "t-acme"
    for bad in (None, {}, {"version": 2}):
        with pytest.raises(dr.DomainOwnershipError) as exc:
            clone.restore(bad)
        assert exc.value.code == "DOMAIN_SNAPSHOT_INVALID"
    assert clone.ownership_for(DOMAIN) == "t-acme"
