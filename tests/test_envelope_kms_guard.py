import copy
import threading

import pytest

import envelope_kms_guard as kms_mod

NOW = "2026-11-28T10:00:00+00:00"
LATER = "2026-11-28T10:05:00+00:00"


def guard(**kwargs):
    return kms_mod.EnvelopeKmsGuard(**kwargs)


def bootstrap(**kwargs):
    kms = guard(**kwargs)
    kms.register_tenant("t1")
    kms.register_service("svc-1", tenant="t1")
    kms.create_data_key("t1", key_id="k1", now=NOW)
    return kms


def test_create_key_requires_registered_tenant():
    kms = guard()
    with pytest.raises(kms_mod.EnvelopeKmsError) as exc:
        kms.create_data_key("t1", key_id="k1", now=NOW)
    assert exc.value.code == "TENANT_UNKNOWN"

    kms.register_tenant("t1")
    view = kms.create_data_key("t1", key_id="k1", now=NOW)
    assert isinstance(view, kms_mod.KeyView)
    assert (view.key_id, view.tenant, view.version, view.status, view.created_at) == (
        "k1", "t1", 1, "active", NOW)
    assert kms.describe_key("t1", "k1") == view
    with pytest.raises(kms_mod.EnvelopeKmsError) as exc2:
        kms.describe_key("t1", "ghost")
    assert exc2.value.code == "KEY_NOT_FOUND"


def test_duplicate_key_id_is_rejected():
    kms = bootstrap()
    with pytest.raises(kms_mod.EnvelopeKmsError) as exc:
        kms.create_data_key("t1", key_id="k1", now=LATER)
    assert exc.value.code == "KEY_EXISTS"
    assert kms.describe_key("t1", "k1").version == 1


def test_wrap_unwrap_roundtrip():
    kms = bootstrap()
    env = kms.wrap(tenant="t1", key_id="k1", plaintext=b"top-secret",
                   service_id="svc-1", now=NOW)
    assert set(env) == {"key_id", "tenant", "version", "nonce",
                        "ciphertext", "tag"}
    assert env["tenant"] == "t1"
    assert env["key_id"] == "k1"
    assert env["version"] == 1
    assert env["ciphertext"] != b"top-secret".hex()
    assert kms.unwrap(env, tenant="t1", service_id="svc-1", now=LATER) == b"top-secret"
    assert kms.stats() == {"wraps": 1, "unwraps": 1, "denied": 0,
                           "rotations": 0, "revoked": 0}


def test_wrap_rejects_bad_plaintext_and_oversize():
    kms = bootstrap(max_plaintext=8)
    for bad in ["text", b""]:
        with pytest.raises(kms_mod.EnvelopeKmsError) as exc:
            kms.wrap(tenant="t1", key_id="k1", plaintext=bad,
                     service_id="svc-1", now=NOW)
        assert exc.value.code == "PLAINTEXT_INVALID"
    with pytest.raises(kms_mod.EnvelopeKmsError) as exc2:
        kms.wrap(tenant="t1", key_id="k1", plaintext=b"0123456789",
                 service_id="svc-1", now=NOW)
    assert exc2.value.code == "PAYLOAD_TOO_LARGE"
    assert kms.stats()["wraps"] == 0
    assert kms.stats()["denied"] == 3
    assert len(kms.audit_entries()) == 3


def test_unwrap_unknown_key_rejected():
    kms = bootstrap()
    env = {"key_id": "ghost", "tenant": "t1", "version": 1,
           "nonce": "00" * 8, "ciphertext": "ab" * 8, "tag": "00" * 32}
    with pytest.raises(kms_mod.EnvelopeKmsError) as exc:
        kms.unwrap(env, tenant="t1", service_id="svc-1", now=NOW)
    assert exc.value.code == "KEY_NOT_FOUND"
    assert kms.stats()["denied"] == 1


