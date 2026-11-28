import copy
import json
from datetime import datetime, timedelta

import pytest

import number_rebind_quarantine as nr

NOW = "2026-11-28T09:00:00+00:00"
OLD = "+8613800138000"
NEW = "+8613800138001"
OTHER = "+8613900139000"
SECOND_NEW = "+8613900139001"
FOREIGN = "+14155550100"
OLD_CODE = "111111"
NEW_CODE = "222222"


def at(seconds):
    return (datetime.fromisoformat(NOW) + timedelta(seconds=seconds)).isoformat()


def quarantine(**kwargs):
    return nr.NumberRebindQuarantine(**kwargs)


def provision(reg, *, account="acc-1", number=OLD, now=NOW):
    return reg.provision_number(account=account, number=number, now=now)


def request(reg, *, account="acc-1", old=OLD, new=NEW,
            old_code=OLD_CODE, new_code=NEW_CODE, now=NOW):
    return reg.request_rebind(account=account, old_number=old, new_number=new,
                              old_code=old_code, new_code=new_code, now=now)


def to_quarantine(reg, *, account="acc-1", old=OLD, new=NEW,
                  old_code=OLD_CODE, new_code=NEW_CODE, now=NOW):
    ticket = request(reg, account=account, old=old, new=new,
                     old_code=old_code, new_code=new_code, now=now)
    reg.confirm_old_number(ticket_id=ticket.ticket_id, code=old_code, now=now)
    return reg.verify_new_number(ticket_id=ticket.ticket_id, code=new_code, now=now)


def test_request_creates_ticket_with_hashed_codes():
    reg = quarantine()
    provision(reg)
    ticket = request(reg)
    assert ticket.state == "requested"
    assert ticket.ticket_id == "rb-0001"
    assert ticket.risk_level == "standard"
    assert ticket.effective_at is None
    assert ticket.cancelled_reason is None
    dumped = json.dumps(reg.snapshot(), ensure_ascii=False)
    assert OLD_CODE not in dumped
    assert NEW_CODE not in dumped
    assert reg.stats()["requested"] == 1


def test_request_rejects_malformed_numbers_and_codes():
    reg = quarantine()
    provision(reg)
    bad = [
        dict(new="86138001380"),
        dict(new="+86 138 0013 8001"),
        dict(new="+86138001380012000"),
        dict(new=OLD),
        dict(new=NEW, new_code="12345"),
        dict(new=NEW, old_code="abcdef"),
        dict(new=NEW, new_code="0000000"),
    ]
    for override in bad:
        with pytest.raises(nr.NumberRebindError) as exc:
            request(reg, **override)
        assert exc.value.code == "NUMBER_INVALID"
    assert reg.stats()["requested"] == 0


def test_request_requires_current_owner_of_old_number():
    reg = quarantine()
    provision(reg)
    with pytest.raises(nr.NumberRebindError) as exc:
        request(reg, old=OTHER)
    assert exc.value.code == "NUMBER_NOT_OWNED"
    assert reg.records_for_account("acc-1") == []


def test_second_open_ticket_is_refused():
    reg = quarantine()
    provision(reg)
    request(reg)
    with pytest.raises(nr.NumberRebindError) as exc:
        request(reg, new="+8613800138002")
    assert exc.value.code == "REBIND_ALREADY_PENDING"
    assert len(reg.records_for_account("acc-1")) == 1


def test_confirm_requires_state_and_correct_code():
    reg = quarantine()
    provision(reg)
    ticket = request(reg)
    with pytest.raises(nr.NumberRebindError) as exc:
        reg.verify_new_number(ticket_id=ticket.ticket_id, code=NEW_CODE, now=NOW)
    assert exc.value.code == "REBIND_STATE_INVALID"
    with pytest.raises(nr.NumberRebindError) as exc:
        reg.confirm_old_number(ticket_id=ticket.ticket_id, code="999999", now=NOW)
    assert exc.value.code == "REBIND_CODE_INVALID"
    assert reg.ticket_status(ticket.ticket_id).state == "requested"
    confirmed = reg.confirm_old_number(ticket_id=ticket.ticket_id, code=OLD_CODE, now=NOW)
    assert confirmed.state == "old_confirmed"
    assert reg.stats()["confirmed"] == 1
    assert reg.stats()["code_failures"] == 1


def test_verify_sets_effective_instant_from_server_clock():
    reg = quarantine()
    provision(reg)
    ticket = request(reg)
    reg.confirm_old_number(ticket_id=ticket.ticket_id, code=OLD_CODE, now=NOW)
    with pytest.raises(nr.NumberRebindError) as exc:
        reg.verify_new_number(ticket_id=ticket.ticket_id, code="000000", now=NOW)
    assert exc.value.code == "REBIND_CODE_INVALID"
    quarantined = reg.verify_new_number(ticket_id=ticket.ticket_id, code=NEW_CODE, now=NOW)
    assert quarantined.state == "quarantine"
    assert quarantined.effective_at == at(86400)
    assert quarantined.risk_level == "standard"
    assert reg.stats()["verified"] == 1


def test_cross_country_rebind_uses_longer_quarantine():
    reg = quarantine()
    provision(reg)
    ticket = request(reg, new=FOREIGN)
    assert ticket.risk_level == "high"
    reg.confirm_old_number(ticket_id=ticket.ticket_id, code=OLD_CODE, now=NOW)
    quarantined = reg.verify_new_number(ticket_id=ticket.ticket_id, code=NEW_CODE, now=NOW)
    assert quarantined.effective_at == at(259200)


