import copy
import hashlib
import threading

import pytest

import pow_login_challenge as powmod

T0 = 1_700_000_000


def gate(**kwargs):
    kwargs.setdefault("base_difficulty", 4)
    kwargs.setdefault("challenge_ttl", 30)
    return powmod.ProofOfWorkLoginGate(**kwargs)


def leading_zeros(value: int) -> int:
    if value == 0:
        return 256
    return 256 - value.bit_length()


def digest_of(challenge, solution: str) -> int:
    raw = "%s:%s:%s" % (challenge.challenge_id, challenge.salt, solution)
    return int(hashlib.sha256(raw.encode("utf-8")).hexdigest(), 16)


def solve(challenge, bits: int) -> str:
    for candidate in range(500_000):
        text = str(candidate)
        if leading_zeros(digest_of(challenge, text)) >= bits:
            return text
    raise AssertionError("work solver failed to find a candidate")


def weak_solution(challenge) -> str:
    for candidate in range(2000):
        text = str(candidate)
        if leading_zeros(digest_of(challenge, text)) == 0:
            return text
    raise AssertionError("no zero-bit candidate found")


def test_issue_challenge_uses_base_difficulty_and_unique_ids():
    g = gate()
    first = g.issue_challenge("alice", "10.0.0.1", now=T0)
    second = g.issue_challenge("alice", "10.0.0.1", now=T0)
    assert first.challenge_id != second.challenge_id
    assert (first.account, first.source) == ("alice", "10.0.0.1")
    assert (second.account, second.source) == ("alice", "10.0.0.1")
    assert first.difficulty == 4
    assert first.issued_at == T0
    assert first.expires_at == T0 + 30
    assert isinstance(first.salt, str) and first.salt
    assert g.stats()["issued"] == 2


def test_issue_challenge_rejects_blank_account_and_source():
    g = gate()
    for account, source in [("", "s1"), ("   ", "s1"), ("alice", ""), ("alice", " \t ")]:
        with pytest.raises(powmod.PowError) as exc:
            g.issue_challenge(account, source, now=T0)
        assert exc.value.code == "invalid_request"
    assert g.quotas("alice", "s1")["account"] == 0


def test_verify_accepts_solution_with_enough_leading_zero_bits():
    g = gate()
    challenge = g.issue_challenge("alice", "10.0.0.1", now=T0)
    solution = solve(challenge, challenge.difficulty + 2)
    outcome = g.verify_solution(challenge.challenge_id, solution, now=T0 + 5)
    assert outcome.accepted is True
    assert outcome.code == "ok"
    assert outcome.difficulty == 4
    assert outcome.challenge_id == challenge.challenge_id
    assert g.stats()["accepted"] == 1


def test_verify_rejects_solution_without_enough_work():
    g = gate()
    challenge = g.issue_challenge("alice", "10.0.0.1", now=T0)
    outcome = g.verify_solution(challenge.challenge_id, weak_solution(challenge), now=T0 + 1)
    assert outcome.accepted is False
    assert outcome.code == "insufficient_work"
    assert g.stats()["rejected"] == 1
    strong = solve(challenge, challenge.difficulty + 2)
    assert g.verify_solution(challenge.challenge_id, strong, now=T0 + 2).accepted is True


def test_verify_rejects_unknown_challenge():
    g = gate()
    outcome = g.verify_solution("no-such-challenge", "0", now=T0)
    assert outcome.accepted is False
    assert outcome.code == "challenge_unknown"
    assert outcome.challenge_id == "no-such-challenge"


def test_verify_rejects_challenge_after_ttl():
    g = gate(challenge_ttl=10)
    challenge = g.issue_challenge("alice", "10.0.0.1", now=T0)
    solution = solve(challenge, challenge.difficulty + 2)
    outcome = g.verify_solution(challenge.challenge_id, solution, now=T0 + 10)
    assert outcome.accepted is False
    assert outcome.code == "challenge_expired"
    assert g.stats()["accepted"] == 0


def test_account_quota_blocks_extra_challenges():
    g = gate(account_limit=2, source_limit=100)
    g.issue_challenge("alice", "10.0.0.1", now=T0)
    g.issue_challenge("alice", "10.0.0.2", now=T0)
    with pytest.raises(powmod.PowError) as exc:
        g.issue_challenge("alice", "10.0.0.3", now=T0)
    assert exc.value.code == "quota_account"
    assert g.quotas("alice", "10.0.0.9")["account"] == 2


