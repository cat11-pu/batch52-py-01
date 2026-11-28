import copy
import threading

import pytest

import onboarding_step_gate as gate_mod

NOW = 1_700_000_000
CHAPTER = "ch-1"

STEPS = [
    {"step_id": "s1", "requires": []},
    {"step_id": "s2", "requires": ["s1"]},
    {"step_id": "s3", "requires": ["s2"]},
]


def gate(**kwargs):
    return gate_mod.OnboardingGate(**kwargs)


def gated(**kwargs):
    board = gate(**kwargs)
    board.define_chapter(CHAPTER, copy.deepcopy(STEPS), reward_gold=100)
    return board


def test_define_chapter_validates_the_model():
    board = gate()
    bad_models = [
        ("ch-1", []),
        ("", [{"step_id": "s1", "requires": []}]),
        ("ch-1", [{"step_id": "s1", "requires": []},
                  {"step_id": "s1", "requires": []}]),
        ("ch-1", [{"step_id": "s1", "requires": []},
                  {"step_id": "s2", "requires": ["ghost"]}]),
        ("ch-1", [{"step_id": "s1", "requires": ["s2"]},
                  {"step_id": "s2", "requires": ["s1"]}]),
    ]
    for chapter_id, steps in bad_models:
        with pytest.raises(gate_mod.OnboardError) as exc:
            board.define_chapter(chapter_id, steps)
        assert exc.value.code == "ONBOARD_MODEL_INVALID"
    assert board.progress("acc-1") == {}


def test_report_completes_a_step_and_counts_it():
    board = gated()
    result = board.report("acc-1", "char-1", "s1", seq=1, now=NOW)
    assert result.account == "acc-1"
    assert result.character == "char-1"
    assert result.step_id == "s1"
    assert result.chapter_id == CHAPTER
    assert result.status == "completed"
    assert result.completed_count == 1
    assert result.total_count == 3
    assert result.seq == 1
    assert board.progress("acc-1")[CHAPTER] == {
        "completed": 1, "skipped": 0, "total": 3, "claimed": False,
    }


def test_report_requires_prerequisites_to_be_completed():
    board = gated()
    with pytest.raises(gate_mod.OnboardError) as exc:
        board.report("acc-1", "char-1", "s2", seq=1, now=NOW)
    assert exc.value.code == "ONBOARD_PREREQ_MISSING"
    assert board.progress("acc-1")[CHAPTER]["completed"] == 0
    assert board.stats()["completions"] == 0


def test_report_rejects_stale_or_repeated_sequence():
    board = gated()
    board.report("acc-1", "char-1", "s1", seq=3, now=NOW)
    with pytest.raises(gate_mod.OnboardError) as exc:
        board.report("acc-1", "char-1", "s1", seq=3, now=NOW)
    assert exc.value.code == "ONBOARD_STALE_SEQ"
    with pytest.raises(gate_mod.OnboardError) as exc:
        board.report("acc-1", "char-1", "s2", seq=2, now=NOW)
    assert exc.value.code == "ONBOARD_STALE_SEQ"
    assert board.stats()["stale_reports"] == 2
    assert board.progress("acc-1")[CHAPTER]["completed"] == 1


def test_report_rejects_unknown_step():
    board = gated()
    with pytest.raises(gate_mod.OnboardError) as exc:
        board.report("acc-1", "char-1", "s99", seq=1, now=NOW)
    assert exc.value.code == "ONBOARD_UNKNOWN_STEP"
    assert board.stats()["completions"] == 0


def test_repeated_completion_is_idempotent():
    board = gated()
    board.report("acc-1", "char-1", "s1", seq=1, now=NOW)
    again = board.report("acc-1", "char-1", "s1", seq=2, now=NOW)
    assert again.status == "duplicate"
    assert again.completed_count == 1
    assert board.stats()["completions"] == 1
    assert board.stats()["duplicates"] == 1
    assert board.progress("acc-1")[CHAPTER]["completed"] == 1


def test_skip_consumes_exactly_one_ticket():
    board = gated()
    board.report("acc-1", "char-1", "s1", seq=1, now=NOW)
    result = board.skip("acc-1", "char-1", "s2", now=NOW)
    assert result.status == "skipped"
    assert result.step_id == "s2"
    assert result.completed_count == 1
    assert board.tickets("acc-1") == 2
    assert board.progress("acc-1")[CHAPTER] == {
        "completed": 1, "skipped": 1, "total": 3, "claimed": False,
    }
    assert board.stats()["skips"] == 1


def test_skip_without_tickets_is_refused():
    board = gate(skip_tickets=1)
    board.define_chapter("ch-2", [
        {"step_id": "a", "requires": []},
        {"step_id": "b", "requires": []},
    ], reward_gold=50)
    board.skip("acc-1", "char-1", "a", now=NOW)
    assert board.tickets("acc-1") == 0
    with pytest.raises(gate_mod.OnboardError) as exc:
        board.skip("acc-1", "char-1", "b", now=NOW)
    assert exc.value.code == "ONBOARD_NO_TICKETS"
    assert board.progress("acc-1")["ch-2"]["skipped"] == 1


