"""Deterministic fuzz corpus minimization by edge coverage."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class FuzzError(ValueError):
    """Raised when a corpus request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Sample:
    sha: str
    edges: tuple[int, ...]
    crash: bool
    first_seen: bool


@dataclass(frozen=True)
class MinimizeResult:
    selected: tuple[str, ...]
    dropped: tuple[str, ...]
    uncovered: tuple[int, ...]
    complete: bool
    stopped_reason: str


class CorpusMinimizer:
    """Keep a minimal corpus that still covers every observed edge."""

    def __init__(self, *, max_samples: int = 10000,
                 max_edges_per_sample: int = 4096) -> None:
        self.max_samples = max_samples
        self.max_edges_per_sample = max_edges_per_sample
        self._lock = threading.RLock()

    def add_sample(self, sha: str, edges, *, crash: bool = False,
                   first_seen: bool = False) -> Sample:
        raise NotImplementedError

    def remove_sample(self, sha: str) -> bool:
        raise NotImplementedError

    def samples(self) -> tuple[Sample, ...]:
        raise NotImplementedError

    def coverage(self) -> tuple[int, ...]:
        raise NotImplementedError

    def minimize(self, total_edges, *, max_selected: int | None = None) -> MinimizeResult:
        raise NotImplementedError

    def result(self) -> tuple[str, ...]:
        raise NotImplementedError

    def explain(self, sha: str) -> str:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
