from datetime import datetime, timedelta

import pytest

import attr_cert_role_broker as ac

NOW = "2026-11-28T09:00:00+00:00"
NOT_BEFORE = "2026-11-01T00:00:00+00:00"
NOT_AFTER = "2027-11-01T00:00:00+00:00"
DIGEST_A = "a" * 64
DIGEST_B = "b" * 64


def at(seconds):
    return (datetime.fromisoformat(NOW) + timedelta(seconds=seconds)).isoformat()


def broker(**kwargs):
    return ac.AttributeCertRoleBroker(**kwargs)


def register(reg, *, issuer="ca-1", serial="1001", subject="alice",
             digest=DIGEST_A, not_before=NOT_BEFORE, not_after=NOT_AFTER,
             roles=("role:admin", "role:ops"), now=NOW):
    return reg.register_certificate(
        issuer=issuer,
        serial=serial,
        subject=subject,
        holder_spki_sha256=digest,
        not_before=not_before,
        not_after=not_after,
        roles=list(roles),
        now=now,
    )


def crl(version, entries=(), issued_at=NOW):
    return {
        "version": version,
        "issued_at": issued_at,
        "revoked": [{"issuer": issuer, "serial": serial} for issuer, serial in entries],
    }


def test_register_normalises_roles_and_counts():
    reg = broker()
    record = register(reg, roles=["role:ops", "role:admin", "role:ops"])
    assert record.roles == ("role:admin", "role:ops")
    assert (record.issuer, record.serial, record.subject) == ("ca-1", "1001", "alice")
    assert record.holder_spki_sha256 == DIGEST_A
    assert record.not_before == NOT_BEFORE
    assert record.not_after == NOT_AFTER
    assert record.revoked is False
    assert reg.stats()["registered"] == 1
    assert reg.stats()["duplicates"] == 0


def test_register_rejects_invalid_certificate_fields():
    reg = broker()
    bad = [
        dict(issuer=""),
        dict(serial="   "),
        dict(subject=""),
        dict(digest="abc"),
        dict(roles=[]),
        dict(roles=["role:ops", 7]),
        dict(not_after=NOT_BEFORE),
    ]
    for override in bad:
        with pytest.raises(ac.AttributeCertError) as exc:
            register(reg, **override)
        assert exc.value.code == "ATTRIBUTE_CERT_INVALID"
    assert reg.stats()["registered"] == 0


def test_register_identical_payload_is_idempotent():
    reg = broker()
    first = register(reg)
    second = register(reg, roles=["role:admin", "role:ops"])
    assert second == first
    assert reg.stats()["registered"] == 1
    assert reg.stats()["duplicates"] == 1


def test_register_conflicting_duplicate_is_rejected():
    reg = broker()
    register(reg)
    with pytest.raises(ac.AttributeCertError) as exc:
        register(reg, subject="bob")
    assert exc.value.code == "ATTRIBUTE_CERT_DUPLICATE"
    assert [row.subject for row in reg.records_for_subject("alice")] == ["alice"]
    assert reg.records_for_subject("bob") == []


def test_holder_binding_is_idempotent_and_conflict_checked():
    reg = broker()
    register(reg)
    binding = reg.bind_holder(issuer="ca-1", serial="1001",
                              holder_spki_sha256=DIGEST_A, now=NOW)
    assert binding.holder_spki_sha256 == DIGEST_A
    assert binding.role_count == 2
    again = reg.bind_holder(issuer="ca-1", serial="1001",
                            holder_spki_sha256=DIGEST_A, now=at(60))
    assert again == binding
    with pytest.raises(ac.AttributeCertError) as exc:
        reg.bind_holder(issuer="ca-1", serial="1001",
                        holder_spki_sha256=DIGEST_B, now=NOW)
    assert exc.value.code == "ATTRIBUTE_CERT_HOLDER_CONFLICT"
    with pytest.raises(ac.AttributeCertError) as exc:
        reg.bind_holder(issuer="ca-1", serial="9999",
                        holder_spki_sha256=DIGEST_A, now=NOW)
    assert exc.value.code == "ATTRIBUTE_CERT_UNKNOWN"


def test_role_expansion_walks_implication_chain():
    reg = broker()
    reg.define_role("role:admin", implies=["role:ops"], permissions=["perm:delete"])
    reg.define_role("role:ops", implies=["role:read"], permissions=["perm:write"])
    reg.define_role("role:read", permissions=["perm:read"])
    assert reg.expand_roles(["role:admin"]) == ("role:admin", "role:ops", "role:read")
    assert reg.expand_roles(["role:read", "role:external"]) == ("role:external", "role:read")
    assert reg.expand_roles([]) == ()


def test_revocation_lookup_fails_closed_without_crl():
    reg = broker(require_crl=True)
    register(reg)
    with pytest.raises(ac.AttributeCertError) as exc:
        reg.roles_for_subject("alice", now=NOW)
    assert exc.value.code == "ATTRIBUTE_CERT_REVOCATION_UNAVAILABLE"
    assert reg.apply_crl(crl(1), now=NOW) == 0
    assert reg.roles_for_subject("alice", now=NOW) == ("role:admin", "role:ops")


def test_roles_for_subject_merges_live_certificates():
    reg = broker()
    register(reg, serial="1001", roles=["role:admin"])
    register(reg, serial="1002", roles=["role:ops", "role:admin"])
    assert [row.serial for row in reg.records_for_subject("alice")] == ["1001", "1002"]
    assert reg.roles_for_subject("alice", now=NOW) == ("role:admin", "role:ops")
    assert reg.roles_for_subject("nobody", now=NOW) == ()