def test_source_quota_spans_accounts():
    g = gate(account_limit=10, source_limit=2)
    g.issue_challenge("a1", "10.0.0.1", now=T0)
    g.issue_challenge("a2", "10.0.0.1", now=T0)
    with pytest.raises(powmod.PowError) as exc:
        g.issue_challenge("a3", "10.0.0.1", now=T0)
    assert exc.value.code == "quota_source"
    report = g.quotas("a3", "10.0.0.1")
    assert report["source"] == 2
    assert report["source_limit"] == 2


def test_purge_expired_frees_quota_and_counts():
    g = gate(account_limit=1, source_limit=10, challenge_ttl=20)
    stale = g.issue_challenge("alice", "10.0.0.1", now=T0)
    with pytest.raises(powmod.PowError) as exc:
        g.issue_challenge("alice", "10.0.0.1", now=T0 + 1)
    assert exc.value.code == "quota_account"
    assert g.purge_expired(now=T0 + 20) == 1
    assert g.purge_expired(now=T0 + 20) == 0
    assert g.stats()["purged"] == 1
    fresh = g.issue_challenge("alice", "10.0.0.1", now=T0 + 21)
    assert fresh.challenge_id != stale.challenge_id


def test_difficulty_rises_with_consecutive_failures_and_resets():
    g = gate(base_difficulty=4, max_difficulty=20)
    assert g.current_difficulty() == 4
    assert g.record_failure() == 4
    assert g.record_failure() == 5
    assert g.record_failure() == 5
    assert g.record_failure() == 6
    assert g.record_success() == 4
    assert g.record_success() == 4
    assert g.stats()["failures"] == 4


def test_difficulty_is_capped_at_max_difficulty():
    g = gate(base_difficulty=4, max_difficulty=5)
    for _ in range(12):
        g.record_failure()
    assert g.current_difficulty() == 5
    challenge = g.issue_challenge("alice", "10.0.0.1", now=T0)
    assert challenge.difficulty == 5


def test_zero_difficulty_accepts_any_solution():
    g = gate(base_difficulty=0)
    challenge = g.issue_challenge("alice", "10.0.0.1", now=T0)
    assert challenge.difficulty == 0
    outcome = g.verify_solution(challenge.challenge_id, "not-a-number", now=T0 + 1)
    assert outcome.accepted is True
    assert outcome.code == "ok"
    assert outcome.difficulty == 0


def test_quota_report_shape():
    g = gate(account_limit=4, source_limit=9)
    g.issue_challenge("alice", "10.0.0.1", now=T0)
    g.issue_challenge("alice", "10.0.0.2", now=T0)
    g.issue_challenge("bob", "10.0.0.1", now=T0)
    assert g.quotas("alice", "10.0.0.1") == {
        "account": 2,
        "account_limit": 4,
        "source": 2,
        "source_limit": 9,
    }
    assert g.quotas("carol", "10.0.0.1") == {
        "account": 0,
        "account_limit": 4,
        "source": 2,
        "source_limit": 9,
    }


def test_snapshot_is_detached_and_restore_roundtrips():
    g = gate(account_limit=2, source_limit=10, challenge_ttl=50)
    challenge = g.issue_challenge("alice", "10.0.0.1", now=T0)
    state = g.snapshot()
    assert set(state) == {"version", "challenges", "consumed", "counters", "stats"}
    pristine = copy.deepcopy(state)
    state["challenges"].clear()
    state["stats"]["issued"] = 99
    assert g.stats()["issued"] == 1
    clone = gate(account_limit=2, source_limit=10, challenge_ttl=50)
    clone.restore(pristine)
    assert clone.stats()["issued"] == 1
    assert clone.quotas("alice", "10.0.0.1")["account"] == 1
    assert clone.issue_challenge("alice", "10.0.0.1", now=T0 + 1).challenge_id != challenge.challenge_id
    with pytest.raises(powmod.PowError) as exc:
        clone.issue_challenge("alice", "10.0.0.1", now=T0 + 1)
    assert exc.value.code == "quota_account"


def test_concurrent_issue_respects_account_quota():
    g = gate(account_limit=3, source_limit=100)
    granted = []
    denied = []
    errors = []
    barrier = threading.Barrier(10)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            granted.append(g.issue_challenge("alice", "10.0.0.%d" % index, now=T0).challenge_id)
        except powmod.PowError as exc:
            denied.append(exc.code)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(granted) == 3
    assert denied == ["quota_account"] * 7
    assert g.quotas("alice", "10.0.0.0")["account"] == 3
