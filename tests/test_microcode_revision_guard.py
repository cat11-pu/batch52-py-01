import copy
import threading

import pytest

import microcode_revision_guard as mr

T0 = 900.0


def guard(**kwargs):
    return mr.MicrocodeRevisionGuard(**kwargs)


def two_core_host(g, host="node1", revision=0x2B):
    g.register_core(host, 0, revision, now=T0)
    g.register_core(host, 1, revision, now=T0)


def test_register_core_and_read_revision():
    g = guard()
    g.register_core("node1", 0, 0x2B, now=T0)
    g.register_core("node1", 1, 0x2A, now=T0)
    g.register_core("node2", 0, 0x30, now=T0)
    assert g.read_revision("node1", 0) == 0x2B
    rows = g.list_cores("node1")
    assert [(row.host, row.core, row.revision) for row in rows] == [
        ("node1", 0, 0x2B),
        ("node1", 1, 0x2A),
    ]
    assert g.list_cores("ghost") == ()
    with pytest.raises(mr.MicrocodeError) as exc:
        g.read_revision("node1", 2)
    assert exc.value.code == mr.CODE_UNKNOWN_CORE
    with pytest.raises(mr.MicrocodeError) as exc:
        g.read_revision("ghost", 0)
    assert exc.value.code == mr.CODE_UNKNOWN_HOST


def test_register_validation_and_idempotent_duplicate():
    g = guard()
    record = g.register_core("node1", 0, 5, now=T0)
    assert (record.host, record.core, record.revision) == ("node1", 0, 5)
    g.register_core("node1", 0, 5, now=T0)
    with pytest.raises(mr.MicrocodeError) as exc:
        g.register_core("node1", 0, 6, now=T0)
    assert exc.value.code == mr.CODE_DUPLICATE_CORE
    for bad in (("", 0, 1), ("node1", -1, 1), ("node1", 0, -1),
                ("node1", "zero", 1)):
        with pytest.raises(mr.MicrocodeError) as exc:
            g.register_core(*bad, now=T0)
        assert exc.value.code == mr.CODE_INVALID_REQUEST
    assert g.stats()["registered"] == 1


def test_core_capacity_is_hard():
    g = guard(max_cores=2)
    g.register_core("node1", 0, 1, now=T0)
    g.register_core("node1", 1, 1, now=T0)
    with pytest.raises(mr.MicrocodeError) as exc:
        g.register_core("node1", 2, 1, now=T0)
    assert exc.value.code == mr.CODE_CORE_LIMIT
    assert len(g.list_cores("node1")) == 2


def test_apply_batch_records_pending_state():
    g = guard()
    two_core_host(g)
    state = g.apply_batch("node1", "b1", {0: 0x2C, 1: 0x2C}, now=T0)
    assert state.host == "node1"
    assert state.batch_id == "b1"
    assert state.status == mr.BATCH_APPLIED
    assert state.cores == (0, 1)
    assert state.attempts == 0
    assert g.pending_batches("node1") == ("b1",)
    assert g.batch_status("node1", "b1").status == mr.BATCH_APPLIED
    assert g.read_revision("node1", 0) == 0x2B
    assert g.stats()["batches_applied"] == 1


def test_apply_batch_validates_targets_and_cores():
    g = guard()
    two_core_host(g)
    with pytest.raises(mr.MicrocodeError) as exc:
        g.apply_batch("node1", "bx1", {0: 0x2B}, now=T0)
    assert exc.value.code == mr.CODE_TARGET_NOT_NEWER
    with pytest.raises(mr.MicrocodeError) as exc:
        g.apply_batch("node1", "bx2", {0: 0x2A}, now=T0)
    assert exc.value.code == mr.CODE_TARGET_NOT_NEWER
    with pytest.raises(mr.MicrocodeError) as exc:
        g.apply_batch("node1", "bx3", {5: 0x2C}, now=T0)
    assert exc.value.code == mr.CODE_UNKNOWN_CORE
    with pytest.raises(mr.MicrocodeError) as exc:
        g.apply_batch("node1", "bx4", {}, now=T0)
    assert exc.value.code == mr.CODE_INVALID_REQUEST
    with pytest.raises(mr.MicrocodeError) as exc:
        g.apply_batch("node1", "bx5", {0: "0x2c"}, now=T0)
    assert exc.value.code == mr.CODE_INVALID_REQUEST
    with pytest.raises(mr.MicrocodeError) as exc:
        g.apply_batch("ghost", "bx6", {0: 1}, now=T0)
    assert exc.value.code == mr.CODE_UNKNOWN_HOST
    assert g.pending_batches("node1") == ()


