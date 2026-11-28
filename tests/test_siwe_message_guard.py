import time

import pytest

import siwe_message_guard as sm

T0 = 1_800_000_000
DOMAIN = "app.example.com"
ORIGIN = "https://app.example.com"
URI = "https://app.example.com/console"
ADDR = "0x52908400098527886e0f7030069857d2e4169ee7"
OTHER = "0x8617e340b3d01fa5f11f306f4090fd50e238070d"


def iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def verifier(mapping):
    def recover(message, signature):
        return mapping.get(signature)

    return recover


def guard(mapping=None, **kwargs):
    return sm.SiweMessageGuard(
        domain=DOMAIN, uri=URI, verifier=verifier(mapping or {}), **kwargs
    )


def message(
    *,
    domain=DOMAIN,
    address=ADDR,
    statement="Sign in to the console",
    uri=URI,
    version="1",
    chain_id=1,
    nonce="nonce-1",
    issued_at=None,
    expiration=None,
    not_before=None,
    request_id=None,
    resources=(),
):
    lines = [f"{domain} wants you to sign in with your Ethereum account:", address, ""]
    if statement:
        lines.append(statement)
        lines.append("")
    lines.append(f"URI: {uri}")
    lines.append(f"Version: {version}")
    lines.append(f"Chain ID: {chain_id}")
    lines.append(f"Nonce: {nonce}")
    lines.append(f"Issued At: {issued_at if issued_at is not None else iso(T0)}")
    if expiration is not None:
        lines.append(f"Expiration Time: {expiration}")
    if not_before is not None:
        lines.append(f"Not Before: {not_before}")
    if request_id is not None:
        lines.append(f"Request ID: {request_id}")
    if resources:
        lines.append("Resources:")
        lines.extend(f"- {item}" for item in resources)
    return "\n".join(lines)


def test_parse_message_extracts_every_field():
    g = guard()
    text = message(
        nonce="nonce-abc",
        expiration=iso(T0 + 300),
        not_before=iso(T0 - 10),
        request_id="req-7",
        resources=("https://app.example.com/a", "ipfs://bafy"),
    )
    parsed = g.parse_message(text)
    assert parsed.domain == DOMAIN
    assert parsed.address == ADDR
    assert parsed.statement == "Sign in to the console"
    assert parsed.uri == URI
    assert parsed.version == "1"
    assert parsed.chain_id == 1
    assert parsed.nonce == "nonce-abc"
    assert parsed.issued_at == iso(T0)
    assert parsed.expiration_time == iso(T0 + 300)
    assert parsed.not_before == iso(T0 - 10)
    assert parsed.request_id == "req-7"
    assert parsed.resources == ("https://app.example.com/a", "ipfs://bafy")


def test_parse_message_rejects_malformed_text():
    g = guard()
    with pytest.raises(sm.SiweError) as exc:
        g.parse_message(message(address="0x123"))
    assert exc.value.code == "SIWE_PARSE_ERROR"

    missing_version = message().replace("Version: 1\n", "")
    with pytest.raises(sm.SiweError) as exc:
        g.parse_message(missing_version)
    assert exc.value.code == "SIWE_PARSE_ERROR"

    with pytest.raises(sm.SiweError) as exc:
        g.parse_message(message() + "\nFoo: bar")
    assert exc.value.code == "SIWE_PARSE_ERROR"


def test_valid_message_establishes_session():
    g = guard({"sig-1": ADDR})
    text = g.format_challenge(ADDR, now=T0)
    parsed = g.parse_message(text)
    session = g.verify(text, origin=ORIGIN, signature="sig-1", now=T0)
    assert session.address == ADDR
    assert session.domain == DOMAIN
    assert session.chain_id == 1
    assert session.nonce == parsed.nonce
    assert session.issued_at == iso(T0)
    assert session.created_at == T0
    assert session.session_id.startswith("sess-")
    assert g.sessions_for(ADDR) == (session,)
    assert g.stats()["verified"] == 1
    assert g.stats()["failed"] == 0


def test_domain_must_match_configured_site():
    g = guard({"sig-1": ADDR})
    text = message(
        domain="evil.example.com",
        nonce="nonce-domain",
        expiration=iso(T0 + 300),
    )
    with pytest.raises(sm.SiweError) as exc:
        g.verify(text, origin=ORIGIN, signature="sig-1", now=T0)
    assert exc.value.code == "SIWE_DOMAIN_MISMATCH"
    assert g.stats()["failed"] == 1
    assert g.sessions_for(ADDR) == ()


