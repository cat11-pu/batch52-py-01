"""认证器清单完整性：账号上限、最后可用因子保护与恢复码整包再生。"""

from __future__ import annotations

import threading
from dataclasses import dataclass

AUTHENTICATOR_KINDS = ("totp", "security_key", "push")
MAX_LABEL_LENGTH = 64
STEP_UP_TTL = 300
AUDIT_CAP = 200


class InventoryError(ValueError):
    """认证器操作被拒绝时抛出，调用方按 code 分支处理。"""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Authenticator:
    account_id: str
    authenticator_id: str
    kind: str
    label: str
    credential_id: str | None
    confirmed: bool
    created_at: int


@dataclass(frozen=True)
class AuditEntry:
    at: int
    action: str
    account_id: str
    authenticator_id: str | None
    detail: str


class AuthenticatorInventoryGuard:
    """维护每个账号的认证器清单、二次认证凭据与恢复码整包。"""

    def __init__(
        self,
        *,
        max_authenticators: int = 5,
        max_security_keys: int = 3,
        recovery_code_count: int = 10,
        recovery_code_length: int = 10,
        audit_cap: int = 200,
    ) -> None:
        self.max_authenticators = max_authenticators
        self.max_security_keys = max_security_keys
        self.recovery_code_count = recovery_code_count
        self.recovery_code_length = recovery_code_length
        self.audit_cap = audit_cap
        self._lock = threading.RLock()

    def register_authenticator(
        self,
        account_id: str,
        *,
        kind: str,
        label: str,
        credential_id: str | None = None,
        confirmed: bool = False,
        now: int,
    ) -> Authenticator:
        raise NotImplementedError

    def confirm_authenticator(
        self, account_id: str, authenticator_id: str, *, now: int
    ) -> Authenticator:
        raise NotImplementedError

    def rename_authenticator(
        self, account_id: str, authenticator_id: str, label: str, *, now: int
    ) -> Authenticator:
        raise NotImplementedError

    def remove_authenticator(
        self, account_id: str, authenticator_id: str, *, proof: str, now: int
    ) -> int:
        raise NotImplementedError

    def list_authenticators(self, account_id: str) -> tuple:
        raise NotImplementedError

    def usable_factor_count(self, account_id: str) -> int:
        raise NotImplementedError

    def begin_step_up(self, account_id: str, *, now: int) -> str:
        raise NotImplementedError

    def issue_recovery_codes(self, account_id: str, *, proof: str, now: int) -> tuple:
        raise NotImplementedError

    def redeem_recovery_code(self, account_id: str, code: str, *, now: int) -> bool:
        raise NotImplementedError

    def recovery_codes_remaining(self, account_id: str) -> int:
        raise NotImplementedError

    def audit_log(self, account_id: str, *, limit: int | None = None) -> tuple:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
