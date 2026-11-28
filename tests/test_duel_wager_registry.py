import copy
import threading

import pytest

import duel_wager_registry as dw

T0 = "2026-11-28T09:00:00+00:00"
T30 = "2026-11-28T09:00:30+00:00"
T61 = "2026-11-28T09:01:01+00:00"
T90 = "2026-11-28T09:01:30+00:00"
T120 = "2026-11-28T09:02:00+00:00"
T200 = "2026-11-28T09:03:20+00:00"


def registry(**kwargs):
    return dw.DuelWagerRegistry(**kwargs)


def funded(*players, amount=1000):
    reg = registry()
    for player in players:
        reg.credit(player, amount)
    return reg


def open_duel(reg, duel_id="duel-1", challenger="alice", opponent="bob",
              wager=100, now=T0):
    return reg.open_challenge(duel_id=duel_id, challenger=challenger,
                              opponent=opponent, wager=wager, now=now)


def test_credit_and_balance_track_wallets():
    reg = registry()
    assert reg.balance("alice") == 0
    assert reg.credit("alice", 1000) == 1000
    assert reg.credit("alice", 250) == 1250
    assert reg.balance("alice") == 1250
    assert reg.balance("bob") == 0
    for bad_amount in (0, -5):
        with pytest.raises(dw.DuelError) as exc:
            reg.credit("alice", bad_amount)
        assert exc.value.code == "DUEL_INVALID"
    with pytest.raises(dw.DuelError) as exc:
        reg.credit("   ", 10)
    assert exc.value.code == "DUEL_INVALID"
    assert reg.balance("alice") == 1250


def test_fee_for_rounds_up():
    reg = registry()
    assert reg.fee_for(100) == 5
    assert reg.fee_for(200) == 10
    assert reg.fee_for(20) == 1
    assert reg.fee_for(1) == 1
    for bad in (0, -100):
        with pytest.raises(dw.DuelError) as exc:
            reg.fee_for(bad)
        assert exc.value.code == "DUEL_INVALID"


def test_open_challenge_escrows_challenger():
    reg = funded("alice", "bob")
    challenge = open_duel(reg)
    assert challenge.duel_id == "duel-1"
    assert (challenge.challenger, challenge.opponent) == ("alice", "bob")
    assert challenge.wager == 100
    assert challenge.status == "open"
    assert challenge.opened_at == T0
    assert challenge.expires_at == T120
    assert challenge.started_at is None
    assert challenge.escrow_challenger == 100
    assert challenge.escrow_opponent == 0
    assert reg.challenge("duel-1") == challenge
    assert reg.balance("alice") == 900
    assert reg.balance("bob") == 1000
    assert reg.open_challenges() == ("duel-1",)
    assert reg.stats() == {"opened": 1, "accepted": 0, "settled": 0,
                           "expired": 0, "forfeits": 0, "draws": 0,
                           "fees_collected": 0}


def test_open_rejects_malformed_duplicate_and_over_capacity():
    reg = funded("alice", "bob", "carol", "erin")
    open_duel(reg)
    with pytest.raises(dw.DuelError) as exc:
        open_duel(reg)
    assert exc.value.code == "DUEL_DUPLICATE"

    with pytest.raises(dw.DuelError) as exc:
        open_duel(reg, duel_id="duel-self", opponent="alice")
    assert exc.value.code == "DUEL_INVALID"
    for wager in (0, -10):
        with pytest.raises(dw.DuelError) as exc:
            open_duel(reg, duel_id="duel-x", wager=wager)
        assert exc.value.code == "DUEL_INVALID"
    with pytest.raises(dw.DuelError) as exc:
        open_duel(reg, duel_id="   ")
    assert exc.value.code == "DUEL_INVALID"

    with pytest.raises(dw.DuelError) as exc:
        open_duel(reg, duel_id="duel-busy", opponent="erin")
    assert exc.value.code == "DUEL_PLAYER_BUSY"

    poor = funded("carol", amount=50)
    with pytest.raises(dw.DuelError) as exc:
        open_duel(poor, challenger="carol", opponent="dave")
    assert exc.value.code == "DUEL_INSUFFICIENT"
    assert poor.balance("carol") == 50

    tight = registry(max_open_challenges=1)
    for player in ("alice", "bob", "carol", "dave"):
        tight.credit(player, 1000)
    open_duel(tight)
    with pytest.raises(dw.DuelError) as exc:
        open_duel(tight, duel_id="duel-2", challenger="carol", opponent="dave")
    assert exc.value.code == "DUEL_CAPACITY"
    assert tight.stats()["opened"] == 1
    assert reg.stats()["opened"] == 1


def test_accept_challenge_escrows_opponent_and_starts_duel():
    reg = funded("alice", "bob")
    open_duel(reg)
    challenge = reg.accept_challenge(duel_id="duel-1", accepter="bob", now=T0)
    assert challenge.status == "active"
    assert challenge.started_at == T0
    assert challenge.escrow_challenger == 100
    assert challenge.escrow_opponent == 100
    assert reg.balance("alice") == 900
    assert reg.balance("bob") == 900
    assert reg.challenge("duel-1") == challenge
    assert reg.open_challenges() == ()
    assert reg.stats()["accepted"] == 1
    assert reg.stats()["opened"] == 1


