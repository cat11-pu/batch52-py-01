import copy
import threading

import pytest

import idle_offline_ledger as idle

NOW = 1_700_000_000


def ledger(**kwargs):
    return idle.IdleOfflineLedger(**kwargs)


def settled(**kwargs):
    book = ledger(**kwargs)
    book.heartbeat("acc-1", now=NOW)
    book.settle_offline("acc-1", "sess-1", now=NOW + 5400)
    return book


def test_heartbeat_returns_previous_mark_and_books_nothing():
    book = ledger()
    assert book.heartbeat("acc-1", now=NOW) == 0
    assert book.heartbeat("acc-1", now=NOW + 30) == NOW
    assert book.stats()["heartbeats"] == 2
    assert book.pending("acc-1") == {"gold": 0, "material": 0}


def test_settlement_uses_server_time_and_ignores_client_report():
    book = ledger()
    book.heartbeat("acc-1", now=NOW)
    out = book.settle_offline("acc-1", "sess-1", now=NOW + 5400,
                              reported_minutes=5)
    assert out.account == "acc-1"
    assert out.session_id == "sess-1"
    assert out.minutes == 90
    assert out.gold == 900
    assert out.material == 180
    assert out.total_gold == 900
    assert out.total_material == 180
    assert book.pending("acc-1") == {"gold": 900, "material": 180}


def test_settlement_clamps_offline_duration_to_the_cap():
    book = ledger()
    book.heartbeat("acc-1", now=NOW)
    out = book.settle_offline("acc-1", "sess-1", now=NOW + 172800)
    assert out.minutes == 720
    assert out.gold == 7200
    assert out.material == 1440


def test_repeated_settlement_for_same_session_is_not_double_booked():
    book = ledger()
    book.heartbeat("acc-1", now=NOW)
    first = book.settle_offline("acc-1", "sess-1", now=NOW + 5400)
    second = book.settle_offline("acc-1", "sess-1", now=NOW + 7200)
    assert second.minutes == first.minutes == 90
    assert second.gold == 900
    assert book.pending("acc-1")["gold"] == 900
    assert book.stats()["settlements"] == 1
    assert book.stats()["settlement_replays"] == 1


def test_settlement_rejects_blank_account_or_session():
    book = ledger()
    with pytest.raises(idle.IdleError) as exc:
        book.settle_offline("acc-1", "", now=NOW)
    assert exc.value.code == "IDLE_INVALID_REQUEST"
    with pytest.raises(idle.IdleError) as exc:
        book.settle_offline("", "sess-1", now=NOW)
    assert exc.value.code == "IDLE_INVALID_REQUEST"
    with pytest.raises(idle.IdleError) as exc:
        book.heartbeat("   ", now=NOW)
    assert exc.value.code == "IDLE_INVALID_REQUEST"
    assert book.stats()["settlements"] == 0
    assert book.stats()["heartbeats"] == 0


def test_claim_moves_pending_balance_into_the_warehouse():
    book = settled()
    record = book.claim("acc-1", "sess-1")
    assert record.account == "acc-1"
    assert record.session_id == "sess-1"
    assert record.applied is True
    assert record.gold_stored == 900
    assert record.material_stored == 180
    assert record.gold_mailed == 0
    assert record.material_mailed == 0
    assert book.pending("acc-1") == {"gold": 0, "material": 0}
    assert book.account_view("acc-1")["warehouse_gold"] == 900
    assert book.account_view("acc-1")["warehouse_material"] == 180
    assert book.mailbox("acc-1") == []


def test_claim_is_idempotent_per_session():
    book = settled()
    first = book.claim("acc-1", "sess-1")
    second = book.claim("acc-1", "sess-1")
    assert first.applied is True
    assert second.applied is False
    assert second.gold_stored == 900
    assert second.material_stored == 180
    assert book.account_view("acc-1")["warehouse_gold"] == 900
    assert book.stats()["claims"] == 1
    assert book.stats()["claim_replays"] == 1


