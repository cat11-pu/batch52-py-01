import copy
import threading

import pytest

import audit_log_integrity_guard as ag

T1 = "2026-11-28T09:00:00+00:00"
T2 = "2026-11-28T09:05:00+00:00"
T3 = "2026-11-28T09:10:00+00:00"
T4 = "2026-11-28T09:15:00+00:00"


def guard(**kwargs):
    return ag.AuditLogIntegrityGuard(**kwargs)


def test_append_builds_chain_with_seq_and_hashes():
    g = guard()
    payload = {"action": "login", "user": "u1"}
    r1 = g.append(payload, actor="alice", now=T1)
    r2 = g.append({"action": "logout", "user": "u1"}, actor="alice", now=T2)
    payload["action"] = "tampered"
    assert r1["payload"] == {"action": "login", "user": "u1"}
    assert r1["seq"] == 1
    assert r2["seq"] == 2
    assert r1["prev_hash"] == ag.GENESIS_HASH
    assert r2["prev_hash"] == r1["hash"]
    assert len(r1["hash"]) == 64
    assert len(r2["hash"]) == 64
    assert r1["hash"] != r2["hash"]
    assert r1["actor"] == "alice"
    assert r1["created_at"] == T1
    assert g.record_count() == 2
    assert g.head() == {"seq": 2, "hash": r2["hash"]}
    assert g.stats()["appended"] == 2


def test_append_rejects_invalid_payload():
    g = guard()
    bad_calls = [
        dict(payload=[], actor="alice"),
        dict(payload={"action": "login"}, actor=""),
        dict(payload={"action": "login"}, actor=7),
        dict(payload={"action": object()}, actor="alice"),
    ]
    for call in bad_calls:
        with pytest.raises(ag.AuditIntegrityError) as exc:
            g.append(call["payload"], actor=call["actor"], now=T1)
        assert exc.value.code == "RECORD_INVALID"
    assert g.record_count() == 0
    assert g.head() == {"seq": 0, "hash": ag.GENESIS_HASH}
    assert g.stats()["appended"] == 0


def test_append_capacity_cap():
    g = guard(max_records=2)
    g.append({"n": 1}, actor="alice", now=T1)
    g.append({"n": 2}, actor="alice", now=T2)
    with pytest.raises(ag.AuditIntegrityError) as exc:
        g.append({"n": 3}, actor="alice", now=T3)
    assert exc.value.code == "LOG_CAPACITY_EXCEEDED"
    assert g.record_count() == 2
    assert g.head()["seq"] == 2


def test_verify_chain_accepts_valid_chain():
    g = guard()
    r1 = g.append({"n": 1}, actor="alice", now=T1)
    r2 = g.append({"n": 2}, actor="alice", now=T2)
    r3 = g.append({"n": 3}, actor="bob", now=T3)
    report = g.verify_chain([r1, r2, r3])
    assert report.valid is True
    assert report.checked == 3
    assert report.break_at is None
    assert report.reason == "OK"
    assert g.stats()["verifications"] == 1


def test_verify_chain_detects_payload_tamper():
    g = guard()
    r1 = g.append({"n": 1}, actor="alice", now=T1)
    r2 = g.append({"n": 2}, actor="alice", now=T2)
    r3 = g.append({"n": 3}, actor="alice", now=T3)
    bad = [r1, dict(r2), r3]
    bad[1]["payload"] = {"n": 99}
    report = g.verify_chain(bad)
    assert report.valid is False
    assert report.break_at == 2
    assert report.reason == "HASH_MISMATCH"


def test_verify_chain_detects_link_break():
    g = guard()
    r1 = g.append({"n": 1}, actor="alice", now=T1)
    r2 = g.append({"n": 2}, actor="alice", now=T2)
    r3 = g.append({"n": 3}, actor="alice", now=T3)
    bad = [r1, r2, dict(r3)]
    bad[2]["prev_hash"] = "f" * 64
    report = g.verify_chain(bad)
    assert report.valid is False
    assert report.break_at == 3


def test_checkpoint_records_current_head():
    g = guard()
    r1 = g.append({"n": 1}, actor="alice", now=T1)
    r2 = g.append({"n": 2}, actor="alice", now=T2)
    assert r1["seq"] == 1
    cp = g.checkpoint(label="daily", now=T3)
    assert cp == {"label": "daily", "seq": 2,
                  "head_hash": r2["hash"], "created_at": T3}
    assert g.checkpoints() == [cp]
    assert g.stats()["checkpoints"] == 1


def test_verify_range_accepts_anchored_range():
    g = guard()
    r1 = g.append({"n": 1}, actor="alice", now=T1)
    r2 = g.append({"n": 2}, actor="alice", now=T2)
    r3 = g.append({"n": 3}, actor="alice", now=T3)
    r4 = g.append({"n": 4}, actor="alice", now=T4)
    anchor = g.checkpoint(label="before-range", now=T1)
    assert anchor["head_hash"] == r1["hash"]
    report = g.verify_range([r2, r3, r4], start_seq=2, end_seq=4,
                            anchor=anchor)
    assert report.valid is True
    assert report.start_seq == 2
    assert report.end_seq == 4
    assert report.reason == "OK"


