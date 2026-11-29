"""钱包签名登录消息校验：域含端口精确匹配、nonce 单次与地址格式归一。"""

from __future__ import annotations

import re
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlsplit

SIWE_VERSION = "1"
NONCE_TTL = 300
CLOCK_SKEW = 60
MAX_FAILURES = 5
FAILURE_WINDOW = 60

MESSAGE_SUFFIX = " wants you to sign in with your Ethereum account:"
REQUIRED_FIELDS = ("URI", "Version", "Chain ID", "Nonce", "Issued At")
OPTIONAL_FIELDS = ("Expiration Time", "Not Before", "Request ID")

SIWE_PARSE_ERROR = "SIWE_PARSE_ERROR"
SIWE_DOMAIN_MISMATCH = "SIWE_DOMAIN_MISMATCH"
SIWE_ORIGIN_MISMATCH = "SIWE_ORIGIN_MISMATCH"
SIWE_VERSION_UNSUPPORTED = "SIWE_VERSION_UNSUPPORTED"
SIWE_CHAIN_UNSUPPORTED = "SIWE_CHAIN_UNSUPPORTED"
SIWE_URI_INVALID = "SIWE_URI_INVALID"
SIWE_ISSUED_IN_FUTURE = "SIWE_ISSUED_IN_FUTURE"
SIWE_EXPIRED = "SIWE_EXPIRED"
SIWE_NOT_YET_VALID = "SIWE_NOT_YET_VALID"
SIWE_NONCE_UNKNOWN = "SIWE_NONCE_UNKNOWN"
SIWE_NONCE_EXPIRED = "SIWE_NONCE_EXPIRED"
SIWE_NONCE_CONSUMED = "SIWE_NONCE_CONSUMED"
SIWE_SIGNATURE_INVALID = "SIWE_SIGNATURE_INVALID"
SIWE_SIGNATURE_MISMATCH = "SIWE_SIGNATURE_MISMATCH"
SIWE_SESSION_CONFLICT = "SIWE_SESSION_CONFLICT"
SIWE_RATE_LIMITED = "SIWE_RATE_LIMITED"

ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
CHAIN_ID_RE = re.compile(r"^\d+$")

STAT_KEYS = ("issued", "verified", "failed", "rate_limited", "revoked")