def test_unwrap_detects_ciphertext_tamper():
    kms = bootstrap()
    env = kms.wrap(tenant="t1", key_id="k1", plaintext=b"ledger",
                   service_id="svc-1", now=NOW)
    bad = dict(env)
    bad["ciphertext"] = ("00" if env["ciphertext"][:2] != "00" else "11") + env["ciphertext"][2:]
    assert bad["ciphertext"] != env["ciphertext"]
    with pytest.raises(kms_mod.EnvelopeKmsError) as exc:
        kms.unwrap(bad, tenant="t1", service_id="svc-1", now=LATER)
    assert exc.value.code == "INTEGRITY_FAILED"
    entry = kms.audit_entries()[-1]
    assert entry["operation"] == "unwrap"
    assert entry["outcome"] == "denied"
    assert entry["code"] == "INTEGRITY_FAILED"


def test_envelope_structure_validation():
    kms = bootstrap()
    env = kms.wrap(tenant="t1", key_id="k1", plaintext=b"data",
                   service_id="svc-1", now=NOW)
    assert kms.verify_envelope(env) is True
    missing = dict(env)
    missing.pop("tag")
    assert kms.verify_envelope(missing) is False
    with pytest.raises(kms_mod.EnvelopeKmsError) as exc:
        kms.unwrap(missing, tenant="t1", service_id="svc-1", now=NOW)
    assert exc.value.code == "ENVELOPE_INVALID"
    nonhex = dict(env)
    nonhex["ciphertext"] = "zz"
    assert kms.verify_envelope(nonhex) is False


def test_rotate_monotonic_and_new_wrap_uses_latest():
    kms = bootstrap()
    assert kms.rotate(tenant="t1", key_id="k1", now=LATER) == 2
    assert kms.rotate(tenant="t1", key_id="k1", now=LATER) == 3
    view = kms.describe_key("t1", "k1")
    assert view.version == 3
    assert view.status == "active"
    env = kms.wrap(tenant="t1", key_id="k1", plaintext=b"fresh",
                   service_id="svc-1", now=LATER)
    assert env["version"] == 3
    assert kms.stats()["rotations"] == 2


def test_revoked_key_blocks_wrap_and_unwrap():
    kms = bootstrap()
    env = kms.wrap(tenant="t1", key_id="k1", plaintext=b"old",
                   service_id="svc-1", now=NOW)
    kms.revoke_key(tenant="t1", key_id="k1", now=LATER)
    kms.revoke_key(tenant="t1", key_id="k1", now=LATER)
    assert kms.describe_key("t1", "k1").status == "revoked"
    with pytest.raises(kms_mod.EnvelopeKmsError) as exc:
        kms.wrap(tenant="t1", key_id="k1", plaintext=b"new",
                 service_id="svc-1", now=LATER)
    assert exc.value.code == "KEY_REVOKED"
    with pytest.raises(kms_mod.EnvelopeKmsError) as exc2:
        kms.unwrap(env, tenant="t1", service_id="svc-1", now=LATER)
    assert exc2.value.code == "KEY_REVOKED"
    assert kms.stats()["revoked"] == 1


def test_service_registration_and_tenant_binding():
    kms = bootstrap()
    kms.register_tenant("t2")
    kms.register_service("svc-2", tenant="t2")
    kms.register_service("svc-ro", tenant="t1", can_unwrap=False)
    with pytest.raises(kms_mod.EnvelopeKmsError) as exc:
        kms.wrap(tenant="t1", key_id="k1", plaintext=b"x",
                 service_id="ghost", now=NOW)
    assert exc.value.code == "SERVICE_UNKNOWN"
    with pytest.raises(kms_mod.EnvelopeKmsError) as exc2:
        kms.wrap(tenant="t1", key_id="k1", plaintext=b"x",
                 service_id="svc-2", now=NOW)
    assert exc2.value.code == "SERVICE_NOT_AUTHORIZED"
    env = kms.wrap(tenant="t1", key_id="k1", plaintext=b"x",
                   service_id="svc-1", now=NOW)
    with pytest.raises(kms_mod.EnvelopeKmsError) as exc3:
        kms.unwrap(env, tenant="t1", service_id="svc-ro", now=NOW)
    assert exc3.value.code == "SERVICE_NOT_AUTHORIZED"
    assert kms.stats()["denied"] == 3
    with pytest.raises(kms_mod.EnvelopeKmsError) as exc4:
        kms.register_service("svc-2", tenant="t1")
    assert exc4.value.code == "SERVICE_CONFLICT"


