"""XPath injection probing: context detection, true/false ladder, baseline-based verdicts."""

from __future__ import annotations

import copy
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from math import sqrt

STRING_LADDER = (
    ("string-true", "' or '1'='1", True),
    ("string-false", "' and '1'='2", False),
)

NUMERIC_LADDER = (
    ("numeric-true", " or 1=1", True),
    ("numeric-false", " and 1=2", False),
)

VERDICTS = ("injectable", "clean", "inconclusive")

MIN_THRESHOLD = 1.0


class XPathError(ValueError):
    """Raised when a probe cannot be sequenced."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Probe:
    name: str
    payload: str
    expect_true: bool


@dataclass(frozen=True)
class Conclusion:
    target: str
    param: str
    verdict: str
    requests: int


class XPathProbeSequencer:
    """Sequence baseline sampling and true/false payload pairs per target and parameter."""

    def __init__(self, *, budget_per_target: int = 8, baseline_samples: int = 3,
                 max_targets: int = 32, clock=None) -> None:
        if not self._is_positive_int(budget_per_target):
            raise XPathError("XPATH_CONFIG_INVALID", "budget_per_target must be a positive integer")
        if not self._is_positive_int(baseline_samples):
            raise XPathError("XPATH_CONFIG_INVALID", "baseline_samples must be a positive integer")
        if not self._is_positive_int(max_targets):
            raise XPathError("XPATH_CONFIG_INVALID", "max_targets must be a positive integer")
        self.budget_per_target = budget_per_target
        self.baseline_samples = baseline_samples
        self.max_targets = max_targets
        self._clock = clock
        self._lock = threading.RLock()
        self._spent = {}
        self._conclusions = {}
        self._target_locks = {}
        self._stats = {
            "probes": 0,
            "requests": 0,
            "injectable": 0,
            "clean": 0,
            "inconclusive": 0,
            "targets": 0,
        }

    @staticmethod
    def _is_positive_int(value) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value > 0

    def _target_lock(self, target: str) -> threading.Lock:
        with self._lock:
            lock = self._target_locks.get(target)
            if lock is None:
                lock = threading.Lock()
                self._target_locks[target] = lock
            return lock

    def detect_context(self, sample: str) -> str:
        if not isinstance(sample, str) or not sample:
            raise XPathError("XPATH_SAMPLE_INVALID", "sample must be a non-empty string")
        for index, char in enumerate(sample):
            if char == "=" and index + 1 < len(sample):
                right = sample[index + 1]
                if right in ("'", '"'):
                    return "string"
                if right.isdigit():
                    return "numeric"
                break
        raise XPathError("XPATH_CONTEXT_UNKNOWN", {"sample": sample})

    def build_ladder(self, context: str) -> tuple:
        if context == "string":
            return tuple(Probe(name, payload, expect_true)
                         for name, payload, expect_true in STRING_LADDER)
        if context == "numeric":
            return tuple(Probe(name, payload, expect_true)
                         for name, payload, expect_true in NUMERIC_LADDER)
        raise XPathError("XPATH_CONTEXT_UNKNOWN", {"context": context})

    def evaluate(self, true_resp: int, false_resp: int, baseline) -> str:
        if not baseline:
            raise XPathError("XPATH_BASELINE_INVALID", "baseline must contain at least one sample")
        mean = sum(baseline) / len(baseline)
        variance = sum((value - mean) ** 2 for value in baseline) / len(baseline)
        threshold = max(MIN_THRESHOLD, 3.0 * sqrt(variance))
        true_shift = true_resp - mean
        false_shift = false_resp - mean
        true_out = abs(true_shift) > threshold
        false_out = abs(false_shift) > threshold
        if true_out and false_out and (true_shift > 0 > false_shift or false_shift > 0 > true_shift):
            return "injectable"
        if not true_out and not false_out:
            return "clean"
        return "inconclusive"

    def probe(self, target: str, param: str, sample: str, send) -> str:
        if not isinstance(target, str) or not target:
            raise XPathError("XPATH_TARGET_INVALID", {"target": target})
        if not isinstance(param, str) or not param:
            raise XPathError("XPATH_PARAM_INVALID", {"param": param})
        if not callable(send):
            raise XPathError("XPATH_SEND_INVALID", "send must be callable")

        with self._target_lock(target):
            with self._lock:
                existing = self._conclusions.get(target, {}).get(param)
                if existing is not None:
                    return existing.verdict

            context = self.detect_context(sample)
            ladder = self.build_ladder(context)
            request_count = self.baseline_samples + len(ladder)

            with self._lock:
                spent = self._spent.get(target, 0)
                if target not in self._spent:
                    if len(self._spent) >= self.max_targets:
                        raise XPathError(
                            "XPATH_TARGET_LIMIT_REACHED",
                            {"target": target, "max_targets": self.max_targets},
                        )
                if spent + request_count > self.budget_per_target:
                    raise XPathError(
                        "XPATH_BUDGET_EXHAUSTED",
                        {
                            "target": target,
                            "budget_left": self.budget_per_target - spent,
                            "required": request_count,
                        },
                    )
                self._spent[target] = spent + request_count
                if target not in self._conclusions:
                    self._conclusions[target] = {}

            baseline = [send("") for _ in range(self.baseline_samples)]
            responses = {probe.expect_true: send(probe.payload) for probe in ladder}
            verdict = self.evaluate(responses[True], responses[False], baseline)
            conclusion = Conclusion(target, param, verdict, request_count)

            with self._lock:
                self._conclusions[target][param] = conclusion
                self._stats["probes"] += 1
                self._stats["requests"] += request_count
                self._stats[verdict] += 1
                self._stats["targets"] = len(self._spent)
            return verdict

    def probe_batch(self, jobs) -> list:
        jobs = list(jobs)
        if not jobs:
            return []
        max_workers = min(len(jobs), self.max_targets)
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(self.probe, *job) for job in jobs]
            return [future.result() for future in futures]

    def budget_left(self, target: str) -> int:
        with self._lock:
            return self.budget_per_target - self._spent.get(target, 0)

    def conclusion(self, target: str, param: str):
        with self._lock:
            conclusion = self._conclusions.get(target, {}).get(param)
            return None if conclusion is None else conclusion.verdict

    def conclusions_for(self, target: str) -> dict:
        with self._lock:
            return {param: conclusion.verdict
                    for param, conclusion in self._conclusions.get(target, {}).items()}

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "budget_per_target": self.budget_per_target,
                "baseline_samples": self.baseline_samples,
                "max_targets": self.max_targets,
                "spent": copy.deepcopy(self._spent),
                "conclusions": copy.deepcopy(self._conclusions),
                "stats": copy.deepcopy(self._stats),
                "clocked_at": self._clock() if self._clock is not None else None,
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            self.budget_per_target = state["budget_per_target"]
            self.baseline_samples = state["baseline_samples"]
            self.max_targets = state["max_targets"]
            self._spent = copy.deepcopy(state["spent"])
            self._conclusions = copy.deepcopy(state["conclusions"])
            self._stats = copy.deepcopy(state["stats"])
            self._target_locks = {target: threading.Lock() for target in self._spent}
