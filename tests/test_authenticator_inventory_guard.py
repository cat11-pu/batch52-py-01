import copy

import pytest

import authenticator_inventory_guard as ai

T0 = 1_800_000_000


def inventory(**kwargs):
    return ai.AuthenticatorInventoryGuard(**kwargs)


def add(g, label, *, account="u1", kind="totp", confirmed=True, now=T0, credential_id=None):
    return g.register_authenticator(
        account,
        kind=kind,
        label=label,
        credential_id=credential_id,
        confirmed=confirmed,
        now=now,
    )


def test_register_and_confirm_totp():
    g = inventory()
    record = add(g, "Phone", confirmed=False)
    assert record.account_id == "u1"
    assert record.kind == "totp"
    assert record.label == "Phone"
    assert record.credential_id is None
    assert record.confirmed is False
    assert record.created_at == T0
    assert record.authenticator_id.startswith("auth-")

    confirmed = g.confirm_authenticator("u1", record.authenticator_id, now=T0 + 5)
    assert confirmed.confirmed is True
    assert confirmed.authenticator_id == record.authenticator_id
    assert g.usable_factor_count("u1") == 1
    assert g.stats()["registered"] == 1
    assert g.stats()["confirmed"] == 1
    assert [entry.action for entry in g.audit_log("u1")] == ["register", "confirm"]


def test_duplicate_label_is_case_insensitive():
    g = inventory()
    add(g, "Phone")
    with pytest.raises(ai.InventoryError) as exc:
        add(g, "phone")
    assert exc.value.code == "AUTH_DUPLICATE_LABEL"
    with pytest.raises(ai.InventoryError) as exc:
        add(g, "  PHONE  ")
    assert exc.value.code == "AUTH_DUPLICATE_LABEL"
    assert len(g.list_authenticators("u1")) == 1
    assert g.stats()["rejected"] == 2


def test_account_cap_rejects_sixth_authenticator():
    g = inventory()
    add(g, "one", kind="totp")
    add(g, "two", kind="totp")
    add(g, "three", kind="totp")
    add(g, "four", kind="push")
    add(g, "five", kind="push")
    with pytest.raises(ai.InventoryError) as exc:
        add(g, "six", kind="totp")
    assert exc.value.code == "AUTH_LIMIT_REACHED"
    assert len(g.list_authenticators("u1")) == 5
    assert [record.label for record in g.list_authenticators("u1")] == [
        "one",
        "two",
        "three",
        "four",
        "five",
    ]
    assert g.stats()["registered"] == 5
    assert g.stats()["rejected"] == 1


def test_invalid_input_is_rejected():
    g = inventory()
    with pytest.raises(ai.InventoryError) as exc:
        add(g, "watch", kind="sms")
    assert exc.value.code == "AUTH_INVALID_INPUT"
    with pytest.raises(ai.InventoryError) as exc:
        add(g, "   ")
    assert exc.value.code == "AUTH_INVALID_INPUT"
    with pytest.raises(ai.InventoryError) as exc:
        g.register_authenticator("", kind="totp", label="Phone", now=T0)
    assert exc.value.code == "AUTH_INVALID_INPUT"
    assert g.list_authenticators("u1") == ()


def test_rename_changes_label_and_writes_old_and_new():
    g = inventory()
    first = add(g, "Phone")
    add(g, "Tablet")
    renamed = g.rename_authenticator("u1", first.authenticator_id, "Work phone", now=T0 + 10)
    assert renamed.label == "Work phone"
    assert renamed.confirmed is True
    assert [record.label for record in g.list_authenticators("u1")] == [
        "Work phone",
        "Tablet",
    ]
    entry = g.audit_log("u1")[-1]
    assert entry.action == "rename"
    assert "Phone" in entry.detail
    assert "Work phone" in entry.detail
    assert g.stats()["renamed"] == 1


def test_rename_to_existing_label_is_rejected():
    g = inventory()
    first = add(g, "Phone")
    add(g, "Tablet")
    with pytest.raises(ai.InventoryError) as exc:
        g.rename_authenticator("u1", first.authenticator_id, "tablet", now=T0 + 10)
    assert exc.value.code == "AUTH_DUPLICATE_LABEL"
    assert [record.label for record in g.list_authenticators("u1")] == ["Phone", "Tablet"]


def test_rename_unknown_authenticator_is_rejected():
    g = inventory()
    add(g, "Phone")
    with pytest.raises(ai.InventoryError) as exc:
        g.rename_authenticator("u1", "auth-9999", "Other", now=T0)
    assert exc.value.code == "AUTH_NOT_FOUND"
    assert g.list_authenticators("u1")[0].label == "Phone"


def test_remove_requires_step_up_proof():
    g = inventory()
    add(g, "Phone")
    add(g, "Tablet")
    with pytest.raises(ai.InventoryError) as exc:
        g.remove_authenticator("u1", g.list_authenticators("u1")[0].authenticator_id,
                               proof="", now=T0)
    assert exc.value.code == "AUTH_REAUTH_REQUIRED"
    with pytest.raises(ai.InventoryError) as exc:
        g.remove_authenticator("u1", g.list_authenticators("u1")[0].authenticator_id,
                               proof="forged-proof", now=T0)
    assert exc.value.code == "AUTH_REAUTH_REQUIRED"
    assert len(g.list_authenticators("u1")) == 2
    assert g.stats()["removed"] == 0


