import copy
import threading

import pytest

import time_namespace_offset_guard as tg

NS = "ctr-a"
NS2 = "ctr-b"
SEC = tg.SECOND_NS


def guard(**kwargs):
    return tg.TimeNamespaceGuard(**kwargs)


def prepared(**kwargs):
    instance = guard(**kwargs)
    instance.create_namespace(NS)
    return instance


def test_create_namespace_defaults_and_sorted_listing():
    g = guard()
    state = g.create_namespace(NS)
    assert state == tg.NamespaceState(ns_id=NS, generation=0, monotonic_offset_ns=0,
                                      boottime_offset_ns=0, drift_ns=0, frozen=False)
    g.create_namespace("alpha")
    assert [row.ns_id for row in g.namespaces()] == ["alpha", NS]
    assert g.namespace(NS) == state
    assert g.stats() == {"namespaces": 2, "sets": 0, "rejected": 0, "reads": 0,
                         "conversions": 0, "restores": 0}


def test_create_namespace_rejects_duplicate_invalid_and_overflow():
    g = guard(max_namespaces=2)
    g.create_namespace(NS)
    with pytest.raises(tg.TimeNamespaceError) as duplicate:
        g.create_namespace(NS)
    assert duplicate.value.code == "TNS_NAMESPACE_EXISTS"

    for bad in ("", "   ", "ns/1", "a" * 65, None):
        with pytest.raises(tg.TimeNamespaceError) as refused:
            g.create_namespace(bad)
        assert refused.value.code == "TNS_NAMESPACE_INVALID"

    g.create_namespace(NS2)
    with pytest.raises(tg.TimeNamespaceError) as full:
        g.create_namespace("ctr-c")
    assert full.value.code == "TNS_CAPACITY_EXCEEDED"
    assert [row.ns_id for row in g.namespaces()] == [NS, NS2]


def test_set_offset_forward_bumps_generation_and_reports_change():
    g = prepared()
    change = g.set_offset(NS, monotonic_offset_ns=5 * SEC, boottime_offset_ns=7 * SEC)
    assert change == tg.OffsetChange(ns_id=NS, generation=1, previous_monotonic_ns=0,
                                     monotonic_offset_ns=5 * SEC, previous_boottime_ns=0,
                                     boottime_offset_ns=7 * SEC, drift_ns=0)
    state = g.namespace(NS)
    assert (state.generation, state.monotonic_offset_ns,
            state.boottime_offset_ns) == (1, 5 * SEC, 7 * SEC)

    assert g.set_offset(NS, monotonic_offset_ns=6 * SEC).generation == 2
    assert g.namespace(NS).boottime_offset_ns == 7 * SEC
    assert g.stats() == {"namespaces": 1, "sets": 2, "rejected": 0, "reads": 0,
                         "conversions": 0, "restores": 0}


def test_set_offset_partial_update_leaves_other_clock_untouched():
    g = prepared()
    g.set_offset(NS, boottime_offset_ns=3 * SEC)
    change = g.set_offset(NS, monotonic_offset_ns=SEC)
    assert (change.previous_monotonic_ns, change.monotonic_offset_ns) == (0, SEC)
    assert (change.previous_boottime_ns, change.boottime_offset_ns) == (3 * SEC, 3 * SEC)
    assert change.generation == 2
    assert g.namespace(NS).boottime_offset_ns == 3 * SEC


def test_read_clock_applies_namespace_offsets():
    g = prepared()
    g.set_offset(NS, monotonic_offset_ns=SEC, boottime_offset_ns=2 * SEC)
    mono = g.read_clock(NS, "MONOTONIC", 10 * SEC)
    assert mono == tg.ClockReading(ns_id=NS, clock="MONOTONIC", host_ns=10 * SEC,
                                   value_ns=11 * SEC, generation=1)
    boot = g.read_clock(NS, "BOOTTIME", 10 * SEC)
    assert boot.value_ns == 12 * SEC
    assert boot.generation == 1
    assert g.stats()["reads"] == 2


