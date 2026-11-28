import pytest

import cgnat_port_block_guard as cg

PUB = "203.0.113.1"


def allocator(**kwargs):
    return cg.CgnatPortBlockAllocator(**kwargs)


def flow_kwargs(private_port, remote_port, now=0):
    return dict(private_ip="10.0.0.7", private_port=private_port,
                remote_ip="198.51.100.9", remote_port=remote_port,
                protocol="tcp", now=now)


def test_allocate_returns_contiguous_block_from_1024():
    a = allocator(block_size=128)
    block = a.allocate("u1", private_ip="10.0.0.7", now=0)
    assert block.user == "u1"
    assert block.public_ip == PUB
    assert (block.start, block.end) == (1024, 1151)
    assert block.created_at == 0
    assert block.reserved_until == 0
    assert a.blocks_of("u1") == [block]
    assert a.stats()["blocks_allocated"] == 1


def test_allocate_is_idempotent_for_existing_user():
    a = allocator(block_size=128)
    first = a.allocate("u1", private_ip="10.0.0.7", now=0)
    second = a.allocate("u1", private_ip="10.0.0.8", now=50)
    assert second == first
    assert len(a.blocks_of("u1")) == 1
    assert a.stats()["blocks_allocated"] == 1


def test_extend_appends_second_block_after_the_first():
    a = allocator(block_size=128, max_blocks_per_user=2)
    a.allocate("u1", private_ip="10.0.0.7", now=0)
    second = a.extend("u1", private_ip="10.0.0.7", now=10)
    assert (second.start, second.end) == (1152, 1279)
    assert [block.start for block in a.blocks_of("u1")] == [1024, 1152]
    assert a.stats()["blocks_allocated"] == 2


def test_extend_respects_block_quota():
    a = allocator(block_size=128, max_blocks_per_user=2)
    a.allocate("u1", private_ip="10.0.0.7")
    a.extend("u1", private_ip="10.0.0.7")
    with pytest.raises(cg.CgnatError) as exc:
        a.extend("u1", private_ip="10.0.0.7")
    assert exc.value.code == "CGNAT_BLOCK_LIMIT"
    assert len(a.blocks_of("u1")) == 2
    assert a.stats()["blocks_allocated"] == 2


def test_map_flow_uses_first_free_port_and_records_ledger():
    a = allocator(block_size=512, mapping_ttl=300)
    a.allocate("u1", private_ip="10.0.0.7", now=0)
    mapping = a.map_flow("u1", **flow_kwargs(40000, 443, now=1000))
    assert mapping.public_ip == PUB
    assert mapping.public_port == 1024
    assert mapping.user == "u1"
    assert mapping.private_ip == "10.0.0.7"
    assert mapping.private_port == 40000
    assert mapping.remote_ip == "198.51.100.9"
    assert mapping.remote_port == 443
    assert mapping.protocol == "tcp"
    assert mapping.created_at == 1000
    assert mapping.expires_at == 1300
    assert a.stats()["flows_mapped"] == 1


def test_map_flow_hands_out_distinct_ports():
    a = allocator(block_size=512)
    a.allocate("u1", private_ip="10.0.0.7")
    first = a.map_flow("u1", **flow_kwargs(40000, 443))
    second = a.map_flow("u1", **flow_kwargs(40001, 443))
    assert first.public_port == 1024
    assert second.public_port == 1025


def test_map_flow_without_block_is_rejected():
    a = allocator()
    with pytest.raises(cg.CgnatError) as exc:
        a.map_flow("ghost", **flow_kwargs(40000, 443))
    assert exc.value.code == "CGNAT_NO_BLOCK"


def test_reverse_lookup_bounded_by_mapping_window():
    a = allocator(block_size=512, mapping_ttl=300)
    a.allocate("u1", private_ip="10.0.0.7", now=0)
    a.map_flow("u1", **flow_kwargs(40000, 443, now=1000))
    assert a.reverse_lookup(PUB, 1024, 1000) == "u1"
    assert a.reverse_lookup(PUB, 1024, 1299) == "u1"
    assert a.reverse_lookup(PUB, 1024, 1300) is None
    assert a.reverse_lookup(PUB, 1024, 999) is None


