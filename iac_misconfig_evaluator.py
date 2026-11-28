"""Infrastructure-as-code resource graph policy evaluation."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class IacError(ValueError):
    """Raised when an evaluation request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ResourceNode:
    address: str
    kind: str
    name: str
    module_path: str
    attributes: dict


@dataclass(frozen=True)
class ModuleLoad:
    path: str
    module_name: str
    outputs: dict
    resources: tuple[ResourceNode, ...]


@dataclass(frozen=True)
class RefValue:
    expr: str
    status: str
    value: str


@dataclass(frozen=True)
class Finding:
    resource: str
    rule_id: str
    severity: str
    evidence: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class EvaluationResult:
    policy_version: str
    evaluated: int
    findings: tuple[Finding, ...]
    compliant: tuple[str, ...]
    waived: int


@dataclass(frozen=True)
class Waiver:
    waiver_id: str
    rule_id: str
    resource_pattern: str
    expires_at: str
    reason: str
    approver: str


@dataclass(frozen=True)
class CacheReport:
    reevaluated: tuple[str, ...]
    reused: tuple[str, ...]
    findings: tuple[Finding, ...]


class IacMisconfigEvaluator:
    """Parse module descriptors into a resource graph and evaluate policies."""

    def __init__(self, *, max_resources: int = 2048) -> None:
        self.max_resources = max_resources
        self._lock = threading.RLock()

    def load_module(self, path: str) -> ModuleLoad:
        raise NotImplementedError

    def resolve_ref(self, expr: str) -> RefValue:
        raise NotImplementedError

    def evaluate(self, policy_set, *, now=None) -> EvaluationResult:
        raise NotImplementedError

    def add_waiver(self, waiver_id: str, *, rule_id: str, resource_pattern: str,
                   expires_at: str, reason: str, approver: str) -> Waiver:
        raise NotImplementedError

    def waivers(self) -> tuple[Waiver, ...]:
        raise NotImplementedError

    def reevaluate(self, changed_paths, *, now=None) -> CacheReport:
        raise NotImplementedError

    def graph(self) -> tuple[ResourceNode, ...]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
