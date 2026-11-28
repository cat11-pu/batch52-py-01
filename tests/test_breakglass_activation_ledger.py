import copy

import pytest

import breakglass_activation_ledger as bg

T0 = 1_800_000_000
HOUR = 3600


def ledger(**kwargs):
    return bg.BreakglassActivationLedger(**kwargs)


def activated(**kwargs):
    instance = ledger(**kwargs)
    instance.enroll_account("bg-1", password_version=3, now=T0 - 60)
    record = instance.request_activation(
        "bg-1",
        requester="ops-1",
        approvers=["sec-2", "sec-1"],
        reason="restore database",
        ticket="CHG-9",
        now=T0,
    )
    return instance, record


def test_enroll_creates_sealed_account():
    g = ledger()
    account = g.enroll_account("bg-1", password_version=4, now=T0)
    assert account.account_id == "bg-1"
    assert account.password_version == 4
    assert account.state == "sealed"
    assert account.activation_id is None
    assert account.enrolled_at == T0
    assert account.ever_activated is False
    credential = g.check_credential("bg-1", now=T0)
    assert credential.state == "sealed"
    assert credential.activation_id is None
    assert credential.expires_at is None
    assert credential.forced_password_change is False
    assert [entry.action for entry in g.history("bg-1")] == ["enroll"]
    assert g.stats()["enrolled"] == 1


def test_activation_requires_two_approvers():
    g = ledger()
    g.enroll_account("bg-1", now=T0)
    with pytest.raises(bg.BreakglassError) as exc:
        g.request_activation(
            "bg-1", requester="ops-1", approvers=["sec-1"],
            reason="restore", ticket="CHG-1", now=T0,
        )
    assert exc.value.code == "BG_APPROVERS_INSUFFICIENT"
    with pytest.raises(bg.BreakglassError) as exc:
        g.request_activation(
            "bg-1", requester="ops-1", approvers=[],
            reason="restore", ticket="CHG-1", now=T0,
        )
    assert exc.value.code == "BG_APPROVERS_INSUFFICIENT"
    assert g.failed_attempts("bg-1") == 2
    assert g.active_activation("bg-1", now=T0) is None
    assert g.check_credential("bg-1", now=T0).state == "sealed"


def test_activation_requires_reason_and_ticket():
    g = ledger()
    g.enroll_account("bg-1", now=T0)
    with pytest.raises(bg.BreakglassError) as exc:
        g.request_activation(
            "bg-1", requester="ops-1", approvers=["sec-1", "sec-2"],
            reason="   ", ticket="CHG-1", now=T0,
        )
    assert exc.value.code == "BG_INVALID_INPUT"
    with pytest.raises(bg.BreakglassError) as exc:
        g.request_activation(
            "bg-1", requester="ops-1", approvers=["sec-1", "sec-2"],
            reason="restore", ticket="", now=T0,
        )
    assert exc.value.code == "BG_TICKET_REQUIRED"
    assert g.check_credential("bg-1", now=T0).state == "sealed"
    assert g.stats()["activated"] == 0


def test_activation_for_unknown_account_is_rejected():
    g = ledger()
    with pytest.raises(bg.BreakglassError) as exc:
        g.request_activation(
            "ghost", requester="ops-1", approvers=["sec-1", "sec-2"],
            reason="restore", ticket="CHG-1", now=T0,
        )
    assert exc.value.code == "BG_UNKNOWN_ACCOUNT"
    assert g.stats()["activated"] == 0
    assert g.stats()["rejected"] == 1


def test_successful_activation_sets_window_and_rotation_flag():
    g, activation = activated()
    assert activation.activation_id.startswith("act-")
    assert activation.account_id == "bg-1"
    assert activation.requester == "ops-1"
    assert activation.approvers == ("sec-1", "sec-2")
    assert activation.reason == "restore database"
    assert activation.ticket == "CHG-9"
    assert activation.activated_at == T0
    assert activation.expires_at == T0 + 2 * HOUR
    assert activation.sealed_at is None
    assert activation.forced_password_change is True
    assert g.active_activation("bg-1", now=T0) == activation

    credential = g.check_credential("bg-1", now=T0)
    assert credential.state == "active"
    assert credential.activation_id == activation.activation_id
    assert credential.expires_at == activation.expires_at
    assert credential.forced_password_change is True
    assert g.stats()["activated"] == 1
    assert g.history("bg-1")[-1].action == "activate"


def test_activation_hours_are_configurable():
    g = ledger(activation_hours=8)
    g.enroll_account("bg-1", now=T0)
    activation = g.request_activation(
        "bg-1", requester="ops-1", approvers=["sec-1", "sec-2"],
        reason="restore", ticket="CHG-2", now=T0,
    )
    assert activation.expires_at == T0 + 8 * HOUR


def test_use_while_active_is_queued_for_post_review():
    g, activation = activated()
    record = g.use("bg-1", actor="ops-1", action="restart-service", now=T0 + 60)
    assert record.account_id == "bg-1"
    assert record.activation_id == activation.activation_id
    assert record.actor == "ops-1"
    assert record.action == "restart-service"
    assert record.at == T0 + 60
    assert record.post_review is True
    assert record.reviewed is False
    assert g.pending_reviews(now=T0 + 60) == ("bg-1",)
    assert g.stats()["uses"] == 1
    assert g.history("bg-1")[-1].action == "use"