def test_accept_rejects_wrong_target_and_insufficient_funds():
    reg = funded("alice", "bob", "carol", amount=1000)
    open_duel(reg)
    with pytest.raises(dw.DuelError) as exc:
        reg.accept_challenge(duel_id="duel-404", accepter="bob", now=T0)
    assert exc.value.code == "DUEL_UNKNOWN"
    with pytest.raises(dw.DuelError) as exc:
        reg.accept_challenge(duel_id="duel-1", accepter="carol", now=T0)
    assert exc.value.code == "DUEL_NOT_OPPONENT"
    assert reg.balance("carol") == 1000
    assert reg.challenge("duel-1").status == "open"

    poor = registry()
    poor.credit("alice", 1000)
    poor.credit("dave", 10)
    open_duel(poor, opponent="dave")
    with pytest.raises(dw.DuelError) as exc:
        poor.accept_challenge(duel_id="duel-1", accepter="dave", now=T0)
    assert exc.value.code == "DUEL_INSUFFICIENT"
    assert poor.balance("dave") == 10
    assert poor.challenge("duel-1").status == "open"
    assert poor.stats()["accepted"] == 0


def test_accept_after_window_expires_and_refunds_challenger():
    reg = funded("alice", "bob")
    open_duel(reg)
    with pytest.raises(dw.DuelError) as exc:
        reg.accept_challenge(duel_id="duel-1", accepter="bob", now=T120)
    assert exc.value.code == "DUEL_EXPIRED"
    assert reg.balance("alice") == 1000
    assert reg.balance("bob") == 1000
    assert reg.challenge("duel-1").status == "expired"
    assert reg.stats()["expired"] == 1
    assert reg.stats()["accepted"] == 0
    with pytest.raises(dw.DuelError) as exc:
        reg.accept_challenge(duel_id="duel-1", accepter="bob", now=T200)
    assert exc.value.code == "DUEL_NOT_OPEN"

    second = funded("alice", "bob")
    open_duel(second, duel_id="duel-2", wager=50)
    with pytest.raises(dw.DuelError) as exc:
        second.expire(duel_id="duel-2", now=T30)
    assert exc.value.code == "DUEL_NOT_EXPIRED"
    assert second.balance("alice") == 950
    expired = second.expire(duel_id="duel-2", now=T120)
    assert expired.status == "expired"
    assert second.balance("alice") == 1000
    assert second.open_challenges() == ()
    assert second.stats()["expired"] == 1


def test_settle_pays_pot_minus_fee_to_winner():
    reg = funded("alice", "bob")
    open_duel(reg)
    reg.accept_challenge(duel_id="duel-1", accepter="bob", now=T0)
    out = reg.settle(duel_id="duel-1", winner="alice", now=T90)
    assert out.duel_id == "duel-1"
    assert out.status == "settled"
    assert out.winner == "alice"
    assert out.payout == 190
    assert out.fee == 10
    assert out.forfeit is False
    assert out.duplicate is False
    assert reg.balance("alice") == 1090
    assert reg.balance("bob") == 900
    assert reg.challenge("duel-1").status == "settled"
    assert reg.stats()["settled"] == 1
    assert reg.stats()["fees_collected"] == 10


def test_settle_rejects_unknown_inactive_and_foreign_winner():
    reg = funded("alice", "bob", "carol")
    with pytest.raises(dw.DuelError) as exc:
        reg.settle(duel_id="duel-404", winner="alice", now=T0)
    assert exc.value.code == "DUEL_UNKNOWN"

    open_duel(reg)
    with pytest.raises(dw.DuelError) as exc:
        reg.settle(duel_id="duel-1", winner="alice", now=T0)
    assert exc.value.code == "DUEL_NOT_ACTIVE"

    reg.accept_challenge(duel_id="duel-1", accepter="bob", now=T0)
    with pytest.raises(dw.DuelError) as exc:
        reg.settle(duel_id="duel-1", winner="carol", now=T90)
    assert exc.value.code == "DUEL_INVALID"
    assert reg.balance("alice") == 900
    assert reg.balance("bob") == 900
    assert reg.stats()["settled"] == 0


def test_settle_is_idempotent_per_duel():
    reg = funded("alice", "bob")
    open_duel(reg)
    reg.accept_challenge(duel_id="duel-1", accepter="bob", now=T0)
    first = reg.settle(duel_id="duel-1", winner="bob", now=T90)
    again = reg.settle(duel_id="duel-1", winner="alice", now=T200)
    assert again.duplicate is True
    assert again.winner == first.winner == "bob"
    assert again.payout == first.payout == 190
    assert reg.balance("bob") == 1090
    assert reg.balance("alice") == 900
    assert reg.stats()["settled"] == 1
    assert reg.stats()["fees_collected"] == 10


