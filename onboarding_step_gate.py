"""New-player onboarding gates: step prerequisites, skip tickets and one-shot chapter rewards.

A chapter is a declared list of steps, each step optionally depending on steps
declared before it. Completion events carry a monotonic sequence per account
and are applied under one lock so two characters of the same account cannot
overwrite each other. Skip tickets are consumed exactly once per skipped step.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass


class OnboardError(ValueError):
    """Raised when an onboarding operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class StepResult:
    account: str
    character: str
    step_id: str
    chapter_id: str
    status: str
    completed_count: int
    total_count: int
    seq: int


@dataclass(frozen=True)
class RewardRecord:
    account: str
    chapter_id: str
    gold: int
    claimed_at: int


class OnboardingGate:
    """Gate onboarding steps per account and hand out chapter rewards once."""

    def __init__(self, *, skip_tickets: int = 3, max_steps: int = 64,
                 clock=None) -> None:
        self.skip_tickets = skip_tickets
        self.max_steps = max_steps
        self._clock = clock
        self._lock = threading.RLock()

    def define_chapter(self, chapter_id: str, steps, *, reward_gold: int = 100) -> int:
        raise NotImplementedError

    def report(self, account: str, character: str, step_id: str, *, seq: int,
               now: int | None = None) -> StepResult:
        raise NotImplementedError

    def skip(self, account: str, character: str, step_id: str, *,
             now: int | None = None) -> StepResult:
        raise NotImplementedError

    def claim_reward(self, account: str, chapter_id: str, *, now: int) -> RewardRecord:
        raise NotImplementedError

    def progress(self, account: str) -> dict:
        raise NotImplementedError

    def tickets(self, account: str) -> int:
        raise NotImplementedError

    def top_up_tickets(self, account: str, count: int) -> int:
        raise NotImplementedError

    def reset(self, account: str) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
