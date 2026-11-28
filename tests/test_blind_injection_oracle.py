import copy
import threading

import pytest

import blind_injection_oracle as bo


def oracle(**kwargs):
    return bo.BlindInjectionOracle(**kwargs)


def with_baseline(**kwargs):
    o = oracle(**kwargs)
    o.sample_baseline("t", [60, 100, 140, 180])
    return o


def test_sample_baseline_reports_median_and_dispersion():
    o = oracle()
    report = o.sample_baseline("t", [60, 100, 140, 180])
    assert isinstance(report, bo.BaselineReport)
    assert report.target == "t"
    assert report.samples == (60, 100, 140, 180)
    assert report.median == 120.0
    assert report.mad == 40.0
    assert report.threshold >= 24.0
    assert o.baseline("t") == report
    assert o.stats()["baselines"] == 1
    assert o.budget("t")["used"] == 0


def test_sample_baseline_rejects_bad_samples():
    o = oracle()
    for samples in ([], [100, -5], ["100"], [1.5], [True]):
        with pytest.raises(bo.OracleError) as exc:
            o.sample_baseline("t", samples)
        assert exc.value.code == "ORACLE_SAMPLE_INVALID"
    with pytest.raises(bo.OracleError) as blank:
        o.sample_baseline("  ", [100])
    assert blank.value.code == "ORACLE_SAMPLE_INVALID"
    assert o.baseline("t") is None
    assert o.stats()["baselines"] == 0


def test_sample_baseline_enforces_sample_limit():
    o = oracle(baseline_samples=3)
    with pytest.raises(bo.OracleError) as exc:
        o.sample_baseline("t", [100, 101, 102, 103])
    assert exc.value.code == "ORACLE_SAMPLE_LIMIT"
    assert o.baseline("t") is None


def test_probe_records_and_consumes_budget():
    o = oracle(requests_per_target=5, cooldown_rounds=0)
    result = o.probe("t", "' AND 1=1 --", round_index=0, length=512)
    assert isinstance(result, bo.ProbeResult)
    assert (result.target, result.payload) == ("t", "' AND 1=1 --")
    assert result.round_index == 0
    assert result.length == 512
    assert result.elapsed_ms == 0.0
    assert result.status == 200
    budget = o.budget("t")
    assert set(budget) == {"limit", "used", "remaining", "last_round",
                           "cooldown_rounds"}
    assert (budget["limit"], budget["used"], budget["remaining"]) == (5, 1, 4)
    assert o.stats()["probes"] == 1


def test_probe_budget_exhaustion():
    o = oracle(requests_per_target=2, cooldown_rounds=0)
    o.probe("t", "a", round_index=0, length=500)
    o.probe("t", "b", round_index=1, length=501)
    with pytest.raises(bo.OracleError) as exc:
        o.probe("t", "c", round_index=2, length=502)
    assert exc.value.code == "ORACLE_BUDGET_EXHAUSTED"
    assert o.budget("t")["used"] == 2
    assert o.stats()["budget_denied"] == 1


def test_probe_cooldown_between_rounds():
    o = oracle(cooldown_rounds=2)
    o.probe("t", "a", round_index=0, length=500)
    with pytest.raises(bo.OracleError) as exc:
        o.probe("t", "b", round_index=1, length=501)
    assert exc.value.code == "ORACLE_COOLDOWN"
    assert o.stats()["cooldown_denied"] == 1
    o.probe("t", "c", round_index=2, length=502)
    assert o.budget("t")["used"] == 2
    assert o.budget("t")["last_round"] == 2


def test_probe_retry_limit():
    o = oracle(max_retries=2, cooldown_rounds=0)
    o.probe("t", "same", round_index=0, length=500)
    o.probe("t", "same", round_index=0, length=501)
    with pytest.raises(bo.OracleError) as exc:
        o.probe("t", "same", round_index=0, length=502)
    assert exc.value.code == "ORACLE_RETRY_LIMIT"
    assert o.budget("t")["used"] == 2
    assert o.stats()["probes"] == 2


def test_probe_rejects_invalid_observations():
    o = oracle(cooldown_rounds=0)
    for kwargs in (
        {"target": "  ", "payload": "a", "length": 10},
        {"target": "t", "payload": "", "length": 10},
        {"target": "t", "payload": "a", "length": -1},
        {"target": "t", "payload": "a", "length": 10, "round_index": -1},
    ):
        with pytest.raises(bo.OracleError) as exc:
            o.probe(kwargs.pop("target"), kwargs.pop("payload"), **kwargs)
        assert exc.value.code == "ORACLE_PROBE_INVALID"
    assert o.stats()["probes"] == 0


