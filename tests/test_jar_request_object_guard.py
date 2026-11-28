import base64
import hashlib
import hmac
import json

import pytest

import jar_request_object_guard as jg

T0 = 1_800_000_000
AUDIENCE = "https://as.example.com"
SECRET = b"client-1-secret"
REDIRECT = "https://rp.example.com/cb"


def b64url(payload):
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def sign(claims, *, secret=SECRET, kid="k1", alg="HS256"):
    header = b64url({"alg": alg, "kid": kid, "typ": "oauth-authz-req+jwt"})
    body = b64url(claims)
    signing_input = f"{header}.{body}".encode("ascii")
    digest = hmac.new(secret, signing_input, hashlib.sha256).digest()
    return f"{header}.{body}.{base64.urlsafe_b64encode(digest).rstrip(b'=').decode('ascii')}"


def claims(**overrides):
    base = {
        "iss": "client-1",
        "aud": AUDIENCE,
        "exp": T0 + 300,
        "iat": T0,
        "jti": "jti-1",
        "client_id": "client-1",
        "response_type": "code",
        "redirect_uri": REDIRECT,
        "scope": "openid profile",
    }
    base.update(overrides)
    return base


def guard(**kwargs):
    instance = jg.JarRequestObjectGuard(audience=AUDIENCE, **kwargs)
    instance.register_client("client-1", {"k1": SECRET})
    return instance


def test_valid_request_returns_normalised_claims():
    g = guard()
    encoded = sign(claims(scope="openid profile openid"))
    result = g.validate_request(
        {"client_id": "client-1", "request": encoded, "state": "st-1"}, now=T0
    )
    assert result.client_id == "client-1"
    assert result.response_type == ("code",)
    assert result.redirect_uri == REDIRECT
    assert result.scope == ("openid", "profile")
    assert result.jti == "jti-1"
    assert result.issued_at == T0
    assert result.expires_at == T0 + 300
    assert result.state == "st-1"
    assert g.stats()["validated"] == 1
    assert g.stats()["rejected"] == 0


def test_request_uri_carrier_resolves_claims():
    g = guard()
    encoded = sign(claims(jti="jti-uri"))
    uri = g.create_request_uri("client-1", encoded, now=T0)
    assert uri.startswith("urn:ietf:params:oauth:request_uri:")
    result = g.validate_request(
        {"client_id": "client-1", "request_uri": uri}, now=T0 + 5
    )
    assert result.jti == "jti-uri"
    assert result.client_id == "client-1"
    assert g.stats()["request_uris_consumed"] == 1
    assert g.stats()["validated"] == 1


def test_missing_carrier_is_rejected():
    g = guard()
    with pytest.raises(jg.JarError) as exc:
        g.validate_request({"client_id": "client-1"}, now=T0)
    assert exc.value.code == "JAR_OBJECT_MISSING"
    assert g.stats()["rejected"] == 1
    assert g.stats()["validated"] == 0


def test_both_carriers_are_rejected():
    g = guard()
    encoded = sign(claims(jti="jti-both"))
    uri = g.create_request_uri("client-1", encoded, now=T0)
    with pytest.raises(jg.JarError) as exc:
        g.validate_request(
            {"client_id": "client-1", "request": encoded, "request_uri": uri},
            now=T0,
        )
    assert exc.value.code == "JAR_OBJECT_AMBIGUOUS"
    assert g.stats()["validated"] == 0


def test_unsupported_algorithm_is_rejected():
    g = guard()
    encoded = sign(claims(jti="jti-alg"), alg="none")
    with pytest.raises(jg.JarError) as exc:
        g.validate_request({"client_id": "client-1", "request": encoded}, now=T0)
    assert exc.value.code == "JAR_ALGORITHM_REJECTED"
    assert g.stats()["validated"] == 0


def test_tampered_signature_is_rejected():
    g = guard()
    encoded = sign(claims(jti="jti-sig"))
    head, body, signature = encoded.split(".")
    replacement = "AA" if not signature.endswith("AA") else "BB"
    broken = ".".join([head, body, signature[:-2] + replacement])
    with pytest.raises(jg.JarError) as exc:
        g.validate_request({"client_id": "client-1", "request": broken}, now=T0)
    assert exc.value.code == "JAR_SIGNATURE_INVALID"
    assert g.stats()["rejected"] == 1


def test_unknown_client_is_rejected():
    g = guard()
    encoded = sign(claims(jti="jti-client"))
    with pytest.raises(jg.JarError) as exc:
        g.validate_request({"client_id": "client-9", "request": encoded}, now=T0)
    assert exc.value.code == "JAR_CLIENT_UNKNOWN"
    assert g.has_client("client-1") is True
    assert g.has_client("client-9") is False


