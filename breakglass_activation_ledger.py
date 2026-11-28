"""破窗账号激活：双人审批去重、时限封存与账号级冷却。"""

from __future__ import annotations

import threading
from dataclasses import dataclass

ACTIVATION_HOURS = 2
COOLDOWN_SECONDS = 3600
MAX_FAILED_ATTEMPTS = 3
REVIEW_WINDOW_HOURS = 24
AUDIT_CAP = 200

SECONDS_PER_HOUR = 3600


class BreakglassError(ValueError):
    """破窗操作被拒绝时抛出，调用方按 code 分支处理。"""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Account:
    account_id: str
    password_version: int
    state: str
    activation_id: str | None
    enrolled_at: int
    failures: int
    cooldown_until: int
    ever_activated: bool


@dataclass(frozen=True)
class Activation:
    activation_id: str
    account_id: str
    requester: str
    approvers: tuple
    reason: str
    ticket: str
    activated_at: int
    expires_at: int
    sealed_at: int | None
    forced_password_change: bool


@dataclass(frozen=True)
class UseRecord:
    use_id: str
    account_id: str
    activation_id: str
    actor: str
    action: str
    at: int
    post_review: bool
    reviewed: bool


@dataclass(frozen=True)
class CredentialState:
    account_id: str
    state: str
    activation_id: str | None
    expires_at: int | None
    forced_password_change: bool


@dataclass(frozen=True)
class AuditEntry:
    at: int
    action: str
    account_id: str
    actor: str
    detail: str


class BreakglassActivationLedger:
    """维护封存账号、激活实例、使用流水与事后复核队列。"""

    def __init__(
        self,
        *,
        activation_hours: int = ACTIVATION_HOURS,
        cooldown_seconds: int = COOLDOWN_SECONDS,
        max_failed_attempts: int = MAX_FAILED_ATTEMPTS,
        review_window_hours: int = REVIEW_WINDOW_HOURS,
        audit_cap: int = AUDIT_CAP,
    ) -> None:
        self.activation_hours = activation_hours
        self.cooldown_seconds = cooldown_seconds
        self.max_failed_attempts = max_failed_attempts
        self.review_window_hours = review_window_hours
        self.audit_cap = audit_cap
        self._lock = threading.RLock()

    def enroll_account(
        self, account_id: str, *, password_version: int = 1, now: int
    ) -> Account:
        raise NotImplementedError

    def request_activation(
        self,
        account_id: str,
        *,
        requester: str,
        approvers,
        reason: str,
        ticket: str,
        now: int,
    ) -> Activation:
        raise NotImplementedError

    def check_credential(self, account_id: str, *, now: int) -> CredentialState:
        raise NotImplementedError

    def use(self, account_id: str, *, actor: str, action: str, now: int) -> UseRecord:
        raise NotImplementedError

    def seal(
        self, account_id: str, *, actor: str, now: int, note: str | None = None
    ) -> Activation:
        raise NotImplementedError

    def reconcile(self, now: int) -> tuple:
        raise NotImplementedError

    def active_activation(self, account_id: str, *, now: int) -> Activation | None:
        raise NotImplementedError

    def complete_review(self, account_id: str, *, reviewer: str, now: int) -> int:
        raise NotImplementedError

    def pending_reviews(self, *, now: int) -> tuple:
        raise NotImplementedError

    def failed_attempts(self, account_id: str) -> int:
        raise NotImplementedError

    def cooldown_remaining(self, account_id: str, *, now: int) -> int:
        raise NotImplementedError

    def history(self, account_id: str) -> tuple:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