def test_reverse_lookup_unknown_port_returns_none():
    a = allocator(block_size=512)
    a.allocate("u1", private_ip="10.0.0.7", now=0)
    assert a.reverse_lookup(PUB, 30000, 0) is None
    assert a.reverse_lookup("203.0.113.9", 1024, 0) is None


def test_expire_removes_matured_mappings_only():
    a = allocator(block_size=512, mapping_ttl=300)
    a.allocate("u1", private_ip="10.0.0.7", now=0)
    a.map_flow("u1", **flow_kwargs(40000, 443, now=0))
    a.map_flow("u1", **flow_kwargs(40001, 443, now=100))
    assert a.expire(299) == 0
    assert a.expire(300) == 1
    assert a.expire(400) == 1
    assert a.stats()["expired"] == 2
    assert a.reverse_lookup(PUB, 1024, 300) is None


def test_exhausted_block_recycles_least_recently_used_port():
    a = allocator(block_size=1, mapping_ttl=300)
    a.allocate("u1", private_ip="10.0.0.7", now=0)
    first = a.map_flow("u1", **flow_kwargs(40000, 443, now=0))
    second = a.map_flow("u1", **flow_kwargs(40001, 8443, now=10))
    assert first.public_port == 1024
    assert second.public_port == 1024
    assert second.remote_port == 8443
    assert a.stats()["recycled"] == 1
    assert a.reverse_lookup(PUB, 1024, 10) == "u1"


def test_release_flow_is_idempotent():
    a = allocator(block_size=512)
    a.allocate("u1", private_ip="10.0.0.7")
    kwargs = flow_kwargs(40000, 443)
    a.map_flow("u1", **kwargs)
    assert a.release_flow("u1", **kwargs) is True
    assert a.release_flow("u1", **kwargs) is False
    assert a.stats()["released"] == 1
    assert a.reverse_lookup(PUB, 1024, 0) is None


def test_users_and_blocks_are_sorted():
    a = allocator(block_size=64, public_ips=(PUB, "203.0.113.2"))
    a.allocate("u2", private_ip="10.0.0.9")
    a.allocate("u1", private_ip="10.0.0.7")
    assert a.users() == ["u1", "u2"]
    assert a.blocks_of("u9") == []
    assert [block.user for block in a.blocks_of("u2")] == ["u2"]


def test_stats_track_allocations_mappings_and_releases():
    a = allocator(block_size=512, mapping_ttl=300)
    a.allocate("u1", private_ip="10.0.0.7", now=0)
    keep = flow_kwargs(40000, 443, now=0)
    drop = flow_kwargs(40001, 443, now=0)
    a.map_flow("u1", **keep)
    a.map_flow("u1", **drop)
    a.release_flow("u1", **drop)
    a.expire(1000)
    assert a.stats()["blocks_allocated"] == 1
    assert a.stats()["flows_mapped"] == 2
    assert a.stats()["released"] == 1
    assert a.stats()["expired"] == 1
    assert a.stats()["recycled"] == 0


def test_snapshot_restore_roundtrip_and_malformed_state():
    a = allocator(block_size=512, mapping_ttl=300)
    a.allocate("u1", private_ip="10.0.0.7", now=0)
    a.map_flow("u1", **flow_kwargs(40000, 443, now=1000))
    state = a.snapshot()

    clone = allocator(block_size=512, mapping_ttl=300)
    clone.restore(state)
    assert [block.start for block in clone.blocks_of("u1")] == [1024]
    assert clone.reverse_lookup(PUB, 1024, 1100) == "u1"
    assert clone.stats()["flows_mapped"] == 1

    state["mappings"].clear()
    assert a.reverse_lookup(PUB, 1024, 1100) == "u1"

    with pytest.raises(cg.CgnatError) as malformed:
        clone.restore({"blocks": "nope"})
    assert malformed.value.code == "CGNAT_SNAPSHOT_INVALID"
    assert clone.reverse_lookup(PUB, 1024, 1100) == "u1"