def test_read_clock_realtime_is_not_shifted():
    g = prepared()
    g.set_offset(NS, monotonic_offset_ns=SEC, boottime_offset_ns=SEC)
    real = g.read_clock(NS, "REALTIME", 42 * SEC)
    assert real.value_ns == 42 * SEC
    assert real.host_ns == 42 * SEC
    assert real.clock == "REALTIME"
    assert real.generation == 1


def test_read_clock_rejects_unknown_clock_namespace_and_bad_host_value():
    g = prepared()
    with pytest.raises(tg.TimeNamespaceError) as unknown_clock:
        g.read_clock(NS, "TAI", SEC)
    assert unknown_clock.value.code == "TNS_UNKNOWN_CLOCK"

    with pytest.raises(tg.TimeNamespaceError) as unknown_ns:
        g.read_clock("missing", "MONOTONIC", SEC)
    assert unknown_ns.value.code == "TNS_UNKNOWN_NAMESPACE"

    with pytest.raises(tg.TimeNamespaceError) as bad_host:
        g.read_clock(NS, "MONOTONIC", "1000")
    assert bad_host.value.code == "TNS_READ_INVALID"
    assert g.stats()["reads"] == 0


def test_set_offset_refuses_empty_unknown_and_non_integer_requests():
    g = prepared()
    with pytest.raises(tg.TimeNamespaceError) as empty:
        g.set_offset(NS)
    assert empty.value.code == "TNS_NO_OFFSET"

    with pytest.raises(tg.TimeNamespaceError) as unknown_ns:
        g.set_offset("missing", monotonic_offset_ns=SEC)
    assert unknown_ns.value.code == "TNS_UNKNOWN_NAMESPACE"

    with pytest.raises(tg.TimeNamespaceError) as bad_value:
        g.set_offset(NS, monotonic_offset_ns="1000")
    assert bad_value.value.code == "TNS_OFFSET_INVALID"

    assert g.stats()["rejected"] == 3
    assert g.stats()["sets"] == 0
    assert g.namespace(NS).generation == 0


def test_to_host_inverts_read_clock():
    g = prepared()
    g.set_offset(NS, monotonic_offset_ns=4 * SEC)
    reading = g.read_clock(NS, "MONOTONIC", 7 * SEC)
    assert g.to_host(NS, reading.value_ns, clock="MONOTONIC") == 7 * SEC
    assert g.to_host(NS, 99 * SEC, clock="REALTIME") == 99 * SEC
    assert g.stats()["conversions"] == 2


def test_convert_between_namespaces_uses_each_side_offset():
    g = prepared()
    g.create_namespace(NS2)
    g.set_offset(NS, monotonic_offset_ns=3 * SEC)
    assert g.convert_between(NS, NS, 5 * SEC) == 5 * SEC
    assert g.convert_between(NS, NS2, 10 * SEC) == 7 * SEC
    assert g.convert_between(NS2, NS, 10 * SEC) == 13 * SEC
    assert g.convert_between(NS, NS2, 10 * SEC, clock="REALTIME") == 10 * SEC
    assert g.stats()["conversions"] == 4


def test_freeze_blocks_settings_but_keeps_reads_working():
    g = prepared()
    g.set_offset(NS, monotonic_offset_ns=SEC)
    assert g.freeze(NS).frozen is True

    with pytest.raises(tg.TimeNamespaceError) as frozen:
        g.set_offset(NS, monotonic_offset_ns=2 * SEC)
    assert frozen.value.code == "TNS_NAMESPACE_FROZEN"

    assert g.read_clock(NS, "MONOTONIC", 0).value_ns == SEC
    assert g.thaw(NS).frozen is False
    assert g.set_offset(NS, monotonic_offset_ns=2 * SEC).generation == 2

    with pytest.raises(tg.TimeNamespaceError) as unknown_ns:
        g.freeze("missing")
    assert unknown_ns.value.code == "TNS_UNKNOWN_NAMESPACE"


