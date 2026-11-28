import copy
import threading

import pytest

import concurrent_session_cap as capmod

T0 = 1_700_000_000


def new_cap(**kwargs):
    return capmod.ConcurrentSessionCap(**kwargs)


def test_first_admission_creates_active_session():
    cap = new_cap()
    result = cap.admit("alice", "t1", "normal", "dev-a", now=T0)
    assert result.admitted is True
    assert result.code == "ok"
    assert result.evicted == ()
    session = result.session
    assert session.account == "alice"
    assert session.tenant == "t1"
    assert session.role == "normal"
    assert session.device == "dev-a"
    assert session.created_at == T0
    assert session.last_seen == T0
    assert [row.session_id for row in cap.sessions_for("alice")] == [session.session_id]
    assert cap.session_state(session.session_id) == "active"


def test_second_normal_login_evicts_oldest_and_invalidates_it():
    cap = new_cap()
    first = cap.admit("alice", "t1", "normal", "dev-a", now=T0).session
    result = cap.admit("alice", "t1", "normal", "dev-b", now=T0 + 5)
    assert result.admitted is True
    assert result.evicted == (first.session_id,)
    assert [row.session_id for row in cap.sessions_for("alice")] == [result.session.session_id]
    assert cap.session_state(first.session_id) == "evicted"
    assert cap.touch(first.session_id, now=T0 + 6) is False


def test_vip_cap_allows_five_and_evicts_the_sixth():
    cap = new_cap()
    sessions = [cap.admit("vip-user", "t1", "vip", "dev-%d" % index, now=T0 + index).session
                for index in range(5)]
    assert len(cap.sessions_for("vip-user")) == 5
    result = cap.admit("vip-user", "t1", "vip", "dev-5", now=T0 + 10)
    assert result.admitted is True
    assert result.evicted == (sessions[0].session_id,)
    assert len(cap.sessions_for("vip-user")) == 5
    assert cap.stats()["evicted"] == 1


def test_touch_moves_session_to_the_back_of_the_eviction_order():
    cap = new_cap()
    cap.set_tenant_role_cap("t1", "vip", 2)
    first = cap.admit("user", "t1", "vip", "dev-1", now=T0).session
    second = cap.admit("user", "t1", "vip", "dev-2", now=T0 + 1).session
    assert cap.touch(first.session_id, now=T0 + 2) is True
    result = cap.admit("user", "t1", "vip", "dev-3", now=T0 + 3)
    assert result.evicted == (second.session_id,)
    assert [row.session_id for row in cap.sessions_for("user")] == [
        first.session_id,
        result.session.session_id,
    ]


def test_release_frees_a_slot_without_evicting_anyone():
    cap = new_cap()
    first = cap.admit("alice", "t1", "normal", "dev-a", now=T0).session
    assert cap.release(first.session_id) is True
    assert cap.release(first.session_id) is False
    assert cap.session_state(first.session_id) == "released"
    result = cap.admit("alice", "t1", "normal", "dev-b", now=T0 + 1)
    assert result.admitted is True
    assert result.evicted == ()
    assert cap.stats()["released"] == 1


def test_eviction_log_records_reason_and_moment():
    cap = new_cap()
    first = cap.admit("alice", "t1", "normal", "dev-a", now=T0).session
    cap.admit("alice", "t1", "normal", "dev-b", now=T0 + 5)
    assert cap.eviction_log("alice") == [
        {"session_id": first.session_id, "account": "alice", "reason": "capacity", "at": T0 + 5}
    ]
    assert cap.eviction_log() == cap.eviction_log("alice")
    assert cap.eviction_log("bob") == []


def test_unknown_role_is_refused():
    cap = new_cap()
    with pytest.raises(capmod.SessionError) as exc:
        cap.admit("alice", "t1", "guest", "dev-a", now=T0)
    assert exc.value.code == "unknown_role"
    assert cap.sessions_for("alice") == []


def test_blank_fields_are_refused():
    cap = new_cap()
    calls = [
        ("", "t1", "normal", "dev-a"),
        ("   ", "t1", "normal", "dev-a"),
        ("alice", "", "normal", "dev-a"),
        ("alice", "t1", "normal", "  "),
    ]
    for account, tenant, role, device in calls:
        with pytest.raises(capmod.SessionError) as exc:
            cap.admit(account, tenant, role, device, now=T0)
        assert exc.value.code == "invalid_request"
    assert cap.stats()["admitted"] == 0