def test_audit_records_success_and_denial():
    kms = bootstrap()
    env = kms.wrap(tenant="t1", key_id="k1", plaintext=b"x",
                   service_id="svc-1", now=NOW)
    kms.unwrap(env, tenant="t1", service_id="svc-1", now=LATER)
    with pytest.raises(kms_mod.EnvelopeKmsError):
        kms.wrap(tenant="t1", key_id="k1", plaintext=b"y",
                 service_id="ghost", now=LATER)
    entries = kms.audit_entries()
    assert [entry["seq"] for entry in entries] == [1, 2, 3]
    assert [entry["operation"] for entry in entries] == ["wrap", "unwrap", "wrap"]
    assert [entry["outcome"] for entry in entries] == ["ok", "ok", "denied"]
    assert entries[2]["code"] == "SERVICE_UNKNOWN"
    for entry in entries:
        assert set(entry) == {"seq", "operation", "tenant", "key_id",
                              "service_id", "outcome", "code"}
    assert kms.stats() == {"wraps": 1, "unwraps": 1, "denied": 1,
                           "rotations": 0, "revoked": 0}


def test_audit_is_bounded():
    kms = bootstrap(max_audit_entries=3)
    for index in range(5):
        kms.wrap(tenant="t1", key_id="k1", plaintext=f"p-{index}".encode(),
                 service_id="svc-1", now=NOW)
    entries = kms.audit_entries()
    assert len(entries) == 3
    assert [entry["seq"] for entry in entries] == [3, 4, 5]
    assert kms.stats()["wraps"] == 5


def test_snapshot_detached_and_restore_roundtrip():
    kms = bootstrap()
    env = kms.wrap(tenant="t1", key_id="k1", plaintext=b"evidence",
                   service_id="svc-1", now=NOW)
    kms.unwrap(env, tenant="t1", service_id="svc-1", now=LATER)
    state = kms.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"schema", "tenants", "services", "keys",
                             "audit", "stats"}

    state["keys"].clear()
    state["stats"]["wraps"] = 99
    assert kms.describe_key("t1", "k1").version == 1
    assert kms.stats()["wraps"] == 1

    clone = guard()
    clone.restore(pristine)
    assert clone.describe_key("t1", "k1").version == 1
    assert len(clone.audit_entries()) == 2
    assert clone.unwrap(env, tenant="t1", service_id="svc-1", now=LATER) == b"evidence"
    assert clone.stats()["unwraps"] == 2


def test_restore_rejects_malformed_state_keeps_live_data():
    kms = bootstrap()
    bad_states = [
        None,
        {},
        {"schema": 1, "tenants": "nope", "services": [], "keys": [],
         "audit": [], "stats": {}},
        {"schema": 1, "tenants": [], "services": [], "keys": [],
         "audit": "bad", "stats": {}},
        {"schema": 1, "tenants": [], "services": [], "keys": [], "audit": [],
         "stats": {"wraps": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(kms_mod.EnvelopeKmsError) as exc:
            kms.restore(bad)
        assert exc.value.code == "SNAPSHOT_INVALID"
    assert kms.describe_key("t1", "k1").status == "active"
    env = kms.wrap(tenant="t1", key_id="k1", plaintext=b"still-here",
                   service_id="svc-1", now=LATER)
    assert kms.unwrap(env, tenant="t1", service_id="svc-1", now=LATER) == b"still-here"


def test_concurrent_wrap_unwrap_accounting():
    kms = bootstrap()
    errors = []
    ciphertexts = []
    barrier = threading.Barrier(12)
    sink = threading.Lock()

    def worker(index):
        try:
            barrier.wait(timeout=5)
            secret = f"secret-{index}".encode()
            env = kms.wrap(tenant="t1", key_id="k1", plaintext=secret,
                           service_id="svc-1", now=NOW)
            assert kms.unwrap(env, tenant="t1", service_id="svc-1", now=NOW) == secret
            with sink:
                ciphertexts.append(env["ciphertext"])
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,))
               for index in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(set(ciphertexts)) == 12
    assert kms.stats() == {"wraps": 12, "unwraps": 12, "denied": 0,
                           "rotations": 0, "revoked": 0}
