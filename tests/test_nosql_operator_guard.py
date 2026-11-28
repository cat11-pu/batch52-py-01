import nosql_operator_guard
from nosql_operator_guard import (
    InspectionResult,
    NoSqlGuardError,
    NoSqlOperatorGuard,
    RejectEntry,
)


def test_allowed_operator_read_only_comparisons():
    guard = NoSqlOperatorGuard()
    assert guard.allowed_operator("$eq") is True
    assert guard.allowed_operator("$gte") is True
    assert guard.allowed_operator("$and") is True
    assert guard.allowed_operator("name") is False
    assert guard.allowed_operator("$frobnicate") is False


def test_deny_operator_blocks_new_key():
    guard = NoSqlOperatorGuard()
    assert guard.allowed_operator("$comment") is False
    guard.allow_operator("$comment")
    assert guard.allowed_operator("$comment") is True
    guard.deny_operator("$comment")
    assert guard.allowed_operator("$comment") is False
    result = guard.inspect({"$comment": "note"})
    assert result.allowed is False
    assert result.reason == "NOSQL_OPERATOR_DENIED"
    assert result.hit_path == "$comment"


def test_plain_document_is_allowed():
    guard = NoSqlOperatorGuard()
    result = guard.inspect({"name": "ann", "age": 30})
    assert isinstance(result, InspectionResult)
    assert result.allowed is True
    assert result.reason == ""
    assert result.operator is None
    assert result.hit_path is None
    assert result.depth == 1


def test_nested_read_only_operator_is_allowed():
    guard = NoSqlOperatorGuard()
    result = guard.inspect({"age": {"$gte": 18}})
    assert result.allowed is True
    assert result.operator is None
    assert result.depth == 2


def test_where_operator_is_rejected_at_root():
    guard = NoSqlOperatorGuard()
    result = guard.inspect({"$where": "this.a == 1"})
    assert result.allowed is False
    assert result.reason == "NOSQL_OPERATOR_DENIED"
    assert result.operator == "$where"
    assert result.hit_path == "$where"


def test_expr_operator_is_rejected_at_root():
    guard = NoSqlOperatorGuard()
    result = guard.inspect({"$expr": {"$gt": ["$a", 1]}})
    assert result.allowed is False
    assert result.reason == "NOSQL_OPERATOR_DENIED"
    assert result.operator == "$expr"
    assert result.hit_path == "$expr"


def test_depth_reported_for_nested_document():
    guard = NoSqlOperatorGuard()
    assert guard.depth_of({"a": {"b": 1}}) == 2
    assert guard.depth_of("scalar") == 0
    assert guard.inspect({"a": {"b": 1}}).depth == 2


def test_depth_counts_list_level():
    guard = NoSqlOperatorGuard()
    payload = {"$and": [{"age": {"$gt": 1}}]}
    assert guard.depth_of(payload) == 4
    result = guard.inspect(payload)
    assert result.allowed is True
    assert result.depth == 4


def test_key_budget_rejects_instead_of_truncating():
    guard = NoSqlOperatorGuard(max_keys=3)
    result = guard.inspect({"a": {"b": {"c": {"e": 1}}}})
    assert result.allowed is False
    assert result.reason == "NOSQL_KEY_BUDGET"
    assert guard.stats()["quota_exceeded"] == 1


def test_stats_exposes_fixed_key_set():
    guard = NoSqlOperatorGuard()
    guard.inspect({"name": "ann"})
    guard.inspect({"$where": "1"})
    stats = guard.stats()
    assert set(stats) == {
        "inspections", "allowed", "rejected", "rejects",
        "max_depth_seen", "quota_exceeded",
    }
    assert stats["inspections"] == 2
    assert stats["allowed"] == 1
    assert stats["rejected"] == 1
    assert stats["rejects"] == 1
    assert stats["max_depth_seen"] == 1
    assert stats["quota_exceeded"] == 0


def test_reject_ledger_dedupes_same_key_and_path():
    guard = NoSqlOperatorGuard()
    guard.record_reject("$where", "$where")
    guard.record_reject("$where", "$where")
    entries = guard.rejects()
    assert len(entries) == 1
    assert isinstance(entries[0], RejectEntry)
    assert entries[0].operator == "$where"
    assert entries[0].path == "$where"
    assert entries[0].count == 2


def test_reject_ledger_evicts_oldest_at_capacity():
    guard = NoSqlOperatorGuard(max_rejects=2)
    guard.record_reject("$where", "p1")
    guard.record_reject("$expr", "p2")
    guard.record_reject("$function", "p3")
    assert guard.rejects() == [
        RejectEntry("$expr", "p2", 1),
        RejectEntry("$function", "p3", 1),
    ]
    assert guard.stats()["rejects"] == 2


def test_snapshot_restore_keeps_ledger_denies_and_stats():
    guard = NoSqlOperatorGuard()
    guard.deny_operator("$comment")
    guard.inspect({"$where": "1"})
    state = guard.snapshot()
    fresh = NoSqlOperatorGuard()
    fresh.restore(state)
    assert fresh.rejects() == guard.rejects()
    assert fresh.stats() == guard.stats()
    assert fresh.allowed_operator("$comment") is False


def test_inspect_batch_counts_are_complete():
    guard = NoSqlOperatorGuard()
    payloads = [
        {"a": 1},
        {"$where": "1"},
        {"b": 2},
        {"$expr": {"$gt": [1, 2]}},
        {"c": 3},
        {"$function": {"body": "x"}},
        {"d": 4},
        {"$accumulator": {"init": "x"}},
    ]
    results = guard.inspect_batch(payloads)
    assert len(results) == 8
    assert [r.allowed for r in results] == [True, False] * 4
    stats = guard.stats()
    assert stats["inspections"] == 8
    assert stats["allowed"] == 4
    assert stats["rejected"] == 4


def test_non_mapping_root_raises_guard_error():
    guard = NoSqlOperatorGuard()
    try:
        guard.inspect("plain string")
    except NoSqlGuardError as exc:
        assert exc.code == "NOSQL_PAYLOAD_INVALID"
    else:
        raise AssertionError("expected NoSqlGuardError")
