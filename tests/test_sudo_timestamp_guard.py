import copy
import threading

import pytest

import sudo_timestamp_guard as tg

TTY = "tty:/dev/pts/3"
HOST = "web-01"


def guard(**kwargs):
    return tg.SudoTimestampGuard(**kwargs)


def prepared(**kwargs):
    instance = guard(**kwargs)
    instance.issue_ticket("ops", key=TTY, host=HOST, now=1000)
    return instance


def empty_stats(**overrides):
    counters = {"tickets": 0, "issued": 0, "checked": 0, "expired": 0,
                "failures": 0, "restores": 0}
    counters.update(overrides)
    return counters


def test_issue_ticket_fields_and_ttl():
    g = guard(ttl=300)
    ticket = g.issue_ticket("ops", key=TTY, host=HOST, now=1000)
    assert ticket == tg.Ticket(user="ops", key=TTY, host=HOST, policy_version=1,
                               issued_at=1000, expires_at=1300)
    assert g.tickets("ops") == (ticket,)
    assert g.policy_version() == 1
    assert g.stats() == empty_stats(tickets=1, issued=1)


def test_issue_ticket_validates_user_key_host_and_ttl():
    g = guard()
    bad_requests = (
        dict(user="", key=TTY, host=HOST),
        dict(user="a b", key=TTY, host=HOST),
        dict(user="a/b", key=TTY, host=HOST),
        dict(user=None, key=TTY, host=HOST),
        dict(user="ops", key="pts/3", host=HOST),
        dict(user="ops", key="tty:", host=HOST),
        dict(user="ops", key="tty:/dev/pts/3 x", host=HOST),
        dict(user="ops", key=42, host=HOST),
        dict(user="ops", key=TTY, host=""),
        dict(user="ops", key=TTY, host="web 01"),
        dict(user="ops", key=TTY, host=None),
    )
    for request in bad_requests:
        user = request.pop("user")
        with pytest.raises(tg.SudoTimestampError) as refused:
            g.issue_ticket(user, now=1000, **request)
        assert refused.value.code in ("SUDO_USER_INVALID", "SUDO_KEY_INVALID",
                                      "SUDO_HOST_INVALID")

    for bad_ttl in (0, -1, "300"):
        with pytest.raises(tg.SudoTimestampError) as refused:
            g.issue_ticket("ops", key=TTY, host=HOST, ttl=bad_ttl, now=1000)
        assert refused.value.code == "SUDO_TTL_INVALID"
    assert g.stats() == empty_stats()


def test_check_valid_ticket_reports_remaining():
    g = prepared()
    verdict = g.check_ticket("ops", TTY, host=HOST, now=1100)
    assert verdict == tg.TicketVerdict(status="VALID",
                                       ticket=g.tickets("ops")[0], remaining=200)
    assert g.stats()["checked"] == 1

    fresh = g.check_ticket("ops", TTY, host=HOST, now=1299)
    assert (fresh.status, fresh.remaining) == ("VALID", 1)


def test_check_unknown_ticket():
    g = guard()
    verdict = g.check_ticket("ops", TTY, host=HOST, now=1000)
    assert (verdict.status, verdict.ticket, verdict.remaining) == ("NO_TICKET", None, 0)
    assert g.stats()["checked"] == 0


def test_check_expired_ticket_removes_it():
    g = prepared(ttl=300)
    verdict = g.check_ticket("ops", TTY, host=HOST, now=1300)
    assert (verdict.status, verdict.ticket, verdict.remaining) == ("EXPIRED", None, 0)
    assert g.tickets("ops") == ()
    assert g.stats()["expired"] == 1

    again = g.check_ticket("ops", TTY, host=HOST, now=1301)
    assert again.status == "NO_TICKET"


def test_check_host_mismatch_invalidates_ticket():
    g = prepared()
    verdict = g.check_ticket("ops", TTY, host="web-02", now=1100)
    assert (verdict.status, verdict.ticket, verdict.remaining) == (
        "HOST_MISMATCH", None, 0)
    assert g.tickets("ops") == ()

    again = g.check_ticket("ops", TTY, host=HOST, now=1100)
    assert again.status == "NO_TICKET"


def test_clear_key_and_clear_user():
    g = guard()
    g.issue_ticket("ops", key="tty:/dev/pts/3", host=HOST, now=1000)
    g.issue_ticket("ops", key="tty:/dev/pts/4", host=HOST, now=1000)
    g.issue_ticket("dev", key="ppid:4821", host="web-02", now=1000)

    assert g.clear_key("ops", "tty:/dev/pts/3") is True
    assert g.clear_key("ops", "tty:/dev/pts/3") is False
    assert g.clear_user("ops") == 1
    assert g.clear_user("nobody") == 0
    assert g.tickets("ops") == ()
    assert len(g.tickets("dev")) == 1
    assert g.stats()["tickets"] == 1


def test_policy_version_starts_and_bumps():
    g = guard()
    assert g.policy_version() == 1
    assert g.bump_policy_version() == 2
    assert g.bump_policy_version() == 3
    assert g.policy_version() == 3

    ticket = g.issue_ticket("ops", key=TTY, host=HOST, now=1000)
    assert ticket.policy_version == 3


def test_record_failure_counts_and_caps():
    g = guard(max_failures=3, cooldown=60)
    first = g.record_failure("ops", TTY, host=HOST, now=100)
    assert first == tg.FailureState(user="ops", key=TTY, count=1, locked_until=None)
    assert g.record_failure("ops", TTY, host=HOST, now=110).count == 2

    third = g.record_failure("ops", TTY, host=HOST, now=130)
    assert (third.count, third.locked_until) == (3, 190)
    assert g.failure_state("ops", TTY) == third
    assert g.stats()["failures"] == 3


