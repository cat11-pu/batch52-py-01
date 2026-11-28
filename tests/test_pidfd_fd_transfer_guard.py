import copy
import threading

import pytest

import pidfd_fd_transfer_guard as tg

TENANT = "acme"


def guard(**kwargs):
    return tg.PidfdTransferGuard(**kwargs)


def prepared(pid=1001, uid=1000, start_time=7, **kwargs):
    instance = guard(**kwargs)
    instance.register_process(pid, uid=uid, start_time=start_time)
    return instance


def empty_stats(**overrides):
    counters = {"processes": 0, "transfers": 0, "refused": 0, "revokes": 0,
                "reuses": 0, "handles": 0, "restores": 0}
    counters.update(overrides)
    return counters


def test_register_process_defaults_and_lookup():
    g = guard()
    record = g.register_process(1001, uid=1000, start_time=7)
    assert record == tg.ProcessRecord(pid=1001, uid=1000, ns="init",
                                      state="RUNNING", start_time=7)
    assert g.process(1001) == record
    assert g.stats() == empty_stats(processes=1)

    with pytest.raises(tg.PidfdTransferError) as unknown:
        g.process(4242)
    assert unknown.value.code == "PIDFD_TARGET_UNKNOWN"


def test_register_process_rejects_invalid_records():
    g = guard()
    bad_calls = (
        dict(pid=0, uid=1000),
        dict(pid=-5, uid=1000),
        dict(pid="1001", uid=1000),
        dict(pid=1001, uid=-1),
        dict(pid=1001, uid="1000"),
        dict(pid=1001, uid=1000, ns=""),
        dict(pid=1001, uid=1000, ns="user/1000"),
        dict(pid=1001, uid=1000, state="SLEEPING"),
        dict(pid=1001, uid=1000, start_time=-1),
    )
    for call in bad_calls:
        pid = call.pop("pid")
        with pytest.raises(tg.PidfdTransferError) as refused:
            g.register_process(pid, **call)
        assert refused.value.code == "PIDFD_PROCESS_INVALID"
    assert g.stats() == empty_stats()


def test_register_process_duplicate_same_start_time_refused():
    g = prepared()
    with pytest.raises(tg.PidfdTransferError) as duplicate:
        g.register_process(1001, uid=1000, start_time=7)
    assert duplicate.value.code == "PIDFD_PROCESS_EXISTS"
    assert g.stats()["processes"] == 1
    assert g.stats()["reuses"] == 0


def test_describe_fd_stores_and_replaces_descriptor():
    g = prepared()
    info = g.describe_fd(1001, 7, fd_type="socket", mode="rw")
    assert info == tg.DescriptorInfo(pid=1001, fd=7, fd_type="socket", mode="rw")
    assert g.descriptor(1001, 7) == info
    assert g.describe_fd(1001, 7) == info

    replaced = g.describe_fd(1001, 7, fd_type="pipe", mode="r")
    assert replaced.fd_type == "pipe"
    assert g.descriptor(1001, 7) == replaced

    with pytest.raises(tg.PidfdTransferError) as unknown:
        g.descriptor(1001, 99)
    assert unknown.value.code == "PIDFD_FD_UNKNOWN"


def test_describe_fd_validates_arguments():
    g = prepared()
    with pytest.raises(tg.PidfdTransferError) as unknown:
        g.describe_fd(4242, 7, fd_type="socket")
    assert unknown.value.code == "PIDFD_TARGET_UNKNOWN"

    bad_calls = (
        (-1, dict(fd_type="socket")),
        ("7", dict(fd_type="socket")),
        (7, dict(fd_type="")),
        (7, dict(fd_type="socket", mode="x")),
    )
    for fd, kwargs in bad_calls:
        with pytest.raises(tg.PidfdTransferError) as refused:
            g.describe_fd(1001, fd, **kwargs)
        assert refused.value.code == "PIDFD_DESCRIPTOR_INVALID"


def test_check_target_allows_matching_running_process_and_root():
    g = prepared()
    verdict = g.check_target(TENANT, 1001, caller_uid=1000)
    assert verdict == tg.TargetVerdict(allowed=True, code=None, detail=None)
    assert g.check_target(TENANT, 1001, caller_uid=0).allowed is True
    assert g.stats()["refused"] == 0


def test_check_target_rejects_unknown_exited_and_uid_mismatch():
    g = prepared()
    g.register_process(1002, uid=1000, state="EXITED", start_time=3)
    g.register_process(1003, uid=2000, start_time=4)

    missing = g.check_target(TENANT, 4242, caller_uid=1000)
    assert (missing.allowed, missing.code, missing.detail) == (
        False, "PIDFD_TARGET_UNKNOWN", None)

    exited = g.check_target(TENANT, 1002, caller_uid=1000)
    assert (exited.allowed, exited.code, exited.detail) == (
        False, "PIDFD_TARGET_EXITED", "EXITED")

    mismatch = g.check_target(TENANT, 1003, caller_uid=1000)
    assert (mismatch.allowed, mismatch.code) == (False, "PIDFD_UID_MISMATCH")
    assert g.stats()["refused"] == 0