def test_decide_reports_injection_on_clear_difference():
    o = oracle()
    verdict = o.decide([1000, 1000, 1000, 1000, 1000],
                       [900, 900, 900, 900, 900])
    assert isinstance(verdict, bo.Verdict)
    assert verdict.verdict == "INJECTED"
    assert verdict.mode == "length"
    assert verdict.score == 100.0
    assert verdict.threshold == 24.0
    assert o.stats()["decisions"] == 1
    assert o.stats()["injected"] == 1
    assert [row.verdict for row in o.verdicts()] == ["INJECTED"]


def test_decide_reports_inconclusive_when_true_shorter():
    o = oracle()
    verdict = o.decide([800, 800, 800], [1000, 1000, 1000])
    assert verdict.verdict == "INCONCLUSIVE"
    assert verdict.score == 200.0
    assert o.stats()["inconclusive"] == 1
    assert o.stats()["not_injected"] == 0


def test_decide_rejects_invalid_stats_and_mode():
    o = oracle()
    with pytest.raises(bo.OracleError) as empty:
        o.decide([], [1000])
    assert empty.value.code == "ORACLE_STATS_INVALID"
    with pytest.raises(bo.OracleError) as mixed:
        o.decide([1000], ["1000"])
    assert mixed.value.code == "ORACLE_STATS_INVALID"
    with pytest.raises(bo.OracleError) as mode:
        o.decide([1000], [900], mode="size")
    assert mode.value.code == "ORACLE_MODE_INVALID"
    assert o.verdicts() == []
    assert o.stats()["decisions"] == 0


def test_decide_requires_baseline_for_named_target():
    o = oracle()
    with pytest.raises(bo.OracleError) as exc:
        o.decide([1000], [900], target="t")
    assert exc.value.code == "ORACLE_NO_BASELINE"
    o.sample_baseline("t", [60, 100, 140, 180])
    verdict = o.decide([1200], [900], target="t")
    assert verdict.target == "t"
    assert verdict.verdict == "INJECTED"
    assert verdict.threshold >= 24.0


def test_snapshot_is_detached_and_restore_roundtrip():
    o = with_baseline(requests_per_target=4, cooldown_rounds=0)
    o.probe("t", "a", round_index=0, length=500)
    o.probe("t", "b", round_index=1, length=900)
    o.decide([1000], [900])
    state = o.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "baselines", "probes", "decisions",
                             "budgets", "counters"}

    state["baselines"].clear()
    state["counters"]["probes"] = 999
    assert o.baseline("t").median == 120.0
    assert o.stats()["probes"] == 2

    clone = oracle()
    clone.restore(pristine)
    assert clone.baseline("t").median == 120.0
    assert clone.budget("t")["used"] == 2
    assert clone.stats()["probes"] == 2
    assert clone.stats()["decisions"] == 1
    assert [row.verdict for row in clone.verdicts()] == ["INJECTED"]


def test_restore_rejects_malformed_state():
    o = with_baseline()
    bad_states = [
        None,
        {},
        {"version": 1, "baselines": [], "probes": [], "decisions": [],
         "budgets": {}, "counters": {}},
        {"version": 1, "baselines": {}, "probes": "x", "decisions": [],
         "budgets": {}, "counters": {}},
        {"version": 1, "baselines": {}, "probes": [], "decisions": [],
         "budgets": {}, "counters": []},
    ]
    for bad in bad_states:
        with pytest.raises(bo.OracleError) as exc:
            o.restore(bad)
        assert exc.value.code == "ORACLE_SNAPSHOT_INVALID"
    assert o.baseline("t").median == 120.0
    assert o.stats()["restores"] == 0


def test_concurrent_same_target_probes_serialize():
    o = oracle(requests_per_target=24, cooldown_rounds=0)
    errors = []
    barrier = threading.Barrier(8)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            for step in range(3):
                o.probe("t", "p-%d-%d" % (index, step),
                        round_index=index + step * 8, length=500 + step)
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert o.stats()["probes"] == 24
    assert o.budget("t")["used"] == 24
    assert o.budget("t")["remaining"] == 0
