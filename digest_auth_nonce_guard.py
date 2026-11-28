"""HTTP Digest nonce guard: signed nonces, nc replay window, stale re-challenge."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time
from dataclasses import dataclass, field

SUPPORTED_ALGORITHMS = ("MD5-sess", "SHA-256")
SUPPORTED_QOP = ("auth", "auth-int")
DEFAULT_SECRET = b"gsb-digest-nonce-guard-default"

_ALGORITHM_ALIASES = {name.lower(): name for name in SUPPORTED_ALGORITHMS}
_REQUIRED_FIELDS = ("username", "realm", "nonce", "uri", "response")
_NC_PATTERN = re.compile(r"^[0-9A-Fa-f]{8}$")
_SNAPSHOT_VERSION = 1
_NC_HISTORY_LIMIT = 64
_MISSING = object()
_STAT_NAMES = (
    "challenges",
    "accepted",
    "rejected",
    "stale_challenges",
    "purged",
    "evicted",
)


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


@dataclass
class _NonceRecord:
    issued_at: int
    expires_at: int
    signature: str
    opaque: str
    sequence: int
    used_nc: dict[str, set[int]] = field(default_factory=dict)
    expired: bool = False
    lock: object = field(default_factory=threading.RLock, repr=False, compare=False)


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
        self.realm = realm if isinstance(realm, str) else str(realm)
        if secret is None:
            self.secret = DEFAULT_SECRET
        elif isinstance(secret, str):
            self.secret = secret.encode("utf-8")
        else:
            self.secret = bytes(secret)
        self.nonce_ttl = int(nonce_ttl)
        self.nonce_capacity = max(0, int(nonce_capacity))
        self.algorithms = _normalise_algorithms(algorithms)
        if not self.algorithms:
            self.algorithms = SUPPORTED_ALGORITHMS
        self._algorithm_lookup = {name.lower(): name for name in self.algorithms}
        self._clock = clock

        self._users: dict[str, str] = {}
        for user, password in dict(users or {}).items():
            self._users[str(user)] = (
                password if isinstance(password, str) else str(password)
            )

        self._nonces: dict[str, _NonceRecord] = {}
        self._stats = {name: 0 for name in _STAT_NAMES}
        self._logical_now: int | None = None
        self._sequence = 0
        self._nc_cnonce_limit = max(16, self.nonce_capacity * 4)

        self._lock = threading.RLock()
        self._stats_lock = threading.Lock()
        self._users_lock = threading.Lock()
        self._time_lock = threading.Lock()

    def set_password(self, user: str, password: str) -> None:
        value = password if isinstance(password, str) else str(password)
        with self._users_lock:
            self._users[str(user)] = value

    def issue_challenge(self, now=None) -> DigestChallenge:
        now_at = self._resolve_now(now)

        with self._lock:
            while True:
                token = secrets.token_urlsafe(24)
                signature = self._sign_nonce(now_at, token)
                nonce = "%d:%s:%s" % (now_at, token, signature)
                if nonce not in self._nonces:
                    break

            opaque = secrets.token_urlsafe(24)
            self._sequence += 1
            record = _NonceRecord(
                issued_at=now_at,
                expires_at=now_at + self.nonce_ttl,
                signature=signature,
                opaque=opaque,
                sequence=self._sequence,
            )
            self._nonces[nonce] = record
            with self._stats_lock:
                self._stats["challenges"] += 1

            while len(self._nonces) > self.nonce_capacity:
                victim_key, victim = min(
                    self._nonces.items(),
                    key=lambda item: (item[1].issued_at, item[1].sequence),
                )
                victim.lock.acquire()
                try:
                    if self._nonces.get(victim_key) is victim:
                        del self._nonces[victim_key]
                        with self._stats_lock:
                            self._stats["evicted"] += 1
                finally:
                    victim.lock.release()

        return DigestChallenge(
            realm=self.realm,
            nonce=nonce,
            opaque=opaque,
            qop=",".join(SUPPORTED_QOP),
            algorithm=self.algorithms[0],
            stale=False,
        )

    def parse_authorization(self, header: str) -> dict:
        if isinstance(header, (bytes, bytearray)):
            try:
                header = bytes(header).decode("utf-8")
            except UnicodeDecodeError as exc:
                raise DigestError("malformed") from exc
        if not isinstance(header, str):
            raise DigestError("malformed")

        text = header.strip()
        if not text:
            raise DigestError("malformed")
        parts = text.split(None, 1)
        if len(parts) != 2 or parts[0].lower() != "digest":
            raise DigestError("malformed")
        return _parse_digest_parameters(parts[1])

    def check_authorization(
        self,
        header: str,
        *,
        method: str = "GET",
        uri: str = "/",
        body: str | None = None,
        now=None,
    ) -> DigestResult:
        try:
            params = self.parse_authorization(header)
        except DigestError as exc:
            return self._reject(exc.code)

        username = params.get("username")
        raw_algorithm = params.get("algorithm")
        raw_qop = params.get("qop") if "qop" in params else None

        if any(not params.get(name) for name in _REQUIRED_FIELDS):
            return self._reject(
                "missing_field",
                username=username,
                algorithm=raw_algorithm,
                qop=raw_qop,
            )

        if "algorithm" in params:
            algorithm = self._algorithm_lookup.get(params["algorithm"].strip().lower())
            if algorithm is None:
                return self._reject(
                    "algorithm_unsupported",
                    username=username,
                    algorithm=raw_algorithm,
                    qop=raw_qop,
                )
        else:
            algorithm = self.algorithms[0]

        qop = raw_qop
        if qop is not None and qop not in SUPPORTED_QOP:
            return self._reject(
                "qop_unsupported",
                username=username,
                algorithm=algorithm,
                qop=raw_qop,
            )

        if qop is not None:
            if not params.get("cnonce") or "nc" not in params:
                return self._reject(
                    "missing_field",
                    username=username,
                    algorithm=algorithm,
                    qop=qop,
                )

        nc_raw = params.get("nc")
        if nc_raw is not None and _NC_PATTERN.fullmatch(nc_raw) is None:
            return self._reject(
                "nc_invalid",
                username=username,
                algorithm=algorithm,
                qop=qop,
            )

        now_at = self._resolve_now(now)
        nonce = params["nonce"]
        record: _NonceRecord | None = None
        with self._lock:
            record = self._nonces.get(nonce)
            if record is not None:
                record.lock.acquire()

        if record is None:
            return self._reject(
                "nonce_invalid",
                username=username,
                algorithm=algorithm,
                qop=qop,
            )

        try:
            if not self._verify_nonce(nonce, record):
                return self._reject(
                    "nonce_invalid",
                    username=username,
                    algorithm=algorithm,
                    qop=qop,
                )

            if params["realm"] != self.realm:
                return self._reject(
                    "realm_mismatch",
                    username=username,
                    algorithm=algorithm,
                    qop=qop,
                )

            if record.expired or now_at >= record.expires_at:
                record.expired = True
                return self._reject(
                    "stale_nonce",
                    username=username,
                    algorithm=algorithm,
                    qop=qop,
                    stale=True,
                )

            if params["uri"] != uri:
                return self._reject(
                    "uri_mismatch",
                    username=username,
                    algorithm=algorithm,
                    qop=qop,
                )

            with self._users_lock:
                password = self._users.get(username, _MISSING)
            if password is _MISSING:
                return self._reject(
                    "unknown_user",
                    username=username,
                    algorithm=algorithm,
                    qop=qop,
                )

            expected = self._expected_response(
                params,
                algorithm=algorithm,
                password=password,
                method=method,
                uri=uri,
                body=body,
                qop=qop,
            )
            supplied = params["response"].strip().lower()
            if not constant_time_equal(expected, supplied):
                return self._reject(
                    "bad_credentials",
                    username=username,
                    algorithm=algorithm,
                    qop=qop,
                )

            if qop is not None:
                if not self._accept_nc(record, params["cnonce"], int(nc_raw, 16)):
                    return self._reject(
                        "replay",
                        username=username,
                        algorithm=algorithm,
                        qop=qop,
                    )

            return self._accept(username, algorithm, qop)
        finally:
            record.lock.release()

    def nonce_state(self, nonce: str) -> str:
        now_at = self._resolve_now(None)
        with self._lock:
            record = self._nonces.get(nonce)
            if record is None:
                return "unknown"
            if record.expired or now_at >= record.expires_at:
                return "expired"
            return "live"

    def live_nonces(self) -> int:
        now_at = self._resolve_now(None)
        with self._lock:
            return sum(
                1
                for record in self._nonces.values()
                if not record.expired and now_at < record.expires_at
            )

    def purge_expired(self, now=None) -> int:
        now_at = self._resolve_now(now)
        purged = 0
        with self._lock:
            expired = [
                (nonce, record)
                for nonce, record in self._nonces.items()
                if record.expired or now_at >= record.expires_at
            ]
            for nonce, record in sorted(expired, key=lambda item: item[1].sequence):
                record.lock.acquire()
                try:
                    if self._nonces.get(nonce) is record:
                        del self._nonces[nonce]
                        purged += 1
                finally:
                    record.lock.release()
            if purged:
                with self._stats_lock:
                    self._stats["purged"] += purged
        return purged

    def snapshot(self) -> dict:
        now_at = self._resolve_now(None)
        with self._lock:
            nonces = {}
            for nonce, record in self._nonces.items():
                record.lock.acquire()
                try:
                    nonces[nonce] = {
                        "issued_at": record.issued_at,
                        "expires_at": record.expires_at,
                        "signature": record.signature,
                        "opaque": record.opaque,
                        "expired": bool(
                            record.expired or now_at >= record.expires_at
                        ),
                        "used_nc": {
                            cnonce: sorted(values)
                            for cnonce, values in record.used_nc.items()
                        },
                    }
                finally:
                    record.lock.release()
            with self._stats_lock:
                stats = dict(self._stats)
            secret = bytes(self.secret)
        return {
            "version": _SNAPSHOT_VERSION,
            "secret": secret,
            "nonces": nonces,
            "stats": stats,
        }

    def restore(self, state: dict) -> None:
        if not isinstance(state, dict):
            raise ValueError("state must be a dict")

        incoming_nonces = state.get("nonces") or {}
        if not isinstance(incoming_nonces, dict):
            raise ValueError("state['nonces'] must be a dict")

        restored: dict[str, _NonceRecord] = {}
        sequence = 0
        for nonce, raw in incoming_nonces.items():
            if not isinstance(raw, dict):
                raise ValueError("nonce records must be dicts")
            issued_at = int(raw.get("issued_at", 0))
            expires_at = int(raw.get("expires_at", issued_at + self.nonce_ttl))
            signature = str(raw.get("signature", ""))
            opaque = str(raw.get("opaque", ""))
            expired = bool(raw.get("expired", False))

            used_nc: dict[str, set[int]] = {}
            raw_used = raw.get("used_nc") or {}
            if isinstance(raw_used, dict):
                for cnonce, values in raw_used.items():
                    if isinstance(values, (int, str)):
                        try:
                            seen = {int(values)}
                        except (TypeError, ValueError):
                            continue
                    else:
                        try:
                            seen = {int(value) for value in values}
                        except (TypeError, ValueError):
                            continue
                    if not seen:
                        continue
                    if len(seen) > _NC_HISTORY_LIMIT:
                        seen = set(sorted(seen)[-_NC_HISTORY_LIMIT:])
                    if len(used_nc) >= self._nc_cnonce_limit:
                        break
                    used_nc[str(cnonce)] = seen

            sequence += 1
            restored[str(nonce)] = _NonceRecord(
                issued_at=issued_at,
                expires_at=expires_at,
                signature=signature,
                opaque=opaque,
                sequence=sequence,
                used_nc=used_nc,
                expired=expired,
            )

        secret = state.get("secret", self.secret)
        if isinstance(secret, str):
            secret_value = secret.encode("utf-8")
        else:
            secret_value = bytes(secret)

        incoming_stats = state.get("stats") or {}
        stats = {
            name: int(incoming_stats.get(name, 0)) for name in _STAT_NAMES
        }
        logical_now = (
            max(record.issued_at for record in restored.values())
            if restored
            else None
        )

        with self._lock:
            self._nonces = restored
            self._sequence = sequence
            self.secret = secret_value
            with self._stats_lock:
                self._stats = stats
            with self._time_lock:
                self._logical_now = logical_now

    def stats(self) -> dict:
        with self._stats_lock:
            return dict(self._stats)

    def _resolve_now(self, now=None) -> int:
        if now is not None:
            value = int(now)
        elif self._clock is not None:
            value = int(self._clock())
        else:
            with self._time_lock:
                if self._logical_now is not None:
                    return self._logical_now
            value = int(time.time())
        with self._time_lock:
            self._logical_now = value
        return value

    def _sign_nonce(self, issued_at: int, token: str) -> str:
        message = ("%s\x00%d\x00%s" % (self.realm, issued_at, token)).encode(
            "utf-8"
        )
        return hmac.new(self.secret, message, hashlib.sha256).hexdigest()

    def _verify_nonce(self, nonce: str, record: _NonceRecord) -> bool:
        parts = nonce.split(":")
        if len(parts) != 3:
            return False
        issued_text, token, signature = parts
        if not token or not signature:
            return False
        try:
            issued_at = int(issued_text)
        except ValueError:
            return False
        if issued_at != record.issued_at:
            return False
        expected = self._sign_nonce(issued_at, token)
        if not isinstance(record.signature, str):
            return False
        return constant_time_equal(expected, signature) and constant_time_equal(
            expected, record.signature
        )

    def _expected_response(
        self,
        params: dict,
        *,
        algorithm: str,
        password: str,
        method: str,
        uri: str,
        body: str | None,
        qop: str | None,
    ) -> str:
        digest_name = "md5" if algorithm.startswith("MD5") else "sha256"
        username = params["username"]
        realm = params["realm"]
        nonce = params["nonce"]
        cnonce = params.get("cnonce", "")

        ha1 = hashlib.new(
            digest_name, ("%s:%s:%s" % (username, realm, password)).encode("utf-8")
        ).hexdigest()
        if algorithm == "MD5-sess":
            ha1 = hashlib.new(
                "md5", ("%s:%s:%s" % (ha1, nonce, cnonce)).encode("utf-8")
            ).hexdigest()

        if qop == "auth-int":
            entity = _hash_entity(digest_name, body)
            ha2 = hashlib.new(
                digest_name, ("%s:%s:%s" % (method, uri, entity)).encode("utf-8")
            ).hexdigest()
        else:
            ha2 = hashlib.new(
                digest_name, ("%s:%s" % (method, uri)).encode("utf-8")
            ).hexdigest()

        if qop:
            canonical = "%s:%s:%s:%s:%s:%s" % (
                ha1,
                nonce,
                params["nc"],
                cnonce,
                qop,
                ha2,
            )
        else:
            canonical = "%s:%s:%s" % (ha1, nonce, ha2)
        return hashlib.new(digest_name, canonical.encode("utf-8")).hexdigest()

    def _accept_nc(self, record: _NonceRecord, cnonce: str, value: int) -> bool:
        if cnonce in record.used_nc:
            seen = record.used_nc[cnonce]
            if seen and value <= max(seen):
                return False
            seen.add(value)
        else:
            if len(record.used_nc) >= self._nc_cnonce_limit:
                return False
            seen = {value}
            record.used_nc[cnonce] = seen

        if len(seen) > _NC_HISTORY_LIMIT:
            for old in sorted(seen)[: len(seen) - _NC_HISTORY_LIMIT]:
                seen.remove(old)
        return True

    def _accept(self, username: str, algorithm: str, qop: str | None) -> DigestResult:
        with self._stats_lock:
            self._stats["accepted"] += 1
        return DigestResult(
            status="ok",
            code="ok",
            username=username,
            algorithm=algorithm,
            qop=qop,
            stale=False,
        )

    def _reject(
        self,
        code: str,
        *,
        username: str | None = None,
        algorithm: str | None = None,
        qop: str | None = None,
        stale: bool = False,
    ) -> DigestResult:
        with self._stats_lock:
            self._stats["rejected"] += 1
            if stale:
                self._stats["stale_challenges"] += 1
        return DigestResult(
            status="rejected",
            code=code,
            username=username,
            algorithm=algorithm,
            qop=qop,
            stale=stale,
        )


def _normalise_algorithms(algorithms) -> tuple[str, ...]:
    if isinstance(algorithms, str):
        algorithms = (algorithms,)
    normalised: list[str] = []
    for value in algorithms or ():
        if not isinstance(value, str):
            continue
        canonical = _ALGORITHM_ALIASES.get(value.strip().lower())
        if canonical is not None and canonical not in normalised:
            normalised.append(canonical)
    return tuple(normalised)


def _parse_digest_parameters(text: str) -> dict:
    params: dict[str, str] = {}
    length = len(text)
    index = 0

    while True:
        while index < length and text[index] in " \t":
            index += 1
        if index >= length:
            break
        if text[index] == ",":
            raise DigestError("malformed")

        name_start = index
        while index < length and text[index] not in "=, \t":
            index += 1
        name = text[name_start:index]
        if not name:
            raise DigestError("malformed")
        while index < length and text[index] in " \t":
            index += 1
        if index >= length or text[index] != "=":
            raise DigestError("malformed")
        index += 1
        while index < length and text[index] in " \t":
            index += 1

        if index < length and text[index] == '"':
            index += 1
            value_parts: list[str] = []
            while index < length:
                char = text[index]
                if char == "\\":
                    index += 1
                    if index >= length:
                        raise DigestError("malformed")
                    value_parts.append(text[index])
                    index += 1
                elif char == '"':
                    index += 1
                    break
                else:
                    value_parts.append(char)
                    index += 1
            else:
                raise DigestError("malformed")
            value = "".join(value_parts)
            while index < length and text[index] in " \t":
                index += 1
            if index < length and text[index] != ",":
                raise DigestError("malformed")
        else:
            value_start = index
            while index < length and text[index] != ",":
                index += 1
            value = text[value_start:index].strip()

        key = name.lower()
        if key in params:
            raise DigestError("malformed")
        params[key] = value

        if index >= length:
            break
        index += 1
        while index < length and text[index] in " \t":
            index += 1
        if index >= length:
            raise DigestError("malformed")

    return params


def _hash_entity(digest_name: str, body) -> str:
    if body is None:
        data = b""
    elif isinstance(body, bytes):
        data = body
    elif isinstance(body, bytearray):
        data = bytes(body)
    else:
        data = str(body).encode("utf-8")
    return hashlib.new(digest_name, data).hexdigest()


def hash_hex(algorithm: str, text: str) -> str:
    """Hash a text with the digest family named by a Digest algorithm token."""
    token = str(algorithm).strip().lower()
    if token.startswith("md5"):
        name = "md5"
    else:
        name = token.replace("-", "")
    return hashlib.new(name, text.encode("utf-8")).hexdigest()


def constant_time_equal(left: str, right: str) -> bool:
    """Compare two digests without leaking the first mismatch position."""
    left_bytes = left.encode("utf-8") if isinstance(left, str) else bytes(left)
    right_bytes = right.encode("utf-8") if isinstance(right, str) else bytes(right)
    return hmac.compare_digest(left_bytes, right_bytes)


def _epoch(clock) -> int:
    if clock is None:
        return int(time.time())
    return int(clock())
