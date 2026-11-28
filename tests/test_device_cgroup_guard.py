import copy
import threading

import pytest

import device_cgroup_guard as dcg


def guard(**kwargs):
    return dcg.DeviceCgroupGuard(**kwargs)


def test_rule_insertion_is_idempotent_and_keeps_ordinals():
    g = guard()
    g.create_group("root")
    rule = g.add_rule("root", "allow", 10, 1)
    assert (rule.group, rule.action, rule.major, rule.minor) == ("root", "allow", 10, 1)
    assert rule.ordinal == 1
    assert g.add_rule("root", "allow", 10, 1) == rule
    wild = g.add_rule("root", "allow", "*", "*")
    assert (wild.major, wild.minor, wild.ordinal) == ("*", "*", 2)
    assert [row.action for row in g.rules_for("root")] == ["allow", "allow"]
    assert g.stats() == {"rules": 2, "groups": 1, "evaluations": 0,
                         "allowed": 0, "denied": 0, "hot_updates": 0}


def test_invalid_rule_and_unknown_group_are_rejected():
    g = guard()
    g.create_group("g")
    with pytest.raises(dcg.DeviceCgroupError) as exc:
        g.add_rule("g", "permit", 10, 1)
    assert exc.value.code == "DEVICE_RULE_INVALID"
    with pytest.raises(dcg.DeviceCgroupError) as exc:
        g.add_rule("g", "allow", -1, 0)
    assert exc.value.code == "DEVICE_RULE_INVALID"
    with pytest.raises(dcg.DeviceCgroupError) as exc:
        g.add_rule("g", "allow", "*", 5)
    assert exc.value.code == "DEVICE_RULE_INVALID"
    with pytest.raises(dcg.DeviceCgroupError) as exc:
        g.add_rule("missing", "allow", 1, 1)
    assert exc.value.code == "DEVICE_GROUP_UNKNOWN"
    assert g.rules_for("g") == ()
    assert g.stats()["rules"] == 0


def test_exact_rule_allows_matching_device():
    g = guard()
    g.create_group("root")
    g.add_rule("root", "allow", 10, 1)
    access = g.evaluate("root", 10, 1)
    assert access.allowed is True
    assert access.reason == "allow"
    assert access.matched_group == "root"
    assert access.matched_rule.action == "allow"
    assert (access.matched_rule.major, access.matched_rule.minor) == (10, 1)
    assert g.stats()["evaluations"] == 1
    assert g.stats()["allowed"] == 1


def test_wildcard_allow_and_default_deny_groups():
    g = guard()
    g.create_group("wild")
    g.add_rule("wild", "allow", "*", "*")
    assert g.evaluate("wild", 8, 3).allowed is True
    g.create_group("empty")
    access = g.evaluate("empty", 8, 3)
    assert access.allowed is False
    assert access.reason == "no_allow"
    assert access.matched_rule is None
    assert g.stats()["evaluations"] == 2
    assert g.stats()["denied"] == 1


def test_deny_beats_allow_for_the_same_device_in_one_group():
    g = guard()
    g.create_group("g")
    g.add_rule("g", "allow", 10, 1)
    g.add_rule("g", "deny", 10, 1)
    access = g.evaluate("g", 10, 1)
    assert access.allowed is False
    assert access.reason == "deny"
    assert access.matched_group == "g"
    assert access.matched_rule.action == "deny"
    assert g.stats()["denied"] == 1


def test_remove_rule_reports_count_and_updates_verdicts():
    g = guard()
    g.create_group("g")
    g.add_rule("g", "allow", 10, 1)
    g.add_rule("g", "allow", 10, 2)
    assert g.remove_rule("g", "allow", 10, 1) == 1
    assert g.remove_rule("g", "allow", 10, 1) == 0
    assert [(row.major, row.minor) for row in g.rules_for("g")] == [(10, 2)]
    assert g.evaluate("g", 10, 1).allowed is False
    assert g.evaluate("g", 10, 2).allowed is True


def test_unknown_group_and_missing_parent_are_rejected():
    g = guard()
    g.create_group("root")
    with pytest.raises(dcg.DeviceCgroupError) as exc:
        g.evaluate("nope", 1, 1)
    assert exc.value.code == "DEVICE_GROUP_UNKNOWN"
    with pytest.raises(dcg.DeviceCgroupError) as exc:
        g.create_group("child", parent="nope")
    assert exc.value.code == "DEVICE_GROUP_UNKNOWN"
    with pytest.raises(dcg.DeviceCgroupError) as exc:
        g.create_group("root")
    assert exc.value.code == "DEVICE_GROUP_EXISTS"
    assert g.groups() == ("root",)


