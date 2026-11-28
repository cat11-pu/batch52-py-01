"""Statistical oracle for blind injection detection.

Baseline sampling estimates response jitter, probe calls account per-target
request budgets and cooldowns, and decisions compare true/false condition
observations against an adaptive threshold.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass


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

    def sample_baseline(self, target: str, samples) -> BaselineReport:
        raise NotImplementedError

    def baseline(self, target: str) -> BaselineReport | None:
        raise NotImplementedError

    def probe(self, target: str, payload: str, *, round_index: int = 0,
              length: int, elapsed_ms: float = 0.0,
              status: int = 200) -> ProbeResult:
        raise NotImplementedError

    def decide(self, true_stats, false_stats, *, target: str | None = None,
               mode: str = "length") -> Verdict:
        raise NotImplementedError

    def budget(self, target: str) -> dict:
        raise NotImplementedError

    def verdicts(self, *, target: str | None = None) -> list[Verdict]:
        raise NotImplementedError

    def targets(self) -> list[str]:
        raise NotImplementedError

    def reset_target(self, target: str) -> bool:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
