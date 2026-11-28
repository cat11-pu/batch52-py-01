import copy

import pytest

import mass_assignment_scanner as mas

ENDPOINT = "/api/user/update"


class FakeServer:
    """Echo the accepted payload back as the stored record."""

    def __init__(self):
        self.calls = []
        self.state = {}

    def transport(self, endpoint, payload):
        self.calls.append((endpoint, copy.deepcopy(payload)))
        record = self.state.setdefault(endpoint, {})
        record.update(copy.deepcopy(payload))
        return copy.deepcopy(record)

    def reader(self, endpoint):
        return copy.deepcopy(self.state.get(endpoint, {}))


class SilentServer:
    """Accept the request but never persist anything."""

    def __init__(self):
        self.calls = []

    def transport(self, endpoint, payload):
        self.calls.append((endpoint, copy.deepcopy(payload)))
        return {}

    def reader(self, endpoint):
        return {}


def scanner(server=None, **kwargs):
    server = server or FakeServer()
    return mas.MassAssignmentScanner(transport=server.transport,
                                     reader=server.reader, **kwargs)


def test_normalize_field_collapses_variants():
    sc = scanner()
    assert sc.normalize_field("  Role-ID ") == "role_id"
    assert sc.normalize_field("userName") == "username"
    assert sc.normalize_field("A__B") == "a_b"


def test_build_variants_covers_naming_styles_and_nesting():
    sc = scanner()
    variants = sc.build_variants("user_name")
    assert tuple(item.name for item in variants) == (
        "user_name", "userName", "profile.user_name")
    assert variants[1].path == ("userName",)
    assert variants[2].path == ("profile", "user_name")
    assert all(item.value == "admin" for item in variants)


def test_build_variants_respects_max_variants():
    sc = scanner(max_variants=2)
    variants = sc.build_variants("user_name")
    assert tuple(item.name for item in variants) == ("user_name", "userName")


def test_register_endpoint_validates_input():
    sc = scanner()
    sc.register_endpoint(ENDPOINT, ("title", "role_id"))
    with pytest.raises(mas.MassAssignError) as exc:
        sc.register_endpoint(ENDPOINT, ("title",))
    assert exc.value.code == "MASS_ENDPOINT_DUPLICATE"
    with pytest.raises(mas.MassAssignError) as exc:
        sc.register_endpoint("", ("title",))
    assert exc.value.code == "MASS_INVALID_ENDPOINT"
    with pytest.raises(mas.MassAssignError) as exc:
        sc.register_endpoint("/api/x", ())
    assert exc.value.code == "MASS_INVALID_ENDPOINT"


def test_probe_marks_persisted_field_writable():
    server = FakeServer()
    sc = scanner(server)
    sc.register_endpoint(ENDPOINT, ("title",))
    result = sc.probe(ENDPOINT, mas.Variant("title", ("title",), "x"))
    assert result.verdict == "writable"
    assert result.readback == "x"
    assert result.request_sent is True
    assert server.calls == [(ENDPOINT, {"title": "x"})]


def test_probe_marks_accepted_but_unstored_field_rejected():
    server = SilentServer()
    sc = scanner(server)
    sc.register_endpoint(ENDPOINT, ("title",))
    result = sc.probe(ENDPOINT, mas.Variant("title", ("title",), "x"))
    assert result.verdict == "rejected"
    assert result.readback is None
    assert result.request_sent is True
    assert len(server.calls) == 1


def test_probe_of_unknown_endpoint_raises():
    sc = scanner()
    with pytest.raises(mas.MassAssignError) as exc:
        sc.probe(ENDPOINT, mas.Variant("title", ("title",), "x"))
    assert exc.value.code == "MASS_ENDPOINT_UNKNOWN"


def test_probe_of_absent_field_is_ignored_without_request():
    server = FakeServer()
    sc = scanner(server)
    sc.register_endpoint(ENDPOINT, ("title",))
    result = sc.probe(ENDPOINT, mas.Variant("nickname", ("nickname",), "x"))
    assert result.verdict == "ignored"
    assert result.request_sent is False
    assert server.calls == []