def test_step_up_proof_is_single_use_and_expires():
    g = inventory()
    add(g, "Phone")
    add(g, "Tablet")
    add(g, "Laptop", kind="push")
    records = g.list_authenticators("u1")

    expired = g.begin_step_up("u1", now=T0)
    with pytest.raises(ai.InventoryError) as exc:
        g.remove_authenticator("u1", records[0].authenticator_id, proof=expired, now=T0 + 301)
    assert exc.value.code == "AUTH_REAUTH_REQUIRED"

    proof = g.begin_step_up("u1", now=T0 + 400)
    remaining = g.remove_authenticator(
        "u1", records[0].authenticator_id, proof=proof, now=T0 + 400
    )
    assert remaining == 2
    with pytest.raises(ai.InventoryError) as exc:
        g.remove_authenticator("u1", records[1].authenticator_id, proof=proof, now=T0 + 401)
    assert exc.value.code == "AUTH_REAUTH_REQUIRED"
    assert len(g.list_authenticators("u1")) == 2


def test_removing_last_confirmed_factor_is_rejected():
    g = inventory()
    only = add(g, "Phone")
    assert g.usable_factor_count("u1") == 1
    proof = g.begin_step_up("u1", now=T0)
    with pytest.raises(ai.InventoryError) as exc:
        g.remove_authenticator("u1", only.authenticator_id, proof=proof, now=T0)
    assert exc.value.code == "AUTH_LAST_FACTOR"
    assert len(g.list_authenticators("u1")) == 1
    assert g.stats()["removed"] == 0


def test_remove_success_reports_remaining_count():
    g = inventory()
    first = add(g, "Phone")
    add(g, "Tablet")
    add(g, "Laptop", kind="push")
    proof = g.begin_step_up("u1", now=T0)
    assert g.remove_authenticator("u1", first.authenticator_id, proof=proof, now=T0) == 2
    assert len(g.list_authenticators("u1")) == 2
    assert g.audit_log("u1")[-1].action == "remove"
    assert g.stats()["removed"] == 1
    assert g.stats()["step_ups"] >= 1


def test_usable_factor_count_only_counts_confirmed_records():
    g = inventory()
    add(g, "Phone")
    add(g, "Laptop", kind="push")
    pending = add(g, "Backup", confirmed=False)
    assert g.usable_factor_count("u1") == 2
    g.confirm_authenticator("u1", pending.authenticator_id, now=T0 + 5)
    assert g.usable_factor_count("u1") == 3
    assert g.usable_factor_count("nobody") == 0


def test_recovery_codes_are_issued_once_and_redeemed_once():
    g = inventory()
    add(g, "Phone")
    proof = g.begin_step_up("u1", now=T0)
    codes = g.issue_recovery_codes("u1", proof=proof, now=T0)
    assert len(codes) == 10
    assert all(len(code) == 10 for code in codes)
    assert len(set(codes)) == 10
    assert g.recovery_codes_remaining("u1") == 10

    assert g.redeem_recovery_code("u1", codes[0], now=T0 + 5) is True
    assert g.redeem_recovery_code("u1", codes[0], now=T0 + 6) is False
    assert g.redeem_recovery_code("u1", "0000000000", now=T0 + 7) is False
    assert g.redeem_recovery_code("ghost", codes[1], now=T0 + 8) is False
    assert g.recovery_codes_remaining("u1") == 9
    assert g.stats()["codes_redeemed"] == 1


def test_recovery_pack_requires_fresh_step_up():
    g = inventory()
    add(g, "Phone")
    with pytest.raises(ai.InventoryError) as exc:
        g.issue_recovery_codes("u1", proof="", now=T0)
    assert exc.value.code == "AUTH_REAUTH_REQUIRED"

    proof = g.begin_step_up("u1", now=T0)
    first = g.issue_recovery_codes("u1", proof=proof, now=T0)
    assert len(first) == 10
    with pytest.raises(ai.InventoryError) as exc:
        g.issue_recovery_codes("u1", proof=proof, now=T0 + 1)
    assert exc.value.code == "AUTH_REAUTH_REQUIRED"

    fresh = g.begin_step_up("u1", now=T0 + 2)
    second = g.issue_recovery_codes("u1", proof=fresh, now=T0 + 2)
    assert len(second) == 10
    assert g.recovery_codes_remaining("u1") == 10
    assert g.stats()["recovery_issued"] == 2


def test_snapshot_is_detached_and_restore_roundtrips():
    g = inventory()
    add(g, "Phone")
    proof = g.begin_step_up("u1", now=T0)
    codes = g.issue_recovery_codes("u1", proof=proof, now=T0)
    state = g.snapshot()
    pristine = copy.deepcopy(state)

    state.clear()
    assert g.usable_factor_count("u1") == 1
    assert g.recovery_codes_remaining("u1") == 10

    clone = inventory()
    clone.restore(pristine)
    assert clone.usable_factor_count("u1") == 1
    assert clone.recovery_codes_remaining("u1") == 10
    assert clone.redeem_recovery_code("u1", codes[3], now=T0 + 10) is True

    for bad in (None, {}, {"version": 2}, []):
        with pytest.raises(ai.InventoryError) as exc:
            clone.restore(bad)
        assert exc.value.code == "AUTH_SNAPSHOT_INVALID"
    assert clone.recovery_codes_remaining("u1") == 9