def test_new_number_is_not_a_login_factor_during_quarantine():
    reg = quarantine()
    provision(reg)
    to_quarantine(reg)
    decision = reg.check_login_factor(NEW, now=NOW)
    assert decision.usable is False
    assert decision.role == "none"
    assert decision.reason == "quarantine_hold"
    assert decision.account is None


def test_clock_switches_factor_before_reaper_runs():
    reg = quarantine()
    provision(reg)
    to_quarantine(reg)
    assert reg.stats()["effective"] == 0
    old_decision = reg.check_login_factor(OLD, now=at(86400))
    new_decision = reg.check_login_factor(NEW, now=at(86400))
    assert old_decision.usable is False
    assert old_decision.reason == "rebind_effective"
    assert new_decision.usable is True
    assert new_decision.role == "login"
    assert new_decision.account == "acc-1"
    assert reg.active_number("acc-1", now=at(86400)) == NEW


def test_apply_due_rebinds_is_idempotent():
    reg = quarantine()
    provision(reg)
    to_quarantine(reg)
    assert reg.apply_due_rebinds(now=NOW) == 0
    assert reg.apply_due_rebinds(now=at(86400)) == 1
    assert reg.apply_due_rebinds(now=at(86400)) == 0
    assert reg.ticket_status("rb-0001").state == "effective"
    assert reg.active_number("acc-1", now=at(86400)) == NEW
    assert reg.number_available(OLD, now=at(86400)) is True
    assert reg.stats()["effective"] == 1


def test_number_hold_blocks_other_accounts_until_cancelled():
    reg = quarantine()
    provision(reg)
    provision(reg, account="acc-2", number=OTHER)
    ticket = to_quarantine(reg)
    with pytest.raises(nr.NumberRebindError) as exc:
        request(reg, account="acc-2", old=OTHER, new=NEW)
    assert exc.value.code == "NUMBER_OCCUPIED"
    reg.cancel_rebind(ticket_id=ticket.ticket_id, reason="changed_mind", now=NOW)
    assert reg.number_available(NEW, now=NOW) is True
    replacement = request(reg, account="acc-2", old=OTHER, new=NEW)
    assert replacement.state == "requested"


def test_cancel_refuses_effective_ticket_and_is_one_shot():
    reg = quarantine()
    provision(reg)
    provision(reg, account="acc-2", number=OTHER)
    live = to_quarantine(reg)
    reg.apply_due_rebinds(now=at(86400))
    with pytest.raises(nr.NumberRebindError) as exc:
        reg.cancel_rebind(ticket_id=live.ticket_id, reason="too_late", now=at(86400))
    assert exc.value.code == "REBIND_STATE_INVALID"
    pending = request(reg, account="acc-2", old=OTHER, new=SECOND_NEW)
    cancelled = reg.cancel_rebind(ticket_id=pending.ticket_id,
                                 reason="user_changed_mind", now=NOW)
    assert cancelled.state == "cancelled"
    assert cancelled.cancelled_reason == "user_changed_mind"
    with pytest.raises(nr.NumberRebindError) as exc:
        reg.cancel_rebind(ticket_id=pending.ticket_id, reason="again", now=NOW)
    assert exc.value.code == "REBIND_STATE_INVALID"
    assert reg.stats()["cancelled"] == 1


def test_repeated_wrong_codes_cancel_ticket():
    reg = quarantine(max_code_attempts=3)
    provision(reg)
    ticket = request(reg)
    for wrong in ("000000", "000001"):
        with pytest.raises(nr.NumberRebindError) as exc:
            reg.confirm_old_number(ticket_id=ticket.ticket_id, code=wrong, now=NOW)
        assert exc.value.code == "REBIND_CODE_INVALID"
    with pytest.raises(nr.NumberRebindError) as exc:
        reg.confirm_old_number(ticket_id=ticket.ticket_id, code="000002", now=NOW)
    assert exc.value.code == "REBIND_ATTEMPTS_EXCEEDED"
    status = reg.ticket_status(ticket.ticket_id)
    assert status.state == "cancelled"
    assert status.cancelled_reason == "attempts_exceeded"
    with pytest.raises(nr.NumberRebindError) as exc:
        reg.confirm_old_number(ticket_id=ticket.ticket_id, code=OLD_CODE, now=NOW)
    assert exc.value.code == "REBIND_STATE_INVALID"
    assert reg.number_available(NEW, now=NOW) is True


def test_pending_cap_counts_all_accounts():
    reg = quarantine(max_pending_total=1)
    provision(reg)
    provision(reg, account="acc-2", number=OTHER)
    request(reg)
    with pytest.raises(nr.NumberRebindError) as exc:
        request(reg, account="acc-2", old=OTHER, new=SECOND_NEW)
    assert exc.value.code == "REBIND_CAPACITY_EXCEEDED"
    assert len(reg.records_for_account("acc-2")) == 0


def test_snapshot_is_detached_and_restore_validates():
    reg = quarantine()
    provision(reg)
    ticket = request(reg)
    reg.confirm_old_number(ticket_id=ticket.ticket_id, code=OLD_CODE, now=NOW)
    state = reg.snapshot()
    assert set(state) == {"version", "tickets", "active", "holds", "stats"}
    pristine = copy.deepcopy(state)
    state["stats"]["requested"] = 99
    assert reg.stats()["requested"] == 1

    clone = quarantine()
    clone.restore(pristine)
    assert clone.ticket_status(ticket.ticket_id).state == "old_confirmed"
    assert clone.active_number("acc-1", now=NOW) == OLD

    for bad in (None, {}, {"version": 2, "tickets": []}):
        with pytest.raises(nr.NumberRebindError) as exc:
            clone.restore(bad)
        assert exc.value.code == "NUMBER_SNAPSHOT_INVALID"
    assert clone.stats()["requested"] == 1