def test_mark_state_and_reap_process():
    g = prepared()
    marked = g.mark_state(1001, "EXITED")
    assert marked.state == "EXITED"
    assert g.process(1001).state == "EXITED"

    with pytest.raises(tg.PidfdTransferError) as bad_state:
        g.mark_state(1001, "SLEEPING")
    assert bad_state.value.code == "PIDFD_PROCESS_INVALID"

    with pytest.raises(tg.PidfdTransferError) as unknown:
        g.mark_state(9999, "EXITED")
    assert unknown.value.code == "PIDFD_TARGET_UNKNOWN"

    reaped = g.reap_process(1001)
    assert (reaped.pid, reaped.state) == (1001, "EXITED")
    assert g.stats()["processes"] == 0
    with pytest.raises(tg.PidfdTransferError) as gone:
        g.reap_process(1001)
    assert gone.value.code == "PIDFD_TARGET_UNKNOWN"


def test_transfer_returns_handle_and_rejects_unknown_descriptor():
    g = prepared()
    g.describe_fd(1001, 7, fd_type="socket")

    result = g.transfer(TENANT, 1001, 7, caller_uid=1000)
    assert (result.tenant, result.pid, result.fd, result.fd_type,
            result.handle_id, result.quota_left) == (TENANT, 1001, 7, "socket",
                                                     "h-0001", 15)
    assert g.quota(TENANT) == 16
    assert g.quota_used(TENANT) == 1
    assert g.handle_valid("h-0001") is True
    assert [record.handle_id for record in g.handles(TENANT)] == ["h-0001"]

    with pytest.raises(tg.PidfdTransferError) as unknown_fd:
        g.transfer(TENANT, 1001, 9, caller_uid=1000)
    assert unknown_fd.value.code == "PIDFD_FD_UNKNOWN"
    assert g.stats() == empty_stats(processes=1, transfers=1, refused=1, handles=1)


def test_quota_exhaustion_refuses_further_transfers():
    g = prepared(default_quota=2)
    for fd in (3, 4, 5):
        g.describe_fd(1001, fd, fd_type="socket")

    assert g.transfer(TENANT, 1001, 3, caller_uid=1000).quota_left == 1
    assert g.transfer(TENANT, 1001, 4, caller_uid=1000).quota_left == 0
    with pytest.raises(tg.PidfdTransferError) as exhausted:
        g.transfer(TENANT, 1001, 5, caller_uid=1000)
    assert exhausted.value.code == "PIDFD_QUOTA_EXHAUSTED"
    assert g.quota_used(TENANT) == 2

    assert g.set_quota(TENANT, 3) == 3
    assert g.transfer(TENANT, 1001, 5, caller_uid=1000).quota_left == 0

    assert g.set_quota(TENANT, 0) == 0
    with pytest.raises(tg.PidfdTransferError) as zero:
        g.transfer(TENANT, 1001, 3, caller_uid=1000)
    assert zero.value.code == "PIDFD_QUOTA_EXHAUSTED"

    for bad in (-1, "3"):
        with pytest.raises(tg.PidfdTransferError) as invalid:
            g.set_quota(TENANT, bad)
        assert invalid.value.code == "PIDFD_QUOTA_INVALID"


def test_revoke_handle_releases_quota_idempotently():
    g = prepared()
    g.describe_fd(1001, 7, fd_type="socket")
    result = g.transfer(TENANT, 1001, 7, caller_uid=1000)
    assert g.quota_used(TENANT) == 1

    revoked = g.revoke_handle(result.handle_id)
    assert (revoked.handle_id, revoked.valid) == ("h-0001", False)
    assert g.handle_valid("h-0001") is False
    assert g.quota_used(TENANT) == 0

    again = g.revoke_handle("h-0001")
    assert again.valid is False
    assert g.quota_used(TENANT) == 0
    assert g.stats()["revokes"] == 1
    assert [record.valid for record in g.handles(TENANT)] == [False]

    with pytest.raises(tg.PidfdTransferError) as unknown:
        g.revoke_handle("h-9999")
    assert unknown.value.code == "PIDFD_HANDLE_UNKNOWN"
    with pytest.raises(tg.PidfdTransferError) as bad_handle:
        g.handle_valid("h-9999")
    assert bad_handle.value.code == "PIDFD_HANDLE_UNKNOWN"


