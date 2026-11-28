from datetime import datetime, timedelta

import pytest

import identifier_canonicalize_gate as ig

NOW = "2026-11-28T09:00:00+00:00"


def at(seconds):
    return (datetime.fromisoformat(NOW) + timedelta(seconds=seconds)).isoformat()


def gate(**kwargs):
    return ig.IdentifierCanonicalizer(**kwargs)


def test_canonical_key_folds_case_and_compatibility_forms():
    canon = gate()
    assert canon.canonical_key("  Alice@Example.COM  ") == "alice@example.com"
    assert canon.canonical_key("\uff21lice@Example.com") == "alice@example.com"
    assert canon.classify_scripts("alice") == frozenset({"LATIN"})


def test_email_alias_and_dot_policies_fold_to_one_key():
    canon = gate()
    assert canon.canonical_key("A.L.I.C.E+promo@Example.com") == "alice@example.com"
    assert canon.canonical_key("alice+news@example.com") == "alice@example.com"


def test_policy_flags_can_disable_alias_folding():
    canon = gate(policy={"fold_plus_alias": False, "fold_dots": False})
    assert canon.canonical_key("a.b+c@example.com") == "a.b+c@example.com"
    assert canon.canonical_key("A.B+C@Example.com") == "a.b+c@example.com"


def test_idn_domains_are_converted_to_punycode():
    canon = gate()
    assert canon.to_ascii_domain("B\u00dcCHER.Example") == "xn--bcher-kva.example"
    local, domain = canon.normalize_email("alice@b\u00fccher.example")
    assert (local, domain) == ("alice", "xn--bcher-kva.example")
    assert canon.canonical_key("alice@b\u00fccher.example") == "alice@xn--bcher-kva.example"


def test_invalid_identifiers_are_rejected_and_probed():
    canon = gate()
    bad = ["", "   ", "no-at-sign", "a@b@c", "@example.com", "alice@",
           "alice@exa mple.com", 5]
    for value in bad:
        with pytest.raises(ig.IdentifierError) as exc:
            canon.canonical_key(value)
        assert exc.value.code == "IDENTIFIER_INVALID"
        assert canon.reject_reason(value) == "IDENTIFIER_INVALID"
    assert canon.reject_reason("alice@example.com") is None


def test_mixed_confusable_scripts_are_rejected():
    canon = gate()
    mixed = "\u0430lice@example.com"
    with pytest.raises(ig.IdentifierError) as exc:
        canon.canonical_key(mixed)
    assert exc.value.code == "IDENTIFIER_MIXED_SCRIPT"
    assert canon.classify_scripts("\u0430lice") == frozenset({"CYRILLIC", "LATIN"})
    assert canon.canonical_key("\u0410\u043b\u0438\u0441\u0430", kind="username") == "\u0430\u043b\u0438\u0441\u0430"
    assert canon.classify_scripts("\u0410\u043b\u0438\u0441\u0430") == frozenset({"CYRILLIC"})
    assert canon.reject_reason(mixed) == "IDENTIFIER_MIXED_SCRIPT"


def test_registration_rejects_variant_duplicates():
    canon = gate()
    first = canon.register_identifier(tenant="t1", identifier="alice@example.com",
                                      now=NOW)
    assert first.raw == "alice@example.com"
    assert first.canonical_key == "alice@example.com"
    assert first.kind == "email"
    assert first.policy_version == 1
    with pytest.raises(ig.IdentifierError) as exc:
        canon.register_identifier(tenant="t1", identifier="alice+promo@example.com",
                                  now=NOW)
    assert exc.value.code == "IDENTIFIER_TAKEN"
    assert canon.stats()["conflicts"] == 1


def test_registrations_are_tenant_scoped_and_sorted():
    canon = gate()
    canon.register_identifier(tenant="t1", identifier="bob@example.com", now=NOW)
    canon.register_identifier(tenant="t1", identifier="amy@example.com", now=NOW)
    canon.register_identifier(tenant="t2", identifier="bob@example.com", now=NOW)
    assert canon.records_for_tenant("t1") == ["amy@example.com", "bob@example.com"]
    assert canon.records_for_tenant("t2") == ["bob@example.com"]
    found = canon.lookup_identifier(tenant="t1", canonical_key="bob@example.com")
    assert found.tenant == "t1"
    assert canon.lookup_identifier(tenant="t3", canonical_key="bob@example.com") is None


