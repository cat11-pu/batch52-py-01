import copy
import threading

import pytest

import credential_spray_guard as cg


def guard(**kwargs):
    return cg.CredentialSprayGuard(**kwargs)


def test_single_failure_counts_source_and_account_dimensions():
    g = guard()
    out = g.record_failure(source="203.0.113.7", account="  Alice  ", at=1000)
    assert isinstance(out, cg.FailureOutcome)
    assert out.seq == 1
    assert out.source == "203.0.113.7"
    assert out.account == "  Alice  "
    assert out.source_accounts == 1
    assert out.account_sources == 1
    assert out.source_lock_until is None
    assert out.account_lock_until is None
    events = g.failure_events()
    assert len(events) == 1
    assert (events[0]["seq"], events[0]["source"]) == (1, "203.0.113.7")
    assert events[0]["account"] == "  Alice  "
    assert events[0]["at"] == 1000
    assert g.stats() == {"failures": 1, "successes": 0, "source_locks": 0,
                         "account_locks": 0, "success_clears": 0, "rollbacks": 0}


def test_source_spray_locks_after_distinct_accounts():
    g = guard(source_threshold=5)
    outs = [g.record_failure(source="198.51.100.9", account=f"user-{index}",
                             at=1000 + index) for index in range(5)]
    assert [out.source_accounts for out in outs] == [1, 2, 3, 4, 5]
    assert all(out.source_lock_until is None for out in outs[:4])
    assert outs[-1].source_lock_until == 1004 + 1800
    assert g.is_locked("source", "198.51.100.9", 2000) is True
    assert g.locked_sources(2000) == ("198.51.100.9",)
    assert g.stats()["source_locks"] == 1


def test_account_bruteforce_locks_after_distinct_sources():
    g = guard(account_threshold=3)
    outs = [g.record_failure(source=f"192.0.2.{index + 1}", account="bob",
                             at=1000 + index) for index in range(3)]
    assert [out.account_sources for out in outs] == [1, 2, 3]
    assert outs[-1].account_lock_until == 1002 + 1800
    assert g.is_locked("account", "bob", 2000) is True
    assert g.locked_accounts(2000) == ("bob",)
    assert g.stats()["account_locks"] == 1


def test_repeated_pair_counts_once():
    g = guard()
    outs = [g.record_failure(source="203.0.113.50", account="carol", at=1000)
            for _ in range(6)]
    assert [out.seq for out in outs] == [1, 2, 3, 4, 5, 6]
    assert outs[-1].source_accounts == 1
    assert outs[-1].account_sources == 1
    assert outs[-1].source_lock_until is None
    assert outs[-1].account_lock_until is None
    assert g.stats()["failures"] == 6


def test_window_slides_and_drops_stale_failures():
    g = guard(window_seconds=600)
    g.record_failure(source="203.0.113.60", account="dave", at=100)
    fresh = g.record_failure(source="203.0.113.60", account="erin", at=800)
    assert fresh.source_accounts == 1
    later = g.record_failure(source="203.0.113.60", account="frank", at=900)
    assert later.source_accounts == 2


def test_two_dimensions_are_counted_separately():
    g = guard(source_threshold=3, account_threshold=3)
    spray = [g.record_failure(source="203.0.113.70", account=f"spray-{index}",
                              at=1000 + index) for index in range(3)]
    assert spray[-1].source_lock_until == 1002 + 1800
    assert spray[-1].account_lock_until is None
    assert g.locked_accounts(2000) == ()
    hit = [g.record_failure(source=f"198.51.100.{80 + index}",
                            account="target",
                            at=1000 + index) for index in range(3)]
    assert hit[-1].account_lock_until == 1002 + 1800
    assert g.is_locked("source", "198.51.100.80", 2000) is False


def test_lock_is_not_extended_while_active():
    g = guard(source_threshold=2)
    g.record_failure(source="203.0.113.80", account="u1", at=1000)
    locked = g.record_failure(source="203.0.113.80", account="u2", at=1001)
    assert locked.source_lock_until == 1001 + 1800
    again = g.record_failure(source="203.0.113.80", account="u3", at=1200)
    assert again.source_lock_until == 1001 + 1800
    assert again.source_accounts == 3
    assert g.stats()["source_locks"] == 1


def test_success_clears_account_evidence_in_window():
    g = guard(account_threshold=3)
    g.record_failure(source="192.0.2.10", account="frank", at=1000)
    g.record_failure(source="192.0.2.11", account="frank", at=1010)
    assert g.account_summary("frank", 1020)["distinct_sources"] == 2
    cleared = g.record_success(source="192.0.2.12", account="frank", at=1020)
    assert cleared == 2
    summary = g.account_summary("frank", 1021)
    assert summary["distinct_sources"] == 0
    assert summary["failures"] == 0
    after = g.record_failure(source="192.0.2.13", account="frank", at=1030)
    assert after.account_sources == 1
    assert after.account_lock_until is None
    assert g.stats()["success_clears"] == 2


