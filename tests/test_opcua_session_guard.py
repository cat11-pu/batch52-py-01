import pytest

import opcua_session_guard as og

CERT = "cert-a"
POLICY = "Basic256Sha256"


def guard(**kwargs):
    kwargs.setdefault("trusted_certs", (CERT,))
    return og.OpcUaSessionGuard(**kwargs)


def signature(nonce, cert=CERT):
    return og.OpcUaSessionGuard.expected_signature(cert, nonce)


def open_channel(g, nonce="n-1", client="c1", policy=POLICY, now=0):
    return g.open_secure_channel(client_id=client, security_policy=policy,
                                 client_cert=CERT, nonce=nonce,
                                 signature=signature(nonce), now=now)


def test_open_channel_with_supported_policy():
    g = guard()
    channel = open_channel(g)
    assert channel.channel_id == "ch-1"
    assert channel.client_id == "c1"
    assert channel.security_policy == POLICY
    assert channel.opened_at == 0
    assert channel.closed is False
    assert g.channel_status("ch-1")["open"] is True
    assert g.stats()["channels_opened"] == 1


def test_unsupported_security_policy_is_rejected():
    g = guard()
    with pytest.raises(og.OpcUaError) as exc:
        open_channel(g, policy="Basic128Rsa15")
    assert exc.value.code == "OPCUA_POLICY_UNSUPPORTED"
    assert g.stats()["channels_opened"] == 0


def test_untrusted_certificate_is_rejected():
    g = guard()
    with pytest.raises(og.OpcUaError) as exc:
        g.open_secure_channel(client_id="c1", security_policy=POLICY,
                              client_cert="cert-b", nonce="n-1",
                              signature=signature("n-1", cert="cert-b"))
    assert exc.value.code == "OPCUA_CERT_UNTRUSTED"


def test_revoked_certificate_is_rejected():
    g = guard(revoked_certs=(CERT,))
    with pytest.raises(og.OpcUaError) as exc:
        open_channel(g)
    assert exc.value.code == "OPCUA_CERT_REVOKED"


def test_nonce_replay_is_rejected():
    g = guard()
    g.verify_nonce("c1", "n-1")
    with pytest.raises(og.OpcUaError) as exc:
        g.verify_nonce("c1", "n-1")
    assert exc.value.code == "OPCUA_NONCE_REPLAY"


def test_bad_signature_is_rejected():
    g = guard()
    with pytest.raises(og.OpcUaError) as exc:
        g.open_secure_channel(client_id="c1", security_policy=POLICY,
                              client_cert=CERT, nonce="n-1",
                              signature="0" * 64)
    assert exc.value.code == "OPCUA_SIGNATURE_INVALID"


def test_valid_handshake_opens_channel():
    g = guard()
    channel = open_channel(g)
    assert isinstance(channel, og.Channel)
    assert channel.last_request_seq == 0


def test_request_sequence_is_monotonic():
    g = guard()
    open_channel(g)
    assert g.request_seq("ch-1", 1) is True
    assert g.request_seq("ch-1", 2) is True
    assert g.request_seq("ch-1", 1) is False
    assert g.channel_status("ch-1")["last_request_seq"] == 2
    assert g.stats()["seq_rejected"] == 1


def test_duplicate_request_sequence_is_dropped():
    g = guard()
    open_channel(g)
    assert g.request_seq("ch-1", 5) is True
    assert g.request_seq("ch-1", 5) is False
    assert g.stats()["seq_rejected"] == 1


def test_close_channel_is_idempotent():
    g = guard()
    open_channel(g)
    assert g.close_secure_channel("ch-1") is True
    assert g.close_secure_channel("ch-1") is False
    assert g.channel_status("ch-1")["open"] is False
    assert g.stats()["channels_closed"] == 1


def test_session_limit_per_client_is_enforced():
    g = guard(max_sessions_per_client=2)
    open_channel(g, nonce="n-1")
    open_channel(g, nonce="n-2")
    g.open_session(channel_id="ch-1", client_id="c1", session_id="s-1",
                   token_expires_at=1000, now=0)
    g.open_session(channel_id="ch-2", client_id="c1", session_id="s-2",
                   token_expires_at=1000, now=0)
    with pytest.raises(og.OpcUaError) as exc:
        g.open_session(channel_id="ch-1", client_id="c1", session_id="s-3",
                       token_expires_at=1000, now=0)
    assert exc.value.code == "OPCUA_SESSION_LIMIT"
    assert g.stats()["sessions_opened"] == 2


def test_session_state_follows_token_expiry():
    g = guard()
    open_channel(g)
    g.open_session(channel_id="ch-1", client_id="c1", session_id="s-1",
                   token_expires_at=1000, now=0)
    assert g.session_state("s-1", now=999) == "active"
    assert g.session_state("s-1", now=1000) == "inactive"


def test_session_timeout_releases_only_sessions():
    g = guard(session_timeout=60)
    open_channel(g)
    g.open_session(channel_id="ch-1", client_id="c1", session_id="s-1",
                   token_expires_at=10000, now=0)
    assert g.session_expire(59) == 0
    assert g.session_expire(60) == 1
    assert g.session_state("s-1", now=60) == "closed"
    assert g.stats()["sessions_expired"] == 1


def test_channel_timeout_closes_idle_channels():
    g = guard(channel_timeout=300)
    open_channel(g)
    assert g.channel_expire(299) == 0
    assert g.channel_expire(300) == 1
    assert g.channel_status("ch-1")["open"] is False
    assert g.stats()["channels_closed"] == 1


def test_snapshot_restore_roundtrip_and_malformed_state():
    g = guard()
    open_channel(g)
    g.open_session(channel_id="ch-1", client_id="c1", session_id="s-1",
                   token_expires_at=1000, now=0)
    state = g.snapshot()

    clone = guard()
    clone.restore(state)
    assert clone.channel_status("ch-1")["open"] is True
    assert clone.session_state("s-1", now=100) == "active"
    assert clone.stats()["channels_opened"] == 1
    with pytest.raises(og.OpcUaError) as replay:
        clone.verify_nonce("c1", "n-1")
    assert replay.value.code == "OPCUA_NONCE_REPLAY"

    state["channels"].clear()
    assert g.channel_status("ch-1")["open"] is True

    with pytest.raises(og.OpcUaError) as malformed:
        clone.restore({"channels": 3})
    assert malformed.value.code == "OPCUA_SNAPSHOT_INVALID"
    assert clone.channel_status("ch-1")["open"] is True
