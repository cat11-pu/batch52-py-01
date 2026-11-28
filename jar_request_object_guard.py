"""JAR 签名授权请求对象校验：签名者绑定、jti 重放窗口与参数冲突拒绝。"""

from __future__ import annotations

import threading
from dataclasses import dataclass

ALGORITHM = "HS256"
REQUEST_URI_PREFIX = "urn:ietf:params:oauth:request_uri:"
MAX_CLOCK_SKEW = 300
MAX_OBJECT_BYTES = 65536

SUPPORTED_QUERY_PARAMETERS = frozenset(
    {
        "client_id",
        "request",
        "request_uri",
        "response_type",
        "redirect_uri",
        "scope",
        "state",
    }
)

SUPPORTED_CLAIMS = frozenset(
    {
        "iss",
        "aud",
        "exp",
        "nbf",
        "iat",
        "jti",
        "client_id",
        "response_type",
        "redirect_uri",
        "scope",
    }
)


class JarError(ValueError):
    """请求对象校验被拒绝时抛出，调用方按 code 分支处理。"""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ValidatedRequest:
    """通过校验的请求对象投影。"""

    client_id: str
    response_type: tuple[str, ...]
    redirect_uri: str
    scope: tuple[str, ...]
    jti: str
    issued_at: int | None
    expires_at: int
    state: str | None


class JarRequestObjectGuard:
    """按 client_id 取密钥验签，并把 jti 与 request_uri 记账为一次性。"""

    def __init__(
        self,
        *,
        audience: str,
        clock_skew: int = 60,
        request_uri_ttl: int = 120,
        jti_retention: int = 3600,
        max_object_bytes: int = 8192,
    ) -> None:
        self.audience = audience
        self.clock_skew = clock_skew
        self.request_uri_ttl = request_uri_ttl
        self.jti_retention = jti_retention
        self.max_object_bytes = max_object_bytes
        self._lock = threading.RLock()

    def register_client(self, client_id: str, keys: dict) -> None:
        raise NotImplementedError

    def has_client(self, client_id: str) -> bool:
        raise NotImplementedError

    def create_request_uri(self, client_id: str, encoded_object: str, *, now: int) -> str:
        raise NotImplementedError

    def request_uri_state(self, uri: str, *, now: int) -> str:
        raise NotImplementedError

    def validate_request(self, query: dict, *, now: int) -> ValidatedRequest:
        raise NotImplementedError

    def decode_object(self, encoded: str) -> tuple:
        raise NotImplementedError

    def jti_seen(self, issuer: str, client_id: str, jti: str) -> bool:
        raise NotImplementedError

    def prune(self, *, now: int) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
