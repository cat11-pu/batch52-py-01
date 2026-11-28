"""OPC UA secure channel and session guard.

Certificate and policy admission at handshake time, per-client session
budgets, channel request sequence tracking and layered expiry.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

SEQ_MASK = 0xFFFFFFFF


class OpcUaError(ValueError):
    """Raised when a handshake or session operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Channel:
    channel_id: str
    client_id: str
    security_policy: str
    opened_at: int
    last_request_seq: int
    closed: bool


@dataclass(frozen=True)
class Session:
    session_id: str
    channel_id: str
    client_id: str
    token_expires_at: int
    opened_at: int
    closed: bool


class OpcUaSessionGuard:
    """Server-side secure channel and session bookkeeping."""

    def __init__(self, *, policies=("Basic256Sha256", "Aes256Sha256RsaPss"),
                 trusted_certs=(), revoked_certs=(),
                 max_sessions_per_client: int = 2, session_timeout: int = 60,
                 channel_timeout: int = 300) -> None:
        self.policies = tuple(policies)
        self.trusted_certs = set(trusted_certs)
        self.revoked_certs = set(revoked_certs)
        self.max_sessions_per_client = max_sessions_per_client
        self.session_timeout = session_timeout
        self.channel_timeout = channel_timeout
        self._lock = threading.RLock()

    @staticmethod
    def expected_signature(client_cert: str, nonce: str) -> str:
        raise NotImplementedError

    def cert_status(self, client_cert: str) -> str:
        raise NotImplementedError

    def verify_nonce(self, client_id: str, nonce: str) -> None:
        raise NotImplementedError

    def open_secure_channel(self, *, client_id: str, security_policy: str,
                            client_cert: str, nonce: str, signature: str,
                            now: int = 0) -> Channel:
        raise NotImplementedError

    def close_secure_channel(self, channel_id: str) -> bool:
        raise NotImplementedError

    def channel_status(self, channel_id: str) -> dict:
        raise NotImplementedError

    def request_seq(self, channel_id: str, seq: int) -> bool:
        raise NotImplementedError

    def open_session(self, *, channel_id: str, client_id: str,
                     session_id: str, token_expires_at: int,
                     now: int = 0) -> Session:
        raise NotImplementedError

    def close_session(self, session_id: str) -> bool:
        raise NotImplementedError

    def session_state(self, session_id: str, now: int = 0) -> str:
        raise NotImplementedError

    def session_expire(self, now: int) -> int:
        raise NotImplementedError

    def channel_expire(self, now: int) -> int:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
