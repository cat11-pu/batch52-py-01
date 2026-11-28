import copy
import hashlib

import pytest

import iscsi_chap_guard as icg

TARGET = "iqn.2026-11.example:storage"
HOST1 = "iqn.2026-11.example:host-01"
HOST2 = "iqn.2026-11.example:host-02"
SECRET1 = "initiator-one-secret"
SECRET2 = "initiator-two-secret"
TARGET_SECRET = "target-side-secret"
NOW = 1_800_000_000


def guard(**overrides):
    params = dict(
        target_name=TARGET,
        target_secret=TARGET_SECRET,
        initiator_acls={HOST1: SECRET1, HOST2: SECRET2},
    )
    params.update(overrides)
    return icg.IscsiChapGuard(**params)


def login(g, cid="c1", name=HOST1, now=NOW, **kwargs):
    return g.begin_login(cid=cid, initiator_name=name, now=now, **kwargs)


def challenge_response(secret, challenge):
    return hashlib.md5(
        b"\x01" + secret.encode("utf-8") + challenge.encode("utf-8")
    ).hexdigest()


def test_begin_login_returns_security_negotiation():
    g = guard()
    out = login(g)
    assert out["cid"] == "c1"
    assert out["stage"] == "SecurityNegotiation"
    assert out["auth_method"] == "CHAP"
    assert g.stage("c1") == "SecurityNegotiation"
    assert g.session_state("c1") == "negotiating"
    assert g.active_sessions() == 1


def test_chap_challenge_is_lowercase_hex():
    g = guard()
    login(g)
    challenge = g.chap_challenge(cid="c1", now=NOW)
    assert isinstance(challenge, str)
    assert len(challenge) == 32
    assert challenge == challenge.lower()
    assert all(char in "0123456789abcdef" for char in challenge)


def test_chap_verify_accepts_matching_response():
    g = guard()
    login(g)
    challenge = g.chap_challenge(cid="c1", now=NOW)
    response = challenge_response(SECRET1, challenge)
    assert g.chap_verify(cid="c1", response=response, now=NOW) is True
    assert g.session_state("c1") == "authenticated"
    assert g.failures(HOST1) == 0
    assert g.stats() == {"logins": 1, "authenticated": 1,
                         "failed_challenges": 0, "closed": 0}


def test_chap_verify_rejects_wrong_secret():
    g = guard()
    login(g)
    challenge = g.chap_challenge(cid="c1", now=NOW)
    response = challenge_response("not-the-secret", challenge)
    assert g.chap_verify(cid="c1", response=response, now=NOW) is False
    assert g.session_state("c1") == "negotiating"
    assert g.failures(HOST1) == 1
    assert g.stats()["failed_challenges"] == 1


def test_three_failures_ban_initiator():
    g = guard(max_failures=3)
    login(g)
    for _ in range(3):
        challenge = g.chap_challenge(cid="c1", now=NOW)
        assert g.chap_verify(cid="c1", response="0" * 32, now=NOW) is False
    assert g.failures(HOST1) == 3
    assert g.is_banned(initiator_name=HOST1, now=NOW) is True
    with pytest.raises(icg.IscsiLoginError) as exc:
        login(g, cid="c2")
    assert exc.value.code == "ISCSI_BANNED"


def test_ban_expires_after_window():
    g = guard(max_failures=2, ban_seconds=300)
    login(g)
    for _ in range(2):
        g.chap_challenge(cid="c1", now=NOW)
        g.chap_verify(cid="c1", response="f" * 32, now=NOW)
    assert g.is_banned(initiator_name=HOST1, now=NOW + 299) is True
    assert g.is_banned(initiator_name=HOST1, now=NOW + 300) is False
    assert g.failures(HOST1) == 0
    out = login(g, cid="c9", now=NOW + 300)
    assert out["auth_method"] == "CHAP"


def test_advance_requires_authentication():
    g = guard()
    login(g)
    with pytest.raises(icg.IscsiLoginError) as exc:
        g.advance(cid="c1")
    assert exc.value.code == "ISCSI_STAGE_INVALID"
    assert g.stage("c1") == "SecurityNegotiation"


