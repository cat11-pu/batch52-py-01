import pytest

import keybind_profile_store as kb


def store(**kwargs):
    return kb.KeybindProfileStore(**kwargs)


def test_normalize_puts_modifiers_in_canonical_order():
    s = store()
    assert s.normalize_combo(("S", "Ctrl")) == ("ctrl", "s")
    assert s.normalize_combo(("Shift", "Ctrl", "Q")) == ("ctrl", "shift", "q")


def test_normalize_rejects_empty_and_multi_key_combos():
    s = store()
    for bad in ((), ("",), ("a", "b")):
        with pytest.raises(kb.KeybindError) as caught:
            s.normalize_combo(bad)
        assert caught.value.code == "INVALID_COMBO"


def test_bind_increments_version():
    s = store()
    assert s.version_of("keyboard") == 1
    assert s.bind("keyboard", "jump", ("F",)) == 2
    assert s.bind("keyboard", "jump", ("G",)) == 3
    assert s.binding_of("keyboard", "jump") == ("f",)


def test_bind_unknown_action_is_rejected():
    s = store()
    with pytest.raises(kb.KeybindError) as caught:
        s.bind("keyboard", "teleport", ("t",))
    assert caught.value.code == "UNKNOWN_ACTION"
    assert s.version_of("keyboard") == 1


def test_bind_unknown_device_is_rejected():
    s = store()
    with pytest.raises(kb.KeybindError) as caught:
        s.bind("joystick", "jump", ("f",))
    assert caught.value.code == "UNKNOWN_DEVICE"


def test_detect_conflict_finds_identical_combo():
    s = store()
    s.bind("keyboard", "attack", ("Ctrl", "S"))
    assert s.detect_conflict("keyboard", ("S", "CTRL"),
                             exclude_action="jump") == "attack"


def test_detect_conflict_returns_none_for_free_key():
    s = store()
    assert s.detect_conflict("keyboard", ("d",)) is None
    s.bind("keyboard", "interact", ("f",))
    assert s.detect_conflict("keyboard", ("d",)) is None


def test_detect_conflict_ignores_excluded_action():
    s = store()
    s.bind("keyboard", "attack", ("Ctrl", "S"))
    assert s.detect_conflict("keyboard", ("ctrl", "s"),
                             exclude_action="attack") is None


def test_bind_rejects_conflicting_combo():
    s = store()
    s.bind("keyboard", "attack", ("ctrl", "s"))
    with pytest.raises(kb.KeybindError) as caught:
        s.bind("keyboard", "interact", ("S", "ctrl"))
    assert caught.value.code == "CONFLICT"
    assert caught.value.detail == "attack"
    assert s.binding_of("keyboard", "interact") is None
    assert s.version_of("keyboard") == 2


def test_unbind_creates_explicit_empty_binding():
    s = store()
    version = s.unbind("keyboard", "jump")
    assert version == 2
    assert s.binding_of("keyboard", "jump") == ()
    assert s.effective_binding("keyboard", "jump") == ()


def test_effective_binding_falls_back_to_default():
    s = store()
    assert s.binding_of("keyboard", "interact") is None
    assert s.effective_binding("keyboard", "interact") == ("e",)


def test_versions_are_tracked_per_device():
    s = store()
    s.bind("keyboard", "jump", ("f",))
    s.bind("keyboard", "jump", ("g",))
    assert s.version_of("keyboard") == 3
    assert s.version_of("gamepad") == 1
    assert s.devices() == ("keyboard", "gamepad")


def test_merge_adopts_higher_remote_version():
    s = store()
    remote = kb.DeviceProfile(device="keyboard", version=9,
                              bindings={"jump": ("W",)})
    out = s.merge("keyboard", remote)
    assert out.applied is True
    assert out.version == 9
    assert s.version_of("keyboard") == 9
    assert s.binding_of("keyboard", "jump") == ("w",)
    assert s.binding_of("keyboard", "attack") is None


def test_merge_ignores_equal_or_lower_version():
    s = store()
    same = kb.DeviceProfile(device="keyboard", version=1, bindings={"jump": ("w",)})
    out = s.merge("keyboard", same)
    assert out.applied is False
    assert out.version == 1
    older = kb.DeviceProfile(device="keyboard", version=0, bindings={"jump": ("x",)})
    again = s.merge("keyboard", older)
    assert again.applied is False
    assert s.binding_of("keyboard", "jump") is None


def test_snapshot_restore_roundtrip():
    s = store()
    s.bind("keyboard", "jump", ("f",))
    s.bind("gamepad", "attack", ("btn_x",))
    state = s.snapshot()
    clone = store()
    clone.restore(state)
    assert clone.version_of("keyboard") == s.version_of("keyboard")
    assert clone.version_of("gamepad") == s.version_of("gamepad")
    assert clone.binding_of("keyboard", "jump") == ("f",)
    assert clone.binding_of("gamepad", "attack") == ("btn_x",)
    assert clone.effective_binding("keyboard", "inventory") == ("i",)
    with pytest.raises(kb.KeybindError) as caught:
        clone.restore("broken")
    assert caught.value.code == "SNAPSHOT_INVALID"