def test_skip_does_not_burn_a_ticket_without_prerequisites():
    board = gated()
    with pytest.raises(gate_mod.OnboardError) as exc:
        board.skip("acc-1", "char-1", "s2", now=NOW)
    assert exc.value.code == "ONBOARD_PREREQ_MISSING"
    assert board.tickets("acc-1") == 3
    assert board.progress("acc-1")[CHAPTER]["skipped"] == 0


def test_claim_reward_after_every_step_is_completed():
    board = gated()
    board.report("acc-1", "char-1", "s1", seq=1, now=NOW)
    board.report("acc-1", "char-1", "s2", seq=2, now=NOW)
    board.report("acc-1", "char-1", "s3", seq=3, now=NOW)
    reward = board.claim_reward("acc-1", CHAPTER, now=NOW + 5)
    assert reward.account == "acc-1"
    assert reward.chapter_id == CHAPTER
    assert reward.gold == 100
    assert reward.claimed_at == NOW + 5
    assert board.progress("acc-1")[CHAPTER]["claimed"] is True
    assert board.stats()["rewards"] == 1


def test_claim_reward_twice_is_refused():
    board = gated()
    board.report("acc-1", "char-1", "s1", seq=1, now=NOW)
    board.report("acc-1", "char-1", "s2", seq=2, now=NOW)
    board.report("acc-1", "char-1", "s3", seq=3, now=NOW)
    board.claim_reward("acc-1", CHAPTER, now=NOW)
    with pytest.raises(gate_mod.OnboardError) as exc:
        board.claim_reward("acc-1", CHAPTER, now=NOW + 1)
    assert exc.value.code == "ONBOARD_ALREADY_CLAIMED"
    assert board.stats()["rewards"] == 1


def test_claim_reward_rejects_an_incomplete_chapter():
    board = gated()
    board.report("acc-1", "char-1", "s1", seq=1, now=NOW)
    with pytest.raises(gate_mod.OnboardError) as exc:
        board.claim_reward("acc-1", CHAPTER, now=NOW)
    assert exc.value.code == "ONBOARD_CHAPTER_INCOMPLETE"
    assert board.stats()["rewards"] == 0


def test_reset_clears_progress_but_keeps_issued_rewards():
    board = gated()
    board.report("acc-1", "char-1", "s1", seq=1, now=NOW)
    board.report("acc-1", "char-1", "s2", seq=2, now=NOW)
    board.report("acc-1", "char-1", "s3", seq=3, now=NOW)
    board.claim_reward("acc-1", CHAPTER, now=NOW)
    assert board.reset("acc-1") == 3
    assert board.progress("acc-1")[CHAPTER] == {
        "completed": 0, "skipped": 0, "total": 3, "claimed": True,
    }
    with pytest.raises(gate_mod.OnboardError) as exc:
        board.claim_reward("acc-1", CHAPTER, now=NOW)
    assert exc.value.code == "ONBOARD_ALREADY_CLAIMED"
    again = board.report("acc-1", "char-1", "s1", seq=4, now=NOW)
    assert again.status == "completed"


def test_concurrent_report_of_one_step_keeps_a_single_record():
    board = gated()
    board.report("acc-1", "char-1", "s1", seq=1, now=NOW)
    completed = []
    duplicates = []
    errors = []
    barrier = threading.Barrier(8)

    def worker(seq):
        try:
            barrier.wait(timeout=5)
            result = board.report("acc-1", "char-1", "s2", seq=seq, now=NOW)
            if result.status == "completed":
                completed.append(1)
            else:
                duplicates.append(1)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(2 + index,))
               for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(completed) == 1
    assert len(duplicates) == 7
    assert board.progress("acc-1")[CHAPTER]["completed"] == 2
    assert board.stats()["completions"] == 2


def test_snapshot_is_detached_and_restore_keeps_progress_tickets_and_sequence():
    board = gated()
    board.report("acc-1", "char-1", "s1", seq=1, now=NOW)
    board.skip("acc-1", "char-1", "s2", now=NOW)
    board.top_up_tickets("acc-1", 2)
    assert board.tickets("acc-1") == 4

    state = board.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "chapters", "progress", "tickets",
                             "rewards", "stats"}

    state["progress"].clear()
    state["tickets"].clear()
    assert board.tickets("acc-1") == 4
    assert board.progress("acc-1")[CHAPTER]["completed"] == 1

    clone = gate()
    clone.restore(pristine)
    assert clone.stats()["restores"] == 1
    assert clone.tickets("acc-1") == 4
    assert clone.progress("acc-1")[CHAPTER] == {
        "completed": 1, "skipped": 1, "total": 3, "claimed": False,
    }
    with pytest.raises(gate_mod.OnboardError) as exc:
        clone.report("acc-1", "char-1", "s1", seq=1, now=NOW)
    assert exc.value.code == "ONBOARD_STALE_SEQ"
    assert clone.report("acc-1", "char-1", "s1", seq=2, now=NOW).status == "duplicate"