def test_claim_of_unknown_session_is_refused():
    book = settled()
    with pytest.raises(idle.IdleError) as exc:
        book.claim("acc-1", "sess-ghost")
    assert exc.value.code == "IDLE_UNKNOWN_SESSION"
    assert book.stats()["claims"] == 0
    assert book.pending("acc-1")["gold"] == 900


def test_warehouse_cap_limits_what_is_stored():
    book = ledger(warehouse_capacity=100)
    book.heartbeat("acc-1", now=NOW)
    book.settle_offline("acc-1", "sess-1", now=NOW + 5400)
    record = book.claim("acc-1", "sess-1")
    assert record.gold_stored == 100
    assert record.material_stored == 180
    assert book.account_view("acc-1")["warehouse_gold"] == 100
    assert book.pending("acc-1")["gold"] == 0
    assert book.capacity_remaining("acc-1") == 0


def test_accounts_do_not_share_pending_or_warehouse():
    book = ledger()
    book.heartbeat("acc-1", now=NOW)
    book.heartbeat("acc-2", now=NOW)
    book.settle_offline("acc-1", "sess-1", now=NOW + 600)
    assert book.pending("acc-1")["gold"] == 100
    assert book.pending("acc-2")["gold"] == 0
    assert book.account_view("acc-2")["warehouse_gold"] == 0
    assert book.capacity_remaining("acc-2") == 5000
    assert book.mailbox("acc-2") == []


def test_snapshot_is_detached_from_live_state():
    book = settled()
    state = book.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "accounts", "sessions", "ledger", "stats"}

    state["accounts"].clear()
    state["sessions"].clear()
    state["stats"]["claims"] = 999
    assert book.pending("acc-1")["gold"] == 900
    assert book.stats()["claims"] == 0


def test_restore_roundtrip_keeps_pending_and_claim_idempotency():
    book = settled()
    book.claim("acc-1", "sess-1")
    pristine = copy.deepcopy(book.snapshot())

    clone = ledger()
    clone.restore(pristine)
    assert clone.stats()["restores"] == 1
    assert clone.pending("acc-1") == {"gold": 0, "material": 0}
    assert clone.account_view("acc-1")["warehouse_gold"] == 900
    replay = clone.claim("acc-1", "sess-1")
    assert replay.applied is False
    assert replay.gold_stored == 900
    assert clone.account_view("acc-1")["warehouse_gold"] == 900


def test_claim_only_consumes_the_pending_of_its_own_session():
    book = ledger()
    book.heartbeat("acc-1", now=NOW)
    book.settle_offline("acc-1", "sess-1", now=NOW + 600)
    book.settle_offline("acc-1", "sess-2", now=NOW + 1200)
    assert book.pending("acc-1")["gold"] == 200
    first = book.claim("acc-1", "sess-1")
    assert first.gold_stored == 100
    assert book.pending("acc-1")["gold"] == 100
    second = book.claim("acc-1", "sess-2")
    assert second.gold_stored == 100
    assert book.pending("acc-1")["gold"] == 0
    assert book.account_view("acc-1")["warehouse_gold"] == 200


def test_concurrent_claim_applies_exactly_once():
    book = settled()
    applied = []
    replayed = []
    errors = []
    barrier = threading.Barrier(8)

    def worker():
        try:
            barrier.wait(timeout=5)
            record = book.claim("acc-1", "sess-1")
            if record.applied:
                applied.append(1)
            else:
                replayed.append(1)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(applied) == 1
    assert len(replayed) == 7
    assert book.account_view("acc-1")["warehouse_gold"] == 900
    assert book.stats()["claims"] == 1


def test_stats_track_every_operation_once():
    book = ledger()
    book.heartbeat("acc-1", now=NOW)
    book.heartbeat("acc-1", now=NOW + 10)
    book.settle_offline("acc-1", "sess-1", now=NOW + 5400)
    book.claim("acc-1", "sess-1")
    book.claim("acc-1", "sess-1")
    assert book.stats() == {
        "heartbeats": 2,
        "settlements": 1,
        "settlement_replays": 0,
        "claims": 1,
        "claim_replays": 1,
        "mails_issued": 0,
        "restores": 0,
    }
