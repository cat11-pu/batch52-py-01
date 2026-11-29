"""JAR 签名授权请求对象校验：签名者绑定、jti 重放窗口与参数冲突拒绝。"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import math
import re
import secrets
import threading
from collections.abc import Mapping
from dataclasses import dataclass

ALGORITHM = "HS256"
REQUEST_URI_PREFIX = "urn:ietf:params:oauth:request_uri:"
MAX_CLOCK_SKEW = 300
MAX_OBJECT_BYTES = 65536
SNAPSHOT_VERSION = 1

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

_BASE64URL_SEGMENT = re.compile(r"^[A-Za-z0-9_-]+$")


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


@dataclass
class _RequestUriRecord:
    encoded_object: str
    client_id: str
    created_at: int
    expires_at: int
    consumed_at: int | None = None


def _positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a positive integer")
    if not math.isfinite(value) or int(value) != value or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return int(value)


def _clock_skew(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"clock_skew must be between 0 and {MAX_CLOCK_SKEW}")
    if not math.isfinite(value) or int(value) != value:
        raise ValueError(f"clock_skew must be between 0 and {MAX_CLOCK_SKEW}")
    skew = int(value)
    if skew < 0 or skew > MAX_CLOCK_SKEW:
        raise ValueError(f"clock_skew must be between 0 and {MAX_CLOCK_SKEW}")
    return skew


def _timestamp(value: object, field: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise JarError(
            "JAR_SIGNATURE_INVALID",
            {"reason": "invalid_claim", "claim": field},
        )
    if not math.isfinite(value):
        raise JarError(
            "JAR_SIGNATURE_INVALID",
            {"reason": "invalid_claim", "claim": field},
        )
    return int(value) if isinstance(value, int) else value


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key: {key}")
        result[key] = value
    return result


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
        if not isinstance(audience, str) or not audience:
            raise ValueError("audience must be a non-empty string")
        self.audience = audience
        self.clock_skew = _clock_skew(clock_skew)
        self.request_uri_ttl = _positive_int(request_uri_ttl, "request_uri_ttl")
        self.jti_retention = _positive_int(jti_retention, "jti_retention")
        self.max_object_bytes = _positive_int(max_object_bytes, "max_object_bytes")
        self._lock = threading.RLock()
        self._clients: dict[str, dict[str, bytes]] = {}
        self._request_uris: dict[str, _RequestUriRecord] = {}
        self._jti_ledger: dict[tuple[str, str, str], int | float] = {}
        self._stats = {
            "validated": 0,
            "rejected": 0,
            "request_uris_consumed": 0,
            "jti_recorded": 0,
            "pruned": 0,
        }

    @staticmethod
    def _copy_keys(keys: object) -> dict[str, bytes]:
        if not isinstance(keys, Mapping):
            raise ValueError("keys must be a mapping")
        copied = {}
        for kid, secret in keys.items():
            if not isinstance(kid, str) or not kid:
                raise ValueError("key ids must be non-empty strings")
            if isinstance(secret, str):
                secret_bytes = secret.encode("utf-8")
            elif isinstance(secret, (bytes, bytearray, memoryview)):
                secret_bytes = bytes(secret)
            else:
                raise ValueError("client keys must be strings or bytes")
            copied[kid] = secret_bytes
        return copied

    def register_client(self, client_id: str, keys: dict) -> None:
        if not isinstance(client_id, str) or not client_id:
            raise ValueError("client_id must be a non-empty string")
        copied = self._copy_keys(keys)
        with self._lock:
            self._clients[client_id] = copied

    def has_client(self, client_id: str) -> bool:
        with self._lock:
            return client_id in self._clients

    def _new_request_uri_locked(self) -> str:
        while True:
            uri = REQUEST_URI_PREFIX + secrets.token_urlsafe(32)
            if uri not in self._request_uris:
                return uri

    def create_request_uri(
        self, client_id: str, encoded_object: str, *, now: int
    ) -> str:
        if not isinstance(encoded_object, str):
            raise JarError(
                "JAR_SIGNATURE_INVALID",
                {"reason": "object_not_a_string"},
            )
        with self._lock:
            if (
                not isinstance(client_id, str)
                or not client_id
                or client_id not in self._clients
            ):
                raise JarError("JAR_CLIENT_UNKNOWN", {"client_id": client_id})
            uri = self._new_request_uri_locked()
            self._request_uris[uri] = _RequestUriRecord(
                encoded_object=encoded_object,
                client_id=client_id,
                created_at=now,
                expires_at=now + self.request_uri_ttl,
            )
            return uri

    def request_uri_state(self, uri: str, *, now: int) -> str:
        with self._lock:
            record = self._request_uris.get(uri)
            if record is None:
                return "unknown"
            if record.consumed_at is not None:
                return "consumed"
            if now >= record.expires_at:
                return "expired"
            return "active"

    @staticmethod
    def _decode_segment(segment: str, detail: str) -> object:
        if not _BASE64URL_SEGMENT.fullmatch(segment) or len(segment) % 4 == 1:
            raise JarError(
                "JAR_SIGNATURE_INVALID",
                {"reason": "malformed_object", "part": detail},
            )
        padding = "=" * (-len(segment) % 4)
        try:
            raw = base64.b64decode(
                (segment + padding).encode("ascii"),
                altchars=b"-_",
                validate=True,
            )
        except (binascii.Error, ValueError) as exc:
            raise JarError(
                "JAR_SIGNATURE_INVALID",
                {"reason": "malformed_object", "part": detail},
            ) from exc
        try:
            text = raw.decode("utf-8")
            return json.loads(text, object_pairs_hook=_unique_object)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise JarError(
                "JAR_SIGNATURE_INVALID",
                {"reason": "malformed_object", "part": detail},
            ) from exc

    @staticmethod
    def _split_object(encoded: str) -> tuple[str, str, str]:
        parts = encoded.split(".")
        if (
            len(parts) != 3
            or not parts[0]
            or not parts[1]
            or any(
                not _BASE64URL_SEGMENT.fullmatch(part) or len(part) % 4 == 1
                for part in parts[:2]
            )
        ):
            raise JarError(
                "JAR_SIGNATURE_INVALID",
                {"reason": "malformed_object"},
            )
        return parts[0], parts[1], parts[2]

    @staticmethod
    def _check_signature_segment(segment: str) -> None:
        if segment and (
            not _BASE64URL_SEGMENT.fullmatch(segment) or len(segment) % 4 == 1
        ):
            raise JarError(
                "JAR_SIGNATURE_INVALID",
                {"reason": "signature_encoding"},
            )

    def _check_object_size(self, encoded: str) -> None:
        if len(encoded.encode("utf-8")) > self.max_object_bytes:
            raise JarError(
                "JAR_OBJECT_TOO_LARGE",
                {"max_object_bytes": self.max_object_bytes},
            )

    def decode_object(self, encoded: str) -> tuple:
        if not isinstance(encoded, str):
            raise JarError(
                "JAR_SIGNATURE_INVALID",
                {"reason": "object_not_a_string"},
            )
        self._check_object_size(encoded)
        header_segment, body_segment, signature_segment = self._split_object(
            encoded
        )
        self._check_signature_segment(signature_segment)
        header = self._decode_segment(header_segment, "header")
        body = self._decode_segment(body_segment, "body")
        if not isinstance(header, dict) or not isinstance(body, dict):
            raise JarError(
                "JAR_SIGNATURE_INVALID",
                {"reason": "malformed_object"},
            )
        return header, body

    def _validate_locked(self, query: object, *, now: int) -> ValidatedRequest:
        if not isinstance(query, Mapping):
            raise JarError(
                "JAR_OBJECT_MISSING",
                {"reason": "query_not_a_mapping"},
            )

        for name in query:
            if not isinstance(name, str) or name not in SUPPORTED_QUERY_PARAMETERS:
                raise JarError(
                    "JAR_PARAMETER_UNSUPPORTED",
                    {"parameter": name},
                )

        raw_request = query.get("request")
        raw_request_uri = query.get("request_uri")
        has_request = raw_request is not None and raw_request != ""
        has_request_uri = raw_request_uri is not None and raw_request_uri != ""
        if not has_request and not has_request_uri:
            raise JarError(
                "JAR_OBJECT_MISSING",
                {"reason": "missing_carrier"},
            )
        if has_request and has_request_uri:
            raise JarError(
                "JAR_OBJECT_AMBIGUOUS",
                {"reason": "both_carriers"},
            )

        client_id = query.get("client_id")
        if not isinstance(client_id, str) or not client_id:
            raise JarError("JAR_CLIENT_UNKNOWN", {"client_id": client_id})
        if client_id not in self._clients:
            raise JarError("JAR_CLIENT_UNKNOWN", {"client_id": client_id})

        uri_record = None
        if has_request_uri:
            if not isinstance(raw_request_uri, str):
                raise JarError(
                    "JAR_OBJECT_MISSING",
                    {"reason": "invalid_request_uri"},
                )
            uri_record = self._request_uris.get(raw_request_uri)
            if uri_record is None:
                raise JarError(
                    "JAR_OBJECT_MISSING",
                    {
                        "reason": "unknown_request_uri",
                        "request_uri": raw_request_uri,
                    },
                )
            if uri_record.consumed_at is not None:
                raise JarError(
                    "JAR_OBJECT_AMBIGUOUS",
                    {
                        "reason": "request_uri_consumed",
                        "request_uri": raw_request_uri,
                    },
                )
            if now >= uri_record.expires_at:
                raise JarError(
                    "JAR_EXPIRED",
                    {
                        "reason": "request_uri_expired",
                        "request_uri": raw_request_uri,
                    },
                )
            if uri_record.client_id != client_id:
                raise JarError(
                    "JAR_PARAMETER_CONFLICT",
                    {"reason": "request_uri_client_mismatch"},
                )
            encoded = uri_record.encoded_object
        else:
            if not isinstance(raw_request, str):
                raise JarError(
                    "JAR_SIGNATURE_INVALID",
                    {"reason": "object_not_a_string"},
                )
            encoded = raw_request

        self._check_object_size(encoded)
        header_segment, body_segment, signature_segment = self._split_object(
            encoded
        )
        header = self._decode_segment(header_segment, "header")
        if not isinstance(header, dict):
            raise JarError(
                "JAR_SIGNATURE_INVALID",
                {"reason": "malformed_header"},
            )
        if header.get("alg") != ALGORITHM:
            raise JarError(
                "JAR_ALGORITHM_REJECTED",
                {"algorithm": header.get("alg")},
            )

        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise JarError(
                "JAR_SIGNATURE_INVALID",
                {"reason": "unknown_kid", "kid": kid},
            )
        secret = self._clients[client_id].get(kid)
        if secret is None:
            raise JarError(
                "JAR_SIGNATURE_INVALID",
                {"reason": "unknown_kid", "kid": kid},
            )

        self._check_signature_segment(signature_segment)
        if not signature_segment:
            raise JarError(
                "JAR_SIGNATURE_INVALID",
                {"reason": "missing_signature"},
            )
        try:
            actual_signature = base64.b64decode(
                (
                    signature_segment
                    + "=" * (-len(signature_segment) % 4)
                ).encode("ascii"),
                altchars=b"-_",
                validate=True,
            )
        except (binascii.Error, ValueError) as exc:
            raise JarError(
                "JAR_SIGNATURE_INVALID",
                {"reason": "signature_encoding"},
            ) from exc
        signing_input = f"{header_segment}.{body_segment}".encode("ascii")
        expected_signature = hmac.new(
            secret,
            signing_input,
            hashlib.sha256,
        ).digest()
        if not hmac.compare_digest(expected_signature, actual_signature):
            raise JarError(
                "JAR_SIGNATURE_INVALID",
                {"reason": "signature_mismatch"},
            )

        payload = self._decode_segment(body_segment, "body")
        if not isinstance(payload, dict):
            raise JarError(
                "JAR_SIGNATURE_INVALID",
                {"reason": "malformed_claims"},
            )

        result = self._validate_claims_and_query(
            payload,
            query,
            client_id,
            now=now,
        )

        self._prune_jti_locked(now)
        jti_key = (result.client_id, client_id, result.jti)
        if jti_key in self._jti_ledger:
            raise JarError(
                "JAR_OBJECT_AMBIGUOUS",
                {"reason": "jti_replay", "jti": result.jti},
            )

        if uri_record is not None:
            uri_record.consumed_at = now
            self._stats["request_uris_consumed"] += 1
        self._jti_ledger[jti_key] = max(
            now + self.jti_retention,
            result.expires_at + self.clock_skew + 1,
        )
        self._stats["jti_recorded"] += 1
        self._stats["validated"] += 1
        return result

    def _validate_claims_and_query(
        self,
        payload: dict,
        query: Mapping,
        client_id: str,
        *,
        now: int,
    ) -> ValidatedRequest:
        unsupported = set(payload) - SUPPORTED_CLAIMS
        if unsupported:
            raise JarError(
                "JAR_PARAMETER_UNSUPPORTED",
                {"claim": sorted(unsupported)[0]},
            )

        issuer = payload.get("iss")
        if not isinstance(issuer, str) or issuer != client_id:
            raise JarError(
                "JAR_ISSUER_MISMATCH",
                {"issuer": issuer, "client_id": client_id},
            )

        claim_client_id = payload.get("client_id")
        if not isinstance(claim_client_id, str) or claim_client_id != client_id:
            raise JarError(
                "JAR_PARAMETER_CONFLICT",
                {
                    "reason": "client_id_mismatch",
                    "client_id": claim_client_id,
                },
            )

        audience = payload.get("aud")
        if isinstance(audience, str):
            audience_ok = audience == self.audience
        elif isinstance(audience, (list, tuple)):
            audience_ok = self.audience in audience
        else:
            audience_ok = False
        if not audience_ok:
            raise JarError(
                "JAR_AUDIENCE_MISMATCH",
                {"audience": audience},
            )

        if "exp" not in payload:
            raise JarError("JAR_EXPIRED", {"reason": "exp_missing"})
        expires_at = _timestamp(payload["exp"], "exp")
        if now > expires_at + self.clock_skew:
            raise JarError("JAR_EXPIRED", {"exp": expires_at})

        if "nbf" in payload:
            not_before = _timestamp(payload["nbf"], "nbf")
            if not_before > now + self.clock_skew:
                raise JarError(
                    "JAR_NOT_YET_VALID",
                    {"nbf": not_before},
                )

        if "iat" in payload:
            issued_at = _timestamp(payload["iat"], "iat")
        else:
            issued_at = None

        jti = payload.get("jti")
        if not isinstance(jti, str) or not jti:
            raise JarError("JAR_JTI_MISSING", {"jti": jti})

        response_type_value = self._claim_or_query(
            payload,
            query,
            "response_type",
            conflict_reason="response_type_conflict",
        )
        response_type = self._response_type_tuple(response_type_value)

        redirect_uri_value = self._claim_or_query(
            payload,
            query,
            "redirect_uri",
            conflict_reason="redirect_uri_conflict",
        )
        if not isinstance(redirect_uri_value, str):
            raise JarError(
                "JAR_PARAMETER_CONFLICT",
                {"reason": "redirect_uri_missing"},
            )

        scope_value = self._claim_or_query(
            payload,
            query,
            "scope",
            conflict_reason="scope_conflict",
        )
        scope = self._scope_tuple(scope_value)

        state = self._state_value(payload, query)
        if state is not None and not isinstance(state, str):
            raise JarError(
                "JAR_PARAMETER_CONFLICT",
                {"reason": "state_invalid"},
            )

        return ValidatedRequest(
            client_id=client_id,
            response_type=response_type,
            redirect_uri=redirect_uri_value,
            scope=scope,
            jti=jti,
            issued_at=issued_at,
            expires_at=expires_at,
            state=state,
        )

    @staticmethod
    def _claim_or_query(
        payload: Mapping,
        query: Mapping,
        name: str,
        *,
        conflict_reason: str,
    ) -> object:
        claim_present = name in payload
        query_present = name in query and query[name] is not None
        if (
            claim_present
            and query_present
            and payload[name] != query[name]
        ):
            raise JarError(
                "JAR_PARAMETER_CONFLICT",
                {"reason": conflict_reason, "parameter": name},
            )
        if claim_present:
            return payload[name]
        if query_present:
            return query[name]
        return None

    @staticmethod
    def _response_type_tuple(value: object) -> tuple[str, ...]:
        if isinstance(value, str):
            parts = tuple(value.split())
        elif isinstance(value, (list, tuple)) and all(
            isinstance(item, str) for item in value
        ):
            parts = tuple(
                item for entry in value for item in entry.split()
            )
        else:
            parts = ()
        if not parts:
            raise JarError(
                "JAR_PARAMETER_CONFLICT",
                {"reason": "response_type_missing"},
            )
        return parts

    @staticmethod
    def _scope_tuple(value: object) -> tuple[str, ...]:
        if value is None:
            return ()
        if isinstance(value, str):
            items = value.split()
        elif isinstance(value, (list, tuple)) and all(
            isinstance(item, str) for item in value
        ):
            items = [part for entry in value for part in entry.split()]
        else:
            raise JarError(
                "JAR_PARAMETER_CONFLICT",
                {"reason": "scope_invalid"},
            )
        return tuple(sorted(set(items)))

    @staticmethod
    def _state_value(payload: Mapping, query: Mapping) -> object:
        claim_present = "state" in payload
        query_present = "state" in query and query["state"] is not None
        if (
            claim_present
            and query_present
            and payload["state"] != query["state"]
        ):
            raise JarError(
                "JAR_PARAMETER_CONFLICT",
                {"reason": "state_conflict", "parameter": "state"},
            )
        if query_present:
            return query["state"]
        if claim_present:
            return payload["state"]
        return None

    def validate_request(self, query: dict, *, now: int) -> ValidatedRequest:
        with self._lock:
            try:
                return self._validate_locked(query, now=now)
            except JarError:
                self._stats["rejected"] += 1
                raise

    def jti_seen(self, issuer: str, client_id: str, jti: str) -> bool:
        with self._lock:
            return (issuer, client_id, jti) in self._jti_ledger

    def _prune_jti_locked(self, now: int) -> int:
        stale = [
            key
            for key, expires_at in self._jti_ledger.items()
            if expires_at <= now
        ]
        for key in stale:
            del self._jti_ledger[key]
        self._stats["pruned"] += len(stale)
        return len(stale)

    def prune(self, *, now: int) -> int:
        with self._lock:
            stale_uris = [
                uri
                for uri, record in self._request_uris.items()
                if record.expires_at <= now
            ]
            for uri in stale_uris:
                del self._request_uris[uri]
            return len(stale_uris) + self._prune_jti_locked(now)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": SNAPSHOT_VERSION,
                "clients": {
                    client_id: {
                        kid: bytes(secret)
                        for kid, secret in keys.items()
                    }
                    for client_id, keys in self._clients.items()
                },
                "request_uris": {
                    uri: {
                        "encoded_object": record.encoded_object,
                        "client_id": record.client_id,
                        "created_at": record.created_at,
                        "expires_at": record.expires_at,
                        "consumed_at": record.consumed_at,
                    }
                    for uri, record in self._request_uris.items()
                },
                "jti": [
                    {
                        "issuer": issuer,
                        "client_id": client_id,
                        "jti": jti,
                        "expires_at": expires_at,
                    }
                    for (issuer, client_id, jti), expires_at
                    in self._jti_ledger.items()
                ],
                "stats": {
                    **self._stats,
                    "clients": len(self._clients),
                },
            }

    @staticmethod
    def _restore_error(detail: object) -> JarError:
        return JarError("JAR_SNAPSHOT_INVALID", detail)

    def restore(self, state: dict) -> None:
        if not isinstance(state, dict):
            raise self._restore_error("snapshot_not_a_mapping")
        if state.get("version") != SNAPSHOT_VERSION:
            raise self._restore_error("unsupported_version")

        raw_clients = state.get("clients")
        raw_request_uris = state.get("request_uris")
        raw_jti = state.get("jti")
        raw_stats = state.get("stats")
        if not isinstance(raw_clients, dict):
            raise self._restore_error("clients")
        if not isinstance(raw_request_uris, dict):
            raise self._restore_error("request_uris")
        if not isinstance(raw_jti, list):
            raise self._restore_error("jti")
        if not isinstance(raw_stats, dict):
            raise self._restore_error("stats")

        clients = {}
        for client_id, keys in raw_clients.items():
            if not isinstance(client_id, str) or not client_id:
                raise self._restore_error("client_id")
            try:
                clients[client_id] = self._copy_keys(keys)
            except ValueError as exc:
                raise self._restore_error("client_keys") from exc

        request_uris = {}
        for uri, value in raw_request_uris.items():
            if not isinstance(uri, str) or not uri.startswith(
                REQUEST_URI_PREFIX
            ):
                raise self._restore_error("request_uri")
            if not isinstance(value, dict):
                raise self._restore_error("request_uri_record")
            try:
                encoded_object = value["encoded_object"]
                client_id = value["client_id"]
                created_at = value["created_at"]
                expires_at = value["expires_at"]
                consumed_at = value["consumed_at"]
            except KeyError as exc:
                raise self._restore_error("request_uri_record") from exc
            if not isinstance(encoded_object, str):
                raise self._restore_error("encoded_object")
            if not isinstance(client_id, str) or client_id not in clients:
                raise self._restore_error("request_uri_client")
            if (
                isinstance(created_at, bool)
                or not isinstance(created_at, (int, float))
                or not math.isfinite(created_at)
            ):
                raise self._restore_error("created_at")
            if (
                isinstance(expires_at, bool)
                or not isinstance(expires_at, (int, float))
                or not math.isfinite(expires_at)
            ):
                raise self._restore_error("expires_at")
            if consumed_at is not None and (
                isinstance(consumed_at, bool)
                or not isinstance(consumed_at, (int, float))
                or not math.isfinite(consumed_at)
            ):
                raise self._restore_error("consumed_at")
            request_uris[uri] = _RequestUriRecord(
                encoded_object=encoded_object,
                client_id=client_id,
                created_at=created_at,
                expires_at=expires_at,
                consumed_at=consumed_at,
            )

        jti_ledger = {}
        for entry in raw_jti:
            if not isinstance(entry, dict):
                raise self._restore_error("jti_record")
            try:
                issuer = entry["issuer"]
                client_id = entry["client_id"]
                jti = entry["jti"]
                expires_at = entry["expires_at"]
            except KeyError as exc:
                raise self._restore_error("jti_record") from exc
            if not all(
                isinstance(item, str) and item
                for item in (issuer, client_id, jti)
            ):
                raise self._restore_error("jti_record")
            if (
                isinstance(expires_at, bool)
                or not isinstance(expires_at, (int, float))
                or not math.isfinite(expires_at)
            ):
                raise self._restore_error("jti_expires_at")
            key = (issuer, client_id, jti)
            if key in jti_ledger:
                raise self._restore_error("duplicate_jti")
            jti_ledger[key] = expires_at

        stat_names = (
            "validated",
            "rejected",
            "request_uris_consumed",
            "jti_recorded",
            "pruned",
        )
        stats = {}
        for name in stat_names:
            value = raw_stats.get(name)
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value < 0
            ):
                raise self._restore_error(name)
            stats[name] = value

        with self._lock:
            self._clients = {
                client_id: {
                    kid: bytes(secret)
                    for kid, secret in keys.items()
                }
                for client_id, keys in clients.items()
            }
            self._request_uris = {
                uri: _RequestUriRecord(
                    encoded_object=record.encoded_object,
                    client_id=record.client_id,
                    created_at=record.created_at,
                    expires_at=record.expires_at,
                    consumed_at=record.consumed_at,
                )
                for uri, record in request_uris.items()
            }
            self._jti_ledger = dict(jti_ledger)
            self._stats = stats

    def stats(self) -> dict:
        with self._lock:
            return {
                **self._stats,
                "clients": len(self._clients),
            }
