import copy
import threading

import pytest

import iommu_domain_guard as ig

DEV0 = "0000:3b:00.0"
DEV1 = "0000:3b:00.1"
DEV2 = "0000:3b:00.2"


def guard(**kwargs):
    return ig.IommuDomainGuard(**kwargs)


def single(**kwargs):
    instance = guard(**kwargs)
    instance.register_group(12, [ig.DeviceSpec(DEV0)])
    return instance


def test_register_group_records_sorted_devices_and_reservations():
    g = guard()
    state = g.register_group(12, [
        ig.DeviceSpec(DEV1, reserved=((0x1000, 0x1000),)),
        ig.DeviceSpec(DEV0, reserved=((0x8000, 0x2000), (0x0, 0x1000))),
    ])
    assert state == ig.GroupState(
        group_id=12, devices=(DEV0, DEV1), domain_id=None,
        reserved=((DEV0, 0x0, 0x1000), (DEV0, 0x8000, 0x2000), (DEV1, 0x1000, 0x1000)))
    g.register_group(3, [ig.DeviceSpec("0000:00:01.0")])
    assert [item.group_id for item in g.groups()] == [3, 12]
    assert g.group_state(12) == state
    assert g.stats() == {"allocations": 0, "releases": 0, "mappings": 0,
                         "hotplug_removals": 0, "hotplug_adds": 0}


def test_register_group_refuses_duplicates_empty_and_conflicting_devices():
    g = guard()
    g.register_group(7, [ig.DeviceSpec(DEV0)])

    with pytest.raises(ig.IommuError) as duplicate_group:
        g.register_group(7, [ig.DeviceSpec(DEV1)])
    assert duplicate_group.value.code == "IOMMU_GROUP_EXISTS"

    with pytest.raises(ig.IommuError) as duplicate_device:
        g.register_group(8, [ig.DeviceSpec(DEV1), ig.DeviceSpec(DEV1)])
    assert duplicate_device.value.code == "IOMMU_DEVICE_CONFLICT"

    with pytest.raises(ig.IommuError) as shared_device:
        g.register_group(8, [ig.DeviceSpec(DEV0)])
    assert shared_device.value.code == "IOMMU_DEVICE_CONFLICT"

    with pytest.raises(ig.IommuError) as empty_group:
        g.register_group(9, [])
    assert empty_group.value.code == "IOMMU_GROUP_EMPTY"

    with pytest.raises(ig.IommuError) as bad_group:
        g.register_group(-1, [ig.DeviceSpec("0000:00:02.0")])
    assert bad_group.value.code == "IOMMU_INVALID_ARGUMENT"

    with pytest.raises(ig.IommuError) as bad_reserved:
        g.register_group(9, [ig.DeviceSpec("0000:00:03.0", reserved=((0x100, 0x10),))])
    assert bad_reserved.value.code == "IOMMU_INVALID_ARGUMENT"
    assert [item.group_id for item in g.groups()] == [7]


def test_assign_domain_for_a_single_device_group():
    g = single()
    domain = g.assign_domain(12)
    assert domain == ig.DomainState(domain_id=1, group_id=12, devices=(DEV0,),
                                    mapping_count=0)
    assert g.group_state(12).domain_id == 1
    assert g.domain(1) == domain
    assert g.domains() == (domain,)
    assert g.stats()["allocations"] == 1


def test_assign_domain_refuses_unknown_busy_and_foreign_devices():
    g = single()
    with pytest.raises(ig.IommuError) as unknown_group:
        g.assign_domain(99)
    assert unknown_group.value.code == "IOMMU_UNKNOWN_GROUP"

    g.assign_domain(12)
    with pytest.raises(ig.IommuError) as busy:
        g.assign_domain(12)
    assert busy.value.code == "IOMMU_GROUP_BUSY"

    g.register_group(13, [ig.DeviceSpec(DEV1)])
    with pytest.raises(ig.IommuError) as foreign:
        g.assign_domain(13, devices=[DEV0])
    assert foreign.value.code == "IOMMU_DEVICE_NOT_IN_GROUP"
    assert g.group_state(13).domain_id is None
    assert [item.group_id for item in g.domains()] == [12]
    assert g.stats()["allocations"] == 1


