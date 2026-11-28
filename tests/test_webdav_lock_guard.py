import copy
import threading

import pytest

import webdav_lock_guard as wg

NOW = 1000
LATER = 1100


def guard(**kwargs):
    return wg.WebdavLockGuard(**kwargs)


def locked(path="/docs/a.txt", owner="alice", **kwargs):
    g = guard()
    out = g.acquire_lock(path=path, owner=owner, **kwargs)
    assert out.status == 201
    return g, out.token


def test_acquire_exclusive_lock_creates_token_and_expiry():
    g = guard()
    out = g.acquire_lock(path="/docs/a.txt", owner="alice", depth="0",
                         timeout=300, now=NOW)
    assert isinstance(out, wg.LockResult)
    assert out.status == 201
    assert out.code == "WEBDAV_LOCK_CREATED"
    assert out.conflicts == ()
    assert out.token.startswith("opaquelocktoken:")
    assert len(out.token) == len("opaquelocktoken:") + 32

    rows = g.locks_for("/docs/a.txt")
    assert len(rows) == 1
    info = rows[0]
    assert info.token == out.token
    assert (info.path, info.owner, info.scope) == ("/docs/a.txt", "alice", "exclusive")
    assert info.depth == "0"
    assert info.timeout == 300
    assert (info.acquired_at, info.expires_at) == (NOW, NOW + 300)
    assert g.is_locked("/docs/a.txt", NOW) is True
    assert g.is_locked("/docs/a.txt", NOW + 300) is False
    assert g.stats()["granted"] == 1


def test_second_exclusive_lock_conflicts_with_423():
    g, token = locked()
    out = g.acquire_lock(path="/docs/a.txt", owner="bob", depth="0", now=LATER)
    assert out.status == 423
    assert out.code == "WEBDAV_LOCK_CONFLICT"
    assert out.token is None
    assert out.conflicts == ("/docs/a.txt",)
    assert [row.token for row in g.locks_for("/docs/a.txt")] == [token]
    assert g.stats()["conflicts"] == 1


def test_shared_locks_coexist_up_to_resource_cap():
    g = guard(max_locks_per_resource=2)
    first = g.acquire_lock(path="/shared", owner="alice", scope="shared", depth="0", now=NOW)
    second = g.acquire_lock(path="/shared", owner="bob", scope="shared", depth="0", now=NOW)
    assert (first.status, second.status) == (201, 201)
    assert first.token != second.token
    third = g.acquire_lock(path="/shared", owner="carol", scope="shared", depth="0", now=NOW)
    assert third.status == 423
    assert third.code == "WEBDAV_LOCK_CONFLICT"
    assert len(g.locks_for("/shared")) == 2
    elsewhere = g.acquire_lock(path="/other", owner="carol", scope="shared", depth="0", now=NOW)
    assert elsewhere.status == 201


def test_exclusive_request_conflicts_with_existing_shared():
    g = guard()
    g.acquire_lock(path="/mixed", owner="alice", scope="shared", depth="0", now=NOW)
    out = g.acquire_lock(path="/mixed", owner="bob", scope="exclusive", depth="0", now=NOW)
    assert out.status == 423
    assert out.conflicts == ("/mixed",)
    assert g.acquire_lock(path="/free", owner="bob", depth="0", now=NOW).status == 201


def test_owner_lock_cap_rejects_new_path():
    g = guard(max_locks_per_owner=2)
    assert g.acquire_lock(path="/a", owner="alice", depth="0", now=NOW).status == 201
    assert g.acquire_lock(path="/b", owner="alice", depth="0", now=NOW).status == 201
    with pytest.raises(wg.WebdavLockError) as exc:
        g.acquire_lock(path="/c", owner="alice", depth="0", now=NOW)
    assert exc.value.code == "WEBDAV_OWNER_LIMIT"
    assert g.owner_lock_count("alice") == 2
    assert g.acquire_lock(path="/c", owner="bob", depth="0", now=NOW).status == 201


def test_release_lock_is_token_scoped_and_idempotent():
    g, token = locked(path="/r")
    assert g.release_lock(path="/r", token="opaquelocktoken:" + "0" * 32) is False
    assert len(g.locks_for("/r")) == 1
    assert g.release_lock(path="/r", token=token) is True
    assert g.locks_for("/r") == []
    assert g.release_lock(path="/r", token=token) is False
    assert g.stats()["released"] == 1


def test_refresh_extends_expiry_and_keeps_token():
    g, token = locked(path="/rf", timeout=300)
    info = g.refresh_lock(path="/rf", token=token, timeout=900, now=NOW + 200)
    assert info.token == token
    assert info.timeout == 900
    assert info.acquired_at == NOW
    assert info.expires_at == NOW + 200 + 900
    assert g.is_locked("/rf", NOW + 1000) is True
    assert g.stats()["refreshed"] == 1


