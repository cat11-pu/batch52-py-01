import pytest

import gem_inlay_ledger as gl


def armor(**kwargs):
    led = gl.GemInlayLedger(**kwargs)
    led.add_socket("armor", "s1", "red")
    led.add_socket("armor", "s2", "red")
    led.add_socket("armor", "s3", "red")
    return led


def stocked(**kwargs):
    led = armor(**kwargs)
    led.bag_add("p1", "ruby-1", "red", 1)
    led.bag_add("p1", "ruby-2", "red", 1)
    led.bag_add("p1", "ruby-3", "red", 1)
    return led


def test_socket_matching_color_binds_and_consumes_from_bag():
    led = stocked()
    state = led.socket("armor", "s1", "ruby-1", player_id="p1")
    assert state == gl.SocketState(socket_id="s1", color="red",
                                   gem_id="ruby-1", gem_level=1)
    assert led.bag_count("p1", "ruby-1") == 0
    assert led.bound("ruby-1") is True
    assert led.sockets_of("armor")[0].gem_id == "ruby-1"


def test_socket_wrong_color_is_rejected_and_bag_is_kept():
    led = armor()
    led.add_socket("armor", "s4", "blue")
    led.bag_add("p1", "ruby-1", "red", 1)
    with pytest.raises(gl.SocketError) as caught:
        led.socket("armor", "s4", "ruby-1", player_id="p1")
    assert caught.value.code == "COLOR_MISMATCH"
    assert led.bag_count("p1", "ruby-1") == 1
    assert led.sockets_of("armor")[3].gem_id is None


def test_socket_unknown_gem_is_rejected():
    led = armor()
    with pytest.raises(gl.SocketError) as caught:
        led.socket("armor", "s1", "ghost-gem", player_id="p1")
    assert caught.value.code == "GEM_NOT_IN_BAG"
    assert led.sockets_of("armor")[0].gem_id is None


def test_socket_occupied_socket_is_rejected():
    led = stocked()
    led.socket("armor", "s1", "ruby-1", player_id="p1")
    with pytest.raises(gl.SocketError) as caught:
        led.socket("armor", "s1", "ruby-2", player_id="p1")
    assert caught.value.code == "SOCKET_OCCUPIED"
    assert led.bag_count("p1", "ruby-2") == 1


def test_socket_unknown_socket_is_rejected():
    led = stocked()
    with pytest.raises(gl.SocketError) as caught:
        led.socket("armor", "s9", "ruby-1", player_id="p1")
    assert caught.value.code == "UNKNOWN_SOCKET"


def test_resonance_activates_at_threshold():
    led = stocked()
    led.socket("armor", "s1", "ruby-1", player_id="p1")
    led.socket("armor", "s2", "ruby-2", player_id="p1")
    led.socket("armor", "s3", "ruby-3", player_id="p1")
    state = led.resonance("armor")
    assert state.active is True
    assert state.color == "red"
    assert state.count == 3
    assert state.bonus == 12


def test_resonance_inactive_below_threshold():
    led = stocked()
    led.socket("armor", "s1", "ruby-1", player_id="p1")
    led.socket("armor", "s2", "ruby-2", player_id="p1")
    state = led.resonance("armor")
    assert state.active is False
    assert state.color == "red"
    assert state.count == 2
    assert state.bonus == 0


def test_resonance_tracks_dominant_color():
    led = gl.GemInlayLedger()
    led.add_socket("armor", "s1", "red")
    led.add_socket("armor", "s2", "red")
    led.add_socket("armor", "s3", "red")
    led.add_socket("armor", "s4", "blue")
    led.bag_add("p1", "ruby-1", "red", 1)
    led.bag_add("p1", "ruby-2", "red", 1)
    led.bag_add("p1", "ruby-3", "red", 1)
    led.bag_add("p1", "sapphire-1", "blue", 1)
    led.socket("armor", "s1", "ruby-1", player_id="p1")
    led.socket("armor", "s2", "ruby-2", player_id="p1")
    led.socket("armor", "s4", "sapphire-1", player_id="p1")
    before = led.resonance("armor")
    assert (before.active, before.color, before.count) == (False, "red", 2)
    led.socket("armor", "s3", "ruby-3", player_id="p1")
    after = led.resonance("armor")
    assert (after.active, after.color, after.count, after.bonus) == (
        True, "red", 3, 12)


def test_unsocket_success_returns_gem_to_bag():
    led = stocked()
    led.socket("armor", "s1", "ruby-1", player_id="p1")
    result = led.unsocket("armor", "s1", roll=0)
    assert result.success is True
    assert result.destroyed is False
    assert (result.gem_id, result.rate) == ("ruby-1", 90)
    assert led.bag_count("p1", "ruby-1") == 1
    assert led.bound("ruby-1") is False
    assert led.sockets_of("armor")[0].gem_id is None


def test_unsocket_success_rate_follows_gem_level():
    led = armor()
    assert [led.unsocket_rate(level) for level in (1, 3, 4, 6, 7, 9, 10)] == [
        90, 90, 70, 70, 50, 50, 30]


def test_unsocket_failure_destroys_gem_and_frees_socket():
    led = stocked()
    led.socket("armor", "s1", "ruby-1", player_id="p1")
    result = led.unsocket("armor", "s1", roll=99)
    assert result.success is False
    assert result.destroyed is True
    assert led.destroyed_gems("p1") == ("ruby-1",)
    assert led.bag_count("p1", "ruby-1") == 0
    assert led.sockets_of("armor")[0].gem_id is None


def test_unsocket_empty_socket_is_rejected():
    led = armor()
    with pytest.raises(gl.SocketError) as caught:
        led.unsocket("armor", "s1", roll=0)
    assert caught.value.code == "EMPTY_SOCKET"


def test_inventory_summary_counts_bag_and_bound_gems():
    led = stocked()
    led.socket("armor", "s1", "ruby-1", player_id="p1")
    assert led.inventory_summary("p1") == {"bag": 2, "bound": 1, "destroyed": 0}


def test_bag_stacks_same_gem_id():
    led = armor()
    assert led.bag_add("p1", "ruby-1", "red", 1) == 1
    assert led.bag_add("p1", "ruby-1", "red", 3) == 2
    assert led.bag_count("p1", "ruby-1") == 2
    assert led.bag_count("p2", "ruby-1") == 0


def test_snapshot_restore_roundtrip():
    led = stocked()
    led.socket("armor", "s1", "ruby-1", player_id="p1")
    led.socket("armor", "s2", "ruby-2", player_id="p1")
    state = led.snapshot()
    clone = gl.GemInlayLedger()
    clone.restore(state)
    assert clone.sockets_of("armor") == led.sockets_of("armor")
    assert clone.resonance("armor") == led.resonance("armor")
    assert clone.bag_count("p1", "ruby-3") == 1
    assert clone.bound("ruby-1") is True
    with pytest.raises(gl.SocketError) as caught:
        clone.restore("not-a-state")
    assert caught.value.code == "SNAPSHOT_INVALID"