def test_child_group_inherits_parent_allow_and_reports_chain():
    g = guard()
    g.create_group("root")
    g.create_group("child", parent="root")
    g.add_rule("root", "allow", 10, 5)
    access = g.evaluate("child", 10, 5)
    assert access.allowed is True
    assert access.reason == "allow"
    assert access.matched_group == "root"
    assert g.audit_chain("child", 10, 5) == (("root", "allow"), ("child", "inherit"))


def test_child_deny_narrows_permission_but_parent_stays_allowed():
    g = guard()
    g.create_group("root")
    g.create_group("child", parent="root")
    g.add_rule("root", "allow", 10, 5)
    g.add_rule("child", "deny", 10, 5)
    child = g.evaluate("child", 10, 5)
    assert child.allowed is False
    assert child.reason == "deny"
    assert child.matched_group == "child"
    assert g.evaluate("root", 10, 5).allowed is True


def test_drop_group_removes_the_whole_subtree():
    g = guard()
    g.create_group("root")
    g.create_group("child", parent="root")
    g.create_group("other")
    assert g.drop_group("root") == 2
    assert g.groups() == ("other",)
    with pytest.raises(dcg.DeviceCgroupError) as exc:
        g.evaluate("child", 10, 5)
    assert exc.value.code == "DEVICE_GROUP_UNKNOWN"


def test_rule_capacity_is_a_hard_limit():
    g = guard(max_rules=2)
    g.create_group("g")
    g.add_rule("g", "allow", 10, 1)
    g.add_rule("g", "allow", 10, 2)
    with pytest.raises(dcg.DeviceCgroupError) as exc:
        g.add_rule("g", "allow", 10, 3)
    assert exc.value.code == "DEVICE_CAPACITY_EXCEEDED"
    assert len(g.rules_for("g")) == 2


def test_set_rules_replaces_atomically_and_reports_affected_devices():
    g = guard()
    g.create_group("g")
    g.add_rule("g", "allow", 10, 1)
    assert g.evaluate("g", 10, 1).allowed is True
    affected = g.set_rules("g", [("deny", 10, 1), ("allow", 10, 2)])
    assert affected == ((10, 1),)
    assert [(row.action, row.major, row.minor) for row in g.rules_for("g")] == [
        ("deny", 10, 1), ("allow", 10, 2)]
    assert g.evaluate("g", 10, 1).allowed is False
    assert g.evaluate("g", 10, 2).allowed is True
    assert g.stats()["hot_updates"] == 1


def test_snapshot_is_detached_and_restore_roundtrips():
    g = guard()
    g.create_group("root")
    g.add_rule("root", "allow", 10, 1)
    g.evaluate("root", 10, 1)
    state = g.snapshot()
    assert set(state) == {"version", "groups", "rules", "queried", "stats"}
    saved = copy.deepcopy(state)
    state["rules"].clear()
    state["stats"]["evaluations"] = 99
    assert g.stats()["evaluations"] == 1
    clone = guard()
    clone.restore(saved)
    assert clone.stats()["evaluations"] == 1
    assert clone.groups() == ("root",)
    assert clone.rules_for("root")[0].action == "allow"
    assert clone.evaluate("root", 10, 1).allowed is True


def test_restore_rejects_malformed_state_without_touching_live_data():
    g = guard()
    g.create_group("root")
    g.add_rule("root", "allow", 10, 1)
    bad_states = [
        None,
        {},
        {"version": 1},
        {"version": 1, "groups": [], "rules": {}, "queried": {},
         "stats": {"rules": 1, "groups": 1, "evaluations": 0,
                   "allowed": 0, "denied": 0, "hot_updates": 0}},
        {"version": 1, "groups": {}, "rules": {}, "queried": {}, "stats": {}},
    ]
    for bad in bad_states:
        with pytest.raises(dcg.DeviceCgroupError) as exc:
            g.restore(bad)
        assert exc.value.code == "DEVICE_SNAPSHOT_INVALID"
    assert g.groups() == ("root",)
    assert g.evaluate("root", 10, 1).allowed is True


def test_concurrent_hot_swap_never_exposes_a_partial_rule_set():
    g = guard()
    g.create_group("g")
    g.set_rules("g", [("allow", 10, "*")])
    seen = set()
    errors = []

    def writer():
        try:
            for index in range(150):
                if index % 2:
                    g.set_rules("g", [("allow", 10, "*")])
                else:
                    g.set_rules("g", [("deny", 10, "*")])
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    def reader():
        try:
            for _ in range(150):
                access = g.evaluate("g", 10, 7)
                seen.add((access.allowed, access.reason))
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=writer)]
    threads += [threading.Thread(target=reader) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert errors == []
    assert seen <= {(True, "allow"), (False, "deny")}
    assert seen
