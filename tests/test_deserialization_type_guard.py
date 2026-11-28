import copy
import threading

import pytest

import deserialization_type_guard as dg

NOW = "2026-11-28T09:00:00+00:00"
LATER = "2026-11-28T09:05:00+00:00"


def guard(**kwargs):
    return dg.DeserializationTypeGuard(**kwargs)


def test_register_type_and_describe():
    g = guard()
    spec = g.register_type("app.models.User", {"id": "str", "name": "str"},
                           polymorphic=True)
    assert isinstance(spec, dg.TypeSpec)
    assert spec.qualified_name == "app.models.User"
    assert [(f.name, f.type_name) for f in spec.fields] == [
        ("id", "str"), ("name", "str")]
    assert spec.polymorphic is True
    assert g.describe_type("app.models.User") == spec
    plain = g.register_type("app.models.Audit", {"action": "str"})
    assert plain.polymorphic is False


def test_duplicate_registration_is_idempotent_and_conflict_rejected():
    g = guard()
    first = g.register_type("app.models.User", {"id": "str"})
    second = g.register_type("app.models.User", {"id": "str"})
    assert second == first
    assert g.stats()["duplicates"] == 1
    with pytest.raises(dg.TypeGuardError) as exc:
        g.register_type("app.models.User", {"id": "int"})
    assert exc.value.code == "TYPE_DUPLICATE"
    assert g.describe_type("app.models.User") == first


def test_allow_type_requires_registration_and_toggles():
    g = guard()
    with pytest.raises(dg.TypeGuardError) as exc:
        g.allow_type("app.models.Ghost")
    assert exc.value.code == "TYPE_UNKNOWN"
    g.register_type("app.models.User", {})
    assert g.is_allowed("app.models.User") is False
    g.allow_type("app.models.User")
    assert g.is_allowed("app.models.User") is True
    assert g.disallow_type("app.models.User") is True
    assert g.disallow_type("app.models.User") is False
    assert g.is_allowed("app.models.User") is False


def test_parse_payload_roundtrip_and_rejects_invalid():
    g = guard()
    raw = '{"__type__": "app.models.User", "name": "kim"}'
    assert g.parse_payload(raw) == {"__type__": "app.models.User", "name": "kim"}
    for bad in ["{not json", "[]", '"text"', "null"]:
        with pytest.raises(dg.TypeGuardError) as exc:
            g.parse_payload(bad)
        assert exc.value.code == "PAYLOAD_INVALID"


def test_resolve_field_type_returns_declared_name():
    g = guard()
    g.register_type("app.models.User", {"address": "app.models.Address", "id": "str"})
    g.register_type("app.models.Address", {"city": "str"})
    assert g.resolve_field_type("app.models.User", "address") == "app.models.Address"
    assert g.resolve_field_type("app.models.User", "id") == "str"
    with pytest.raises(dg.TypeGuardError) as exc:
        g.resolve_field_type("app.models.User", "missing")
    assert exc.value.code == "FIELD_NOT_DECLARED"
    with pytest.raises(dg.TypeGuardError) as exc2:
        g.resolve_field_type("app.models.Ghost", "id")
    assert exc2.value.code == "TYPE_UNKNOWN"


def test_validate_allowed_payload_records_chain_and_audit():
    g = guard()
    g.register_type("app.models.Address", {"city": "str"})
    g.register_type("app.models.User", {"id": "str", "address": "app.models.Address"})
    g.allow_type("app.models.Address")
    g.allow_type("app.models.User")
    payload = {"id": "u-1",
               "address": {"__type__": "app.models.Address", "city": "SH"}}
    out = g.validate_payload(payload, root_type="app.models.User", now=NOW)
    assert out.allowed is True
    assert out.code == "OK"
    assert out.blocked_type is None
    assert out.chain == ("app.models.User", "app.models.Address")
    entries = g.audit_entries()
    assert len(entries) == 1
    assert entries[0]["seq"] == 1
    assert entries[0]["root_type"] == "app.models.User"
    assert entries[0]["allowed"] is True
    assert g.stats() == {"decisions": 1, "allowed": 1, "blocked": 0,
                         "graphs": 0, "duplicates": 0}


def test_validate_blocked_root_type():
    g = guard()
    g.register_type("app.models.User", {"id": "str"})
    out = g.validate_payload({"id": "u-1"}, root_type="app.models.User")
    assert out.allowed is False
    assert out.code == "TYPE_NOT_ALLOWED"
    assert out.blocked_type == "app.models.User"
    assert out.chain == ("app.models.User",)
    assert g.stats()["blocked"] == 1
    assert g.audit_entries()[-1]["code"] == "TYPE_NOT_ALLOWED"