def test_advance_reaches_full_feature_phase():
    g = guard()
    login(g)
    challenge = g.chap_challenge(cid="c1", now=NOW)
    assert g.chap_verify(cid="c1",
                         response=challenge_response(SECRET1, challenge),
                         now=NOW) is True
    assert g.advance(cid="c1") == "LoginOperationalNegotiation"
    assert g.advance(cid="c1") == "FullFeaturePhase"
    assert g.session_state("c1") == "full"
    with pytest.raises(icg.IscsiLoginError) as exc:
        g.advance(cid="c1")
    assert exc.value.code == "ISCSI_STAGE_INVALID"


def test_session_cap_per_initiator():
    g = guard(max_sessions=2)
    login(g, cid="c1")
    login(g, cid="c2")
    with pytest.raises(icg.IscsiLoginError) as exc:
        login(g, cid="c3")
    assert exc.value.code == "ISCSI_SESSION_LIMIT"
    assert g.active_sessions(HOST1) == 2
    login(g, cid="c4", name=HOST2)
    assert g.active_sessions(HOST2) == 1
    assert g.active_sessions() == 3


def test_close_session_frees_slot():
    g = guard(max_sessions=1)
    login(g, cid="c1")
    with pytest.raises(icg.IscsiLoginError) as exc:
        login(g, cid="c2")
    assert exc.value.code == "ISCSI_SESSION_LIMIT"
    assert g.close_session(cid="c1", now=NOW) is True
    assert g.session_state("c1") == "closed"
    assert g.close_session(cid="c1", now=NOW) is False
    login(g, cid="c2")
    assert g.active_sessions(HOST1) == 1
    assert g.stats()["closed"] == 1


def test_unknown_connection_errors():
    g = guard()
    with pytest.raises(icg.IscsiLoginError) as exc:
        g.chap_challenge(cid="nope", now=NOW)
    assert exc.value.code == "ISCSI_UNKNOWN"
    with pytest.raises(icg.IscsiLoginError) as exc:
        g.advance(cid="nope")
    assert exc.value.code == "ISCSI_UNKNOWN"


def test_failures_are_per_initiator_and_reset_on_success():
    g = guard(max_failures=5)
    login(g, cid="c1")
    login(g, cid="c2", name=HOST2)
    g.chap_challenge(cid="c1", now=NOW)
    assert g.chap_verify(cid="c1", response="a" * 32, now=NOW) is False
    assert g.failures(HOST1) == 1
    assert g.failures(HOST2) == 0
    challenge = g.chap_challenge(cid="c1", now=NOW)
    assert g.chap_verify(cid="c1",
                         response=challenge_response(SECRET1, challenge),
                         now=NOW) is True
    assert g.failures(HOST1) == 0


def test_initiator_name_normalized_for_acl():
    g = guard()
    out = login(g, cid="c1", name="  IQN.2026-11.Example:Host-01  ")
    assert out["auth_method"] == "CHAP"
    assert g.active_sessions("IQN.2026-11.EXAMPLE:HOST-01") == 1
    assert g.active_sessions(HOST1) == 1


def test_snapshot_roundtrip_detached():
    g = guard()
    login(g)
    g.chap_challenge(cid="c1", now=NOW)
    g.chap_verify(cid="c1", response="b" * 32, now=NOW)
    assert g.failures(HOST1) == 1
    snap = g.snapshot()
    assert set(snap) == {"version", "sessions", "failures", "bans", "stats"}
    pristine = copy.deepcopy(snap)
    snap["failures"].clear()
    snap["stats"]["logins"] = 999
    assert g.failures(HOST1) == 1
    assert g.stats()["logins"] == 1

    clone = guard()
    clone.restore(pristine)
    assert clone.failures(HOST1) == 1
    assert clone.stage("c1") == "SecurityNegotiation"
    assert clone.session_state("c1") == "negotiating"
    assert clone.active_sessions(HOST1) == 1


def test_restore_rejects_malformed_snapshot():
    g = guard()
    login(g)
    bad_states = [
        None,
        {},
        {"version": 1, "sessions": [], "failures": {}, "bans": {}, "stats": {}},
        {"version": 2, "sessions": {}, "failures": {}, "bans": {},
         "stats": {"logins": 0, "authenticated": 0,
                   "failed_challenges": 0, "closed": 0}},
        {"version": 1, "sessions": {}, "failures": {}, "bans": {}},
    ]
    for bad in bad_states:
        with pytest.raises(icg.IscsiLoginError) as exc:
            g.restore(bad)
        assert exc.value.code == "ISCSI_SNAPSHOT_INVALID"
    assert g.active_sessions() == 1
    assert g.stage("c1") == "SecurityNegotiation"