def test_remove_namespace_returns_state_and_drops_reads():
    g = prepared()
    g.create_namespace(NS2)
    removed = g.remove_namespace(NS2)
    assert removed.ns_id == NS2
    assert removed.generation == 0
    assert [row.ns_id for row in g.namespaces()] == [NS]

    with pytest.raises(tg.TimeNamespaceError) as again:
        g.remove_namespace(NS2)
    assert again.value.code == "TNS_UNKNOWN_NAMESPACE"

    with pytest.raises(tg.TimeNamespaceError) as read_removed:
        g.read_clock(NS2, "MONOTONIC", 0)
    assert read_removed.value.code == "TNS_UNKNOWN_NAMESPACE"


def test_snapshot_is_detached_and_restore_roundtrips():
    g = prepared()
    g.set_offset(NS, monotonic_offset_ns=2 * SEC, boottime_offset_ns=3 * SEC)
    g.freeze(NS)
    state = g.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "namespaces", "stats"}
    assert set(pristine["namespaces"][NS]) == {"ns_id", "generation", "monotonic_offset_ns",
                                               "boottime_offset_ns", "drift_ns", "frozen"}

    state["namespaces"][NS]["monotonic_offset_ns"] = 999
    state["namespaces"].clear()
    state["stats"]["sets"] = 999
    assert g.namespace(NS).monotonic_offset_ns == 2 * SEC
    assert g.stats()["sets"] == 1

    clone = guard()
    clone.restore(pristine)
    assert clone.namespace(NS) == g.namespace(NS)
    assert clone.stats()["namespaces"] == 1
    assert clone.stats()["sets"] == 1
    assert clone.stats()["restores"] == 1
    with pytest.raises(tg.TimeNamespaceError) as still_frozen:
        clone.set_offset(NS, monotonic_offset_ns=4 * SEC)
    assert still_frozen.value.code == "TNS_NAMESPACE_FROZEN"


def test_restore_rejects_malformed_state_without_touching_live_data():
    g = prepared()
    g.set_offset(NS, monotonic_offset_ns=SEC)
    good_ns = {"ns_id": NS, "generation": 1, "monotonic_offset_ns": SEC,
               "boottime_offset_ns": 0, "drift_ns": 0, "frozen": False}
    good_stats = {"namespaces": 1, "sets": 1, "rejected": 0, "reads": 0,
                  "conversions": 0, "restores": 0}
    bad_states = [
        None,
        {},
        {"version": 2, "namespaces": {}, "stats": good_stats},
        {"version": 1, "namespaces": [], "stats": good_stats},
        {"version": 1, "namespaces": {NS: {"ns_id": NS}}, "stats": good_stats},
        {"version": 1, "namespaces": {NS: dict(good_ns, frozen="no")}, "stats": good_stats},
        {"version": 1, "namespaces": {NS: dict(good_ns, generation=-1)}, "stats": good_stats},
        {"version": 1, "namespaces": {NS: good_ns}, "stats": {"sets": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(tg.TimeNamespaceError) as refused:
            g.restore(bad)
        assert refused.value.code == "TNS_SNAPSHOT_INVALID"

    assert g.namespace(NS).monotonic_offset_ns == SEC
    assert g.namespace(NS).generation == 1
    assert g.stats()["sets"] == 1


def test_concurrent_reads_observe_matching_offset_and_generation():
    g = prepared()
    step = 10_000
    rounds = 200
    errors = []
    observed = [(0, 0)]
    stop = threading.Event()

    def reader():
        while not stop.is_set():
            try:
                state = g.namespace(NS)
                observed.append((state.generation, state.monotonic_offset_ns))
            except Exception as exc:  # pragma: no cover - reported through errors
                errors.append(repr(exc))

    def writer():
        try:
            for index in range(1, rounds + 1):
                g.set_offset(NS, monotonic_offset_ns=index * step,
                             boottime_offset_ns=index * step)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))
        finally:
            stop.set()

    readers = [threading.Thread(target=reader) for _ in range(4)]
    for thread in readers:
        thread.start()
    writer_thread = threading.Thread(target=writer)
    writer_thread.start()
    writer_thread.join()
    for thread in readers:
        thread.join()

    assert errors == []
    assert observed
    assert all(offset == generation * step for generation, offset in observed)
    assert g.namespace(NS).generation == rounds
    assert g.stats()["sets"] == rounds