def test_repeated_failure_does_not_extend_cooldown():
    g = guard(max_failures=2, cooldown=60)
    g.record_failure("ops", TTY, host=HOST, now=100)
    locked = g.record_failure("ops", TTY, host=HOST, now=120)
    assert (locked.count, locked.locked_until) == (2, 180)

    again = g.record_failure("ops", TTY, host=HOST, now=150)
    assert (again.count, again.locked_until) == (2, 180)
    assert g.stats()["failures"] == 3


def test_reset_failures_clears_state():
    g = guard(max_failures=1, cooldown=60)
    g.record_failure("ops", TTY, host=HOST, now=100)
    assert g.failure_state("ops", TTY).count == 1

    cleared = g.reset_failures("ops", TTY)
    assert cleared == tg.FailureState(user="ops", key=TTY, count=0, locked_until=None)
    assert g.failure_state("ops", TTY).count == 0
    after = g.record_failure("ops", TTY, host=HOST, now=120)
    assert (after.count, after.locked_until) == (1, 180)


def test_tickets_listing_sorted_per_user():
    g = guard()
    g.issue_ticket("ops", key="tty:/dev/pts/4", host=HOST, now=1000)
    g.issue_ticket("ops", key="ppid:4821", host=HOST, now=1000)
    g.issue_ticket("ops", key="tty:/dev/pts/3", host=HOST, now=1000)
    assert [ticket.key for ticket in g.tickets("ops")] == [
        "ppid:4821", "tty:/dev/pts/3", "tty:/dev/pts/4"]
    assert g.tickets("nobody") == ()
    assert g.stats()["tickets"] == 3


def test_snapshot_is_detached_and_restore_roundtrips():
    g = prepared(ttl=300)
    g.record_failure("dev", "ppid:4821", host="web-02", now=1000)

    state = g.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "policy_version", "tickets", "failures",
                             "stats"}
    state["tickets"].clear()
    state["failures"].clear()
    state["stats"]["issued"] = 99
    assert g.stats()["tickets"] == 1
    assert g.stats()["issued"] == 1
    assert g.tickets("ops") != ()

    clone = guard()
    clone.restore(pristine)
    assert clone.policy_version() == 1
    assert clone.tickets("ops") == g.tickets("ops")
    assert clone.failure_state("dev", "ppid:4821").count == 1
    verdict = clone.check_ticket("ops", TTY, host=HOST, now=1200)
    assert (verdict.status, verdict.remaining) == ("VALID", 100)
    assert clone.stats() == empty_stats(tickets=1, issued=1, checked=1, failures=1,
                                        restores=1)


def test_restore_rejects_malformed_state():
    g = prepared()
    g.record_failure("dev", "ppid:4821", host="web-02", now=1000)
    good = g.snapshot()
    good_stats = good["stats"]
    good_tickets = good["tickets"]
    good_failures = good["failures"]

    bad_states = [
        None,
        {},
        {"version": 2, "policy_version": 1, "tickets": good_tickets,
         "failures": good_failures, "stats": good_stats},
        {"version": 1, "policy_version": 0, "tickets": {}, "failures": {},
         "stats": good_stats},
        {"version": 1, "policy_version": 1, "tickets": [], "failures": {},
         "stats": good_stats},
        {"version": 1, "policy_version": 1, "tickets": {"ops": []}, "failures": {},
         "stats": good_stats},
        {"version": 1, "policy_version": 1,
         "tickets": {"ops": {TTY: {"user": "ops", "key": TTY, "host": "",
                                   "policy_version": 1, "issued_at": 1,
                                   "expires_at": 2}}},
         "failures": {}, "stats": good_stats},
        {"version": 1, "policy_version": 1,
         "tickets": {"ops": {TTY: {"user": "ops", "key": TTY, "host": HOST,
                                   "policy_version": 1, "issued_at": 5,
                                   "expires_at": 5}}},
         "failures": {}, "stats": good_stats},
        {"version": 1, "policy_version": 1, "tickets": {},
         "failures": {"ops": {TTY: {"user": "ops", "key": TTY, "count": -1,
                                    "locked_until": None}}},
         "stats": good_stats},
        {"version": 1, "policy_version": 1, "tickets": good_tickets,
         "failures": good_failures, "stats": {"issued": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(tg.SudoTimestampError) as refused:
            g.restore(bad)
        assert refused.value.code == "SUDO_SNAPSHOT_INVALID"

    assert g.stats() == empty_stats(tickets=1, issued=1, failures=1)
    assert g.tickets("ops") != ()


def test_concurrent_issue_and_check_keep_tickets_consistent():
    g = guard(ttl=1000)
    errors = []

    def worker(slot):
        try:
            for step in range(50):
                user = "u%d" % (slot % 4)
                key = "tty:/dev/pts/%d" % (slot * 50 + step)
                g.issue_ticket(user, key=key, host=HOST, now=1000)
                g.check_ticket(user, key, host=HOST, now=1000)
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(slot,)) for slot in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    for index in range(4):
        assert len(g.tickets("u%d" % index)) == 100
    assert g.stats()["tickets"] == 400
    assert g.stats()["issued"] == 400
    assert g.stats()["checked"] == 400
    assert g.stats()["expired"] == 0
