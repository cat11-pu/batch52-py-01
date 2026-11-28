import copy

import pytest

import user_identifier_tombstone as ut

T0 = 1_800_000_000
DAY = 86_400


def registry(**kwargs):
    return ut.IdentifierTombstoneRegistry(**kwargs)


def test_reserve_email_sets_retention_window():
    g = registry()
    row = g.reserve(
        "alice@example.com",
        kind="email",
        closed_at=T0,
        owner_account="acct-a",
        reason="user_request",
    )
    assert row.tombstone_id.startswith("tomb-")
    assert row.identifier == "alice@example.com"
    assert row.kind == "email"
    assert row.owner_account == "acct-a"
    assert row.reason == "user_request"
    assert row.created_at == T0
    assert row.closed_at == T0
    assert row.expires_at == T0 + 180 * DAY
    assert row.released_at is None
    assert row.legal_hold is False
    assert row.hold_case is None
    assert g.is_reserved("alice@example.com", kind="email", at=T0) is True
    assert g.stats()["reserved"] == 1


def test_retention_is_per_kind_and_configurable():
    g = registry()
    assert g.retention_for("email") == 180
    assert g.retention_for("username") == 90
    row = g.reserve("bob", kind="username", closed_at=T0)
    assert row.expires_at == T0 + 90 * DAY

    custom = registry(kind_retention={"email": 30})
    assert custom.retention_for("email") == 30
    with pytest.raises(ut.TombstoneError) as exc:
        custom.retention_for("username")
    assert exc.value.code == "TOMB_UNKNOWN_KIND"


def test_reservation_expires_exactly_at_deadline():
    g = registry()
    g.reserve("gina", kind="username", closed_at=T0)
    deadline = T0 + 90 * DAY
    assert g.is_reserved("gina", kind="username", at=deadline - 1) is True
    assert g.is_reserved("gina", kind="username", at=deadline) is False
    verdict = g.check_registration("gina", kind="username", at=deadline)
    assert verdict.status == "available"
    assert verdict.tombstone is None


def test_check_registration_reports_remaining_and_tombstone():
    g = registry()
    g.reserve("frank@example.com", kind="email", closed_at=T0)
    verdict = g.check_registration("frank@example.com", kind="email", at=T0 + 3600)
    assert verdict.identifier == "frank@example.com"
    assert verdict.kind == "email"
    assert verdict.status == "reserved"
    assert verdict.remaining_seconds == 180 * DAY - 3600
    assert verdict.tombstone is not None
    assert verdict.tombstone.identifier == "frank@example.com"


def test_check_registration_available_for_unknown_identifier():
    g = registry()
    verdict = g.check_registration("ghost@example.com", kind="email", at=T0)
    assert verdict.status == "available"
    assert verdict.remaining_seconds == 0
    assert verdict.tombstone is None
    assert g.is_reserved("ghost@example.com", kind="email", at=T0) is False
    assert g.stats()["reserved"] == 0


def test_repeat_reserve_only_refreshes_timestamps():
    g = registry()
    first = g.reserve("eve", kind="username", closed_at=T0, owner_account="acct-6")
    second = g.reserve(
        "eve", kind="username", closed_at=T0 + 1000, owner_account="acct-6",
        reason="second_closure",
    )
    assert second.tombstone_id == first.tombstone_id
    assert second.created_at == T0
    assert second.closed_at == T0 + 1000
    assert second.expires_at == T0 + 1000 + 90 * DAY
    assert second.reason == "second_closure"
    assert len(g.mine("acct-6")) == 1
    assert g.stats()["reserved"] == 1
    assert g.stats()["refreshed"] == 1


def test_invalid_identifier_and_kind_are_rejected():
    g = registry()
    with pytest.raises(ut.TombstoneError) as exc:
        g.reserve("", kind="email", closed_at=T0)
    assert exc.value.code == "TOMB_INVALID_INPUT"
    with pytest.raises(ut.TombstoneError) as exc:
        g.reserve("x@example.com", kind="phone", closed_at=T0)
    assert exc.value.code == "TOMB_UNKNOWN_KIND"
    with pytest.raises(ut.TombstoneError) as exc:
        g.check_registration("x@example.com", kind="phone", at=T0)
    assert exc.value.code == "TOMB_UNKNOWN_KIND"
    assert g.stats()["rejected"] == 3


def test_release_expired_returns_records_and_frees_identifier():
    g = registry()
    g.reserve("hank", kind="username", closed_at=T0, owner_account="acct-h")
    deadline = T0 + 90 * DAY
    records = g.release_expired(deadline)
    assert len(records) == 1
    record = records[0]
    assert record.identifier == "hank"
    assert record.kind == "username"
    assert record.released_at == deadline
    assert record.reason == "expired"
    assert record.tombstone_id
    assert g.is_reserved("hank", kind="username", at=deadline) is False
    assert g.check_registration("hank", kind="username", at=deadline).status == "available"
    assert g.stats()["released"] == 1
    assert g.release_expired(deadline + 10) == ()


