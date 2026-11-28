"""XPath injection probing: context detection, true/false ladder, baseline-based verdicts."""

from __future__ import annotations

import threading
from dataclasses import dataclass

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
        self.budget_per_target = budget_per_target
        self.baseline_samples = baseline_samples
        self.max_targets = max_targets
        self._clock = clock
        self._lock = threading.RLock()

    def detect_context(self, sample: str) -> str:
        raise NotImplementedError

    def build_ladder(self, context: str) -> tuple:
        raise NotImplementedError

    def evaluate(self, true_resp: int, false_resp: int, baseline) -> str:
        raise NotImplementedError

    def probe(self, target: str, param: str, sample: str, send) -> str:
        raise NotImplementedError

    def probe_batch(self, jobs) -> list:
        raise NotImplementedError

    def budget_left(self, target: str) -> int:
        raise NotImplementedError

    def conclusion(self, target: str, param: str):
        raise NotImplementedError

    def conclusions_for(self, target: str) -> dict:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
