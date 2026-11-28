import copy
import struct
import threading

import pytest

import netlink_attr_guard as nag


def attr(type_id, payload=b"", nested=False):
    raw = type_id | (nag.NLA_F_NESTED if nested else 0)
    body = struct.pack("<HH", 4 + len(payload), raw) + payload
    return body + b"\x00" * ((-len(body)) % 4)


def guard(**kwargs):
    return nag.NetlinkAttrGuard(**kwargs)


def test_parse_single_attribute_and_empty_buffer():
    parsed = nag.parse_attrs(attr(1, b"ABCD"))
    assert len(parsed) == 1
    row = parsed[0]
    assert (row.type_id, row.nested, row.payload, row.offset) == (
        1, False, b"ABCD", 0)
    assert row.children == ()
    assert nag.parse_attrs(b"") == ()


def test_parse_multiple_attributes_uses_aligned_offsets():
    buffer = attr(1, b"AB") + attr(2, b"") + attr(3, b"WXYZ")
    rows = nag.parse_attrs(buffer)
    assert [row.type_id for row in rows] == [1, 2, 3]
    assert [row.offset for row in rows] == [0, 8, 12]
    assert [row.payload for row in rows] == [b"AB", b"", b"WXYZ"]


def test_parse_rejects_truncated_and_malformed_headers():
    with pytest.raises(nag.NetlinkAttrError) as exc:
        nag.parse_attrs(b"\x08\x00")
    assert exc.value.code == "NATTR_TRUNCATED"
    assert exc.value.offset == 0
    with pytest.raises(nag.NetlinkAttrError) as exc:
        nag.parse_attrs(struct.pack("<HH", 3, 1))
    assert exc.value.code == "NATTR_INVALID_LEN"
    with pytest.raises(nag.NetlinkAttrError) as exc:
        nag.parse_attrs(struct.pack("<HH", 16, 1) + b"XXXX")
    assert exc.value.code == "NATTR_TRUNCATED"
    assert exc.value.offset == 0


def test_parse_nested_attribute_exposes_children_with_absolute_offsets():
    buffer = attr(5, attr(1) + attr(2), nested=True)
    parsed = nag.parse_attrs(buffer)
    assert len(parsed) == 1
    outer = parsed[0]
    assert (outer.type_id, outer.nested) == (5, True)
    assert [child.type_id for child in outer.children] == [1, 2]
    assert [child.offset for child in outer.children] == [4, 8]
    assert all(child.nested is False for child in outer.children)
    assert outer.payload == attr(1) + attr(2)
    deepest = attr(1)
    middle = attr(2, deepest, nested=True)
    deeper = attr(3, middle, nested=True)
    with pytest.raises(nag.NetlinkAttrError) as exc:
        nag.parse_attrs(deeper, max_depth=1)
    assert exc.value.code == "NATTR_DEPTH_EXCEEDED"


def test_validate_accepts_policy_conforming_request_and_counts_it():
    g = guard()
    g.define_policy("RTM_NEWLINK", required=(1,), optional=(2,), write=True)
    g.set_namespace_mode("net0", "rw")
    report = g.validate("net0", "RTM_NEWLINK", attr(1, b"AAAA") + attr(2, b"BB"))
    assert report.ok is True
    assert report.code == "ok"
    assert report.request_type == "RTM_NEWLINK"
    assert report.namespace == "net0"
    assert [row.type_id for row in report.attrs] == [1, 2]
    assert report.missing == ()
    assert report.offset is None
    assert g.stats() == {"policies": 1, "namespaces": 1, "validated": 1,
                         "rejected": 0, "dumped": 0}


def test_missing_required_attributes_are_reported():
    g = guard()
    g.define_policy("RTM_NEWLINK", required=(1, 3), optional=())
    g.set_namespace_mode("net0", "rw")
    report = g.validate("net0", "RTM_NEWLINK", attr(1, b"AAAA"))
    assert report.ok is False
    assert report.code == "missing_required"
    assert report.missing == (3,)
    assert g.stats()["rejected"] == 1


def test_unexpected_attribute_reports_its_offset():
    g = guard()
    g.define_policy("RTM_NEWLINK", required=(1,), optional=())
    g.set_namespace_mode("net0", "rw")
    report = g.validate("net0", "RTM_NEWLINK", attr(1, b"AAAA") + attr(9))
    assert report.ok is False
    assert report.code == "unexpected_attr"
    assert report.offset == 8


def test_duplicate_attribute_reports_second_offset():
    g = guard()
    g.define_policy("RTM_NEWLINK", required=(1,), optional=())
    g.set_namespace_mode("net0", "rw")
    report = g.validate("net0", "RTM_NEWLINK",
                        attr(1, b"AAAA") + attr(1, b"BBBB"))
    assert report.ok is False
    assert report.code == "duplicate_attr"
    assert report.offset == 8