def test_roles_for_subject_drops_revoked_certificate():
    reg = broker()
    register(reg, serial="1001", roles=["role:admin"])
    register(reg, serial="1002", roles=["role:ops"])
    assert reg.revoke_certificate(issuer="ca-1", serial="1001",
                                  reason="left_company", now=NOW) == 1
    assert reg.roles_for_subject("alice", now=NOW) == ("role:ops",)


def test_permissions_for_subject_flattens_implied_roles():
    reg = broker()
    reg.define_role("role:admin", implies=["role:read"], permissions=["perm:delete"])
    reg.define_role("role:read", permissions=["perm:read", "perm:list"])
    register(reg, roles=["role:admin", "role:unmapped"])
    assert reg.permissions_for_subject("alice", now=NOW) == (
        "perm:delete", "perm:list", "perm:read")
    assert reg.permissions_for_subject("nobody", now=NOW) == ()


def test_revoke_is_idempotent_and_validated():
    reg = broker()
    register(reg, serial="1001")
    register(reg, serial="1002")
    assert reg.revoke_certificate(issuer="ca-1", serial="1001",
                                  reason="left_company", now=NOW) == 1
    assert reg.revoke_certificate(issuer="ca-1", serial="1001",
                                  reason="left_company", now=at(60)) == 0
    with pytest.raises(ac.AttributeCertError) as exc:
        reg.revoke_certificate(issuer="ca-1", serial="9999", reason="gone", now=NOW)
    assert exc.value.code == "ATTRIBUTE_CERT_UNKNOWN"
    with pytest.raises(ac.AttributeCertError) as exc:
        reg.revoke_certificate(issuer="ca-1", serial="1002", reason="  ", now=NOW)
    assert exc.value.code == "ATTRIBUTE_CERT_INVALID"
    assert reg.stats()["revoked"] == 1


def test_stale_crl_version_is_discarded_whole():
    reg = broker()
    register(reg, serial="1001")
    register(reg, serial="1002")
    assert reg.apply_crl(crl(2, [("ca-1", "1001")]), now=NOW) == 1
    with pytest.raises(ac.AttributeCertError) as exc:
        reg.apply_crl(crl(1, [("ca-1", "1002")]), now=at(60))
    assert exc.value.code == "ATTRIBUTE_CERT_CRL_STALE"
    assert reg.is_revoked("ca-1", "1001", now=NOW) is True
    assert reg.is_revoked("ca-1", "1002", now=NOW) is False
    assert reg.stats()["crl_applied"] == 1


def test_newer_crl_cannot_roll_back_existing_revocations():
    reg = broker()
    register(reg, serial="1001")
    register(reg, serial="1002")
    assert reg.apply_crl(crl(1, [("ca-1", "1001")]), now=NOW) == 1
    assert reg.apply_crl(crl(2, []), now=at(60)) == 0
    assert reg.is_revoked("ca-1", "1001", now=NOW) is True
    assert reg.apply_crl(crl(3, [("ca-1", "1001"), ("ca-1", "1002")]), now=at(120)) == 1
    assert reg.roles_for_subject("alice", now=at(120)) == ()


def test_bulk_import_is_atomic():
    reg = broker()
    rows = [
        dict(issuer="ca-1", serial="1001", subject="alice",
             holder_spki_sha256=DIGEST_A, not_before=NOT_BEFORE,
             not_after=NOT_AFTER, roles=["role:admin"]),
        dict(issuer="ca-1", serial="1002", subject="alice",
             holder_spki_sha256=DIGEST_B, not_before=NOT_BEFORE,
             not_after=NOT_AFTER, roles=["role:ops"]),
    ]
    broken = rows + [dict(rows[0], serial="1003", holder_spki_sha256="short")]
    with pytest.raises(ac.AttributeCertError) as exc:
        reg.import_certificates(broken, now=NOW)
    assert exc.value.code == "ATTRIBUTE_CERT_INVALID"
    assert reg.records_for_subject("alice") == []
    assert reg.stats()["imported"] == 0
    assert reg.stats()["registered"] == 0

    assert reg.import_certificates(rows, now=NOW) == 2
    assert reg.stats()["imported"] == 2
    assert reg.roles_for_subject("alice", now=NOW) == ("role:admin", "role:ops")


def test_capacity_cap_and_snapshot_roundtrip():
    reg = broker(max_certificates=2)
    register(reg, serial="1001", roles=["role:admin"])
    register(reg, serial="1002", roles=["role:ops"])
    with pytest.raises(ac.AttributeCertError) as exc:
        register(reg, serial="1003")
    assert exc.value.code == "ATTRIBUTE_CERT_CAPACITY_EXCEEDED"

    state = reg.snapshot()
    assert set(state) == {"version", "certificates", "bindings", "roles",
                          "crl_version", "stats"}
    clone = broker(max_certificates=2)
    clone.restore(state)
    assert clone.roles_for_subject("alice", now=NOW) == ("role:admin", "role:ops")
    assert clone.stats()["registered"] == 2

    state["certificates"].clear()
    assert clone.roles_for_subject("alice", now=NOW) == ("role:admin", "role:ops")
    for bad in (None, {}, {"version": 2}):
        with pytest.raises(ac.AttributeCertError) as exc:
            clone.restore(bad)
        assert exc.value.code == "ATTRIBUTE_CERT_SNAPSHOT_INVALID"
    assert clone.stats()["registered"] == 2
