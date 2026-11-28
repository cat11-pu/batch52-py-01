import copy
import hashlib
import threading

import digest_auth_nonce_guard as digestmod

T0 = 1_700_000_000
USER = "alice"
PASSWORD = "s3cret"


def guard(**kwargs):
    kwargs.setdefault("realm", "gsb")
    kwargs.setdefault("nonce_ttl", 300)
    instance = digestmod.DigestNonceGuard(**kwargs)
    instance.set_password(USER, PASSWORD)
    return instance


def h(name, text):
    return hashlib.new(name, text.encode("utf-8")).hexdigest()


def authorization(challenge, *, user=USER, password=PASSWORD, method="GET", uri="/admin",
                  nc="00000001", cnonce="cnonce-1", qop="auth", algorithm=None,
                  include_response=True, nonce=None):
    algorithm = challenge.algorithm if algorithm is None else algorithm
    if algorithm == "MD5-sess":
        digest_name = "md5"
        inner = h("md5", "%s:%s:%s" % (user, challenge.realm, password))
        ha1 = h("md5", "%s:%s:%s" % (inner, challenge.nonce, cnonce))
    else:
        digest_name = "sha256"
        ha1 = h("sha256", "%s:%s:%s" % (user, challenge.realm, password))
    if qop == "auth-int":
        ha2 = h(digest_name, "%s:%s:%s" % (method, uri, h(digest_name, "")))
    else:
        ha2 = h(digest_name, "%s:%s" % (method, uri))
    if qop:
        response = h(digest_name, "%s:%s:%s:%s:%s:%s" % (ha1, challenge.nonce, nc, cnonce, qop, ha2))
    else:
        response = h(digest_name, "%s:%s:%s" % (ha1, challenge.nonce, ha2))
    fields = [
        'username="%s"' % user,
        'realm="%s"' % challenge.realm,
        'nonce="%s"' % (challenge.nonce if nonce is None else nonce),
        'uri="%s"' % uri,
    ]
    if include_response:
        fields.append('response="%s"' % response)
    fields.extend(["algorithm=%s" % algorithm, 'opaque="%s"' % challenge.opaque])
    if qop:
        fields.extend(['qop=%s' % qop, 'cnonce="%s"' % cnonce, "nc=%s" % nc])
    return "Digest " + ", ".join(fields)


def test_issue_challenge_reports_realm_nonce_and_supported_qop():
    g = guard()
    challenge = g.issue_challenge(now=T0)
    assert challenge.realm == "gsb"
    assert isinstance(challenge.nonce, str) and challenge.nonce
    assert isinstance(challenge.opaque, str) and challenge.opaque
    assert challenge.qop == "auth,auth-int"
    assert challenge.algorithm == "MD5-sess"
    assert challenge.stale is False
    assert g.live_nonces() == 1


def test_each_challenge_gets_a_distinct_nonce_and_opaque():
    g = guard()
    first = g.issue_challenge(now=T0)
    second = g.issue_challenge(now=T0)
    assert first.nonce != second.nonce
    assert first.opaque != second.opaque
    assert g.live_nonces() == 2


def test_valid_md5_sess_authorization_is_accepted():
    g = guard()
    challenge = g.issue_challenge(now=T0)
    result = g.check_authorization(authorization(challenge), method="GET", uri="/admin", now=T0 + 5)
    assert result.status == "ok"
    assert result.code == "ok"
    assert result.username == USER
    assert result.algorithm == "MD5-sess"
    assert result.qop == "auth"
    assert result.stale is False
    assert g.stats()["accepted"] == 1
    assert g.stats()["rejected"] == 0
    assert g.nonce_state(challenge.nonce) == "live"


def test_wrong_password_is_rejected():
    g = guard()
    challenge = g.issue_challenge(now=T0)
    header = authorization(challenge, password="wrong-password")
    result = g.check_authorization(header, uri="/admin", now=T0 + 1)
    assert result.status == "rejected"
    assert result.code == "bad_credentials"
    assert result.stale is False
    assert g.stats()["rejected"] == 1


