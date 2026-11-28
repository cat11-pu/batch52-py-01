"""Mass-assignment probing with field-name normalization and readback checks."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class MassAssignError(ValueError):
    """Raised when a probe or endpoint operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Variant:
    """One payload variant for a probed field."""

    name: str
    path: tuple[str, ...]
    value: str


@dataclass(frozen=True)
class ProbeResult:
    """The conclusion for one (endpoint, field, variant) probe."""

    endpoint: str
    field: str
    variant: str
    verdict: str
    readback: object
    request_sent: bool


class MassAssignmentScanner:
    """Probe update endpoints for writable read-only or server-managed fields."""

    def __init__(self, *, transport, reader, max_requests_per_endpoint: int = 64,
                 max_variants: int = 16, max_concurrency: int = 4) -> None:
        self._transport = transport
        self._reader = reader
        self.max_requests_per_endpoint = max_requests_per_endpoint
        self.max_variants = max_variants
        self.max_concurrency = max_concurrency
        self._lock = threading.RLock()

    def register_endpoint(self, endpoint: str, fields) -> None:
        raise NotImplementedError

    def normalize_field(self, name: str) -> str:
        raise NotImplementedError

    def build_variants(self, field: str, value: str = "admin") -> tuple[Variant, ...]:
        raise NotImplementedError

    def probe(self, endpoint: str, variant: Variant) -> ProbeResult:
        raise NotImplementedError

    def verify(self, endpoint: str, field: str, expected: object) -> bool:
        raise NotImplementedError

    def findings(self) -> tuple[ProbeResult, ...]:
        raise NotImplementedError

    def budget_left(self, endpoint: str) -> int:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
