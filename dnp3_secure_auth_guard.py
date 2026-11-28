"""DNP3 Secure Authentication guard for an outstation.

Critical function code coverage, per-master receive sequence window and
update key generations.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

FUNC_READ = 1
FUNC_WRITE = 2
FUNC_SELECT_BEFORE_OPERATE = 3
FUNC_OPERATE = 4
FUNC_DIRECT_OPERATE = 5
FUNC_DIRECT_OPERATE_NR = 6
FUNC_COLD_RESTART = 13
FUNC_WARM_RESTART = 14
FUNC_RESPONSE = 129


class Dnp3AuthError(ValueError):
    """Raised when an authentication request cannot be evaluated."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Alert:
    master: str
    code: str
    seq: int
    at: int


@dataclass(frozen=True)
class AuthResult:
    accepted: bool
    reason: str
    authenticated: bool
    critical: bool


class Dnp3SecureAuthGuard:
    """Outstation-side secure authentication admission."""

    def __init__(self, *, key: bytes = b"initial-key", window_size: int = 32,
                 max_failures: int = 3) -> None:
        self.key = key
        self.window_size = window_size
        self.max_failures = max_failures
        self._lock = threading.RLock()

    @staticmethod
    def compute_mac(key: bytes, master: str, function_code: int,
                    seq: int) -> str:
        raise NotImplementedError

    def requires_auth(self, function_code: int) -> bool:
        raise NotImplementedError

    def verify(self, *, master: str, function_code: int, seq: int,
               mac: str | None = None, key_id: str = "current",
               now: int = 0) -> AuthResult:
        raise NotImplementedError

    def update_key(self, new_key: bytes) -> str:
        raise NotImplementedError

    def current_key_id(self) -> str:
        raise NotImplementedError

    def unlock(self, master: str) -> bool:
        raise NotImplementedError

    def locked(self, master: str) -> bool:
        raise NotImplementedError

    def status(self, master: str) -> dict:
        raise NotImplementedError

    def alerts(self) -> list[Alert]:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