def test_sessions_for_is_ordered_and_account_scoped():
    cap = new_cap()
    cap.set_tenant_role_cap("t2", "vip", 3)
    cap.admit("user", "t1", "normal", "dev-1", now=T0)
    cap.admit("user", "t2", "vip", "dev-2", now=T0 + 1)
    cap.admit("user", "t2", "vip", "dev-3", now=T0 + 2)
    rows = cap.sessions_for("user")
    assert [row.tenant for row in rows] == ["t1", "t2", "t2"]
    assert [row.last_seen for row in rows] == [T0, T0 + 1, T0 + 2]
    assert cap.sessions_for("nobody") == []


def test_stats_count_the_whole_lifecycle():
    cap = new_cap()
    cap.admit("alice", "t1", "normal", "dev-a", now=T0)
    second = cap.admit("alice", "t1", "normal", "dev-b", now=T0 + 1).session
    cap.release(second.session_id)
    assert cap.stats() == {
        "admitted": 2,
        "evicted": 1,
        "released": 1,
        "rejected": 0,
        "active": 0,
    }


def test_snapshot_is_detached_and_restore_roundtrips():
    cap = new_cap()
    cap.set_tenant_role_cap("t1", "vip", 2)
    session = cap.admit("user", "t1", "vip", "dev-1", now=T0).session
    state = cap.snapshot()
    assert set(state) == {"version", "sessions", "closed", "caps", "tenant_caps", "stats"}
    pristine = copy.deepcopy(state)
    state["sessions"].clear()
    state["stats"]["admitted"] = 99
    assert cap.stats()["admitted"] == 1
    clone = new_cap()
    clone.restore(pristine)
    assert clone.session_state(session.session_id) == "active"
    assert [row.session_id for row in clone.sessions_for("user")] == [session.session_id]
    follow_up = clone.admit("user", "t1", "vip", "dev-2", now=T0 + 5)
    assert follow_up.admitted is True
    assert follow_up.evicted == ()
    overflow = clone.admit("user", "t1", "vip", "dev-3", now=T0 + 6)
    assert overflow.admitted is True
    assert overflow.evicted == (session.session_id,)
    assert clone.stats()["admitted"] == 3


def test_restore_rejects_malformed_state_without_touching_live_data():
    cap = new_cap()
    cap.admit("alice", "t1", "normal", "dev-a", now=T0)
    bad_states = [
        None,
        [],
        {},
        {"version": 1, "sessions": [], "closed": [], "caps": {}, "tenant_caps": {}, "stats": {}},
        {"version": 1, "sessions": "nope", "closed": {}, "caps": {}, "tenant_caps": {}, "stats": {}},
        {"version": 1, "sessions": [], "closed": {}, "caps": {}, "tenant_caps": {},
         "stats": {"admitted": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(capmod.SessionError) as exc:
            cap.restore(bad)
        assert exc.value.code == "snapshot_invalid"
    assert len(cap.sessions_for("alice")) == 1
    assert cap.stats()["admitted"] == 1


def test_concurrent_admissions_across_accounts_keep_each_cap():
    cap = new_cap()
    results = {}
    errors = []
    barrier = threading.Barrier(12)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            results[index] = cap.admit("acct-%d" % index, "t1", "normal", "dev-%d" % index,
                                       now=T0 + index)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(results) == 12
    for index, result in results.items():
        assert result.admitted is True
        assert result.evicted == ()
        assert len(cap.sessions_for("acct-%d" % index)) == 1
    assert cap.stats()["active"] == 12


def test_tenant_cap_overrides_the_role_default():
    cap = new_cap()
    cap.set_tenant_role_cap("t2", "normal", 3)
    assert cap.role_cap("normal") == 1
    first = cap.admit("user", "t2", "normal", "dev-1", now=T0).session
    cap.admit("user", "t2", "normal", "dev-2", now=T0 + 1)
    third = cap.admit("user", "t2", "normal", "dev-3", now=T0 + 2)
    assert third.evicted == ()
    fourth = cap.admit("user", "t2", "normal", "dev-4", now=T0 + 3)
    assert fourth.admitted is True
    assert fourth.evicted == (first.session_id,)
    assert len(cap.sessions_for("user")) == 3


def test_default_role_caps_are_reported():
    cap = new_cap()
    assert cap.role_cap("normal") == 1
    assert cap.role_cap("vip") == 5
    assert cap.role_cap("admin") == 3
    with pytest.raises(capmod.SessionError) as exc:
        cap.role_cap("service")
    assert exc.value.code == "unknown_role"