def test_issuer_must_match_client():
    g = guard()
    encoded = sign(claims(iss="client-2", jti="jti-iss"))
    with pytest.raises(jg.JarError) as exc:
        g.validate_request({"client_id": "client-1", "request": encoded}, now=T0)
    assert exc.value.code == "JAR_ISSUER_MISMATCH"
    assert g.stats()["validated"] == 0


def test_audience_must_match_server():
    g = guard()
    wrong = sign(claims(aud="https://other.example.com", jti="jti-aud-1"))
    with pytest.raises(jg.JarError) as exc:
        g.validate_request({"client_id": "client-1", "request": wrong}, now=T0)
    assert exc.value.code == "JAR_AUDIENCE_MISMATCH"

    listed = sign(claims(aud=[AUDIENCE], jti="jti-aud-2"))
    result = g.validate_request({"client_id": "client-1", "request": listed}, now=T0)
    assert result.jti == "jti-aud-2"
    assert g.stats()["validated"] == 1
    assert g.stats()["rejected"] == 1


def test_expiry_respects_clock_skew_boundary():
    g = guard(clock_skew=60)
    stale = sign(claims(exp=T0 - 61, jti="jti-exp-1"))
    with pytest.raises(jg.JarError) as exc:
        g.validate_request({"client_id": "client-1", "request": stale}, now=T0)
    assert exc.value.code == "JAR_EXPIRED"

    edge = sign(claims(exp=T0 - 60, jti="jti-exp-2"))
    result = g.validate_request({"client_id": "client-1", "request": edge}, now=T0)
    assert result.expires_at == T0 - 60
    assert g.stats()["validated"] == 1


def test_not_before_in_future_is_rejected():
    g = guard(clock_skew=60)
    future = sign(claims(nbf=T0 + 61, jti="jti-nbf-1"))
    with pytest.raises(jg.JarError) as exc:
        g.validate_request({"client_id": "client-1", "request": future}, now=T0)
    assert exc.value.code == "JAR_NOT_YET_VALID"

    edge = sign(claims(nbf=T0 + 60, jti="jti-nbf-2"))
    result = g.validate_request({"client_id": "client-1", "request": edge}, now=T0)
    assert result.jti == "jti-nbf-2"


def test_missing_jti_is_rejected():
    g = guard()
    payload = claims()
    del payload["jti"]
    encoded = sign(payload)
    with pytest.raises(jg.JarError) as exc:
        g.validate_request({"client_id": "client-1", "request": encoded}, now=T0)
    assert exc.value.code == "JAR_JTI_MISSING"
    assert g.stats()["validated"] == 0


def test_unsupported_parameter_and_claim_are_rejected():
    g = guard()
    with pytest.raises(jg.JarError) as exc:
        g.validate_request(
            {"client_id": "client-1", "request": sign(claims(jti="jti-p1")),
             "prompt": "login"},
            now=T0,
        )
    assert exc.value.code == "JAR_PARAMETER_UNSUPPORTED"

    with pytest.raises(jg.JarError) as exc:
        g.validate_request(
            {"client_id": "client-1", "request": sign(claims(jti="jti-p2", prompt="login"))},
            now=T0,
        )
    assert exc.value.code == "JAR_PARAMETER_UNSUPPORTED"
    assert g.stats()["rejected"] == 2


def test_conflicting_redirect_uri_is_rejected():
    g = guard()
    encoded = sign(claims(jti="jti-conflict"))
    with pytest.raises(jg.JarError) as exc:
        g.validate_request(
            {
                "client_id": "client-1",
                "request": encoded,
                "redirect_uri": "https://rp.example.com/other",
            },
            now=T0,
        )
    assert exc.value.code == "JAR_PARAMETER_CONFLICT"

    matching = sign(claims(jti="jti-match"))
    result = g.validate_request(
        {"client_id": "client-1", "request": matching, "redirect_uri": REDIRECT},
        now=T0,
    )
    assert result.redirect_uri == REDIRECT
    assert g.stats()["validated"] == 1
    assert g.stats()["rejected"] == 1


def test_oversized_object_is_rejected_before_parsing():
    g = guard(max_object_bytes=512)
    encoded = sign(claims(jti="jti-big", scope="x" * 600))
    assert len(encoded) > 512
    with pytest.raises(jg.JarError) as exc:
        g.validate_request({"client_id": "client-1", "request": encoded}, now=T0)
    assert exc.value.code == "JAR_OBJECT_TOO_LARGE"
    assert g.stats()["validated"] == 0
