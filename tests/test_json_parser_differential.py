import copy

import pytest

import json_parser_differential as jd


def differential(**kwargs):
    return jd.JsonParserDifferential(**kwargs)


def test_parse_first_returns_nested_structure():
    det = differential()
    out = det.parse_first('{"a": {"b": 1}, "c": [2, 3]}')
    assert out["a"]["b"] == 1
    assert out["c"] == [2, 3]


def test_parse_last_matches_first_without_duplicate_keys():
    text = '{"a": {"b": 1}, "c": [2, 3]}'
    det = differential()
    assert det.parse_last(text) == det.parse_first(text)


def test_diff_of_equal_payloads_is_empty():
    det = differential()
    payload = {"auth": {"role": "user"}, "n": 1}
    assert det.diff(payload, copy.deepcopy(payload)) == ()


def test_diff_reports_nested_changed_path():
    det = differential()
    out = det.diff({"auth": {"role": "user"}}, {"auth": {"role": "admin"}})
    assert len(out) == 1
    item = out[0]
    assert (item.path, item.state, item.first, item.last) == (
        "auth.role", "changed", "user", "admin")


def test_changed_auth_path_is_high_severity():
    det = differential()
    out = det.diff({"auth": {"role": "user"}}, {"auth": {"role": "admin"}})
    assert out[0].severity == "high"


def test_changed_benign_path_is_low_severity():
    det = differential()
    out = det.diff({"profile": {"nickname": "a"}}, {"profile": {"nickname": "b"}})
    assert out[0].path == "profile.nickname"
    assert out[0].severity == "low"


def test_diff_reports_missing_sides_and_sorts_paths():
    det = differential()
    out = det.diff({"b": 2, "a": 1}, {"c": 3, "a": 1})
    assert tuple(item.path for item in out) == ("b", "c")
    assert tuple(item.state for item in out) == ("only_first", "only_last")
    assert out[0].last is None
    assert out[1].first is None


def test_flatten_indexes_list_elements():
    det = differential()
    flat = det.flatten({"items": [{"id": 1}, {"id": 2}], "ok": True})
    assert flat == {"items.0.id": 1, "items.1.id": 2, "ok": True}


def test_depth_limit_is_enforced():
    det = differential(max_depth=2)
    with pytest.raises(jd.JsonDiffError) as exc:
        det.parse_first('{"a": {"b": {"c": 1}}}')
    assert exc.value.code == "JSONDIFF_DEPTH_EXCEEDED"


def test_input_size_limit_is_enforced():
    det = differential(max_input_bytes=16)
    with pytest.raises(jd.JsonDiffError) as exc:
        det.parse_last('{"aaaaaaaaaaaaaaaaaaaa": 1}')
    assert exc.value.code == "JSONDIFF_INPUT_TOO_LARGE"


def test_invalid_json_is_rejected():
    det = differential()
    with pytest.raises(jd.JsonDiffError) as exc:
        det.parse_first('{"a": ')
    assert exc.value.code == "JSONDIFF_PARSE_ERROR"


def test_analyze_result_is_cached_by_content():
    det = differential()
    text = '{"auth": {"role": "user"}}'
    first = det.analyze(text)
    second = det.analyze(text)
    assert first == second
    assert det.stats()["cache_hits"] == 1
    assert det.stats()["payloads"] == 1


def test_stats_count_payloads_and_compared_fields():
    det = differential()
    det.analyze('{"a": 1, "b": {"c": 2}}')
    assert det.stats()["payloads"] == 1
    assert det.stats()["fields_compared"] == 2
    assert set(det.stats()) == {"payloads", "cache_hits", "fields_compared", "risky_paths"}


def test_snapshot_is_detached_and_restore_roundtrips():
    det = differential()
    det.analyze('{"a": 1, "b": {"c": 2}}')
    state = det.snapshot()
    assert set(state) == {"version", "risk", "stats", "cache"}
    pristine = copy.deepcopy(state)

    state["cache"].clear()
    state["stats"]["payloads"] = 99
    assert det.stats()["payloads"] == 1

    clone = differential()
    clone.restore(pristine)
    assert clone.stats()["payloads"] == 1
    assert clone.stats()["fields_compared"] == 2
    assert clone.risky_paths() == ()


def test_restore_rejects_malformed_state_without_touching_live_data():
    det = differential()
    det.analyze('{"a": 1}')
    good_stats = {"payloads": 1, "cache_hits": 0, "fields_compared": 1, "risky_paths": 0}
    bad_states = [
        None,
        {},
        {"version": 2, "risk": [], "stats": good_stats, "cache": {}},
        {"version": 1, "risk": "nope", "stats": good_stats, "cache": {}},
        {"version": 1, "risk": [], "stats": {}, "cache": {}},
    ]
    for bad in bad_states:
        with pytest.raises(jd.JsonDiffError) as exc:
            det.restore(bad)
        assert exc.value.code == "JSONDIFF_SNAPSHOT_INVALID"
    assert det.stats()["payloads"] == 1
    assert det.risky_paths() == ()
