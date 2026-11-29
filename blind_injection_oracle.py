"""Statistical oracle for blind injection detection.

Baseline sampling estimates response jitter, probe calls account per-target
request budgets and cooldowns, and decisions compare true/false condition
observations against an adaptive threshold.
"""

from __future__ import annotations

import copy
import threading
from dataclasses import dataclass


VERSION = 1

_COUNTER_KEYS = (
    "baselines",
    "probes",
    "decisions",
    "injected",
    "not_injected",
    "inconclusive",
    "undetermined",
    "budget_denied",
    "cooldown_denied",
    "restores",
)


def _is_real_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_blank(value) -> bool:
    return not isinstance(value, str) or not value.strip()


def _median(values) -> float:
    ordered = sorted(values)
    size = len(ordered)
    middle = size // 2
    if size % 2:
        return float(ordered[middle])
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _new_counters() -> dict:
    return {key: 0 for key in _COUNTER_KEYS}


class OracleError(ValueError):
    """Raised when an oracle operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class BaselineReport:
    target: str
    samples: tuple[float, ...]
    median: float
    mad: float
    threshold: float


@dataclass(frozen=True)
class ProbeResult:
    target: str
    payload: str
    round_index: int
    length: int
    elapsed_ms: float
    status: int


@dataclass(frozen=True)
class Verdict:
    target: str | None
    verdict: str
    mode: str
    score: float
    threshold: float
    reason: str


class BlindInjectionOracle:
    """Decide boolean and time based blind injection from sampled statistics."""

    def __init__(self, *, baseline_samples: int = 9,
                 requests_per_target: int = 60, cooldown_rounds: int = 2,
                 max_retries: int = 3, min_threshold: float = 24.0,
                 threshold_factor: float = 3.0) -> None:
        self.baseline_samples = baseline_samples
        self.requests_per_target = requests_per_target
        self.cooldown_rounds = cooldown_rounds
        self.max_retries = max_retries
        self.min_threshold = min_threshold
        self.threshold_factor = threshold_factor
        self._lock = threading.RLock()
        self._baselines: dict[str, BaselineReport] = {}
        self._probes: list[ProbeResult] = []
        self._verdicts: list[Verdict] = []
        self._budgets: dict[str, dict] = {}
        self._retries: dict[tuple, int] = {}
        self._counters = _new_counters()

    def _budget_row(self, target: str) -> dict:
        row = self._budgets.get(target)
        if row is None:
            row = {
                "limit": self.requests_per_target,
                "used": 0,
                "remaining": self.requests_per_target,
                "last_round": None,
                "cooldown_rounds": self.cooldown_rounds,
            }
            self._budgets[target] = row
        return row

    def sample_baseline(self, target: str, samples) -> BaselineReport:
        if _is_blank(target):
            raise OracleError("ORACLE_SAMPLE_INVALID", "target is required")
        if not isinstance(samples, list) or not samples:
            raise OracleError("ORACLE_SAMPLE_INVALID",
                              "samples must be a non-empty list")
        for value in samples:
            if not _is_real_int(value) or value < 0:
                raise OracleError("ORACLE_SAMPLE_INVALID",
                                  "samples must be non-negative integers")
        if len(samples) > self.baseline_samples:
            raise OracleError("ORACLE_SAMPLE_LIMIT",
                              "at most %d samples per call"
                              % self.baseline_samples)

        target = target.strip()
        ordered = sorted(samples)
        median = _median(ordered)
        mad = _median([abs(value - median) for value in ordered])
        threshold = max(self.min_threshold,
                        mad * self.threshold_factor)
        report = BaselineReport(
            target=target,
            samples=tuple(samples),
            median=median,
            mad=mad,
            threshold=threshold,
        )
        with self._lock:
            self._baselines[target] = report
            self._budget_row(target)
            self._counters["baselines"] += 1
        return report

    def baseline(self, target: str) -> BaselineReport | None:
        with self._lock:
            return self._baselines.get(target)

    def probe(self, target: str, payload: str, *, round_index: int = 0,
              length: int, elapsed_ms: float = 0.0,
              status: int = 200) -> ProbeResult:
        if _is_blank(target):
            raise OracleError("ORACLE_PROBE_INVALID", "target is required")
        if _is_blank(payload):
            raise OracleError("ORACLE_PROBE_INVALID", "payload is required")
        if not _is_real_int(length) or length < 0:
            raise OracleError("ORACLE_PROBE_INVALID",
                              "length must be a non-negative integer")
        if not _is_real_int(round_index) or round_index < 0:
            raise OracleError("ORACLE_PROBE_INVALID",
                              "round_index must be a non-negative integer")
        if not _is_number(elapsed_ms) or elapsed_ms < 0:
            raise OracleError("ORACLE_PROBE_INVALID",
                              "elapsed_ms must be a non-negative number")
        if not _is_real_int(status) or status <= 0:
            raise OracleError("ORACLE_PROBE_INVALID",
                              "status must be a positive integer")

        target = target.strip()
        payload = payload.strip()
        result = ProbeResult(
            target=target,
            payload=payload,
            round_index=round_index,
            length=length,
            elapsed_ms=float(elapsed_ms),
            status=status,
        )
        retry_key = (target, round_index, payload)

        with self._lock:
            row = self._budget_row(target)
            attempts = self._retries.get(retry_key, 0)
            if attempts >= self.max_retries:
                raise OracleError(
                    "ORACLE_RETRY_LIMIT",
                    "payload retried more than %d times" % self.max_retries,
                )

            last_round = row["last_round"]
            if (self.cooldown_rounds > 0
                    and last_round is not None
                    and round_index < last_round + self.cooldown_rounds
                    and retry_key not in self._retries):
                self._counters["cooldown_denied"] += 1
                raise OracleError(
                    "ORACLE_COOLDOWN",
                    "round %d is within %d rounds of round %d"
                    % (round_index, self.cooldown_rounds, last_round),
                )

            self._retries[retry_key] = attempts + 1

            if row["used"] >= self.requests_per_target:
                self._counters["budget_denied"] += 1
                raise OracleError(
                    "ORACLE_BUDGET_EXHAUSTED",
                    "budget of %d requests exhausted"
                    % self.requests_per_target,
                )

            failed = status >= 400
            if not failed:
                self._probes.append(result)
                row["used"] += 1
                row["remaining"] = self.requests_per_target - row["used"]
                self._counters["probes"] += 1
            if last_round is None or round_index > last_round:
                row["last_round"] = round_index
        return result

    def decide(self, true_stats, false_stats, *, target: str | None = None,
               mode: str = "length") -> Verdict:
        self._validate_stats(true_stats, false_stats)
        if mode not in ("length", "time"):
            raise OracleError("ORACLE_MODE_INVALID",
                              "mode must be 'length' or 'time'")

        named_target = (target.strip()
                        if isinstance(target, str) and target.strip() else None)
        with self._lock:
            threshold = self.min_threshold
            if named_target is not None:
                report = self._baselines.get(named_target)
                if report is None:
                    raise OracleError(
                        "ORACLE_NO_BASELINE",
                        "no baseline sampled for target %r" % named_target,
                    )
                threshold = report.threshold

            true_median = _median(true_stats)
            false_median = _median(false_stats)

            if mode == "time":
                baseline_latency = self._baseline_latency(named_target)
                true_median -= baseline_latency
                false_median -= baseline_latency

            difference = true_median - false_median
            score = round(abs(difference), 3)

            if difference >= threshold:
                verdict_name = "INJECTED"
                reason = "true condition exceeds threshold"
            elif -difference >= threshold:
                verdict_name = "INCONCLUSIVE"
                reason = "reverse difference reaches threshold"
            else:
                verdict_name = "NOT_INJECTED"
                reason = "difference below adaptive threshold"

            if (verdict_name == "NOT_INJECTED"
                    and named_target is not None
                    and self._budgets[named_target]["remaining"] <= 0):
                verdict_name = "UNDETERMINED"
                reason = "budget exhausted before significance reached"

            verdict = Verdict(
                target=named_target,
                verdict=verdict_name,
                mode=mode,
                score=score,
                threshold=threshold,
                reason=reason,
            )
            self._verdicts.append(verdict)
            self._counters["decisions"] += 1
            self._counters[verdict_name.lower()] += 1
        return verdict

    def _validate_stats(self, true_stats, false_stats) -> None:
        for group in (true_stats, false_stats):
            if not isinstance(group, list) or not group:
                raise OracleError("ORACLE_STATS_INVALID",
                                  "stats must be non-empty numeric lists")
            for value in group:
                if not _is_number(value):
                    raise OracleError("ORACLE_STATS_INVALID",
                                      "stats must contain numbers only")
        true_kind = {type(value) for value in true_stats}
        false_kind = {type(value) for value in false_stats}
        numeric_kinds = (int, float)
        if (not all(kind in numeric_kinds for kind in true_kind)
                or not all(kind in numeric_kinds for kind in false_kind)
                or true_kind != false_kind):
            raise OracleError("ORACLE_STATS_INVALID",
                              "true and false stats must share one numeric type")

    def _baseline_latency(self, target: str | None) -> float:
        if target is None:
            return 0.0
        latencies = [probe.elapsed_ms for probe in self._probes
                     if probe.target == target]
        if not latencies:
            return 0.0
        return _median(latencies)

    def budget(self, target: str) -> dict:
        with self._lock:
            row = self._budget_row(target)
            return dict(row)

    def verdicts(self, *, target: str | None = None) -> list[Verdict]:
        with self._lock:
            if target is None:
                return list(self._verdicts)
            return [verdict for verdict in self._verdicts
                    if verdict.target == target]

    def targets(self) -> list[str]:
        with self._lock:
            return sorted(self._budgets)

    def reset_target(self, target: str) -> bool:
        with self._lock:
            existed = target in self._budgets or target in self._baselines
            self._budgets.pop(target, None)
            self._baselines.pop(target, None)
            self._probes = [probe for probe in self._probes
                            if probe.target != target]
            self._verdicts = [verdict for verdict in self._verdicts
                              if verdict.target != target]
            for key in [key for key in self._retries if key[0] == target]:
                self._retries.pop(key, None)
            return existed

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": VERSION,
                "baselines": copy.deepcopy(self._baselines),
                "probes": copy.deepcopy(self._probes),
                "decisions": copy.deepcopy(self._verdicts),
                "budgets": copy.deepcopy(self._budgets),
                "counters": copy.deepcopy(self._counters),
            }

    def restore(self, state: dict) -> None:
        baselines, probes, decisions, budgets, counters = self._parse_state(state)
        with self._lock:
            self._baselines = baselines
            self._probes = probes
            self._verdicts = decisions
            self._budgets = budgets
            self._counters = counters
            self._retries = {}
            for probe in probes:
                key = (probe.target, probe.round_index, probe.payload)
                self._retries[key] = self._retries.get(key, 0) + 1
            self._counters["restores"] += 1

    def _parse_state(self, state):
        required = {"version", "baselines", "probes", "decisions",
                    "budgets", "counters"}
        if not isinstance(state, dict) or not required.issubset(state):
            raise OracleError("ORACLE_SNAPSHOT_INVALID",
                              "snapshot must contain %s" % sorted(required))
        if not _is_real_int(state["version"]):
            raise OracleError("ORACLE_SNAPSHOT_INVALID", "bad version")
        if not isinstance(state["baselines"], dict):
            raise OracleError("ORACLE_SNAPSHOT_INVALID", "baselines must be a dict")
        if not isinstance(state["probes"], list):
            raise OracleError("ORACLE_SNAPSHOT_INVALID", "probes must be a list")
        if not isinstance(state["decisions"], list):
            raise OracleError("ORACLE_SNAPSHOT_INVALID", "decisions must be a list")
        if not isinstance(state["budgets"], dict):
            raise OracleError("ORACLE_SNAPSHOT_INVALID", "budgets must be a dict")
        if not isinstance(state["counters"], dict):
            raise OracleError("ORACLE_SNAPSHOT_INVALID", "counters must be a dict")

        counters = state["counters"]
        if not all(key in counters and _is_real_int(counters[key])
                   for key in _COUNTER_KEYS):
            raise OracleError("ORACLE_SNAPSHOT_INVALID",
                              "counters missing keys or not integers")

        try:
            baselines = {}
            for name, report in state["baselines"].items():
                if not isinstance(name, str) or not isinstance(report, BaselineReport):
                    raise ValueError("bad baseline")
                baselines[name] = copy.deepcopy(report)

            probes = []
            for probe in state["probes"]:
                if not isinstance(probe, ProbeResult):
                    raise ValueError("bad probe")
                probes.append(copy.deepcopy(probe))

            decisions = []
            for verdict in state["decisions"]:
                if not isinstance(verdict, Verdict):
                    raise ValueError("bad decision")
                decisions.append(copy.deepcopy(verdict))

            budgets = {}
            budget_keys = {"limit", "used", "remaining",
                           "last_round", "cooldown_rounds"}
            for name, row in state["budgets"].items():
                if not isinstance(name, str) or not isinstance(row, dict):
                    raise ValueError("bad budget row")
                if set(row) != budget_keys:
                    raise ValueError("bad budget keys")
                if not all(_is_real_int(row[key]) for key in
                           ("limit", "used", "remaining", "cooldown_rounds")):
                    raise ValueError("bad budget integers")
                if row["last_round"] is not None and not _is_real_int(row["last_round"]):
                    raise ValueError("bad last_round")
                budgets[name] = copy.deepcopy(row)
        except ValueError as exc:
            raise OracleError("ORACLE_SNAPSHOT_INVALID", str(exc))

        return (baselines, probes, decisions, budgets,
                copy.deepcopy(counters))

    def stats(self) -> dict:
        with self._lock:
            return {key: self._counters[key] for key in _COUNTER_KEYS}