def test_sha256_algorithm_is_accepted():
    g = guard()
    challenge = g.issue_challenge(now=T0)
    header = authorization(challenge, algorithm="SHA-256")
    result = g.check_authorization(header, uri="/admin", now=T0 + 1)
    assert result.status == "ok"
    assert result.code == "ok"
    assert result.algorithm == "SHA-256"
    assert result.username == USER


def test_unsupported_algorithm_is_rejected():
    g = guard()
    challenge = g.issue_challenge(now=T0)
    header = authorization(challenge, algorithm="SHA-1")
    result = g.check_authorization(header, uri="/admin", now=T0 + 1)
    assert result.status == "rejected"
    assert result.code == "algorithm_unsupported"


def test_malformed_header_is_rejected():
    g = guard()
    g.issue_challenge(now=T0)
    result = g.check_authorization("Basic dXNlcjpwYXNz", uri="/admin", now=T0 + 1)
    assert result.status == "rejected"
    assert result.code == "malformed"


def test_missing_response_parameter_is_rejected():
    g = guard()
    challenge = g.issue_challenge(now=T0)
    header = authorization(challenge, include_response=False)
    result = g.check_authorization(header, uri="/admin", now=T0 + 1)
    assert result.status == "rejected"
    assert result.code == "missing_field"


def test_forged_nonce_is_rejected():
    g = guard()
    challenge = g.issue_challenge(now=T0)
    header = authorization(challenge, nonce="deadbeefdeadbeefdeadbeef")
    result = g.check_authorization(header, uri="/admin", now=T0 + 1)
    assert result.status == "rejected"
    assert result.code == "nonce_invalid"


def test_nc_that_is_not_eight_hex_digits_is_rejected():
    g = guard()
    challenge = g.issue_challenge(now=T0)
    header = authorization(challenge, nc="1")
    result = g.check_authorization(header, uri="/admin", now=T0 + 1)
    assert result.status == "rejected"
    assert result.code == "nc_invalid"


def test_uri_mismatch_is_rejected():
    g = guard()
    challenge = g.issue_challenge(now=T0)
    header = authorization(challenge, uri="/other")
    result = g.check_authorization(header, uri="/admin", now=T0 + 1)
    assert result.status == "rejected"
    assert result.code == "uri_mismatch"


def test_unsupported_qop_is_rejected():
    g = guard()
    challenge = g.issue_challenge(now=T0)
    header = authorization(challenge, qop="bogus")
    result = g.check_authorization(header, uri="/admin", now=T0 + 1)
    assert result.status == "rejected"
    assert result.code == "qop_unsupported"


def test_nonce_capacity_evicts_the_oldest_entries():
    g = guard(nonce_capacity=3)
    for offset in range(5):
        g.issue_challenge(now=T0 + offset)
    assert g.live_nonces() == 3
    assert g.stats()["evicted"] == 2


def test_snapshot_is_detached_and_restore_roundtrips():
    g = guard()
    challenge = g.issue_challenge(now=T0)
    header = authorization(challenge)
    state = g.snapshot()
    assert set(state) == {"version", "secret", "nonces", "stats"}
    pristine = copy.deepcopy(state)
    state["nonces"].clear()
    state["stats"]["accepted"] = 99
    assert g.stats()["accepted"] == 0
    clone = guard()
    clone.restore(pristine)
    assert clone.nonce_state(challenge.nonce) == "live"
    result = clone.check_authorization(header, uri="/admin", now=T0 + 5)
    assert result.status == "ok"
    assert result.username == USER


def test_concurrent_authorizations_with_distinct_nonces():
    g = guard()
    challenges = [g.issue_challenge(now=T0 + index) for index in range(10)]
    results = {}
    errors = []
    barrier = threading.Barrier(10)

    def worker(index):
        challenge = challenges[index]
        header = authorization(challenge, nc="%08x" % (index + 1), cnonce="cnonce-%d" % index)
        try:
            barrier.wait(timeout=5)
            results[index] = g.check_authorization(header, uri="/admin", now=T0 + 30)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(results) == 10
    assert all(result.status == "ok" for result in results.values())
    assert g.stats()["accepted"] == 10