def test_map_range_records_a_mapping_and_counts_it():
    g = single()
    g.assign_domain(12)
    mapping = g.map_range(1, DEV0, 0x1000, 0x2000)
    assert mapping == ig.Mapping(domain_id=1, device_id=DEV0, iova=0x1000,
                                 length=0x2000, prot="rw")
    assert g.domain(1).mapping_count == 1
    assert g.mappings(1) == (mapping,)
    assert g.stats()["mappings"] == 1


def test_map_range_rejects_unaligned_and_oversized_windows():
    g = single()
    g.assign_domain(12)
    cases = [
        ((0x100, 0x1000), "IOMMU_ALIGNMENT_ERROR"),
        ((0x1000, 0x100), "IOMMU_ALIGNMENT_ERROR"),
        ((0x1000, 0), "IOMMU_INVALID_ARGUMENT"),
        ((-0x1000, 0x1000), "IOMMU_INVALID_ARGUMENT"),
        ((ig.MAX_IOVA, 0x1000), "IOMMU_RANGE_EXCEEDED"),
    ]
    for (iova, length), code in cases:
        with pytest.raises(ig.IommuError) as refused:
            g.map_range(1, DEV0, iova, length)
        assert refused.value.code == code
    assert g.domain(1).mapping_count == 0
    assert g.stats()["mappings"] == 0


def test_map_range_refuses_wrong_domain_device_and_protection():
    g = single()
    g.assign_domain(12)
    with pytest.raises(ig.IommuError) as unknown_domain:
        g.map_range(9, DEV0, 0, 0x1000)
    assert unknown_domain.value.code == "IOMMU_UNKNOWN_DOMAIN"

    with pytest.raises(ig.IommuError) as not_in_domain:
        g.map_range(1, DEV1, 0, 0x1000)
    assert not_in_domain.value.code == "IOMMU_DEVICE_NOT_IN_DOMAIN"

    for bad_prot in ("rx", "", "rwxd", None):
        with pytest.raises(ig.IommuError) as refused:
            g.map_range(1, DEV0, 0, 0x1000, prot=bad_prot)
        assert refused.value.code == "IOMMU_INVALID_ARGUMENT"


def test_mapping_conflicts_are_detected_within_one_device_window():
    g = single()
    g.assign_domain(12)
    g.map_range(1, DEV0, 0x1000, 0x1000)
    with pytest.raises(ig.IommuError) as conflict:
        g.map_range(1, DEV0, 0x1800, 0x1000)
    assert conflict.value.code == "IOMMU_MAPPING_CONFLICT"
    assert g.map_range(1, DEV0, 0x2000, 0x1000).iova == 0x2000
    assert g.map_range(1, DEV0, 0, 0x1000).iova == 0
    assert len(g.mappings(1)) == 3


def test_unmap_range_requires_an_exact_match():
    g = single()
    g.assign_domain(12)
    mapping = g.map_range(1, DEV0, 0x1000, 0x2000)
    with pytest.raises(ig.IommuError) as mismatch:
        g.unmap_range(1, DEV0, 0x1000, 0x1000)
    assert mismatch.value.code == "IOMMU_MAPPING_NOT_FOUND"
    assert g.unmap_range(1, DEV0, 0x1000, 0x2000) == mapping
    assert g.mappings(1) == ()
    assert g.domain(1).mapping_count == 0


def test_release_domain_tears_down_mappings_and_frees_the_identifier():
    g = single()
    g.assign_domain(12)
    g.map_range(1, DEV0, 0, 0x1000)
    g.map_range(1, DEV0, 0x1000, 0x1000)
    assert g.release_domain(1) == 2
    assert g.domains() == ()
    assert g.group_state(12).domain_id is None
    assert g.stats()["releases"] == 1

    with pytest.raises(ig.IommuError) as gone:
        g.release_domain(1)
    assert gone.value.code == "IOMMU_UNKNOWN_DOMAIN"
    assert g.assign_domain(12).domain_id == 1