def test_release_before_deadline_keeps_tombstone():
    g = registry()
    g.reserve("iris", kind="username", closed_at=T0)
    assert g.release_expired(T0 + 90 * DAY - 1) == ()
    assert g.is_reserved("iris", kind="username", at=T0 + 90 * DAY - 1) is True
    assert g.stats()["released"] == 0


def test_mark_legal_hold_requires_existing_tombstone():
    g = registry()
    with pytest.raises(ut.TombstoneError) as exc:
        g.mark_legal_hold("nobody@example.com", kind="email", case_id="case-1", at=T0)
    assert exc.value.code == "TOMB_NOT_FOUND"

    g.reserve("dave@example.com", kind="email", closed_at=T0)
    held = g.mark_legal_hold("dave@example.com", kind="email", case_id="case-77", at=T0 + 5)
    assert held.legal_hold is True
    assert held.hold_case == "case-77"
    assert g.tombstone_for("dave@example.com", kind="email").legal_hold is True
    assert g.stats()["holds"] == 1


def test_extend_requires_later_deadline_and_authority():
    g = registry()
    g.reserve("carol@example.com", kind="email", closed_at=T0)
    deadline = T0 + 180 * DAY
    with pytest.raises(ut.TombstoneError) as exc:
        g.extend(
            "carol@example.com", kind="email", until=deadline + DAY,
            reason="court order", authority="", at=T0,
        )
    assert exc.value.code == "TOMB_INVALID_INPUT"
    with pytest.raises(ut.TombstoneError) as exc:
        g.extend(
            "carol@example.com", kind="email", until=deadline,
            reason="court order", authority="court_order", at=T0,
        )
    assert exc.value.code == "TOMB_INVALID_INPUT"

    extended = g.extend(
        "carol@example.com", kind="email", until=deadline + 30 * DAY,
        reason="court order", authority="court_order", at=T0 + 10,
    )
    assert extended.expires_at == deadline + 30 * DAY
    assert g.tombstone_for("carol@example.com", kind="email").expires_at == deadline + 30 * DAY
    assert g.stats()["extended"] == 1


def test_released_tombstone_cannot_be_extended_or_held():
    g = registry()
    g.reserve("bob", kind="username", closed_at=T0)
    deadline = T0 + 90 * DAY
    g.release_expired(deadline)
    with pytest.raises(ut.TombstoneError) as exc:
        g.extend(
            "bob", kind="username", until=deadline + DAY,
            reason="brand", authority="brand_protection", at=deadline + 1,
        )
    assert exc.value.code == "TOMB_ALREADY_RELEASED"
    with pytest.raises(ut.TombstoneError) as exc:
        g.mark_legal_hold("bob", kind="username", case_id="case-2", at=deadline + 1)
    assert exc.value.code == "TOMB_ALREADY_RELEASED"


def test_mine_is_owner_scoped_and_ordered_by_closure():
    g = registry()
    g.reserve("id-a", kind="username", closed_at=T0, owner_account="acct-1")
    g.reserve("id-b", kind="username", closed_at=T0 + 10, owner_account="acct-1")
    g.reserve("id-c", kind="username", closed_at=T0 + 5, owner_account="acct-2")
    rows = g.mine("acct-1")
    assert [row.identifier for row in rows] == ["id-a", "id-b"]
    assert g.mine("acct-3") == ()


def test_capacity_cap_rejects_new_tombstone():
    g = registry(max_tombstones=2)
    g.reserve("a@example.com", kind="email", closed_at=T0)
    g.reserve("b@example.com", kind="email", closed_at=T0)
    with pytest.raises(ut.TombstoneError) as exc:
        g.reserve("c@example.com", kind="email", closed_at=T0)
    assert exc.value.code == "TOMB_LIMIT_REACHED"
    assert g.stats()["reserved"] == 2
    assert g.is_reserved("c@example.com", kind="email", at=T0) is False
    refreshed = g.reserve("a@example.com", kind="email", closed_at=T0 + 1)
    assert refreshed.closed_at == T0 + 1


def test_snapshot_restore_roundtrip_and_invalid_state():
    g = registry()
    g.reserve("jane@example.com", kind="email", closed_at=T0)
    g.reserve("kate", kind="username", closed_at=T0)
    g.release_expired(T0 + 90 * DAY)
    state = g.snapshot()
    pristine = copy.deepcopy(state)

    state.clear()
    assert g.is_reserved("jane@example.com", kind="email", at=T0) is True
    assert g.stats()["released"] == 1

    clone = registry()
    clone.restore(pristine)
    assert clone.is_reserved("jane@example.com", kind="email", at=T0) is True
    assert clone.is_reserved("kate", kind="username", at=T0 + 90 * DAY) is False
    assert clone.stats()["released"] == 1

    for bad in (None, {}, [], {"version": 2}):
        with pytest.raises(ut.TombstoneError) as exc:
            clone.restore(bad)
        assert exc.value.code == "TOMB_SNAPSHOT_INVALID"
    assert clone.is_reserved("jane@example.com", kind="email", at=T0) is True
