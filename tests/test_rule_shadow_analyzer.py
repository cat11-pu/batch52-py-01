import copy

import pytest

import rule_shadow_analyzer as ra


def rule(rule_id, *, action="deny", cidr="10.0.0.0/8", ports=(1, 65535),
         methods=("*",), prefix="", pattern="", negate=False):
    return ra.Rule(rule_id=rule_id, action=action, cidr=cidr,
                   port_lo=ports[0], port_hi=ports[1], methods=methods,
                   path_prefix=prefix, path_pattern=pattern, negate=negate)


def analyzer(**kwargs):
    return ra.RuleShadowAnalyzer(**kwargs)


def test_add_rule_returns_index_and_lists_rules():
    an = analyzer()
    assert an.add_rule(rule("a")) == 0
    assert an.add_rule(rule("b")) == 1
    assert tuple(item.rule_id for item in an.rules()) == ("a", "b")
    assert an.stats()["rules"] == 2


def test_invalid_rule_is_rejected():
    an = analyzer()
    bad = [
        rule(""),
        rule("x", action="log"),
        rule("y", cidr="10.0.0.0/33"),
        rule("z", ports=(80, 70)),
        rule("w", methods=()),
    ]
    for candidate in bad:
        with pytest.raises(ra.ShadowError) as exc:
            an.add_rule(candidate)
        assert exc.value.code == "SHADOW_RULE_INVALID"
    assert an.rules() == ()


def test_rule_capacity_is_enforced():
    an = analyzer(max_rules=2)
    an.add_rule(rule("a"))
    an.add_rule(rule("b"))
    with pytest.raises(ra.ShadowError) as exc:
        an.add_rule(rule("c"))
    assert exc.value.code == "SHADOW_CAPACITY_EXCEEDED"
    assert len(an.rules()) == 2


def test_identical_conditions_subsumes():
    an = analyzer()
    assert an.subsumes(rule("a"), rule("b")) is True


def test_wider_cidr_subsumes_narrower():
    an = analyzer()
    wide = rule("wide", cidr="10.0.0.0/8")
    narrow = rule("narrow", cidr="10.1.2.0/24")
    assert an.subsumes(wide, narrow) is True
    assert an.subsumes(narrow, wide) is False


def test_disjoint_cidr_is_not_subsumed():
    an = analyzer()
    left = rule("left", cidr="10.0.0.0/8")
    right = rule("right", cidr="192.168.0.0/16")
    assert an.subsumes(left, right) is False
    assert an.subsumes(right, left) is False


def test_wider_port_range_subsumes_narrower():
    an = analyzer()
    wide = rule("wide", ports=(100, 200))
    narrow = rule("narrow", ports=(120, 150))
    assert an.subsumes(wide, narrow) is True
    assert an.subsumes(narrow, wide) is False


def test_disjoint_port_ranges_are_not_subsumed():
    an = analyzer()
    left = rule("left", ports=(80, 90))
    right = rule("right", ports=(95, 100))
    assert an.subsumes(left, right) is False
    assert an.subsumes(right, left) is False


def test_method_set_coverage():
    an = analyzer()
    everything = rule("everything", methods=("*",))
    get_post = rule("get_post", methods=("GET", "POST"))
    get_only = rule("get_only", methods=("GET",))
    assert an.subsumes(everything, get_post) is True
    assert an.subsumes(get_only, get_post) is False


def test_path_prefix_coverage():
    an = analyzer()
    any_path = rule("any_path", prefix="")
    admin = rule("admin", prefix="/admin")
    api = rule("api", prefix="/api")
    assert an.subsumes(any_path, admin) is True
    assert an.subsumes(admin, api) is False


def test_analyze_marks_later_rule_shadowed_by_earlier():
    an = analyzer()
    an.add_rule(rule("outer", cidr="10.0.0.0/8"))
    an.add_rule(rule("inner", cidr="10.1.0.0/16"))
    out = an.analyze()
    assert out["complete"] is True
    assert out["comparisons"] == 1
    assert out["total_pairs"] == 1
    assert tuple((item.rule_id, item.shadowed_by) for item in out["findings"]) == (("inner", "outer"),)
    assert an.shadowed() == (ra.ShadowFinding("inner", "outer"),)
    assert an.shadowed_by("inner") == "outer"
    assert an.shadowed_by("outer") is None


def test_earlier_rule_is_not_shadowed_by_later_rule():
    an = analyzer()
    an.add_rule(rule("inner", cidr="10.1.0.0/16"))
    an.add_rule(rule("outer", cidr="10.0.0.0/8"))
    out = an.analyze()
    assert out["findings"] == ()
    assert an.shadowed() == ()


def test_comparison_budget_marks_run_incomplete():
    an = analyzer(max_comparisons=3)
    for index in range(5):
        an.add_rule(rule(f"r{index}", cidr=f"10.{index}.0.0/16"))
    out = an.analyze()
    assert out["complete"] is False
    assert out["comparisons"] == 3
    assert out["total_pairs"] == 10
    assert an.stats()["incomplete_runs"] == 1


def test_snapshot_is_detached_and_restore_roundtrips():
    an = analyzer()
    an.add_rule(rule("outer", cidr="10.0.0.0/8"))
    an.add_rule(rule("inner", cidr="10.1.0.0/16"))
    an.analyze()
    state = an.snapshot()
    assert set(state) == {"version", "rules", "findings", "stats"}
    pristine = copy.deepcopy(state)

    state["rules"].clear()
    state["findings"].clear()
    assert len(an.rules()) == 2
    assert len(an.shadowed()) == 1

    clone = ra.RuleShadowAnalyzer()
    clone.restore(pristine)
    assert tuple(item.rule_id for item in clone.rules()) == ("outer", "inner")
    assert clone.shadowed() == (ra.ShadowFinding("inner", "outer"),)
    assert clone.stats()["runs"] == 1


def test_restore_rejects_malformed_state_without_touching_live_data():
    an = analyzer()
    an.add_rule(rule("outer", cidr="10.0.0.0/8"))
    an.add_rule(rule("inner", cidr="10.1.0.0/16"))
    an.analyze()
    good_stats = {"rules": 2, "runs": 1, "comparisons": 1, "incomplete_runs": 0}
    bad_states = [
        None,
        {},
        {"version": 2, "rules": [], "findings": [], "stats": good_stats},
        {"version": 1, "rules": "nope", "findings": [], "stats": good_stats},
        {"version": 1, "rules": [], "findings": [], "stats": {}},
    ]
    for bad in bad_states:
        with pytest.raises(ra.ShadowError) as exc:
            an.restore(bad)
        assert exc.value.code == "SHADOW_SNAPSHOT_INVALID"
    assert len(an.rules()) == 2
    assert len(an.shadowed()) == 1
