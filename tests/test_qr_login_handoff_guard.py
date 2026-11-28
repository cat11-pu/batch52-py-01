import copy
import threading

import pytest

import qr_login_handoff_guard as qrmod

T0 = 1_700_000_000
DESKTOP = "desktop-fp-01"
PHONE = "phone-fp-01"


def new_guard(**kwargs):
    kwargs.setdefault("ttl", 60)
    return qrmod.QrLoginHandoffGuard(**kwargs)


def test_request_ticket_binds_device_and_expiry():
    guard = new_guard()
    ticket = guard.request_ticket(DESKTOP, now=T0)
    assert ticket.ticket_id
    assert ticket.device_fingerprint == DESKTOP
    assert ticket.created_at == T0
    assert ticket.expires_at == T0 + 60
    assert ticket.state == "pending"
    assert guard.state_of(ticket.ticket_id) == "pending"
    assert guard.stats()["requested"] == 1


def test_request_ticket_requires_a_device_fingerprint():
    guard = new_guard()
    for fingerprint in ("", "   ", None):
        with pytest.raises(qrmod.QrLoginError) as exc:
            guard.request_ticket(fingerprint, now=T0)
        assert exc.value.code == "invalid_request"
    assert guard.stats()["requested"] == 0


def test_pending_quota_per_device():
    guard = new_guard(max_pending_per_device=2)
    first = guard.request_ticket(DESKTOP, now=T0)
    second = guard.request_ticket(DESKTOP, now=T0 + 1)
    with pytest.raises(qrmod.QrLoginError) as exc:
        guard.request_ticket(DESKTOP, now=T0 + 2)
    assert exc.value.code == "too_many_pending"
    guard.cancel(first.ticket_id, now=T0 + 3)
    third = guard.request_ticket(DESKTOP, now=T0 + 4)
    assert third.ticket_id not in (first.ticket_id, second.ticket_id)


def test_scan_moves_ticket_to_scanned():
    guard = new_guard()
    ticket = guard.request_ticket(DESKTOP, now=T0)
    assert guard.scan(ticket.ticket_id, PHONE, now=T0 + 1) == "scanned"
    assert guard.state_of(ticket.ticket_id) == "scanned"
    assert guard.stats()["scanned"] == 1


def test_scan_unknown_ticket_raises():
    guard = new_guard()
    with pytest.raises(qrmod.QrLoginError) as exc:
        guard.scan("qr-does-not-exist", PHONE, now=T0)
    assert exc.value.code == "unknown_ticket"


def test_confirm_without_scan_is_refused():
    guard = new_guard()
    ticket = guard.request_ticket(DESKTOP, now=T0)
    with pytest.raises(qrmod.QrLoginError) as exc:
        guard.confirm(ticket.ticket_id, PHONE, "user-42", now=T0 + 1)
    assert exc.value.code == "not_scanned"
    assert guard.state_of(ticket.ticket_id) == "pending"


def test_confirm_from_another_phone_is_refused():
    guard = new_guard()
    ticket = guard.request_ticket(DESKTOP, now=T0)
    guard.scan(ticket.ticket_id, PHONE, now=T0 + 1)
    with pytest.raises(qrmod.QrLoginError) as exc:
        guard.confirm(ticket.ticket_id, "phone-fp-99", "user-42", now=T0 + 2)
    assert exc.value.code == "wrong_device"
    assert guard.state_of(ticket.ticket_id) == "scanned"
    status = guard.confirm(ticket.ticket_id, PHONE, "user-42", now=T0 + 3)
    assert status.state == "confirmed"


def test_confirm_returns_confirmed_status():
    guard = new_guard()
    ticket = guard.request_ticket(DESKTOP, now=T0)
    guard.scan(ticket.ticket_id, PHONE, now=T0 + 1)
    status = guard.confirm(ticket.ticket_id, PHONE, "user-42", now=T0 + 2)
    assert status.ticket_id == ticket.ticket_id
    assert status.state == "confirmed"
    assert status.code == "ok"
    assert status.session_ticket is None
    assert guard.state_of(ticket.ticket_id) == "confirmed"
    assert guard.stats()["confirmed"] == 1


