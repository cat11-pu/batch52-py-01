"""Mass-assignment probing with field-name normalization and readback checks."""

from __future__ import annotations

import copy
import re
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


_VERDICTS = ("writable", "ignored", "rejected", "overwritten")
_STAT_KEYS = ("probes", "writable", "ignored", "rejected", "overwritten", "requests")
_SNAPSHOT_KEYS = ("version", "endpoints", "findings", "budgets", "stats")
_SNAPSHOT_VERSION = 1
_MISSING = object()


class MassAssignmentScanner:
    """Probe update endpoints for writable read-only or server-managed fields."""

    def __init__(self, *, transport, reader, max_requests_per_endpoint: int = 64,
                 max_variants: int = 16, max_concurrency: int = 4) -> None:
        for label, limit in (("max_requests_per_endpoint", max_requests_per_endpoint),
                             ("max_variants", max_variants),
                             ("max_concurrency", max_concurrency)):
            if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
                raise MassAssignError("MASS_INVALID_CONFIG",
                                      {label: limit})
        self._transport = transport
        self._reader = reader
        self.max_requests_per_endpoint = max_requests_per_endpoint
        self.max_variants = max_variants
        self.max_concurrency = max_concurrency
        self._lock = threading.RLock()
        self._endpoints: dict[str, tuple[str, ...]] = {}
        self._normalized: dict[str, frozenset[str]] = {}
        self._budgets: dict[str, int] = {}
        self._findings: list[ProbeResult] = []
        self._finding_keys: list[tuple] = []
        self._cache: dict[tuple, ProbeResult] = {}
        self._stats = {key: 0 for key in _STAT_KEYS}

    def register_endpoint(self, endpoint: str, fields) -> None:
        with self._lock:
            if not isinstance(endpoint, str) or not endpoint.strip():
                raise MassAssignError("MASS_INVALID_ENDPOINT",
                                      {"endpoint": endpoint})
            field_tuple = tuple(fields) if fields is not None else ()
            if not field_tuple or not all(
                    isinstance(name, str) and name.strip()
                    for name in field_tuple):
                raise MassAssignError("MASS_INVALID_ENDPOINT",
                                      {"endpoint": endpoint,
                                       "fields": field_tuple})
            if endpoint in self._endpoints:
                raise MassAssignError("MASS_ENDPOINT_DUPLICATE",
                                      {"endpoint": endpoint})
            self._endpoints[endpoint] = field_tuple
            self._normalized[endpoint] = frozenset(
                self.normalize_field(name) for name in field_tuple)
            self._budgets[endpoint] = self.max_requests_per_endpoint

    def normalize_field(self, name: str) -> str:
        if not isinstance(name, str):
            raise MassAssignError("MASS_INVALID_FIELD", {"name": name})
        text = re.sub(r"[\s\-]+", "_", name.strip().lower())
        text = re.sub(r"_+", "_", text)
        return text.strip("_")

    @staticmethod
    def _camel(name: str) -> str:
        parts = [part for part in name.split("_") if part]
        if not parts:
            return name
        return parts[0] + "".join(part[:1].upper() + part[1:]
                                  for part in parts[1:])

    @classmethod
    def _fields_match(cls, probe_norm: str, registered_norm: str) -> bool:
        if probe_norm == registered_norm:
            return True
        return (probe_norm.startswith(registered_norm + "_")
                or registered_norm.startswith(probe_norm + "_"))

    def build_variants(self, field: str, value: str = "admin") -> tuple[Variant, ...]:
        if not isinstance(field, str) or not field.strip():
            raise MassAssignError("MASS_INVALID_FIELD", {"field": field})
        field = field.strip()
        candidates = (
            Variant(field, (field,), value),
            Variant(self._camel(field), (self._camel(field),), value),
            Variant("profile." + field, ("profile", field), value),
        )
        seen: set[str] = set()
        variants: list[Variant] = []
        for candidate in candidates:
            if candidate.name in seen:
                continue
            seen.add(candidate.name)
            variants.append(candidate)
        return tuple(variants[:self.max_variants])

    @staticmethod
    def _payload_for(path: tuple[str, ...], value: object) -> dict:
        payload = value
        for key in reversed(path):
            payload = {key: payload}
        return payload

    @staticmethod
    def _extract(record: object, path: tuple[str, ...]) -> object:
        node = record
        for key in path:
            if not isinstance(node, dict) or key not in node:
                return _MISSING
            node = node[key]
        return node

    def probe(self, endpoint: str, variant: Variant) -> ProbeResult:
        with self._lock:
            if endpoint not in self._endpoints:
                raise MassAssignError("MASS_ENDPOINT_UNKNOWN",
                                      {"endpoint": endpoint})
            key = (endpoint, variant.name, tuple(variant.path), variant.value)
            cached = self._cache.get(key)
            if cached is not None:
                return cached
            field = variant.path[-1] if variant.path else variant.name
            field_norm = self.normalize_field(field)
            registered = self._normalized[endpoint]
            if not any(self._fields_match(field_norm, known)
                       for known in registered):
                result = ProbeResult(endpoint, field, variant.name,
                                     "ignored", None, False)
                return self._record(key, result)
            if self._budgets[endpoint] <= 0:
                raise MassAssignError("MASS_BUDGET_EXHAUSTED",
                                      {"endpoint": endpoint})
            self._budgets[endpoint] -= 1
            self._stats["requests"] += 1
            payload = self._payload_for(tuple(variant.path), variant.value)
            self._transport(endpoint, payload)
            record = self._reader(endpoint)
            actual = self._extract(record, tuple(variant.path))
            if actual is _MISSING:
                verdict, readback = "rejected", None
            elif actual == variant.value:
                verdict, readback = "writable", copy.deepcopy(actual)
            else:
                verdict, readback = "overwritten", copy.deepcopy(actual)
            result = ProbeResult(endpoint, field, variant.name,
                                 verdict, readback, True)
            return self._record(key, result)

    def _record(self, key: tuple, result: ProbeResult) -> ProbeResult:
        self._cache[key] = result
        self._findings.append(result)
        self._finding_keys.append(key)
        self._stats["probes"] += 1
        self._stats[result.verdict] += 1
        return result

    def verify(self, endpoint: str, field: str, expected: object) -> bool:
        with self._lock:
            record = self._reader(endpoint)
            path = tuple(part for part in field.split(".") if part)
            actual = self._extract(record, path)
            return actual is not _MISSING and actual == expected

    def findings(self) -> tuple[ProbeResult, ...]:
        with self._lock:
            return tuple(self._findings)

    def budget_left(self, endpoint: str) -> int:
        with self._lock:
            if endpoint not in self._endpoints:
                raise MassAssignError("MASS_ENDPOINT_UNKNOWN",
                                      {"endpoint": endpoint})
            return self._budgets[endpoint]

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def snapshot(self) -> dict:
        with self._lock:
            return copy.deepcopy({
                "version": _SNAPSHOT_VERSION,
                "endpoints": {ep: list(fields)
                              for ep, fields in self._endpoints.items()},
                "findings": [
                    {"endpoint": item.endpoint,
                     "field": item.field,
                     "variant": item.variant,
                     "path": list(path),
                     "value": value,
                     "verdict": item.verdict,
                     "readback": item.readback,
                     "request_sent": item.request_sent}
                    for (_ep, _name, path, value), item
                    in zip(self._finding_keys, self._findings)
                ],
                "budgets": dict(self._budgets),
                "stats": dict(self._stats),
            })

    def restore(self, state: dict) -> None:
        parsed = self._validate_state(state)
        with self._lock:
            self._endpoints = parsed["endpoints"]
            self._normalized = {
                ep: frozenset(self.normalize_field(name) for name in fields)
                for ep, fields in parsed["endpoints"].items()}
            self._budgets = parsed["budgets"]
            self._stats = parsed["stats"]
            self._findings = []
            self._finding_keys = []
            self._cache = {}
            for entry in parsed["findings"]:
                result = ProbeResult(entry["endpoint"], entry["field"],
                                     entry["variant"], entry["verdict"],
                                     entry["readback"], entry["request_sent"])
                key = (entry["endpoint"], entry["variant"],
                       tuple(entry["path"]), entry["value"])
                self._cache[key] = result
                self._findings.append(result)
                self._finding_keys.append(key)

    @staticmethod
    def _validate_state(state: object) -> dict:
        def invalid() -> MassAssignError:
            return MassAssignError("MASS_SNAPSHOT_INVALID",
                                   {"state": type(state).__name__})

        if not isinstance(state, dict) or set(state) != set(_SNAPSHOT_KEYS):
            raise invalid()
        if state["version"] != _SNAPSHOT_VERSION:
            raise invalid()
        endpoints = state["endpoints"]
        if not isinstance(endpoints, dict):
            raise invalid()
        for ep, fields in endpoints.items():
            if not isinstance(ep, str) or not ep:
                raise invalid()
            if (not isinstance(fields, (list, tuple)) or not fields
                    or not all(isinstance(name, str) and name
                               for name in fields)):
                raise invalid()
        findings = state["findings"]
        if not isinstance(findings, list):
            raise invalid()
        for entry in findings:
            if not isinstance(entry, dict):
                raise invalid()
            if not {"endpoint", "field", "variant", "path", "value",
                    "verdict", "readback", "request_sent"} <= set(entry):
                raise invalid()
            if entry["verdict"] not in _VERDICTS:
                raise invalid()
            if not isinstance(entry["path"], (list, tuple)):
                raise invalid()
            if entry["endpoint"] not in endpoints:
                raise invalid()
        budgets = state["budgets"]
        if not isinstance(budgets, dict):
            raise invalid()
        for ep, left in budgets.items():
            if ep not in endpoints:
                raise invalid()
            if not isinstance(left, int) or isinstance(left, bool) or left < 0:
                raise invalid()
        stats = state["stats"]
        if not isinstance(stats, dict) or set(stats) != set(_STAT_KEYS):
            raise invalid()
        if any(not isinstance(value, int) or isinstance(value, bool)
               or value < 0 for value in stats.values()):
            raise invalid()
        return {
            "endpoints": {ep: tuple(fields)
                          for ep, fields in endpoints.items()},
            "findings": copy.deepcopy(findings),
            "budgets": dict(budgets),
            "stats": dict(stats),
        }