def test_duplicate_batch_and_active_batch_conflict():
    g = guard()
    two_core_host(g)
    g.register_core("node2", 0, 0x30, now=T0)
    g.apply_batch("node1", "b1", {0: 0x2C, 1: 0x2C}, now=T0)
    with pytest.raises(mr.MicrocodeError) as exc:
        g.apply_batch("node1", "b1", {0: 0x2D}, now=T0)
    assert exc.value.code == mr.CODE_DUPLICATE_BATCH
    with pytest.raises(mr.MicrocodeError) as exc:
        g.apply_batch("node1", "b2", {0: 0x2D, 1: 0x2D}, now=T0)
    assert exc.value.code == mr.CODE_BATCH_CONFLICT
    other = g.apply_batch("node2", "b1", {0: 0x31}, now=T0)
    assert other.status == mr.BATCH_APPLIED
    assert g.pending_batches("node2") == ("b1",)


def test_verify_all_cores_reaching_target_completes_batch():
    g = guard()
    two_core_host(g)
    g.apply_batch("node1", "b1", {0: 0x2C, 1: 0x2C}, now=T0)
    state = g.verify_batch("node1", "b1", {0: 0x2C, 1: 0x2D}, now=T0)
    assert state.status == mr.BATCH_COMPLETED
    assert g.read_revision("node1", 0) == 0x2C
    assert g.read_revision("node1", 1) == 0x2D
    assert g.pending_batches("node1") == ()
    assert g.stats()["batches_completed"] == 1
    assert g.batch_status("node1", "b1").status == mr.BATCH_COMPLETED


def test_verify_rejects_missing_or_unknown_readbacks():
    g = guard()
    two_core_host(g)
    g.apply_batch("node1", "b1", {0: 0x2C, 1: 0x2C}, now=T0)
    with pytest.raises(mr.MicrocodeError) as exc:
        g.verify_batch("node1", "b1", {0: 0x2C}, now=T0)
    assert exc.value.code == mr.CODE_READBACK_MISSING
    with pytest.raises(mr.MicrocodeError) as exc:
        g.verify_batch("node1", "b1", {0: 0x2C, 1: 0x2C, 2: 0x2C}, now=T0)
    assert exc.value.code == mr.CODE_READBACK_UNKNOWN
    with pytest.raises(mr.MicrocodeError) as exc:
        g.verify_batch("node1", "nope", {0: 0x2C}, now=T0)
    assert exc.value.code == mr.CODE_UNKNOWN_BATCH
    assert g.batch_status("node1", "b1").status == mr.BATCH_APPLIED
    assert g.read_revision("node1", 0) == 0x2B
    assert g.read_revision("node1", 1) == 0x2B
    assert g.stats()["batches_failed"] == 0


def test_verify_short_of_target_marks_rollback_required():
    g = guard()
    two_core_host(g)
    g.apply_batch("node1", "b1", {0: 0x2C, 1: 0x2C}, now=T0)
    state = g.verify_batch("node1", "b1", {0: 0x2C, 1: 0x2B}, now=T0)
    assert state.status == mr.BATCH_ROLLBACK_REQUIRED
    assert g.read_revision("node1", 0) == 0x2C
    assert g.read_revision("node1", 1) == 0x2B
    assert g.stats()["batches_failed"] == 1
    assert g.stats()["batches_completed"] == 0
    assert g.batch_status("node1", "b1").status == mr.BATCH_ROLLBACK_REQUIRED


def test_rollback_restores_before_revisions_and_reschedules():
    g = guard()
    two_core_host(g)
    g.apply_batch("node1", "b1", {0: 0x2C, 1: 0x2C}, now=T0)
    assert g.verify_batch("node1", "b1", {0: 0x2C, 1: 0x2B},
                          now=T0).status == mr.BATCH_ROLLBACK_REQUIRED
    state = g.rollback_batch("node1", "b1", now=T0)
    assert state.status == mr.BATCH_RESCHEDULED
    assert state.attempts == 1
    assert g.read_revision("node1", 0) == 0x2B
    assert g.read_revision("node1", 1) == 0x2B
    assert g.pending_batches("node1") == ("b1",)
    assert g.stats()["batches_rolled_back"] == 1
    retry = g.apply_batch("node1", "b2", {0: 0x2C, 1: 0x2C}, now=T0)
    assert retry.status == mr.BATCH_APPLIED
    assert g.pending_batches("node1") == ("b1", "b2")