def _iso_from_epoch(epoch: int) -> str:
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _epoch_from_iso(text: str) -> int:
    if not isinstance(text, str) or not text.endswith("Z"):
        raise ValueError(f"not a UTC ISO 8601 timestamp: {text!r}")
    moment = datetime.fromisoformat(text[:-1] + "+00:00")
    return int(moment.timestamp())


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
        for name, value in (
            ("nonce_ttl", nonce_ttl),
            ("clock_skew", clock_skew),
            ("max_failures", max_failures),
            ("failure_window", failure_window),
        ):
            if not isinstance(value, (int, float)) or value <= 0:
                raise ValueError(f"{name} must be a positive number")
        if not chain_ids:
            raise ValueError("chain_ids must not be empty")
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
        site = urlsplit(uri)
        self._expected_origin = f"{site.scheme}://{site.netloc}"
        self._nonces: dict = {}
        self._sessions: dict = {}
        self._failures: dict = {}
        self._stats = {key: 0 for key in STAT_KEYS}

    def issue_nonce(self, address: str, *, now: int) -> str:
        if not ADDRESS_RE.match(address or ""):
            raise ValueError(f"invalid Ethereum address: {address!r}")
        with self._lock:
            self._prune_locked(now)
            nonce = uuid.uuid4().hex
            self._nonces[nonce] = {
                "address": address.lower(),
                "issued_at": int(now),
                "consumed": False,
            }
            self._stats["issued"] += 1
            return nonce

    def nonce_state(self, nonce: str, *, now: int) -> str:
        with self._lock:
            record = self._nonces.get(nonce)
            if record is None:
                return "unknown"
            if record["consumed"]:
                return "consumed"
            if self._nonce_expired(record, now):
                return "expired"
            return "active"

    def parse_message(self, text: str) -> SiweMessage:
        if not isinstance(text, str):
            raise SiweError(SIWE_PARSE_ERROR, "message must be text")
        lines = text.split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        if len(lines) < 3 + len(REQUIRED_FIELDS):
            raise SiweError(SIWE_PARSE_ERROR, "message too short")
        header = lines[0]
        if not header.endswith(MESSAGE_SUFFIX):
            raise SiweError(SIWE_PARSE_ERROR, "bad header line")
        domain = header[: -len(MESSAGE_SUFFIX)]
        if not domain:
            raise SiweError(SIWE_PARSE_ERROR, "empty domain")
        address = lines[1]
        if not ADDRESS_RE.match(address):
            raise SiweError(SIWE_PARSE_ERROR, "bad address line")
        if lines[2] != "":
            raise SiweError(SIWE_PARSE_ERROR, "missing blank line after address")
        index = 3
        statement = None
        if index < len(lines) and not lines[index].startswith("URI: "):
            statement_lines = []
            while index < len(lines) and lines[index] != "":
                statement_lines.append(lines[index])
                index += 1
            if index >= len(lines):
                raise SiweError(SIWE_PARSE_ERROR, "unterminated statement")
            statement = "\n".join(statement_lines)
            index += 1
        fields = {}
        for key in REQUIRED_FIELDS:
            if index >= len(lines) or not lines[index].startswith(f"{key}: "):
                raise SiweError(SIWE_PARSE_ERROR, f"missing required field {key}")
            value = lines[index][len(key) + 2 :]
            if not value:
                raise SiweError(SIWE_PARSE_ERROR, f"empty value for {key}")
            fields[key] = value
            index += 1
        for key in OPTIONAL_FIELDS:
            if index < len(lines) and lines[index].startswith(f"{key}: "):
                fields[key] = lines[index][len(key) + 2 :]
                index += 1
        resources = []
        if index < len(lines) and lines[index] == "Resources:":
            index += 1
            while index < len(lines) and lines[index].startswith("- "):
                resources.append(lines[index][2:])
                index += 1
        if index != len(lines):
            raise SiweError(SIWE_PARSE_ERROR, f"unrecognized line: {lines[index]!r}")
        if not CHAIN_ID_RE.match(fields["Chain ID"]):
            raise SiweError(SIWE_PARSE_ERROR, "Chain ID is not an integer")
        try:
            _epoch_from_iso(fields["Issued At"])
            for key in ("Expiration Time", "Not Before"):
                if key in fields:
                    _epoch_from_iso(fields[key])
        except ValueError as exc:
            raise SiweError(SIWE_PARSE_ERROR, str(exc)) from exc
        return SiweMessage(
            domain=domain,
            address=address,
            statement=statement,
            uri=fields["URI"],
            version=fields["Version"],
            chain_id=int(fields["Chain ID"]),
            nonce=fields["Nonce"],
            issued_at=fields["Issued At"],
            expiration_time=fields.get("Expiration Time"),
            not_before=fields.get("Not Before"),
            request_id=fields.get("Request ID"),
            resources=tuple(resources),
        )

    def format_challenge(
        self,
        address: str,
        *,
        now: int,
        statement: str | None = None,
        expiration_seconds: int = 300,
    ) -> str:
        nonce = self.issue_nonce(address, now=now)
        lines = [f"{self.domain}{MESSAGE_SUFFIX}", address, ""]
        if statement:
            lines.append(statement)
            lines.append("")
        lines.extend(
            [
                f"URI: {self.uri}",
                f"Version: {self.version}",
                f"Chain ID: {self.chain_ids[0]}",
                f"Nonce: {nonce}",
                f"Issued At: {_iso_from_epoch(now)}",
                f"Expiration Time: {_iso_from_epoch(now + expiration_seconds)}",
            ]
        )
        return "\n".join(lines)

    def verify(self, text: str, *, origin: str, signature: str, now: int) -> Session:
        parsed = self.parse_message(text)
        address_key = parsed.address.lower()
        with self._lock:
            self._prune_locked(now)
            if self._rate_limited(address_key, origin, now):
                self._stats["rate_limited"] += 1
                raise SiweError(SIWE_RATE_LIMITED, "too many recent failures")
            try:
                self._check_message(parsed, origin, now)
                self._check_nonce(parsed, address_key, now)
                self._check_signature(text, parsed, address_key, signature)
                self._check_session_conflict(address_key)
            except SiweError as exc:
                if exc.code not in (SIWE_NONCE_CONSUMED, SIWE_SESSION_CONFLICT):
                    self._record_failure(address_key, origin, now)
                self._stats["failed"] += 1
                raise
            self._nonces[parsed.nonce]["consumed"] = True
            session = Session(
                session_id=f"sess-{uuid.uuid4().hex}",
                address=address_key,
                domain=parsed.domain,
                chain_id=parsed.chain_id,
                nonce=parsed.nonce,
                issued_at=parsed.issued_at,
                created_at=int(now),
            )
            self._sessions[session.session_id] = session
            self._failures.pop((address_key, origin), None)
            self._stats["verified"] += 1
            return session

    def _check_message(self, parsed: SiweMessage, origin: str, now: int) -> None:
        if parsed.domain != self.domain:
            raise SiweError(
                SIWE_DOMAIN_MISMATCH,
                {"expected": self.domain, "got": parsed.domain},
            )
        if origin != self._expected_origin:
            raise SiweError(
                SIWE_ORIGIN_MISMATCH,
                {"expected": self._expected_origin, "got": origin},
            )
        if parsed.version != self.version:
            raise SiweError(SIWE_VERSION_UNSUPPORTED, parsed.version)
        if parsed.chain_id not in self.chain_ids:
            raise SiweError(SIWE_CHAIN_UNSUPPORTED, parsed.chain_id)
        self._check_uri(parsed.uri)
        if _epoch_from_iso(parsed.issued_at) > now + self.clock_skew:
            raise SiweError(SIWE_ISSUED_IN_FUTURE, parsed.issued_at)
        if parsed.expiration_time is not None:
            if _epoch_from_iso(parsed.expiration_time) <= now:
                raise SiweError(SIWE_EXPIRED, parsed.expiration_time)
        if parsed.not_before is not None:
            if _epoch_from_iso(parsed.not_before) > now + self.clock_skew:
                raise SiweError(SIWE_NOT_YET_VALID, parsed.not_before)

    def _check_uri(self, uri: str) -> None:
        try:
            parts = urlsplit(uri)
            port = parts.port
        except ValueError as exc:
            raise SiweError(SIWE_URI_INVALID, str(exc)) from exc
        domain_host, _, domain_port = self.domain.partition(":")
        if parts.scheme != "https":
            raise SiweError(SIWE_URI_INVALID, "URI scheme must be https")
        if not parts.hostname or parts.hostname.lower() != domain_host.lower():
            raise SiweError(SIWE_URI_INVALID, "URI host must match domain")
        if domain_port and (port or 443) != int(domain_port):
            raise SiweError(SIWE_URI_INVALID, "URI port must match domain")

    def _check_nonce(self, parsed: SiweMessage, address_key: str, now: int) -> None:
        record = self._nonces.get(parsed.nonce)
        if record is None or record["address"] != address_key:
            raise SiweError(SIWE_NONCE_UNKNOWN, parsed.nonce)
        if record["consumed"]:
            raise SiweError(SIWE_NONCE_CONSUMED, parsed.nonce)
        if self._nonce_expired(record, now):
            raise SiweError(SIWE_NONCE_EXPIRED, parsed.nonce)

    def _check_signature(
        self, text: str, parsed: SiweMessage, address_key: str, signature: str
    ) -> None:
        recovered = self._verifier(text, signature) if self._verifier else None
        if not recovered:
            raise SiweError(SIWE_SIGNATURE_INVALID, "signature could not be recovered")
        if recovered.lower() != address_key:
            raise SiweError(
                SIWE_SIGNATURE_MISMATCH,
                {"message_address": parsed.address, "recovered": recovered},
            )

    def _check_session_conflict(self, address_key: str) -> None:
        for session in self._sessions.values():
            if session.address == address_key:
                raise SiweError(SIWE_SESSION_CONFLICT, session.session_id)

    def _nonce_expired(self, record: dict, now: int) -> bool:
        return now >= record["issued_at"] + self.nonce_ttl

    def _rate_limited(self, address_key: str, origin: str, now: int) -> bool:
        stamps = self._failures.get((address_key, origin))
        if not stamps:
            return False
        cutoff = now - self.failure_window
        return sum(1 for stamp in stamps if stamp > cutoff) >= self.max_failures

    def _record_failure(self, address_key: str, origin: str, now: int) -> None:
        self._failures.setdefault((address_key, origin), []).append(int(now))

    def _prune_locked(self, now: int) -> int:
        removed = 0
        retention = self.nonce_ttl + self.clock_skew
        for nonce in [
            nonce
            for nonce, record in self._nonces.items()
            if now >= record["issued_at"] + retention
        ]:
            del self._nonces[nonce]
            removed += 1
        cutoff = now - self.failure_window
        for key in list(self._failures):
            stamps = [stamp for stamp in self._failures[key] if stamp > cutoff]
            if stamps:
                removed += len(self._failures[key]) - len(stamps)
                self._failures[key] = stamps
            else:
                removed += len(self._failures[key])
                del self._failures[key]
        return removed

    def revoke_session(self, session_id: str) -> bool:
        with self._lock:
            if self._sessions.pop(session_id, None) is None:
                return False
            self._stats["revoked"] += 1
            return True

    def sessions_for(self, address: str) -> tuple:
        address_key = (address or "").lower()
        with self._lock:
            return tuple(
                session
                for session in self._sessions.values()
                if session.address == address_key
            )

    def prune(self, *, now: int) -> int:
        with self._lock:
            return self._prune_locked(now)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "nonces": {
                    nonce: dict(record) for nonce, record in self._nonces.items()
                },
                "sessions": {
                    session_id: {
                        "session_id": session.session_id,
                        "address": session.address,
                        "domain": session.domain,
                        "chain_id": session.chain_id,
                        "nonce": session.nonce,
                        "issued_at": session.issued_at,
                        "created_at": session.created_at,
                    }
                    for session_id, session in self._sessions.items()
                },
                "failures": [
                    [address, origin, list(stamps)]
                    for (address, origin), stamps in self._failures.items()
                ],
                "stats": dict(self._stats),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            self._nonces = {
                nonce: {
                    "address": record["address"],
                    "issued_at": int(record["issued_at"]),
                    "consumed": bool(record["consumed"]),
                }
                for nonce, record in state.get("nonces", {}).items()
            }
            self._sessions = {
                session_id: Session(**fields)
                for session_id, fields in state.get("sessions", {}).items()
            }
            self._failures = {
                (address, origin): [int(stamp) for stamp in stamps]
                for address, origin, stamps in state.get("failures", [])
            }
            stats = {key: 0 for key in STAT_KEYS}
            stats.update({key: int(value) for key, value in state.get("stats", {}).items()})
            self._stats = stats

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
