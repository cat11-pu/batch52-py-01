"""Firewall rule shadowing analysis over an ordered rule set."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class ShadowError(ValueError):
    """Raised when a rule-set operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Rule:
    """One ordered protection rule."""

    rule_id: str
    action: str
    cidr: str
    port_lo: int
    port_hi: int
    methods: tuple[str, ...]
    path_prefix: str = ""
    path_pattern: str = ""
    negate: bool = False


@dataclass(frozen=True)
class ShadowFinding:
    """A rule proven unreachable and the earlier rule that covers it."""

    rule_id: str
    shadowed_by: str


class RuleShadowAnalyzer:
    """Decide whether an earlier rule fully covers a later one."""

    def __init__(self, *, max_rules: int = 512,
                 max_comparisons: int = 20000) -> None:
        self.max_rules = max_rules
        self.max_comparisons = max_comparisons
        self._lock = threading.RLock()

    def add_rule(self, rule: Rule) -> int:
        raise NotImplementedError

    def rules(self) -> tuple[Rule, ...]:
        raise NotImplementedError

    def remove_rule(self, rule_id: str) -> bool:
        raise NotImplementedError

    def subsumes(self, a: Rule, b: Rule) -> bool:
        raise NotImplementedError

    def analyze(self) -> dict:
        raise NotImplementedError

    def shadowed(self) -> tuple[ShadowFinding, ...]:
        raise NotImplementedError

    def shadowed_by(self, rule_id: str) -> str | None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