def test_pid_reuse_invalidates_old_handles():
    g = prepared(start_time=100)
    g.describe_fd(1001, 7, fd_type="socket")
    result = g.transfer(TENANT, 1001, 7, caller_uid=1000)
    assert g.quota_used(TENANT) == 1

    reused = g.register_process(1001, uid=1000, start_time=200)
    assert reused.start_time == 200
    assert g.process(1001).start_time == 200
    assert g.handle_valid(result.handle_id) is False
    assert g.quota_used(TENANT) == 0
    assert g.stats()["reuses"] == 1

    with pytest.raises(tg.PidfdTransferError) as stale_fd:
        g.transfer(TENANT, 1001, 7, caller_uid=1000)
    assert stale_fd.value.code == "PIDFD_FD_UNKNOWN"

    g.describe_fd(1001, 9, fd_type="socket")
    fresh = g.transfer(TENANT, 1001, 9, caller_uid=1000)
    assert fresh.handle_id == "h-0002"
    assert (fresh.handle_id, fresh.quota_left) == ("h-0002", 15)


def test_snapshot_is_detached_and_restore_roundtrips():
    g = guard(default_quota=5)
    g.register_process(1001, uid=1000, start_time=11)
    g.register_process(1002, uid=1000, state="EXITED", start_time=12)
    g.describe_fd(1001, 7, fd_type="socket")
    g.transfer(TENANT, 1001, 7, caller_uid=1000)

    state = g.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "processes", "descriptors", "handles",
                             "quotas", "stats"}
    state["processes"].clear()
    state["handles"].clear()
    state["stats"]["transfers"] = 99
    assert g.stats()["processes"] == 2
    assert g.stats()["transfers"] == 1
    assert g.handle_valid("h-0001") is True

    clone = guard()
    clone.restore(pristine)
    assert clone.process(1001) == g.process(1001)
    assert clone.process(1002) == g.process(1002)
    assert clone.descriptor(1001, 7) == g.descriptor(1001, 7)
    assert clone.handle_valid("h-0001") is True
    assert clone.quota_used(TENANT) == 1
    assert clone.stats() == empty_stats(processes=2, transfers=1, handles=1, restores=1)
    assert clone.transfer(TENANT, 1001, 7, caller_uid=1000).handle_id == "h-0002"


def test_restore_rejects_malformed_state():
    g = prepared()
    g.describe_fd(1001, 7, fd_type="socket")
    g.transfer(TENANT, 1001, 7, caller_uid=1000)
    good = g.snapshot()
    good_stats = good["stats"]

    bad_states = [
        None,
        {},
        {"version": 2, "processes": {}, "descriptors": [], "handles": [],
         "quotas": {}, "stats": good_stats},
        {"version": 1, "processes": [], "descriptors": [], "handles": [],
         "quotas": {}, "stats": good_stats},
        {"version": 1, "processes": {"1001": {"pid": 1001, "uid": 1000, "ns": "init",
                                              "state": "SLEEPING", "start_time": 7}},
         "descriptors": [], "handles": [], "quotas": {}, "stats": good_stats},
        {"version": 1, "processes": {"1001": {"pid": 1001, "uid": -1, "ns": "init",
                                              "state": "RUNNING", "start_time": 7}},
         "descriptors": [], "handles": [], "quotas": {}, "stats": good_stats},
        {"version": 1, "processes": good["processes"],
         "descriptors": [{"pid": 4242, "fd": 7, "fd_type": "socket", "mode": "r"}],
         "handles": [], "quotas": {}, "stats": good_stats},
        {"version": 1, "processes": good["processes"],
         "descriptors": [{"pid": 1001, "fd": -1, "fd_type": "socket", "mode": "r"}],
         "handles": [], "quotas": {}, "stats": good_stats},
        {"version": 1, "processes": good["processes"], "descriptors": good["descriptors"],
         "handles": good["handles"], "quotas": {TENANT: -1}, "stats": good_stats},
        {"version": 1, "processes": good["processes"], "descriptors": good["descriptors"],
         "handles": good["handles"], "quotas": good["quotas"],
         "stats": {"transfers": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(tg.PidfdTransferError) as refused:
            g.restore(bad)
        assert refused.value.code == "PIDFD_SNAPSHOT_INVALID"

    assert g.stats() == empty_stats(processes=1, transfers=1, handles=1)
    assert g.handle_valid("h-0001") is True


def test_concurrent_transfers_respect_tenant_quota():
    g = prepared(default_quota=50)
    for fd in range(100):
        g.describe_fd(1001, fd, fd_type="socket")
    successes = []
    refused = []
    errors = []

    def worker(base):
        try:
            for fd in range(base, base + 20):
                try:
                    successes.append(g.transfer(TENANT, 1001, fd, caller_uid=1000))
                except tg.PidfdTransferError as exc:
                    refused.append(exc.code)
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(base,)) for base in (0, 20, 40, 60, 80)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(successes) == 50
    assert refused.count("PIDFD_QUOTA_EXHAUSTED") == 50
    assert g.quota_used(TENANT) == 50
    assert len({result.handle_id for result in successes}) == 50
    assert g.stats()["transfers"] == 50
    assert g.stats()["refused"] == 50
    assert len([record for record in g.handles(TENANT) if record.valid]) == 50