def test_rollback_refused_in_wrong_state():
    g = guard()
    two_core_host(g)
    g.apply_batch("node1", "b1", {0: 0x2C, 1: 0x2C}, now=T0)
    with pytest.raises(mr.MicrocodeError) as exc:
        g.rollback_batch("node1", "b1", now=T0)
    assert exc.value.code == mr.CODE_BATCH_STATE
    g.verify_batch("node1", "b1", {0: 0x2C, 1: 0x2C}, now=T0)
    with pytest.raises(mr.MicrocodeError) as exc:
        g.rollback_batch("node1", "b1", now=T0)
    assert exc.value.code == mr.CODE_BATCH_STATE
    with pytest.raises(mr.MicrocodeError) as exc:
        g.rollback_batch("node1", "zz", now=T0)
    assert exc.value.code == mr.CODE_UNKNOWN_BATCH
    assert g.read_revision("node1", 0) == 0x2C


def test_concurrent_verify_transitions_once():
    g = guard()
    two_core_host(g)
    g.apply_batch("node1", "b1", {0: 0x2C, 1: 0x2C}, now=T0)
    barrier = threading.Barrier(8)
    completed = []
    refusals = []

    def worker():
        try:
            barrier.wait(timeout=5)
            completed.append(g.verify_batch("node1", "b1",
                                            {0: 0x2C, 1: 0x2C}, now=T0))
        except mr.MicrocodeError as exc:
            refusals.append(exc.code)
        except Exception as exc:  # pragma: no cover - reported through refusals
            refusals.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(completed) == 1
    assert refusals == [mr.CODE_BATCH_STATE] * 7
    assert g.batch_status("node1", "b1").status == mr.BATCH_COMPLETED
    assert g.stats()["batches_completed"] == 1


def test_stats_track_batches_and_reads():
    g = guard()
    g.register_core("node1", 0, 5, now=T0)
    g.register_core("node1", 1, 5, now=T0)
    assert g.read_revision("node1", 0) == 5
    assert g.read_revision("node1", 1) == 5
    g.apply_batch("node1", "b1", {0: 6, 1: 6}, now=T0)
    g.verify_batch("node1", "b1", {0: 6, 1: 6}, now=T0)
    assert g.stats() == {
        "registered": 2,
        "batches_applied": 1,
        "batches_completed": 1,
        "batches_failed": 0,
        "batches_rolled_back": 0,
        "reads": 2,
    }


def test_snapshot_is_detached_and_restore_roundtrips():
    g = guard()
    two_core_host(g)
    g.apply_batch("node1", "b1", {0: 0x2C, 1: 0x2C}, now=T0)
    state = g.snapshot()
    assert {"version", "cores", "batches", "stats"} <= set(state)
    pristine = copy.deepcopy(state)
    state["cores"].clear()
    state["stats"]["batches_applied"] = 99
    assert g.stats()["batches_applied"] == 1
    assert g.read_revision("node1", 0) == 0x2B
    assert g.pending_batches("node1") == ("b1",)

    clone = guard()
    clone.restore(pristine)
    assert clone.batch_status("node1", "b1").status == mr.BATCH_APPLIED
    assert clone.read_revision("node1", 0) == 0x2B
    assert clone.pending_batches("node1") == ("b1",)
    assert clone.verify_batch("node1", "b1", {0: 0x2C, 1: 0x2C},
                              now=T0).status == mr.BATCH_COMPLETED
    assert clone.stats()["batches_completed"] == 1


def test_restore_rejects_malformed_state():
    g = guard()
    two_core_host(g)
    g.apply_batch("node1", "b1", {0: 0x2C, 1: 0x2C}, now=T0)
    good = g.snapshot()

    bad_states = [None, {}]
    trimmed = copy.deepcopy(good)
    trimmed.pop("batches")
    bad_states.append(trimmed)
    future = copy.deepcopy(good)
    future["version"] = 2
    bad_states.append(future)
    cores_list = copy.deepcopy(good)
    cores_list["cores"] = []
    bad_states.append(cores_list)
    batches_text = copy.deepcopy(good)
    batches_text["batches"] = "nope"
    bad_states.append(batches_text)
    stats_gap = copy.deepcopy(good)
    stats_gap["stats"].pop("registered")
    bad_states.append(stats_gap)

    for bad in bad_states:
        with pytest.raises(mr.MicrocodeError) as exc:
            g.restore(bad)
        assert exc.value.code == mr.CODE_SNAPSHOT_INVALID

    assert g.pending_batches("node1") == ("b1",)
    assert g.read_revision("node1", 0) == 0x2B
    assert g.stats()["batches_applied"] == 1
