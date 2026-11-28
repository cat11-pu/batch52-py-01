"""Static triage of office macro streams: entrypoints, obfuscation, danger score."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class MacroError(ValueError):
    """Raised when a macro analysis request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class MacroStream:
    part: str
    size: int
    digest: str


@dataclass(frozen=True)
class MacroReport:
    document: str
    digest: str
    streams: tuple[MacroStream, ...]
    entrypoints: tuple[str, ...]
    calls: tuple[str, ...]
    score: int
    verdict: str
    cached: bool


class MacroThreatAnalyzer:
    """Extract VBA streams and grade macro-borne threat."""

    def __init__(self, *, max_streams: int = 16, max_rounds: int = 4,
                 max_seconds: float = 10.0, cache_size: int = 64) -> None:
        self.max_streams = max_streams
        self.max_rounds = max_rounds
        self.max_seconds = max_seconds
        self.cache_size = cache_size
        self._lock = threading.RLock()

    def extract_streams(self, path) -> tuple[MacroStream, ...]:
        raise NotImplementedError

    def auto_entrypoints(self, code) -> tuple[str, ...]:
        raise NotImplementedError

    def deobfuscate(self, expr) -> str:
        raise NotImplementedError

    def dangerous_calls(self, code) -> tuple[str, ...]:
        raise NotImplementedError

    def score(self, calls) -> int:
        raise NotImplementedError

    def analyze(self, path) -> MacroReport:
        raise NotImplementedError

    def verdict(self) -> str:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def reset(self) -> None:
        raise NotImplementedError