def test_use_on_sealed_account_is_rejected():
    g = ledger()
    g.enroll_account("bg-1", now=T0)
    with pytest.raises(bg.BreakglassError) as exc:
        g.use("bg-1", actor="ops-1", action="ls", now=T0)
    assert exc.value.code == "BG_SEALED"
    assert g.stats()["uses"] == 0


def test_manual_seal_ends_activation():
    g, activation = activated()
    g.use("bg-1", actor="ops-1", action="restart-service", now=T0 + 60)
    sealed = g.seal("bg-1", actor="mgr-1", now=T0 + 600, note="incident closed")
    assert sealed.activation_id == activation.activation_id
    assert sealed.sealed_at == T0 + 600
    credential = g.check_credential("bg-1", now=T0 + 601)
    assert credential.state == "sealed"
    assert credential.forced_password_change is True
    with pytest.raises(bg.BreakglassError) as exc:
        g.use("bg-1", actor="ops-1", action="ls", now=T0 + 601)
    assert exc.value.code == "BG_SEALED"
    assert g.active_activation("bg-1", now=T0 + 601) is None
    assert g.stats()["sealed"] == 1
    assert g.history("bg-1")[-1].action == "seal"


def test_seal_without_active_activation_is_rejected():
    g = ledger()
    g.enroll_account("bg-1", now=T0)
    with pytest.raises(bg.BreakglassError) as exc:
        g.seal("bg-1", actor="mgr-1", now=T0)
    assert exc.value.code == "BG_NOT_ACTIVE"
    assert g.stats()["sealed"] == 0


def test_failed_attempts_reset_after_successful_activation():
    g = ledger()
    g.enroll_account("bg-1", now=T0)
    for _ in range(2):
        with pytest.raises(bg.BreakglassError):
            g.request_activation(
                "bg-1", requester="ops-1", approvers=["sec-1"],
                reason="restore", ticket="CHG-3", now=T0,
            )
    assert g.failed_attempts("bg-1") == 2
    assert g.cooldown_remaining("bg-1", now=T0) == 0

    g.request_activation(
        "bg-1", requester="ops-1", approvers=["sec-1", "sec-2"],
        reason="restore", ticket="CHG-3", now=T0,
    )
    assert g.failed_attempts("bg-1") == 0
    assert g.cooldown_remaining("bg-1", now=T0) == 0
    assert g.stats()["activated"] == 1


def test_reconcile_seals_expired_activation():
    g, activation = activated()
    deadline = T0 + 2 * HOUR
    assert g.reconcile(deadline - 1) == ()
    assert g.active_activation("bg-1", now=deadline - 1) == activation
    assert g.reconcile(deadline) == ("bg-1",)
    assert g.active_activation("bg-1", now=deadline) is None
    credential = g.check_credential("bg-1", now=deadline)
    assert credential.state == "sealed"
    assert credential.forced_password_change is True
    assert g.stats()["expired_seals"] == 1
    assert g.reconcile(deadline + HOUR) == ()


def test_review_queue_and_completion():
    g, _ = activated()
    g.use("bg-1", actor="ops-1", action="restart-service", now=T0 + 10)
    g.use("bg-1", actor="ops-1", action="rotate-key", now=T0 + 20)
    assert g.pending_reviews(now=T0 + 30) == ("bg-1",)
    assert g.complete_review("bg-1", reviewer="rev-1", now=T0 + 40) == 2
    assert g.pending_reviews(now=T0 + 40) == ()
    assert g.complete_review("bg-1", reviewer="rev-1", now=T0 + 41) == 0
    assert g.history("bg-1")[-1].action == "review"
    assert g.stats()["reviews"] == 2


def test_history_is_capped_per_account():
    g = ledger(audit_cap=3)
    g.enroll_account("bg-1", now=T0)
    g.request_activation(
        "bg-1", requester="ops-1", approvers=["sec-1", "sec-2"],
        reason="restore", ticket="CHG-4", now=T0,
    )
    g.use("bg-1", actor="ops-1", action="restart-service", now=T0 + 10)
    g.seal("bg-1", actor="mgr-1", now=T0 + 20)
    entries = g.history("bg-1")
    assert len(entries) == 3
    assert [entry.action for entry in entries] == ["activate", "use", "seal"]
    assert all(entry.account_id == "bg-1" for entry in entries)
    assert [entry.at for entry in entries] == sorted(entry.at for entry in entries)


def test_snapshot_restore_and_invalid_state():
    g, _ = activated()
    g.use("bg-1", actor="ops-1", action="restart-service", now=T0 + 30)
    state = g.snapshot()
    pristine = copy.deepcopy(state)

    state.clear()
    assert g.check_credential("bg-1", now=T0).state == "active"
    assert g.stats()["uses"] == 1

    clone = ledger()
    clone.restore(pristine)
    assert clone.check_credential("bg-1", now=T0).state == "active"
    assert clone.pending_reviews(now=T0 + 60) == ("bg-1",)
    assert len(clone.history("bg-1")) == 3

    for bad in (None, {}, [], {"version": 2}):
        with pytest.raises(bg.BreakglassError) as exc:
            clone.restore(bad)
        assert exc.value.code == "BG_SNAPSHOT_INVALID"
    assert clone.check_credential("bg-1", now=T0).state == "active"
    assert clone.stats()["uses"] == 1