def test_verify_range_detects_tamper():
    g = guard()
    r1 = g.append({"n": 1}, actor="alice", now=T1)
    r2 = g.append({"n": 2}, actor="alice", now=T2)
    r3 = g.append({"n": 3}, actor="alice", now=T3)
    anchor = g.checkpoint(label="start", now=T1)
    bad = [r2, dict(r3)]
    bad[1]["payload"] = {"n": 300}
    report = g.verify_range([r2, bad[1]], start_seq=2, end_seq=3,
                            anchor=anchor)
    assert report.valid is False
    assert report.reason == "HASH_MISMATCH"


def test_detect_truncation_by_missing_tail():
    g = guard()
    records = [g.append({"n": index}, actor="alice", now=T1)
               for index in range(1, 5)]
    cp = g.checkpoint(label="tip", now=T4)
    short = g.detect_truncation(records[:2], checkpoint=cp)
    assert short.truncated is True
    assert short.missing_from == 3
    assert short.reason == "MISSING_TAIL"
    full = g.detect_truncation(records, checkpoint=cp)
    assert full.truncated is False
    assert full.missing_from is None
    assert full.reason == "OK"


def test_range_proof_roundtrip_and_tamper():
    g = guard()
    records = [g.append({"n": index}, actor="alice", now=T1)
               for index in range(1, 4)]
    proof = g.range_proof(start_seq=1, end_seq=3)
    assert set(proof) == {"start_seq", "end_seq", "count", "root"}
    assert proof["count"] == 3
    assert len(proof["root"]) == 64
    assert g.verify_range_proof(proof, records) is True
    bad = [records[0], dict(records[1]), records[2]]
    bad[1]["payload"] = {"n": 200}
    assert g.verify_range_proof(proof, bad) is False
    with pytest.raises(ag.AuditIntegrityError) as exc:
        g.range_proof(start_seq=5, end_seq=9)
    assert exc.value.code == "RANGE_INVALID"


def test_compact_removes_expired_prefix_and_counts():
    g = guard()
    g.append({"n": 1}, actor="alice", now=T1)
    g.append({"n": 2}, actor="alice", now=T2)
    g.append({"n": 3}, actor="alice", now=T3)
    removed = g.compact(retain_after=T2)
    assert removed == 1
    assert g.record_count() == 2
    assert g.head()["seq"] == 3
    assert g.compact(retain_after=T2) == 0
    assert g.stats()["compacted"] == 1


def test_snapshot_detached_and_restore_roundtrip():
    g = guard()
    r1 = g.append({"n": 1}, actor="alice", now=T1)
    r2 = g.append({"n": 2}, actor="alice", now=T2)
    cp = g.checkpoint(label="daily", now=T2)
    state = g.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"schema", "records", "checkpoints",
                             "compacted", "stats"}

    state["records"].clear()
    state["stats"]["appended"] = 99
    assert g.record_count() == 2
    assert g.head() == {"seq": 2, "hash": r2["hash"]}

    clone = guard()
    clone.restore(pristine)
    assert clone.record_count() == 2
    assert clone.head() == {"seq": 2, "hash": r2["hash"]}
    assert clone.checkpoints() == [cp]
    assert clone.stats()["appended"] == 2
    r3 = clone.append({"n": 3}, actor="alice", now=T3)
    assert r3["seq"] == 3
    assert r3["prev_hash"] == r2["hash"]


def test_restore_rejects_malformed_state_keeps_live_data():
    g = guard()
    g.append({"n": 1}, actor="alice", now=T1)
    g.append({"n": 2}, actor="alice", now=T2)
    bad_states = [
        None,
        {},
        {"schema": 1, "records": "nope", "checkpoints": [], "compacted": [],
         "stats": {}},
        {"schema": 1, "records": [], "checkpoints": [], "compacted": "bad",
         "stats": {}},
        {"schema": 1, "records": [], "checkpoints": [], "compacted": [],
         "stats": {"appended": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(ag.AuditIntegrityError) as exc:
            g.restore(bad)
        assert exc.value.code == "SNAPSHOT_INVALID"
    assert g.record_count() == 2
    r3 = g.append({"n": 3}, actor="alice", now=T3)
    assert r3["seq"] == 3


def test_concurrent_append_keeps_chain_contiguous():
    g = guard()
    errors = []
    records = []
    sink = threading.Lock()
    barrier = threading.Barrier(12)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            record = g.append({"n": index}, actor=f"w{index}", now=T1)
            with sink:
                records.append(record)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,))
               for index in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert g.record_count() == 12
    ordered = sorted(records, key=lambda item: item["seq"])
    assert [item["seq"] for item in ordered] == list(range(1, 13))
    report = g.verify_chain(ordered)
    assert report.valid is True
    assert report.checked == 12
    assert g.head()["seq"] == 12
