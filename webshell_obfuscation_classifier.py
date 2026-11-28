"""Decode obfuscated web shell samples and classify dangerous capabilities."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class WebShellError(ValueError):
    """Raised when a classification request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class DecodeChain:
    steps: tuple[str, ...]
    plaintext: str
    truncated: bool
    reason: str


@dataclass(frozen=True)
class PlaintextScore:
    hits: tuple[str, ...]
    categories: tuple[str, ...]
    score: int


@dataclass(frozen=True)
class Classification:
    sha: str
    steps: tuple[str, ...]
    hits: tuple[str, ...]
    score: int
    verdict: str
    cached: bool


class WebShellClassifier:
    """Iteratively decode dropped samples and score dangerous function usage."""

    def __init__(self, *, max_layers: int = 3, max_layer_bytes: int = 65536) -> None:
        self.max_layers = max_layers
        self.max_layer_bytes = max_layer_bytes
        self._lock = threading.RLock()

    def decode_chain(self, blob) -> DecodeChain:
        raise NotImplementedError

    def iter_decode(self, blob, budget: dict) -> DecodeChain:
        raise NotImplementedError

    def score_plaintext(self, text: str) -> PlaintextScore:
        raise NotImplementedError

    def classify(self, path: str) -> Classification:
        raise NotImplementedError

    def scan_bytes(self, blob, label: str = "") -> Classification:
        raise NotImplementedError

    def cache_key(self, blob) -> str:
        raise NotImplementedError

    def reports(self) -> tuple[Classification, ...]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