def test_unknown_nonce_is_rejected():
    g = guard({"sig-1": ADDR})
    text = message(nonce="never-issued", expiration=iso(T0 + 300))
    with pytest.raises(sm.SiweError) as exc:
        g.verify(text, origin=ORIGIN, signature="sig-1", now=T0)
    assert exc.value.code == "SIWE_NONCE_UNKNOWN"
    assert g.stats()["verified"] == 0


def test_expired_nonce_is_rejected():
    g = guard({"sig-1": ADDR})
    nonce = g.issue_nonce(ADDR, now=T0)
    text = message(nonce=nonce, expiration=iso(T0 + 3600))
    with pytest.raises(sm.SiweError) as exc:
        g.verify(text, origin=ORIGIN, signature="sig-1", now=T0 + 301)
    assert exc.value.code == "SIWE_NONCE_EXPIRED"
    assert g.nonce_state(nonce, now=T0 + 301) == "expired"


def test_expiration_time_is_enforced():
    g = guard({"sig-1": ADDR})
    first = g.issue_nonce(ADDR, now=T0)
    expired = message(nonce=first, issued_at=iso(T0 - 100), expiration=iso(T0))
    with pytest.raises(sm.SiweError) as exc:
        g.verify(expired, origin=ORIGIN, signature="sig-1", now=T0)
    assert exc.value.code == "SIWE_EXPIRED"

    second = g.issue_nonce(ADDR, now=T0)
    alive = message(nonce=second, issued_at=iso(T0), expiration=iso(T0 + 1))
    session = g.verify(alive, origin=ORIGIN, signature="sig-1", now=T0)
    assert session.nonce == second


def test_not_before_is_enforced_with_skew():
    g = guard({"sig-1": ADDR})
    early = g.issue_nonce(ADDR, now=T0)
    waiting = message(nonce=early, expiration=iso(T0 + 600), not_before=iso(T0 + 61))
    with pytest.raises(sm.SiweError) as exc:
        g.verify(waiting, origin=ORIGIN, signature="sig-1", now=T0)
    assert exc.value.code == "SIWE_NOT_YET_VALID"

    ready = g.issue_nonce(ADDR, now=T0)
    edge = message(nonce=ready, expiration=iso(T0 + 600), not_before=iso(T0 + 60))
    session = g.verify(edge, origin=ORIGIN, signature="sig-1", now=T0)
    assert session.nonce == ready


def test_issued_at_in_the_future_is_rejected():
    g = guard({"sig-1": ADDR})
    early = g.issue_nonce(ADDR, now=T0)
    future = message(nonce=early, issued_at=iso(T0 + 61), expiration=iso(T0 + 600))
    with pytest.raises(sm.SiweError) as exc:
        g.verify(future, origin=ORIGIN, signature="sig-1", now=T0)
    assert exc.value.code == "SIWE_ISSUED_IN_FUTURE"

    allowed = g.issue_nonce(ADDR, now=T0)
    edge = message(nonce=allowed, issued_at=iso(T0 + 60), expiration=iso(T0 + 600))
    session = g.verify(edge, origin=ORIGIN, signature="sig-1", now=T0)
    assert session.issued_at == iso(T0 + 60)


def test_chain_id_must_be_allowed():
    g = guard({"sig-1": ADDR})
    nonce = g.issue_nonce(ADDR, now=T0)
    text = message(nonce=nonce, chain_id=5, expiration=iso(T0 + 600))
    with pytest.raises(sm.SiweError) as exc:
        g.verify(text, origin=ORIGIN, signature="sig-1", now=T0)
    assert exc.value.code == "SIWE_CHAIN_UNSUPPORTED"
    assert g.stats()["failed"] == 1


def test_version_must_be_one():
    g = guard({"sig-1": ADDR})
    nonce = g.issue_nonce(ADDR, now=T0)
    text = message(nonce=nonce, version="2", expiration=iso(T0 + 600))
    with pytest.raises(sm.SiweError) as exc:
        g.verify(text, origin=ORIGIN, signature="sig-1", now=T0)
    assert exc.value.code == "SIWE_VERSION_UNSUPPORTED"


