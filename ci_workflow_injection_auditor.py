"""Audit CI workflow documents for expression injection into command sinks."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class CiAuditError(ValueError):
    """Raised when a workflow document or audit request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Workflow:
    name: str
    triggers: tuple[str, ...]
    permissions: dict
    jobs: dict
    digest: str


@dataclass(frozen=True)
class Finding:
    rule: str
    job: str
    step: int
    sink: str
    expressions: tuple[str, ...]


@dataclass(frozen=True)
class AuditReport:
    workflow: str
    digest: str
    findings: tuple[Finding, ...]
    verdict: str
    cached: bool


class CiWorkflowAuditor:
    """Decide whether workflow expressions reach a command interpreter."""

    def __init__(self, *, max_steps_per_job: int = 64,
                 max_expression_len: int = 512,
                 cache_size: int = 128) -> None:
        self.max_steps_per_job = max_steps_per_job
        self.max_expression_len = max_expression_len
        self.cache_size = cache_size
        self._lock = threading.RLock()

    def parse_workflow(self, path) -> Workflow:
        raise NotImplementedError

    def parse_document(self, doc) -> Workflow:
        raise NotImplementedError

    def untrusted_contexts(self) -> tuple[str, ...]:
        raise NotImplementedError

    def classify_sink(self, node) -> str:
        raise NotImplementedError

    def find_sinks(self, workflow: Workflow) -> tuple[Finding, ...]:
        raise NotImplementedError

    def audit(self, workflow: Workflow) -> AuditReport:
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
