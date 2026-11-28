"""钱包签名登录消息校验：域含端口精确匹配、nonce 单次与地址格式归一。"""

from __future__ import annotations

import threading
from dataclasses import dataclass

SIWE_VERSION = "1"
NONCE_TTL = 300
CLOCK_SKEW = 60
MAX_FAILURES = 5
FAILURE_WINDOW = 60

MESSAGE_SUFFIX = " wants you to sign in with your Ethereum account:"
REQUIRED_FIELDS = ("URI", "Version", "Chain ID", "Nonce", "Issued At")
OPTIONAL_FIELDS = ("Expiration Time", "Not Before", "Request ID")


class SiweError(ValueError):
    """登录消息校验被拒绝时抛出，调用方按 code 分支处理。"""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class SiweMessage:
    domain: str
    address: str
    statement: str | None
    uri: str
    version: str
    chain_id: int
    nonce: str
    issued_at: str
    expiration_time: str | None
    not_before: str | None
    request_id: str | None
    resources: tuple


@dataclass(frozen=True)
class Session:
    session_id: str
    address: str
    domain: str
    chain_id: int
    nonce: str
    issued_at: str
    created_at: int


class SiweMessageGuard:
    """解析 EIP-4361 消息，校验 nonce 与签名，并为地址建立会话。"""

    def __init__(
        self,
        *,
        domain: str,
        uri: str,
        chain_ids: tuple = (1,),
        version: str = SIWE_VERSION,
        nonce_ttl: int = NONCE_TTL,
        clock_skew: int = CLOCK_SKEW,
        max_failures: int = MAX_FAILURES,
        failure_window: int = FAILURE_WINDOW,
        verifier=None,
    ) -> None:
        self.domain = domain
        self.uri = uri
        self.chain_ids = tuple(chain_ids)
        self.version = version
        self.nonce_ttl = nonce_ttl
        self.clock_skew = clock_skew
        self.max_failures = max_failures
        self.failure_window = failure_window
        self._verifier = verifier
        self._lock = threading.RLock()

    def issue_nonce(self, address: str, *, now: int) -> str:
        raise NotImplementedError

    def nonce_state(self, nonce: str, *, now: int) -> str:
        raise NotImplementedError

    def parse_message(self, text: str) -> SiweMessage:
        raise NotImplementedError

    def format_challenge(
        self,
        address: str,
        *,
        now: int,
        statement: str | None = None,
        expiration_seconds: int = 300,
    ) -> str:
        raise NotImplementedError

    def verify(self, text: str, *, origin: str, signature: str, now: int) -> Session:
        raise NotImplementedError

    def revoke_session(self, session_id: str) -> bool:
        raise NotImplementedError

    def sessions_for(self, address: str) -> tuple:
        raise NotImplementedError

    def prune(self, *, now: int) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