def test_second_confirm_is_refused():
    guard = new_guard()
    ticket = guard.request_ticket(DESKTOP, now=T0)
    guard.scan(ticket.ticket_id, PHONE, now=T0 + 1)
    guard.confirm(ticket.ticket_id, PHONE, "user-42", now=T0 + 2)
    with pytest.raises(qrmod.QrLoginError) as exc:
        guard.confirm(ticket.ticket_id, PHONE, "user-42", now=T0 + 3)
    assert exc.value.code == "already_confirmed"


def test_poll_before_confirm_reports_scanned_without_ticket():
    guard = new_guard()
    ticket = guard.request_ticket(DESKTOP, now=T0)
    guard.scan(ticket.ticket_id, PHONE, now=T0 + 1)
    status = guard.poll(ticket.ticket_id, DESKTOP, now=T0 + 2)
    assert status.state == "scanned"
    assert status.code == "scanned"
    assert status.session_ticket is None
    assert guard.stats()["delivered"] == 0


def test_poll_after_confirm_delivers_a_session_ticket():
    guard = new_guard()
    ticket = guard.request_ticket(DESKTOP, now=T0)
    guard.scan(ticket.ticket_id, PHONE, now=T0 + 1)
    guard.confirm(ticket.ticket_id, PHONE, "user-42", now=T0 + 2)
    status = guard.poll(ticket.ticket_id, DESKTOP, now=T0 + 3)
    assert status.state == "confirmed"
    assert status.code == "ok"
    assert isinstance(status.session_ticket, str) and status.session_ticket
    assert guard.stats()["delivered"] == 1


def test_cancel_by_desktop_marks_the_ticket_cancelled():
    guard = new_guard()
    ticket = guard.request_ticket(DESKTOP, now=T0)
    status = guard.cancel(ticket.ticket_id, now=T0 + 1)
    assert status.state == "cancelled"
    assert status.code == "cancelled"
    assert guard.state_of(ticket.ticket_id) == "cancelled"
    with pytest.raises(qrmod.QrLoginError) as exc:
        guard.confirm(ticket.ticket_id, PHONE, "user-42", now=T0 + 2)
    assert exc.value.code == "cancelled"
    assert guard.stats()["cancelled"] == 1


def test_purge_expired_marks_ticket_expired():
    guard = new_guard(ttl=10)
    ticket = guard.request_ticket(DESKTOP, now=T0)
    assert guard.purge_expired(now=T0 + 10) == 1
    assert guard.purge_expired(now=T0 + 10) == 0
    assert guard.state_of(ticket.ticket_id) == "expired"
    status = guard.poll(ticket.ticket_id, DESKTOP, now=T0 + 11)
    assert status.state == "expired"
    assert status.session_ticket is None
    assert guard.stats()["expired"] == 1


def test_snapshot_is_detached_and_restore_roundtrips():
    guard = new_guard()
    ticket = guard.request_ticket(DESKTOP, now=T0)
    guard.scan(ticket.ticket_id, PHONE, now=T0 + 1)
    guard.confirm(ticket.ticket_id, PHONE, "user-42", now=T0 + 2)
    state = guard.snapshot()
    assert set(state) == {"version", "tickets", "stats"}
    pristine = copy.deepcopy(state)
    state["tickets"].clear()
    state["stats"]["confirmed"] = 99
    assert guard.stats()["confirmed"] == 1
    clone = new_guard()
    clone.restore(pristine)
    assert clone.state_of(ticket.ticket_id) == "confirmed"
    assert clone.stats()["confirmed"] == 1
    status = clone.poll(ticket.ticket_id, DESKTOP, now=T0 + 3)
    assert status.state == "confirmed"
    assert status.session_ticket


def test_concurrent_confirm_has_a_single_winner():
    guard = new_guard()
    ticket = guard.request_ticket(DESKTOP, now=T0)
    guard.scan(ticket.ticket_id, PHONE, now=T0 + 1)
    winners = []
    losers = []
    errors = []
    barrier = threading.Barrier(8)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            winners.append(guard.confirm(ticket.ticket_id, PHONE, "user-%d" % index,
                                         now=T0 + 2).session_ticket)
        except qrmod.QrLoginError as exc:
            losers.append(exc.code)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(winners) == 1
    assert losers == ["already_confirmed"] * 7
    assert guard.stats()["confirmed"] == 1
