import xpath_probe_sequencer
from xpath_probe_sequencer import (
    Probe,
    XPathError,
    XPathProbeSequencer,
)


def _quoted_send(payloads):
    def send(payload):
        payloads.append(payload)
        return {"": 50, "' or '1'='1": 100, "' and '1'='2": 40}[payload]
    return send


def test_detect_context_for_quoted_sample():
    sequencer = XPathProbeSequencer()
    assert sequencer.detect_context("//user[name='ann']") == "string"


def test_detect_context_rejects_empty_sample():
    sequencer = XPathProbeSequencer()
    try:
        sequencer.detect_context("")
    except XPathError as exc:
        assert exc.code == "XPATH_SAMPLE_INVALID"
    else:
        raise AssertionError("expected XPathError")


def test_build_ladder_for_string_context():
    sequencer = XPathProbeSequencer()
    ladder = sequencer.build_ladder("string")
    assert [p.name for p in ladder] == ["string-true", "string-false"]
    assert [p.payload for p in ladder] == ["' or '1'='1", "' and '1'='2"]
    assert [p.expect_true for p in ladder] == [True, False]
    assert all(isinstance(p, Probe) for p in ladder)


def test_build_ladder_rejects_unknown_context():
    sequencer = XPathProbeSequencer()
    try:
        sequencer.build_ladder("binary")
    except XPathError as exc:
        assert exc.code == "XPATH_CONTEXT_UNKNOWN"
    else:
        raise AssertionError("expected XPathError")


def test_evaluate_flags_injectable_when_directions_differ():
    sequencer = XPathProbeSequencer()
    assert sequencer.evaluate(100, 40, [50, 50, 50]) == "injectable"


def test_evaluate_returns_clean_inside_threshold():
    sequencer = XPathProbeSequencer()
    assert sequencer.evaluate(50, 51, [50, 50, 50]) == "clean"


def test_evaluate_returns_inconclusive_for_same_direction():
    sequencer = XPathProbeSequencer()
    assert sequencer.evaluate(100, 90, [50, 50, 50]) == "inconclusive"


def test_evaluate_rejects_empty_baseline():
    sequencer = XPathProbeSequencer()
    try:
        sequencer.evaluate(100, 40, [])
    except XPathError as exc:
        assert exc.code == "XPATH_BASELINE_INVALID"
    else:
        raise AssertionError("expected XPathError")


def test_probe_samples_baseline_before_ladder():
    sequencer = XPathProbeSequencer()
    payloads = []
    verdict = sequencer.probe("t1", "name", "//user[name='ann']", _quoted_send(payloads))
    assert verdict == "injectable"
    assert payloads == ["", "", "", "' or '1'='1", "' and '1'='2"]


def test_probe_charges_budget_for_every_request():
    sequencer = XPathProbeSequencer()
    payloads = []
    sequencer.probe("t1", "name", "//user[name='ann']", _quoted_send(payloads))
    assert sequencer.budget_left("t1") == 3
    assert sequencer.stats()["requests"] == 5


def test_probe_refuses_when_budget_is_short():
    sequencer = XPathProbeSequencer(budget_per_target=4)
    payloads = []
    try:
        sequencer.probe("t1", "name", "//user[name='ann']", _quoted_send(payloads))
    except XPathError as exc:
        assert exc.code == "XPATH_BUDGET_EXHAUSTED"
    else:
        raise AssertionError("expected XPathError")
    assert payloads == []
    assert sequencer.budget_left("t1") == 4


def test_conclusion_is_none_until_probe_runs():
    sequencer = XPathProbeSequencer()
    assert sequencer.conclusion("t1", "name") is None
    payloads = []
    sequencer.probe("t1", "name", "//user[name='ann']", _quoted_send(payloads))
    assert sequencer.conclusion("t1", "name") == "injectable"
    assert sequencer.conclusions_for("t1") == {"name": "injectable"}


def test_probe_batch_covers_every_job():
    sequencer = XPathProbeSequencer()
    jobs = []
    for index in range(4):
        jobs.append((
            "t%d" % index,
            "q%d" % index,
            "//user[name='ann']",
            _quoted_send([]),
        ))
    verdicts = sequencer.probe_batch(jobs)
    assert verdicts == ["injectable"] * 4
    stats = sequencer.stats()
    assert stats["probes"] == 4
    assert stats["requests"] == 20
    assert stats["targets"] == 4


def test_snapshot_restore_keeps_budget_and_conclusions():
    sequencer = XPathProbeSequencer()
    payloads = []
    sequencer.probe("t1", "name", "//user[name='ann']", _quoted_send(payloads))
    state = sequencer.snapshot()
    fresh = XPathProbeSequencer()
    fresh.restore(state)
    assert fresh.budget_left("t1") == sequencer.budget_left("t1")
    assert fresh.conclusion("t1", "name") == "injectable"
    assert fresh.stats() == sequencer.stats()


def test_stats_exposes_fixed_key_set():
    sequencer = XPathProbeSequencer()
    payloads = []
    sequencer.probe("t1", "name", "//user[name='ann']", _quoted_send(payloads))
    assert set(sequencer.stats()) == {
        "probes", "requests", "injectable", "clean", "inconclusive", "targets",
    }