def test_validate_rejects_undeclared_field():
    g = guard()
    g.register_type("app.models.User", {"id": "str"})
    g.allow_type("app.models.User")
    out = g.validate_payload({"id": "u-1", "is_admin": True},
                             root_type="app.models.User", now=NOW)
    assert out.allowed is False
    assert out.code == "FIELD_NOT_DECLARED"
    assert out.blocked_type == "app.models.User"
    assert g.stats()["blocked"] == 1


def test_validate_rejects_missing_required_field():
    g = guard()
    g.register_type("app.models.User", {"id": "str", "name": "str"})
    g.allow_type("app.models.User")
    out = g.validate_payload({"id": "u-1"}, root_type="app.models.User")
    assert out.allowed is False
    assert out.code == "FIELD_MISSING"
    assert out.blocked_type == "app.models.User"


def test_audit_is_bounded():
    g = guard(max_audit=3)
    g.register_type("app.models.User", {"id": "str"})
    g.allow_type("app.models.User")
    for _ in range(5):
        g.validate_payload({"id": "u-1"}, root_type="app.models.User", now=NOW)
    entries = g.audit_entries()
    assert len(entries) == 3
    assert [entry["seq"] for entry in entries] == [3, 4, 5]
    assert g.stats()["decisions"] == 5


def test_build_type_graph_diamond():
    g = guard()
    g.register_type("app.models.Root", {"left": "app.models.Left",
                                        "right": "app.models.Right"})
    g.register_type("app.models.Left", {"leaf": "app.models.Leaf"})
    g.register_type("app.models.Right", {"leaf": "app.models.Leaf"})
    g.register_type("app.models.Leaf", {"value": "str"})
    graph = g.build_type_graph("app.models.Root")
    assert graph.root == "app.models.Root"
    assert graph.nodes == ("app.models.Leaf", "app.models.Left",
                           "app.models.Right", "app.models.Root")
    assert graph.edges == (("app.models.Left", "app.models.Leaf"),
                           ("app.models.Right", "app.models.Leaf"),
                           ("app.models.Root", "app.models.Left"),
                           ("app.models.Root", "app.models.Right"))
    assert graph.depth == 2
    assert g.stats()["graphs"] == 1


def test_build_type_graph_depth_limit():
    g = guard(max_depth=3)
    names = [f"app.models.L{index}" for index in range(5)]
    for index in range(4):
        g.register_type(names[index], {"next": names[index + 1]})
    g.register_type(names[4], {"value": "str"})
    with pytest.raises(dg.TypeGuardError) as exc:
        g.build_type_graph(names[0])
    assert exc.value.code == "DEPTH_LIMIT_EXCEEDED"


def test_snapshot_detached_and_restore_roundtrip():
    g = guard()
    g.register_type("app.models.User", {"id": "str"})
    g.allow_type("app.models.User")
    g.validate_payload({"id": "u-1"}, root_type="app.models.User", now=NOW)
    state = g.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"schema", "types", "allowed", "audit", "stats"}

    state["allowed"].clear()
    state["stats"]["decisions"] = 99
    assert g.is_allowed("app.models.User") is True
    assert g.stats()["decisions"] == 1

    clone = guard()
    clone.restore(pristine)
    assert clone.is_allowed("app.models.User") is True
    assert clone.describe_type("app.models.User").fields == (
        dg.FieldSpec("id", "str"),)
    assert clone.audit_entries()[-1]["code"] == "OK"
    assert clone.stats()["decisions"] == 1


def test_restore_rejects_malformed_state_keeps_live_data():
    g = guard()
    g.register_type("app.models.User", {"id": "str"})
    g.allow_type("app.models.User")
    bad_states = [
        None,
        {},
        {"schema": 1, "types": "nope", "allowed": [], "audit": [], "stats": {}},
        {"schema": 1, "types": [], "allowed": "x", "audit": [], "stats": {}},
        {"schema": 1, "types": [], "allowed": [], "audit": [],
         "stats": {"decisions": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(dg.TypeGuardError) as exc:
            g.restore(bad)
        assert exc.value.code == "SNAPSHOT_INVALID"
    assert g.is_allowed("app.models.User") is True
    assert g.describe_type("app.models.User").qualified_name == "app.models.User"


def test_concurrent_registration_and_validation():
    g = guard()
    names = [f"app.models.T{index:02d}" for index in range(12)]
    errors = []
    barrier = threading.Barrier(len(names))

    def worker(name):
        try:
            barrier.wait(timeout=5)
            g.register_type(name, {"value": "str"})
            g.allow_type(name)
            out = g.validate_payload({"value": "x"}, root_type=name, now=NOW)
            assert out.allowed is True
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(name,)) for name in names]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(g.snapshot()["types"]) == len(names)
    assert g.stats()["decisions"] == len(names)
    assert g.stats()["duplicates"] == 0