def test_unlock_only_affects_active_lock():
    g = guard(account_threshold=2)
    g.record_failure(source="192.0.2.20", account="gina", at=1000)
    g.record_failure(source="192.0.2.21", account="gina", at=1010)
    assert g.is_locked("account", "gina", 1020) is True
    assert g.unlock("account", "gina") is True
    assert g.is_locked("account", "gina", 1020) is False
    assert g.unlock("account", "gina") is False
    with pytest.raises(cg.SprayGuardError) as exc:
        g.unlock("tenant", "gina")
    assert exc.value.code == "KIND_INVALID"


def test_rollback_removes_lock_and_reports():
    g = guard(account_threshold=2)
    g.record_failure(source="192.0.2.30", account="hana", at=1000)
    g.record_failure(source="192.0.2.31", account="hana", at=1010)
    report = g.rollback_lock("hana", at=1020, reason="false positive")
    assert isinstance(report, cg.RollbackReport)
    assert report.account == "hana"
    assert report.had_lock is True
    assert report.removed_at == 2810
    assert g.is_locked("account", "hana", 1020) is False
    second = g.rollback_lock("hana", at=1030, reason="again")
    assert second.had_lock is False
    assert second.removed_at is None
    assert g.stats()["rollbacks"] == 1


def test_failure_events_are_bounded_and_keep_raw_account():
    g = guard(max_events=5)
    for index in range(8):
        g.record_failure(source="203.0.113.90", account=f"acct-{index}",
                         at=1000 + index)
    events = g.failure_events()
    assert [event["seq"] for event in events] == [4, 5, 6, 7, 8]
    assert [event["account"] for event in events] == [
        "acct-3", "acct-4", "acct-5", "acct-6", "acct-7"]
    assert events[-1]["at"] == 1007
    assert [event["seq"] for event in g.failure_events(account="acct-7")] == [8]
    raw = guard()
    raw.record_failure(source="198.51.100.70", account="  Mixed  ", at=5)
    assert raw.failure_events()[0]["account"] == "  Mixed  "


def test_invalid_input_is_rejected_without_recording():
    g = guard()
    bad_calls = [
        dict(source="", account="a", at=1),
        dict(source="   ", account="a", at=1),
        dict(source="s", account="", at=1),
        dict(source="s", account="   ", at=1),
        dict(source="s", account="a", at=-1),
        dict(source="s", account="a", at="1000"),
    ]
    for kwargs in bad_calls:
        with pytest.raises(cg.SprayGuardError) as exc:
            g.record_failure(**kwargs)
        assert exc.value.code == "INPUT_INVALID"
    assert g.stats()["failures"] == 0
    assert g.failure_events() == []


def test_stats_and_summaries_track_dimensions():
    g = guard()
    g.record_failure(source="203.0.113.100", account="ivy", at=1000)
    g.record_failure(source="203.0.113.100", account="judy", at=1005)
    g.record_success(source="203.0.113.100", account="ivy", at=1010)
    source_view = g.source_summary("203.0.113.100", 1015)
    assert source_view["source"] == "203.0.113.100"
    assert source_view["distinct_accounts"] == 1
    assert source_view["failures"] == 1
    assert source_view["locked_until"] is None
    assert g.account_summary("judy", 1015) == {
        "account": "judy", "distinct_sources": 1,
        "failures": 1, "locked_until": None}
    assert g.stats() == {"failures": 2, "successes": 1, "source_locks": 0,
                         "account_locks": 0, "success_clears": 1,
                         "rollbacks": 0}


def test_snapshot_detached_and_restore_roundtrips():
    g = guard(account_threshold=2)
    g.record_failure(source="192.0.2.40", account="kim", at=1000)
    g.record_failure(source="192.0.2.41", account="kim", at=1010)
    state = g.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"schema", "events", "locks", "counters", "stats"}

    state["locks"].clear()
    state["stats"]["failures"] = 99
    assert g.stats()["failures"] == 2
    assert g.is_locked("account", "kim", 1020) is True

    clone = guard(account_threshold=2)
    clone.restore(pristine)
    assert clone.is_locked("account", "kim", 1020) is True
    assert clone.account_summary("kim", 1020)["distinct_sources"] == 2
    assert clone.stats()["failures"] == 2
    assert clone.failure_events()[-1]["account"] == "kim"

    bad_states = [
        None,
        {},
        {"schema": 1, "events": "nope", "locks": [], "counters": {},
         "stats": {}},
        {"schema": 1, "events": [], "locks": [], "counters": {},
         "stats": {"failures": 1}},
        {"schema": 1, "events": [], "locks": [], "counters": {}},
    ]
    for bad in bad_states:
        with pytest.raises(cg.SprayGuardError) as exc:
            g.restore(bad)
        assert exc.value.code == "SNAPSHOT_INVALID"
    assert g.is_locked("account", "kim", 1020) is True
    assert g.stats()["failures"] == 2


def test_concurrent_spray_locks_source_exactly_once():
    g = guard(source_threshold=5, account_threshold=3)
    outcomes = []
    errors = []
    barrier = threading.Barrier(8)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            outcomes.append(g.record_failure(
                source="198.18.0.7", account=f"member-{index}", at=1000))
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,))
               for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(outcomes) == 8
    assert g.stats()["failures"] == 8
    assert g.stats()["source_locks"] == 1
    assert g.is_locked("source", "198.18.0.7", 1500) is True
    assert max(outcome.source_accounts for outcome in outcomes) == 8
    assert any(outcome.source_lock_until is not None for outcome in outcomes)