def test_findings_keep_probe_order():
    server = FakeServer()
    sc = scanner(server)
    sc.register_endpoint(ENDPOINT, ("title",))
    sc.probe(ENDPOINT, mas.Variant("title", ("title",), "x"))
    sc.probe(ENDPOINT, mas.Variant("profile.title", ("profile", "title"), "x"))
    assert tuple(item.variant for item in sc.findings()) == ("title", "profile.title")
    assert sc.stats()["probes"] == 2


def test_request_budget_is_enforced():
    server = FakeServer()
    sc = scanner(server, max_requests_per_endpoint=1)
    sc.register_endpoint(ENDPOINT, ("title",))
    sc.probe(ENDPOINT, mas.Variant("title", ("title",), "a"))
    with pytest.raises(mas.MassAssignError) as exc:
        sc.probe(ENDPOINT, mas.Variant("profile.title", ("profile", "title"), "b"))
    assert exc.value.code == "MASS_BUDGET_EXHAUSTED"
    assert len(server.calls) == 1


def test_budget_left_shrinks_after_probe():
    server = FakeServer()
    sc = scanner(server, max_requests_per_endpoint=3)
    sc.register_endpoint(ENDPOINT, ("title",))
    assert sc.budget_left(ENDPOINT) == 3
    sc.probe(ENDPOINT, mas.Variant("title", ("title",), "x"))
    assert sc.budget_left(ENDPOINT) == 2


def test_repeated_probe_reuses_conclusion_without_new_request():
    server = FakeServer()
    sc = scanner(server)
    sc.register_endpoint(ENDPOINT, ("title",))
    variant = mas.Variant("title", ("title",), "x")
    first = sc.probe(ENDPOINT, variant)
    second = sc.probe(ENDPOINT, variant)
    assert first == second
    assert len(server.calls) == 1
    assert sc.stats()["requests"] == 1


def test_verify_compares_readback_value():
    server = FakeServer()
    sc = scanner(server)
    sc.register_endpoint(ENDPOINT, ("title",))
    sc.probe(ENDPOINT, mas.Variant("title", ("title",), "x"))
    assert sc.verify(ENDPOINT, "title", "x") is True
    assert sc.verify(ENDPOINT, "title", "y") is False


def test_snapshot_is_detached_and_restore_roundtrips():
    server = FakeServer()
    sc = scanner(server, max_requests_per_endpoint=3)
    sc.register_endpoint(ENDPOINT, ("title",))
    sc.probe(ENDPOINT, mas.Variant("title", ("title",), "x"))
    state = sc.snapshot()
    assert set(state) == {"version", "endpoints", "findings", "budgets", "stats"}
    pristine = copy.deepcopy(state)

    state["findings"].clear()
    state["stats"]["probes"] = 99
    assert len(sc.findings()) == 1
    assert sc.stats()["probes"] == 1

    clone = mas.MassAssignmentScanner(transport=FakeServer().transport,
                                      reader=FakeServer().reader)
    clone.restore(pristine)
    assert len(clone.findings()) == 1
    assert clone.findings()[0].verdict == "writable"
    assert clone.budget_left(ENDPOINT) == 2


def test_restore_rejects_malformed_state_without_touching_live_data():
    server = FakeServer()
    sc = scanner(server)
    sc.register_endpoint(ENDPOINT, ("title",))
    sc.probe(ENDPOINT, mas.Variant("title", ("title",), "x"))
    good_stats = {"probes": 1, "writable": 1, "ignored": 0,
                  "rejected": 0, "overwritten": 0, "requests": 1}
    bad_states = [
        None,
        {},
        {"version": 2, "endpoints": {}, "findings": [], "budgets": {},
         "stats": good_stats},
        {"version": 1, "endpoints": [], "findings": [], "budgets": {},
         "stats": good_stats},
        {"version": 1, "endpoints": {}, "findings": [], "budgets": {}, "stats": {}},
    ]
    for bad in bad_states:
        with pytest.raises(mas.MassAssignError) as exc:
            sc.restore(bad)
        assert exc.value.code == "MASS_SNAPSHOT_INVALID"
    assert len(sc.findings()) == 1
    assert sc.stats()["probes"] == 1