def test_hotplug_removal_of_the_last_device_releases_the_domain():
    g = single()
    g.assign_domain(12)
    g.map_range(1, DEV0, 0, 0x1000)
    state = g.hotplug_remove(DEV0)
    assert state == ig.GroupState(12, (), None, ())
    assert g.domains() == ()
    assert g.stats()["hotplug_removals"] == 1

    with pytest.raises(ig.IommuError) as absent:
        g.hotplug_remove(DEV0)
    assert absent.value.code == "IOMMU_DEVICE_ABSENT"


def test_hotplug_add_returns_device_as_unassigned_and_allows_reallocation():
    g = single()
    g.assign_domain(12)
    g.hotplug_remove(DEV0)
    state = g.hotplug_add(DEV0)
    assert state == ig.GroupState(12, (DEV0,), None, ())

    with pytest.raises(ig.IommuError) as present:
        g.hotplug_add(DEV0)
    assert present.value.code == "IOMMU_DEVICE_PRESENT"

    with pytest.raises(ig.IommuError) as unknown:
        g.hotplug_add("0000:ff:00.0")
    assert unknown.value.code == "IOMMU_UNKNOWN_DEVICE"
    assert g.assign_domain(12).domain_id == 1
    assert g.stats()["hotplug_adds"] == 1


def test_snapshot_is_detached_and_restore_roundtrips():
    g = single()
    g.assign_domain(12)
    mapping = g.map_range(1, DEV0, 0x1000, 0x1000)
    state = g.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "groups", "domains", "stats"}
    assert set(pristine["groups"]["12"]) == {"devices", "present", "domain_id"}

    state["domains"].clear()
    state["groups"]["12"]["domain_id"] = None
    assert g.domains() == (g.domain(1),)
    assert g.mappings(1) == (mapping,)

    clone = guard()
    clone.restore(pristine)
    assert clone.group_state(12) == g.group_state(12)
    assert clone.mappings(1) == (mapping,)
    assert clone.domain(1).mapping_count == 1
    assert clone.stats()["mappings"] == 1
    clone.unmap_range(1, DEV0, 0x1000, 0x1000)
    assert clone.mappings(1) == ()


def test_restore_rejects_malformed_state_without_touching_live_data():
    g = single()
    g.assign_domain(12)
    g.map_range(1, DEV0, 0x1000, 0x1000)
    good = g.snapshot()

    bad_states = [None]
    for key in ("version", "groups", "domains", "stats"):
        broken = copy.deepcopy(good)
        broken.pop(key)
        bad_states.append(broken)

    broken = copy.deepcopy(good)
    broken["version"] = 5
    bad_states.append(broken)

    broken = copy.deepcopy(good)
    broken["domains"]["1"]["group_id"] = 99
    bad_states.append(broken)

    broken = copy.deepcopy(good)
    broken["domains"]["1"]["mappings"] = {}
    bad_states.append(broken)

    broken = copy.deepcopy(good)
    broken["stats"].pop("allocations")
    bad_states.append(broken)

    for bad in bad_states:
        with pytest.raises(ig.IommuError) as refused:
            g.restore(bad)
        assert refused.value.code == "IOMMU_SNAPSHOT_INVALID"

    assert g.domain(1).mapping_count == 1
    assert g.group_state(12).domain_id == 1
    assert g.stats()["mappings"] == 1


def test_concurrent_allocation_allows_exactly_one_winner():
    g = single()
    errors = []
    winners = []
    barrier = threading.Barrier(8)

    def worker():
        try:
            barrier.wait(timeout=5)
            winners.append(g.assign_domain(12).domain_id)
        except ig.IommuError as exc:
            errors.append(exc.code)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert winners == [1]
    assert errors == ["IOMMU_GROUP_BUSY"] * 7
    assert len(g.domains()) == 1
    assert g.group_state(12).domain_id == 1
    assert g.stats()["allocations"] == 1
