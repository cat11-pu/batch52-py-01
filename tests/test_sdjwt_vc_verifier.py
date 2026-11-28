import base64
import hashlib
import hmac
import json
from datetime import datetime, timedelta

import pytest

import sdjwt_vc_verifier as sd

NOW = "2026-11-28T09:00:00+00:00"
ISSUER = "https://issuer.example"
VERIFIER = "gsb-verifier"
ISSUER_KEY = b"issuer-secret"
HOLDER_KEY = b"holder-secret"


def at(seconds):
    return (datetime.fromisoformat(NOW) + timedelta(seconds=seconds)).isoformat()


def b64raw(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def encode_json(obj) -> str:
    return b64raw(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def sign(key: bytes, signing_input: bytes) -> bytes:
    return hmac.new(key, signing_input, hashlib.sha256).digest()


def disclosure(name, value, salt="salt-0001") -> str:
    return encode_json([salt, name, value])


def digest_of(text: str) -> str:
    return b64raw(hashlib.sha256(text.encode("utf-8")).digest())


def key_resolver(issuer, kid):
    return {
        "issuer-sig": ISSUER_KEY,
        "holder-sig": HOLDER_KEY,
    }.get(kid)


def signature_checker(signing_input, signature, header, key_material):
    if key_material is None:
        return False
    return hmac.compare_digest(sign(key_material, signing_input), signature)


def verifier(**kwargs):
    return sd.SdJwtVcVerifier(key_resolver=key_resolver,
                              signature_checker=signature_checker,
                              verifier_id=VERIFIER, **kwargs)


def base_payload(**overrides):
    payload = {
        "iss": ISSUER,
        "iat": NOW,
        "cnf": {"jwk": {"kid": "holder-sig"}},
        "_sd_alg": "sha-256",
        "_sd": [],
    }
    payload.update(overrides)
    return payload


def make_sd_jwt(*, payload, disclosures=(), kid="issuer-sig", key=ISSUER_KEY,
                alg="ES256"):
    header = {"alg": alg, "kid": kid, "typ": "vc+sd-jwt"}
    signing_input = f"{encode_json(header)}.{encode_json(payload)}".encode("ascii")
    jws = f"{encode_json(header)}.{encode_json(payload)}.{b64raw(sign(key, signing_input))}"
    if disclosures:
        return jws + "~" + "~".join(disclosures) + "~"
    return jws + "~"


def make_kb_jwt(presentation, *, nonce, audience=VERIFIER, iat=NOW,
                kid="holder-sig", key=HOLDER_KEY, sd_hash=None):
    claims = {
        "aud": audience,
        "nonce": nonce,
        "iat": iat,
        "sd_hash": sd_hash or digest_of(presentation),
    }
    header = {"alg": "ES256", "kid": kid, "typ": "kb+jwt"}
    signing_input = f"{encode_json(header)}.{encode_json(claims)}".encode("ascii")
    return f"{encode_json(header)}.{encode_json(claims)}.{b64raw(sign(key, signing_input))}"


def presentation(**payload_overrides):
    role = disclosure("role", "auditor", salt="s-1")
    payload = base_payload(_sd=[digest_of(role)], **payload_overrides)
    token = make_sd_jwt(payload=payload, disclosures=[role])
    return token, role


def test_parse_splits_jws_and_disclosures():
    role = disclosure("role", "auditor")
    token = make_sd_jwt(payload=base_payload(_sd=[digest_of(role)]),
                        disclosures=[role])
    parsed = verifier().parse_sd_jwt(token)
    assert parsed["header"]["alg"] == "ES256"
    assert parsed["payload"]["iss"] == ISSUER
    assert parsed["disclosures"] == (role,)
    assert isinstance(parsed["signature"], bytes)
    for bad in ("only-one-part", "a.b", "a.b.c.d~", "%%%.%%%.%%%~"):
        with pytest.raises(sd.SdJwtError) as exc:
            verifier().parse_sd_jwt(bad)
        assert exc.value.code == "SDJWT_MALFORMED"


def test_resolve_accepts_digest_matched_disclosures():
    role = disclosure("role", "auditor", salt="s-1")
    dept = disclosure("dept", "finance", salt="s-2")
    token = make_sd_jwt(payload=base_payload(_sd=[digest_of(role), digest_of(dept)]),
                        disclosures=[role, dept])
    holder = verifier()
    parsed = holder.parse_sd_jwt(token)
    claims = holder.resolve_disclosures(parsed)
    assert claims["role"] == "auditor"
    assert claims["dept"] == "finance"
    assert claims["iss"] == ISSUER


def test_malformed_disclosures_are_rejected():
    holder = verifier()
    good = disclosure("role", "auditor")
    for bad in (b64raw(b'{"a": 1}'), b64raw(b'[]'), b64raw(b'["s", "n", "v", "x"]'),
                b64raw(b'["s", 5, "v"]'), "!!!not-base64!!!"):
        token = make_sd_jwt(payload=base_payload(_sd=[digest_of(good)]),
                            disclosures=[bad])
        parsed = holder.parse_sd_jwt(token)
        with pytest.raises(sd.SdJwtError) as exc:
            holder.resolve_disclosures(parsed)
        assert exc.value.code == "SDJWT_DISCLOSURE_MALFORMED"


def test_verify_returns_claims_and_consumes_nonce():
    token, _role = presentation()
    holder = verifier()
    kb = make_kb_jwt(token, nonce="nonce-1")
    result = holder.verify_presentation(token=token, kb_jwt=kb,
                                        audience=VERIFIER, nonce="nonce-1", now=NOW)
    assert result.issuer == ISSUER
    assert result.holder == "holder-sig"
    assert result.claims["role"] == "auditor"
    assert result.status == "valid"
    assert result.disclosed == ("role",)
    assert holder.nonce_used("nonce-1") is True
    assert holder.stats()["verified"] == 1


def test_bad_issuer_signature_is_rejected():
    forged = make_sd_jwt(payload=base_payload(), key=b"wrong-key")
    kb = make_kb_jwt(forged, nonce="nonce-sig")
    holder = verifier()
    with pytest.raises(sd.SdJwtError) as exc:
        holder.verify_presentation(token=forged, kb_jwt=kb,
                                   audience=VERIFIER, nonce="nonce-sig", now=NOW)
    assert exc.value.code == "SDJWT_SIGNATURE_INVALID"
    assert holder.stats()["signature_failures"] == 1


def test_unsupported_algorithms_are_rejected():
    token = make_sd_jwt(payload=base_payload(_sd_alg="sha-512"))
    with pytest.raises(sd.SdJwtError) as exc:
        verifier().resolve_disclosures(verifier().parse_sd_jwt(token))
    assert exc.value.code == "SDJWT_UNSUPPORTED_ALG"
    header_only = make_sd_jwt(payload=base_payload(), alg="none")
    with pytest.raises(sd.SdJwtError) as exc:
        verifier().parse_sd_jwt(header_only)
    assert exc.value.code == "SDJWT_UNSUPPORTED_ALG"


def test_key_binding_is_required():
    token, _role = presentation()
    holder = verifier()
    with pytest.raises(sd.SdJwtError) as exc:
        holder.verify_presentation(token=token, kb_jwt=None,
                                   audience=VERIFIER, nonce="nonce-nokb", now=NOW)
    assert exc.value.code == "SDJWT_KB_MISSING"


def test_key_binding_sd_hash_must_match():
    token, _role = presentation()
    kb = make_kb_jwt(token, nonce="nonce-hash", sd_hash=digest_of("a different presentation"))
    with pytest.raises(sd.SdJwtError) as exc:
        verifier().verify_presentation(token=token, kb_jwt=kb,
                                       audience=VERIFIER, nonce="nonce-hash", now=NOW)
    assert exc.value.code == "SDJWT_KB_SD_HASH_MISMATCH"


def test_key_binding_must_use_bound_holder_key():
    token, _role = presentation()
    kb = make_kb_jwt(token, nonce="nonce-holder", kid="other-sig")
    with pytest.raises(sd.SdJwtError) as exc:
        verifier().verify_presentation(token=token, kb_jwt=kb,
                                       audience=VERIFIER, nonce="nonce-holder", now=NOW)
    assert exc.value.code == "SDJWT_HOLDER_MISMATCH"


def test_key_binding_iat_must_be_recent():
    token, _role = presentation()
    stale = make_kb_jwt(token, nonce="nonce-stale", iat=at(-600))
    with pytest.raises(sd.SdJwtError) as exc:
        verifier().verify_presentation(token=token, kb_jwt=stale,
                                       audience=VERIFIER, nonce="nonce-stale", now=NOW)
    assert exc.value.code == "SDJWT_KB_STALE"
    future = make_kb_jwt(token, nonce="nonce-future", iat=at(600))
    with pytest.raises(sd.SdJwtError) as exc:
        verifier().verify_presentation(token=token, kb_jwt=future,
                                       audience=VERIFIER, nonce="nonce-future", now=NOW)
    assert exc.value.code == "SDJWT_KB_STALE"


def test_revoked_status_bit_blocks_presentation():
    holder = verifier()
    holder.register_status_list(issuer=ISSUER, version=1, bits=[0, 1, 0], now=NOW)
    token, _role = presentation(status={"idx": 1})
    kb = make_kb_jwt(token, nonce="nonce-revoked")
    with pytest.raises(sd.SdJwtError) as exc:
        holder.verify_presentation(token=token, kb_jwt=kb,
                                   audience=VERIFIER, nonce="nonce-revoked", now=NOW)
    assert exc.value.code == "SDJWT_STATUS_REVOKED"
    assert holder.check_status(issuer=ISSUER, index=0, now=NOW) == "valid"
    assert holder.check_status(issuer=ISSUER, index=1, now=NOW) == "revoked"
    assert holder.stats()["status_revoked"] == 1


def test_status_index_outside_bitmap_is_unknown():
    holder = verifier()
    holder.register_status_list(issuer=ISSUER, version=1, bits=[0, 0], now=NOW)
    assert holder.check_status(issuer=ISSUER, index=7, now=NOW) == "unknown"
    token, _role = presentation(status={"idx": 7})
    kb = make_kb_jwt(token, nonce="nonce-oob")
    with pytest.raises(sd.SdJwtError) as exc:
        holder.verify_presentation(token=token, kb_jwt=kb,
                                   audience=VERIFIER, nonce="nonce-oob", now=NOW)
    assert exc.value.code == "SDJWT_STATUS_UNKNOWN"


def test_status_list_version_cannot_regress():
    holder = verifier()
    holder.register_status_list(issuer=ISSUER, version=3, bits=[0], now=NOW)
    with pytest.raises(sd.SdJwtError) as exc:
        holder.register_status_list(issuer=ISSUER, version=2, bits=[0, 1], now=NOW)
    assert exc.value.code == "SDJWT_STATUS_STALE"
    assert holder.check_status(issuer=ISSUER, index=0, now=NOW) == "valid"
    with pytest.raises(sd.SdJwtError) as exc:
        holder.check_status(issuer="https://other.example", index=0, now=NOW)
    assert exc.value.code == "SDJWT_STATUS_UNKNOWN"
    assert holder.stats()["status_stale"] == 1


def test_key_cache_and_invalidation():
    holder = verifier()
    holder.cache_issuer_key(issuer=ISSUER, kid="issuer-sig",
                            key_material=ISSUER_KEY, now=NOW)
    token, _role = presentation()
    kb = make_kb_jwt(token, nonce="nonce-cache")
    holder.verify_presentation(token=token, kb_jwt=kb,
                               audience=VERIFIER, nonce="nonce-cache", now=NOW)
    assert holder.stats()["keys_cached"] == 1
    assert holder.invalidate_key(issuer=ISSUER, kid="issuer-sig") == 1
    assert holder.invalidate_key(issuer=ISSUER, kid="issuer-sig") == 0
    assert holder.stats()["keys_cached"] == 0
    unknown = make_sd_jwt(payload=base_payload(), kid="missing-sig")
    kb = make_kb_jwt(unknown, nonce="nonce-unknown", kid="missing-sig")
    with pytest.raises(sd.SdJwtError) as exc:
        holder.verify_presentation(token=unknown, kb_jwt=kb,
                                   audience=VERIFIER, nonce="nonce-unknown", now=NOW)
    assert exc.value.code == "SDJWT_KEY_UNKNOWN"


def test_nonce_store_and_snapshot_roundtrip():
    holder = verifier()
    assert holder.mark_nonce_used("n-a", now=NOW) is True
    assert holder.mark_nonce_used("n-a", now=at(1)) is False
    assert holder.nonce_used("n-a") is True
    assert holder.nonce_used("n-b") is False
    holder.cache_issuer_key(issuer=ISSUER, kid="issuer-sig",
                            key_material=ISSUER_KEY, now=NOW)
    state = holder.snapshot()
    assert set(state) == {"version", "nonces", "keys", "status_lists", "stats"}
    clone = verifier()
    clone.restore(state)
    assert clone.nonce_used("n-a") is True
    assert clone.stats()["keys_cached"] == 1
    state["nonces"].clear()
    assert clone.nonce_used("n-a") is True
    for bad in (None, {}, {"version": 2}):
        with pytest.raises(sd.SdJwtError) as exc:
            clone.restore(bad)
        assert exc.value.code == "SDJWT_SNAPSHOT_INVALID"
    assert clone.nonce_used("n-a") is True