def test_uri_must_be_https_and_on_the_same_host():
    g = guard({"sig-1": ADDR})
    plain = message(nonce=g.issue_nonce(ADDR, now=T0), uri="http://app.example.com/x",
                    expiration=iso(T0 + 600))
    with pytest.raises(sm.SiweError) as exc:
        g.verify(plain, origin=ORIGIN, signature="sig-1", now=T0)
    assert exc.value.code == "SIWE_URI_INVALID"

    foreign = message(nonce=g.issue_nonce(ADDR, now=T0), uri="https://other.example.com/x",
                      expiration=iso(T0 + 600))
    with pytest.raises(sm.SiweError) as exc:
        g.verify(foreign, origin=ORIGIN, signature="sig-1", now=T0)
    assert exc.value.code == "SIWE_URI_INVALID"

    nonce = g.issue_nonce(ADDR, now=T0)
    good = message(nonce=nonce, uri="https://app.example.com/other",
                   expiration=iso(T0 + 600))
    session = g.verify(good, origin=ORIGIN, signature="sig-1", now=T0)
    assert session.nonce == nonce


def test_signature_must_recover_to_message_address():
    g = guard({"sig-other": OTHER})
    missing = message(nonce=g.issue_nonce(ADDR, now=T0), expiration=iso(T0 + 600))
    with pytest.raises(sm.SiweError) as exc:
        g.verify(missing, origin=ORIGIN, signature="sig-unknown", now=T0)
    assert exc.value.code == "SIWE_SIGNATURE_INVALID"

    wrong = message(nonce=g.issue_nonce(ADDR, now=T0), expiration=iso(T0 + 600))
    with pytest.raises(sm.SiweError) as exc:
        g.verify(wrong, origin=ORIGIN, signature="sig-other", now=T0)
    assert exc.value.code == "SIWE_SIGNATURE_MISMATCH"
    assert g.stats()["failed"] == 2
    assert g.stats()["verified"] == 0


def test_repeated_failures_trigger_address_and_origin_rate_limit():
    g = guard({"good": ADDR})
    for index in range(5):
        nonce = g.issue_nonce(ADDR, now=T0 + index)
        text = message(nonce=nonce, issued_at=iso(T0 + index), expiration=iso(T0 + 600))
        with pytest.raises(sm.SiweError) as exc:
            g.verify(text, origin=ORIGIN, signature="bad", now=T0 + index)
        assert exc.value.code == "SIWE_SIGNATURE_INVALID"

    nonce = g.issue_nonce(ADDR, now=T0 + 5)
    text = message(nonce=nonce, issued_at=iso(T0 + 5), expiration=iso(T0 + 600))
    with pytest.raises(sm.SiweError) as exc:
        g.verify(text, origin=ORIGIN, signature="good", now=T0 + 5)
    assert exc.value.code == "SIWE_RATE_LIMITED"
    assert g.stats()["rate_limited"] == 1

    later = g.issue_nonce(ADDR, now=T0 + 61)
    text = message(nonce=later, issued_at=iso(T0 + 61), expiration=iso(T0 + 900))
    session = g.verify(text, origin=ORIGIN, signature="good", now=T0 + 61)
    assert session.address == ADDR
    assert g.stats()["verified"] == 1


def test_second_login_for_same_address_conflicts_until_revoked():
    g = guard({"sig-1": ADDR})
    first_text = g.format_challenge(ADDR, now=T0)
    first = g.verify(first_text, origin=ORIGIN, signature="sig-1", now=T0)

    second_nonce = g.issue_nonce(ADDR, now=T0 + 1)
    second_text = message(nonce=second_nonce, issued_at=iso(T0 + 1), expiration=iso(T0 + 600))
    with pytest.raises(sm.SiweError) as exc:
        g.verify(second_text, origin=ORIGIN, signature="sig-1", now=T0 + 1)
    assert exc.value.code == "SIWE_SESSION_CONFLICT"
    assert g.sessions_for(ADDR) == (first,)

    assert g.revoke_session(first.session_id) is True
    assert g.revoke_session(first.session_id) is False
    assert g.sessions_for(ADDR) == ()

    third_nonce = g.issue_nonce(ADDR, now=T0 + 2)
    third_text = message(nonce=third_nonce, issued_at=iso(T0 + 2), expiration=iso(T0 + 600))
    second = g.verify(third_text, origin=ORIGIN, signature="sig-1", now=T0 + 2)
    assert second.session_id != first.session_id
    assert g.sessions_for(ADDR) == (second,)
