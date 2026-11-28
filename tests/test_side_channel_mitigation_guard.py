import pytest

import side_channel_mitigation_guard as sc


def guard(**kwargs):
    return sc.SideChannelMitigationGuard(**kwargs)


def entry(state, smt=None):
    return {"state": state, "smt": smt}


def test_normalize_state_maps_the_four_kinds():
    inst = guard()
    assert inst.normalize_state("Mitigation: Page Table Isolation") == "mitigated"
    assert inst.normalize_state("Vulnerable") == "vulnerable"
    assert inst.normalize_state("Not affected") == "not_affected"
    assert inst.normalize_state("Unknown") == "unknown"
    assert inst.normalize_state("vendor gibberish") == "unknown"


def test_parse_status_splits_lines_into_entries():
    inst = guard()
    text = "meltdown: Mitigation: Page Table Isolation\nmds: Not affected"
    out = inst.parse_status(text)
    assert out == {
        "meltdown": {"state": "mitigated", "smt": None},
        "mds": {"state": "not_affected", "smt": None},
    }


def test_parse_status_records_smt_disabled():
    inst = guard()
    out = inst.parse_status("mds: Mitigation: Clear CPU buffers; SMT disabled")
    assert out["mds"]["state"] == "mitigated"
    assert out["mds"]["smt"] == "off"


def test_parse_status_rejects_blank_or_malformed_text():
    inst = guard()
    for text in ("", "   ", "meltdown without a colon"):
        with pytest.raises(sc.MitigationError) as excinfo:
            inst.parse_status(text)
        assert excinfo.value.code == "MITIGATION_STATUS_INVALID"


def test_required_for_reports_model_requirements():
    inst = guard()
    req = inst.required_for("intel-xeon-v3")
    assert req["cpu_model"] == "intel-xeon-v3"
    assert req["min_microcode"] == 0x43
    assert req["requirements"] == ("l1tf", "mds", "meltdown")
    assert inst.required_for("intel-core-v2")["requirements"] == ("meltdown", "spectre_v2")


def test_required_for_rejects_unknown_model():
    inst = guard()
    with pytest.raises(sc.MitigationError) as excinfo:
        inst.required_for("vax-11-780")
    assert excinfo.value.code == "MITIGATION_MODEL_UNKNOWN"


def test_evaluate_reports_compliant_host():
    inst = guard()
    entries = {
        "l1tf": entry("not_affected"),
        "mds": entry("not_affected"),
        "meltdown": entry("mitigated"),
    }
    out = inst.evaluate(entries, cpu_model="intel-xeon-v3", microcode=0x50)
    assert out["verdict"] == "compliant"
    assert out["blocking"] == ()
    assert out["missing"] == ()


def test_evaluate_flags_vulnerable_item_as_blocking():
    inst = guard()
    entries = {
        "l1tf": entry("vulnerable"),
        "mds": entry("mitigated"),
        "meltdown": entry("mitigated"),
    }
    out = inst.evaluate(entries, cpu_model="intel-xeon-v3", microcode=0x50)
    assert out["verdict"] == "vulnerable"
    assert out["blocking"] == ("l1tf",)


def test_evaluate_items_are_sorted_by_name():
    inst = guard()
    entries = {
        "mds": entry("mitigated"),
        "meltdown": entry("mitigated"),
        "l1tf": entry("vulnerable"),
    }
    out = inst.evaluate(entries, cpu_model="intel-xeon-v3", microcode=0x50)
    assert [item["name"] for item in out["items"]] == ["l1tf", "mds", "meltdown"]
    assert [item["verdict"] for item in out["items"]] == [
        "vulnerable",
        "compliant",
        "compliant",
    ]


def test_evaluate_rejects_empty_entries():
    inst = guard()
    with pytest.raises(sc.MitigationError) as excinfo:
        inst.evaluate({}, cpu_model="intel-xeon-v3", microcode=0x50)
    assert excinfo.value.code == "MITIGATION_EMPTY_INPUT"


def test_evaluate_reports_missing_required_items_as_pending():
    inst = guard()
    out = inst.evaluate({"meltdown": entry("mitigated")},
                        cpu_model="intel-xeon-v3", microcode=0x50)
    assert out["verdict"] == "pending"
    assert out["missing"] == ("l1tf", "mds")


def test_record_baseline_and_clean_drift():
    inst = guard()
    inst.record_baseline("intel-core-v2", 0x30, {"meltdown": entry("mitigated")})
    recorded = inst.baseline()
    assert recorded["cpu_model"] == "intel-core-v2"
    assert recorded["microcode"] == 0x30
    assert recorded["states"]["meltdown"]["state"] == "mitigated"
    assert inst.drift(recorded) == ()


def test_drift_reports_changed_items():
    inst = guard()
    first = {"meltdown": entry("mitigated"), "spectre_v2": entry("mitigated")}
    inst.record_baseline("intel-core-v2", 0x30, first)
    old = inst.baseline()
    second = {"meltdown": entry("vulnerable"), "spectre_v2": entry("mitigated")}
    inst.record_baseline("intel-core-v2", 0x30, second)
    diffs = inst.drift(old)
    assert ("meltdown", "mitigated", "vulnerable") in diffs
    assert all(name != "spectre_v2" for name, _old, _new in diffs)


def test_snapshot_restore_roundtrip():
    inst = guard()
    inst.record_baseline("intel-xeon-v3", 0x50, {"l1tf": entry("mitigated")})
    state = inst.snapshot()
    assert set(state) == {"baseline", "stats"}
    clone = guard()
    clone.restore(state)
    assert clone.baseline() == inst.baseline()
    assert clone.stats() == inst.stats()
    state["baseline"].clear()
    assert clone.baseline()["cpu_model"] == "intel-xeon-v3"


def test_restore_rejects_malformed_state():
    inst = guard()
    inst.record_baseline("intel-xeon-v3", 0x50, {"l1tf": entry("mitigated")})
    bad_states = [
        None,
        {},
        {"baseline": [], "stats": {}},
        {"baseline": {}, "stats": {"parsed": 0, "evaluated": 0,
                                   "drifts": 0, "baselines": 1}},
        {"baseline": None, "stats": {"parsed": 0}},
    ]
    for bad in bad_states:
        with pytest.raises(sc.MitigationError) as excinfo:
            inst.restore(bad)
        assert excinfo.value.code == "MITIGATION_SNAPSHOT_INVALID"
    assert inst.baseline()["microcode"] == 0x50