def test_refresh_with_foreign_token_or_expired_lock_fails():
    g, token = locked(path="/rx", timeout=300)
    with pytest.raises(wg.WebdavLockError) as exc:
        g.refresh_lock(path="/rx", token="opaquelocktoken:" + "f" * 32, now=NOW + 10)
    assert exc.value.code == "WEBDAV_TOKEN_MISMATCH"
    with pytest.raises(wg.WebdavLockError) as expired:
        g.refresh_lock(path="/rx", token=token, now=NOW + 400)
    assert expired.value.code == "WEBDAV_LOCK_EXPIRED"
    assert g.stats()["refreshed"] == 0


def test_effective_timeout_clamps_to_bounds():
    g = guard(default_timeout=600, min_timeout=60, max_timeout=3600)
    assert g.effective_timeout(None) == 600
    assert g.effective_timeout(30) == 60
    assert g.effective_timeout(900) == 900
    assert g.effective_timeout(99999) == 3600


def test_purge_expired_unlocks_and_allows_new_acquire():
    g = guard()
    g.acquire_lock(path="/p", owner="alice", depth="0", timeout=300, now=NOW)
    g.acquire_lock(path="/q", owner="bob", depth="0", timeout=3600, now=NOW)
    assert g.purge_expired(now=NOW + 400) == 1
    assert g.locks_for("/p") == []
    assert len(g.locks_for("/q")) == 1
    assert g.is_locked("/q", NOW + 400) is True
    assert g.stats()["purged"] == 1
    assert g.acquire_lock(path="/p", owner="bob", depth="0", now=NOW + 400).status == 201


def test_parse_if_header_returns_lock_tokens():
    g = guard()
    assert g.parse_if_header("(<opaquelocktoken:abc123>)") == ("opaquelocktoken:abc123",)
    assert g.parse_if_header("") == ()


def test_check_if_header_allows_matching_token_only():
    g, token = locked(path="/d", timeout=3600)
    allowed = g.check_if_header(path="/d", header="(<%s>)" % token, now=LATER)
    assert allowed.status == 200
    assert allowed.code == "WEBDAV_LOCK_MATCH"
    blocked = g.check_if_header(path="/d", header="", now=LATER)
    assert blocked.status == 423
    assert blocked.code == "WEBDAV_LOCK_CONFLICT"
    free = g.check_if_header(path="/untouched", header="", now=LATER)
    assert free.status == 200
    assert free.code == "WEBDAV_NO_LOCK"


def test_snapshot_is_detached_and_restore_roundtrips():
    g = guard()
    first = g.acquire_lock(path="/s/a", owner="alice", depth="0", timeout=300, now=NOW)
    second = g.acquire_lock(path="/s/b", owner="bob", scope="shared", depth="0",
                            timeout=900, now=NOW)
    state = g.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "locks", "counters"}

    state["locks"].clear()
    state["counters"]["granted"] = 999
    assert g.stats()["granted"] == 2
    assert len(g.locks_for("/s/a")) == 1

    clone = guard()
    clone.restore(pristine)
    restored = clone.locks_for("/s/a")[0]
    assert restored.token == first.token
    assert restored.depth == "0"
    assert restored.expires_at == NOW + 300
    assert clone.locks_for("/s/b")[0].token == second.token
    assert clone.is_locked("/s/b", NOW + 10) is True
    assert clone.stats()["granted"] == 2


def test_concurrent_acquire_same_path_has_single_winner():
    g = guard()
    results = []
    errors = []
    barrier = threading.Barrier(8)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            out = g.acquire_lock(path="/race", owner="o-%d" % index, depth="0", now=NOW)
            results.append(out.status)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert results.count(201) == 1
    assert results.count(423) == 7
    assert len(g.locks_for("/race")) == 1
    assert g.stats()["granted"] == 1
    assert g.stats()["conflicts"] == 7


def test_restore_rejects_malformed_state_without_touching_live_locks():
    g, token = locked(path="/keep")
    bad_states = [
        None,
        {},
        {"version": 3, "locks": [], "counters": {}},
        {"version": 1, "locks": "nope", "counters": {}},
        {"version": 1, "locks": [], "counters": "nope"},
        {"version": 1, "locks": ["not-a-dict"], "counters": {}},
    ]
    for bad in bad_states:
        with pytest.raises(wg.WebdavLockError) as exc:
            g.restore(bad)
        assert exc.value.code == "WEBDAV_SNAPSHOT_INVALID"
    assert [row.token for row in g.locks_for("/keep")] == [token]
    assert g.stats()["granted"] == 1