def test_player_can_only_hold_one_open_duel():
    reg = funded("alice", "bob", "carol")
    open_duel(reg)
    with pytest.raises(dw.DuelError) as exc:
        open_duel(reg, duel_id="duel-2", opponent="carol")
    assert exc.value.code == "DUEL_PLAYER_BUSY"
    with pytest.raises(dw.DuelError) as exc:
        open_duel(reg, duel_id="duel-3", challenger="bob", opponent="carol")
    assert exc.value.code == "DUEL_PLAYER_BUSY"

    reg.accept_challenge(duel_id="duel-1", accepter="bob", now=T0)
    with pytest.raises(dw.DuelError) as exc:
        open_duel(reg, duel_id="duel-4", challenger="carol", opponent="alice")
    assert exc.value.code == "DUEL_PLAYER_BUSY"
    assert reg.stats()["opened"] == 1


def test_disconnect_beyond_grace_forfeits_the_match():
    reg = funded("alice", "bob")
    open_duel(reg)
    reg.accept_challenge(duel_id="duel-1", accepter="bob", now=T0)
    reg.mark_disconnect(duel_id="duel-1", player="bob", now=T0)

    with pytest.raises(dw.DuelError) as exc:
        reg.check_forfeit(duel_id="duel-1", now=T30)
    assert exc.value.code == "DUEL_NO_FORFEIT"
    assert reg.challenge("duel-1").status == "active"

    out = reg.check_forfeit(duel_id="duel-1", now=T61)
    assert out.winner == "alice"
    assert out.forfeit is True
    assert out.payout == 190
    assert out.fee == 10
    assert reg.balance("alice") == 1090
    assert reg.balance("bob") == 900
    assert reg.challenge("duel-1").status == "settled"
    assert reg.stats()["forfeits"] == 1
    assert reg.stats()["settled"] == 1


def test_reconnect_cancels_pending_forfeit():
    reg = funded("alice", "bob")
    open_duel(reg)
    reg.accept_challenge(duel_id="duel-1", accepter="bob", now=T0)
    reg.mark_disconnect(duel_id="duel-1", player="bob", now=T0)
    reg.mark_reconnect(duel_id="duel-1", player="bob", now=T30)
    with pytest.raises(dw.DuelError) as exc:
        reg.check_forfeit(duel_id="duel-1", now=T200)
    assert exc.value.code == "DUEL_NO_FORFEIT"
    assert reg.balance("alice") == 900
    assert reg.balance("bob") == 900
    assert reg.stats()["forfeits"] == 0
    with pytest.raises(dw.DuelError) as exc:
        reg.mark_disconnect(duel_id="duel-1", player="carol", now=T30)
    assert exc.value.code == "DUEL_INVALID"


def test_snapshot_roundtrip_and_restore_validation():
    reg = funded("alice", "bob", "carol", "dave")
    open_duel(reg)
    reg.accept_challenge(duel_id="duel-1", accepter="bob", now=T0)
    open_duel(reg, duel_id="duel-2", challenger="carol", opponent="dave")

    state = reg.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "balances", "challenges",
                             "settlements", "disconnects", "pauses", "stats"}

    state["balances"]["alice"] = 0
    state["challenges"].clear()
    state["stats"]["opened"] = 99
    assert reg.balance("alice") == 900
    assert reg.challenge("duel-1").status == "active"
    assert reg.stats()["opened"] == 2

    clone = registry()
    clone.restore(pristine)
    assert clone.balance("alice") == 900
    assert clone.balance("bob") == 900
    assert clone.challenge("duel-1").status == "active"
    assert clone.open_challenges() == ("duel-2",)
    assert clone.stats()["opened"] == 2
    assert clone.stats()["accepted"] == 1

    bad_states = [
        None,
        {},
        {"version": 2, "balances": {}, "challenges": [], "settlements": {},
         "disconnects": {}, "pauses": [], "stats": {}},
        {"version": 1, "balances": [], "challenges": [], "settlements": {},
         "disconnects": {}, "pauses": [], "stats": {}},
        {"version": 1, "balances": {}, "challenges": "nope", "settlements": {},
         "disconnects": {}, "pauses": [], "stats": {}},
        {"version": 1, "balances": {}, "challenges": [], "settlements": {},
         "disconnects": {}, "pauses": [], "stats": {"opened": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(dw.DuelError) as exc:
            clone.restore(bad)
        assert exc.value.code == "DUEL_SNAPSHOT_INVALID"
    assert clone.challenge("duel-1").status == "active"
    assert clone.stats()["opened"] == 2


def test_concurrent_accept_charges_opponent_once():
    reg = funded("alice", "bob")
    open_duel(reg)
    accepted = []
    errors = []
    barrier = threading.Barrier(8)

    def worker():
        try:
            barrier.wait(timeout=5)
            accepted.append(reg.accept_challenge(duel_id="duel-1",
                                                 accepter="bob", now=T0))
        except Exception as exc:  # pragma: no cover - collected below
            errors.append(getattr(exc, "code", repr(exc)))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(accepted) == 1
    assert errors == ["DUEL_ALREADY_ACCEPTED"] * 7
    assert reg.balance("bob") == 900
    assert reg.stats()["accepted"] == 1
    assert reg.challenge("duel-1").escrow_opponent == 100
