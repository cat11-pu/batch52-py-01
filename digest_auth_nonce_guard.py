"""HTTP Digest nonce guard: signed nonces, nc replay window, stale re-challenge."""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass

SUPPORTED_ALGORITHMS = ("MD5-sess", "SHA-256")
SUPPORTED_QOP = ("auth", "auth-int")
DEFAULT_SECRET = b"gsb-digest-nonce-guard-default"


class DigestError(ValueError):
    """Raised when an authorization header cannot be parsed at all."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class DigestChallenge:
    realm: str
    nonce: str
    opaque: str
    qop: str
    algorithm: str
    stale: bool


@dataclass(frozen=True)
class DigestResult:
    status: str
    code: str
    username: str | None
    algorithm: str | None
    qop: str | None
    stale: bool


class DigestNonceGuard:
    """Validate Digest authorization headers against signed, tracked nonces."""

    def __init__(
        self,
        *,
        realm: str = "gsb",
        secret: bytes | None = None,
        nonce_ttl: int = 300,
        nonce_capacity: int = 64,
        algorithms=SUPPORTED_ALGORITHMS,
        users=None,
        clock=None,
    ) -> None:
        self.realm = realm
        self.secret = DEFAULT_SECRET if secret is None else secret
        self.nonce_ttl = int(nonce_ttl)
        self.nonce_capacity = int(nonce_capacity)
        self.algorithms = tuple(algorithms)
        self._users = dict(users or {})
        self._clock = clock

    def set_password(self, user: str, password: str) -> None:
        raise NotImplementedError

    def issue_challenge(self, now=None) -> DigestChallenge:
        raise NotImplementedError

    def parse_authorization(self, header: str) -> dict:
        raise NotImplementedError

    def check_authorization(self, header: str, *, method: str = "GET", uri: str = "/",
                            body: str | None = None, now=None) -> DigestResult:
        raise NotImplementedError

    def nonce_state(self, nonce: str) -> str:
        raise NotImplementedError

    def live_nonces(self) -> int:
        raise NotImplementedError

    def purge_expired(self, now=None) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError


def hash_hex(algorithm: str, text: str) -> str:
    """Hash a text with the digest family named by a Digest algorithm token."""
    name = "md5" if algorithm.startswith("MD5") else "sha256"
    return hashlib.new(name, text.encode("utf-8")).hexdigest()


def constant_time_equal(left: str, right: str) -> bool:
    """Compare two digests without leaking the first mismatch position."""
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def _epoch(clock) -> int:
    if clock is None:
        return int(time.time())
    return int(clock())