def test_unknown_namespace_and_policy_are_rejected():
    g = guard()
    g.define_policy("RTM_NEWLINK", required=(1,), optional=())
    g.set_namespace_mode("net0", "rw")
    with pytest.raises(nag.NetlinkAttrError) as exc:
        g.validate("net404", "RTM_NEWLINK", attr(1))
    assert exc.value.code == "NATTR_NAMESPACE_UNKNOWN"
    with pytest.raises(nag.NetlinkAttrError) as exc:
        g.validate("net0", "RTM_NOPE", attr(1))
    assert exc.value.code == "NATTR_POLICY_UNKNOWN"


def test_namespace_modes_gate_read_and_write_requests():
    g = guard()
    g.define_policy("RTM_GETLINK", required=(1,), optional=(), write=False)
    g.define_policy("RTM_NEWLINK", required=(1,), optional=(), write=True)
    g.set_namespace_mode("net-ro", "ro")
    g.set_namespace_mode("net-rw", "rw")
    assert g.namespaces() == (("net-ro", "ro"), ("net-rw", "rw"))
    assert g.validate("net-ro", "RTM_GETLINK", attr(1)).ok is True
    assert g.validate("net-rw", "RTM_NEWLINK", attr(1)).ok is True
    with pytest.raises(nag.NetlinkAttrError) as exc:
        g.set_namespace_mode("net-ro", "readonly")
    assert exc.value.code == "NATTR_NAMESPACE_INVALID"


def test_total_length_and_attribute_count_caps_are_enforced():
    small = guard(max_total_len=8)
    small.define_policy("RTM_NEWLINK", required=(1,), optional=())
    small.set_namespace_mode("net0", "rw")
    with pytest.raises(nag.NetlinkAttrError) as exc:
        small.validate("net0", "RTM_NEWLINK", attr(1, b"AAAA") + attr(2, b"BB"))
    assert exc.value.code == "NATTR_TOO_LARGE"
    narrow = guard(max_attrs=1)
    narrow.define_policy("RTM_NEWLINK", required=(), optional=(1, 2))
    narrow.set_namespace_mode("net0", "rw")
    with pytest.raises(nag.NetlinkAttrError) as exc:
        narrow.validate("net0", "RTM_NEWLINK", attr(1) + attr(2))
    assert exc.value.code == "NATTR_TOO_MANY"


def test_slice_dump_returns_short_pages_and_cursor():
    g = guard(dump_budget=8)
    page = g.slice_dump([10, 20, 30])
    assert page.items == (10, 20, 30)
    assert page.has_more is False
    assert page.next_cursor is None
    tail = g.slice_dump([10, 20, 30], cursor=1)
    assert tail.items == (20, 30)
    assert tail.has_more is False
    empty = g.slice_dump([10, 20, 30], cursor=3)
    assert empty.items == ()
    assert empty.next_cursor is None
    assert g.stats()["dumped"] == 5


def test_snapshot_is_detached_and_restore_roundtrips():
    g = guard()
    g.define_policy("RTM_NEWLINK", required=(1,), optional=(2,), write=True)
    g.set_namespace_mode("net0", "rw")
    g.validate("net0", "RTM_NEWLINK", attr(1) + attr(2))
    state = g.snapshot()
    assert set(state) == {"version", "policies", "namespaces", "stats"}
    saved = copy.deepcopy(state)
    state["policies"].clear()
    state["stats"]["validated"] = 99
    assert g.stats()["validated"] == 1
    clone = guard()
    clone.restore(saved)
    assert clone.policies() == ("RTM_NEWLINK",)
    assert clone.validate("net0", "RTM_NEWLINK", attr(1) + attr(2)).ok is True
    assert clone.stats()["validated"] == 2


def test_restore_rejects_malformed_state_without_touching_live_data():
    g = guard()
    g.define_policy("RTM_NEWLINK", required=(1,), optional=())
    g.set_namespace_mode("net0", "rw")
    bad_states = [
        None,
        {},
        {"version": 1},
        {"version": 1, "policies": [], "namespaces": {}, "stats": {}},
        {"version": 1, "policies": {}, "namespaces": [], "stats": {}},
    ]
    for bad in bad_states:
        with pytest.raises(nag.NetlinkAttrError) as exc:
            g.restore(bad)
        assert exc.value.code == "NATTR_SNAPSHOT_INVALID"
    assert g.policies() == ("RTM_NEWLINK",)
    assert g.validate("net0", "RTM_NEWLINK", attr(1)).ok is True


def test_concurrent_policy_swap_never_mixes_required_sets():
    g = guard()
    g.set_namespace_mode("net0", "rw")
    g.define_policy("RTM_NEWLINK", required=(1,), optional=())
    outcomes = set()
    errors = []

    def writer():
        try:
            for index in range(150):
                if index % 2:
                    g.define_policy("RTM_NEWLINK", required=(1,), optional=())
                else:
                    g.define_policy("RTM_NEWLINK", required=(1, 2), optional=())
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    def reader():
        try:
            for _ in range(150):
                report = g.validate("net0", "RTM_NEWLINK", attr(1))
                outcomes.add((report.ok, report.code, report.missing))
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=writer)]
    threads += [threading.Thread(target=reader) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert errors == []
    assert outcomes <= {(True, "ok", ()), (False, "missing_required", (2,))}
    assert outcomes