def test_login_binding_rejects_unknown_identifier():
    canon = gate()
    canon.register_identifier(tenant="t1", identifier="alice@example.com", now=NOW)
    found = canon.bind_login(tenant="t1", identifier="alice@example.com", now=at(60))
    assert found.canonical_key == "alice@example.com"
    assert found.kind == "email"
    with pytest.raises(ig.IdentifierError) as exc:
        canon.bind_login(tenant="t1", identifier="ghost@example.com", now=at(60))
    assert exc.value.code == "IDENTIFIER_UNKNOWN"
    assert canon.stats()["logins"] == 1


def test_tenant_capacity_and_release():
    canon = gate(max_per_tenant=2)
    canon.register_identifier(tenant="t1", identifier="a@example.com", now=NOW)
    canon.register_identifier(tenant="t1", identifier="b@example.com", now=NOW)
    with pytest.raises(ig.IdentifierError) as exc:
        canon.register_identifier(tenant="t1", identifier="c@example.com", now=NOW)
    assert exc.value.code == "IDENTIFIER_CAPACITY_EXCEEDED"
    assert canon.release_identifier(tenant="t1", canonical_key="a@example.com") == 1
    assert canon.release_identifier(tenant="t1", canonical_key="a@example.com") == 0
    canon.register_identifier(tenant="t1", identifier="c@example.com", now=NOW)
    assert canon.records_for_tenant("t1") == ["b@example.com", "c@example.com"]
    assert canon.stats()["released"] == 1


def test_policy_bump_does_not_rewrite_existing_keys():
    canon = gate()
    stored = canon.register_identifier(tenant="t1", identifier="a.b@example.com",
                                       now=NOW)
    assert stored.canonical_key == "ab@example.com"
    version = canon.bump_policy(changes={"fold_dots": False}, now=at(60))
    assert version == 2
    assert canon.canonical_key("a.b@example.com") == "a.b@example.com"
    kept = canon.lookup_identifier(tenant="t1", canonical_key="ab@example.com")
    assert kept.policy_version == 1
    assert canon.records_for_tenant("t1") == ["ab@example.com"]
    assert canon.audit_map("t1")[0]["policy_version"] == 1
    assert canon.stats()["policy_bumps"] == 1


def test_new_policy_allows_new_key_for_same_raw_identifier():
    canon = gate()
    canon.register_identifier(tenant="t1", identifier="a.b@example.com", now=NOW)
    canon.bump_policy(changes={"fold_dots": False}, now=at(60))
    fresh = canon.register_identifier(tenant="t1", identifier="a.b@example.com",
                                      now=at(120))
    assert fresh.canonical_key == "a.b@example.com"
    assert fresh.policy_version == 2
    assert canon.records_for_tenant("t1") == ["a.b@example.com", "ab@example.com"]


def test_bump_policy_validates_keys_and_types():
    canon = gate()
    for changes in ({"unknown_flag": True}, {"lowercase": "yes"}, {}):
        with pytest.raises(ig.IdentifierError) as exc:
            canon.bump_policy(changes=changes, now=NOW)
        assert exc.value.code == "IDENTIFIER_POLICY_INVALID"
    assert canon.stats()["policy_bumps"] == 0


def test_audit_map_is_a_detached_sorted_view():
    canon = gate()
    canon.register_identifier(tenant="t1", identifier="bob@example.com", now=NOW)
    canon.register_identifier(tenant="t1", identifier="amy@example.com", now=NOW)
    rows = canon.audit_map("t1")
    assert [row["canonical_key"] for row in rows] == ["amy@example.com", "bob@example.com"]
    assert rows[0]["raw"] == "amy@example.com"
    rows.clear()
    assert len(canon.audit_map("t1")) == 2


def test_snapshot_restore_and_validation():
    canon = gate()
    canon.register_identifier(tenant="t1", identifier="alice@example.com", now=NOW)
    state = canon.snapshot()
    assert set(state) == {"version", "registrations", "policy", "policy_version",
                          "stats"}
    clone = gate()
    clone.restore(state)
    found = clone.lookup_identifier(tenant="t1", canonical_key="alice@example.com")
    assert found.raw == "alice@example.com"
    assert clone.canonical_key("alice@example.com") == "alice@example.com"
    state["registrations"].clear()
    assert clone.records_for_tenant("t1") == ["alice@example.com"]
    for bad in (None, {}, {"version": 2}):
        with pytest.raises(ig.IdentifierError) as exc:
            clone.restore(bad)
        assert exc.value.code == "IDENTIFIER_SNAPSHOT_INVALID"
    assert clone.records_for_tenant("t1") == ["alice@example.com"]
