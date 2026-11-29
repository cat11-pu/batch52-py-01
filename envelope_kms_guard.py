"""Envelope encryption guard: per-tenant data keys, unwrap authorization and audit."""

from __future__ import annotations

import copy
import hashlib
import hmac
import os
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timezone


class EnvelopeKmsError(ValueError):
    """Raised when a key operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class KeyView:
    key_id: str
    tenant: str
    version: int
    status: str
    created_at: str


@dataclass
class _KeyRecord:
    key_id: str
    tenant: str
    version: int
    status: str
    created_at: str
    versions: dict[int, bytes]


class EnvelopeKmsGuard:
    """Manage tenant data keys, envelope wrap/unwrap, rotation and access audit."""

    _SCHEMA = 1
    _NONCE_BYTES = 16
    _KEY_BYTES = 32
    _HEX_RE = re.compile(r"^[0-9a-fA-F]+$")
    _ENVELOPE_FIELDS = {
        "key_id",
        "tenant",
        "version",
        "nonce",
        "ciphertext",
        "tag",
    }
    _AUDIT_FIELDS = {
        "seq",
        "operation",
        "tenant",
        "key_id",
        "service_id",
        "outcome",
        "code",
    }
    _STATS_FIELDS = {"wraps", "unwraps", "denied", "rotations", "revoked"}
    _SNAPSHOT_FIELDS = {
        "schema",
        "tenants",
        "services",
        "keys",
        "audit",
        "stats",
    }

    def __init__(self, *, max_plaintext: int = 65536,
                 max_audit_entries: int = 500) -> None:
        if max_plaintext < 1:
            raise ValueError("max_plaintext must be positive")
        if max_audit_entries < 1:
            raise ValueError("max_audit_entries must be positive")
        self.max_plaintext = max_plaintext
        self.max_audit_entries = max_audit_entries
        self._lock = threading.RLock()
        self._tenants: set[str] = set()
        self._services: dict[str, dict[str, object]] = {}
        self._keys: dict[str, dict[str, _KeyRecord]] = {}
        self._audit: list[dict] = []
        self._next_seq = 1
        self._stats = {
            "wraps": 0,
            "unwraps": 0,
            "denied": 0,
            "rotations": 0,
            "revoked": 0,
        }

    @staticmethod
    def _is_int(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    @classmethod
    def _is_hex(cls, value: object) -> bool:
        return (
            isinstance(value, str)
            and bool(value)
            and len(value) % 2 == 0
            and cls._HEX_RE.fullmatch(value) is not None
        )

    @staticmethod
    def _audit_text(value: object) -> str | None:
        if isinstance(value, str) and value.strip():
            return value
        return None

    @staticmethod
    def _now(now: str | None) -> str:
        if now is None:
            return datetime.now(timezone.utc).isoformat()
        return now if isinstance(now, str) else str(now)

    def _record(self, operation: str, tenant: object, key_id: object,
                service_id: object, outcome: str,
                code: str | None) -> None:
        entry = {
            "seq": self._next_seq,
            "operation": operation,
            "tenant": self._audit_text(tenant),
            "key_id": self._audit_text(key_id),
            "service_id": self._audit_text(service_id),
            "outcome": outcome,
            "code": code,
        }
        self._next_seq += 1
        self._audit.append(entry)
        overflow = len(self._audit) - self.max_audit_entries
        if overflow > 0:
            del self._audit[:overflow]

    def _deny(self, operation: str, tenant: object, key_id: object,
              service_id: object, code: str) -> None:
        self._stats["denied"] += 1
        self._record(operation, tenant, key_id, service_id, "denied", code)

    def _require_tenant(self, tenant: object) -> str:
        if not isinstance(tenant, str) or tenant not in self._tenants:
            raise EnvelopeKmsError("TENANT_UNKNOWN", {"tenant": tenant})
        return tenant

    def _has_service_identity(self, service_id: object) -> bool:
        return isinstance(service_id, str) and bool(service_id.strip())

    def _authorize_service(self, service_id: object, tenant: str) -> None:
        if not self._has_service_identity(service_id):
            raise EnvelopeKmsError("AUDIT_INDETERMINATE",
                                   {"service_id": service_id})
        service = self._services.get(service_id)
        if service is None:
            raise EnvelopeKmsError("SERVICE_UNKNOWN",
                                   {"service_id": service_id})
        if service["tenant"] != tenant or not service["can_unwrap"]:
            raise EnvelopeKmsError("SERVICE_NOT_AUTHORIZED",
                                   {"service_id": service_id})

    def _get_key(self, tenant: str, key_id: object) -> _KeyRecord:
        if not isinstance(key_id, str) or not key_id:
            raise EnvelopeKmsError("KEY_NOT_FOUND", {"key_id": key_id})
        record = self._keys.get(tenant, {}).get(key_id)
        if record is None:
            raise EnvelopeKmsError("KEY_NOT_FOUND", {"key_id": key_id})
        return record

    @classmethod
    def _parse_envelope(cls, envelope: object) -> dict:
        if not isinstance(envelope, dict):
            raise EnvelopeKmsError("ENVELOPE_INVALID", "envelope must be a dict")
        if not cls._ENVELOPE_FIELDS.issubset(envelope):
            missing = sorted(cls._ENVELOPE_FIELDS.difference(envelope))
            raise EnvelopeKmsError("ENVELOPE_INVALID",
                                   {"missing": missing})

        key_id = envelope["key_id"]
        tenant = envelope["tenant"]
        version = envelope["version"]
        nonce = envelope["nonce"]
        ciphertext = envelope["ciphertext"]
        tag = envelope["tag"]

        if not isinstance(key_id, str) or not key_id:
            raise EnvelopeKmsError("ENVELOPE_INVALID", "invalid key_id")
        if not isinstance(tenant, str) or not tenant:
            raise EnvelopeKmsError("ENVELOPE_INVALID", "invalid tenant")
        if not cls._is_int(version) or version < 1:
            raise EnvelopeKmsError("ENVELOPE_INVALID", "invalid version")
        if not cls._is_hex(nonce):
            raise EnvelopeKmsError("ENVELOPE_INVALID", "invalid nonce")
        if not cls._is_hex(ciphertext):
            raise EnvelopeKmsError("ENVELOPE_INVALID", "invalid ciphertext")
        if not cls._is_hex(tag):
            raise EnvelopeKmsError("ENVELOPE_INVALID", "invalid tag")

        try:
            nonce_bytes = bytes.fromhex(nonce)
            ciphertext_bytes = bytes.fromhex(ciphertext)
            tag_bytes = bytes.fromhex(tag)
        except ValueError as exc:
            raise EnvelopeKmsError("ENVELOPE_INVALID", str(exc)) from None

        return {
            "key_id": key_id,
            "tenant": tenant,
            "version": version,
            "nonce": nonce_bytes,
            "ciphertext": ciphertext_bytes,
            "tag": tag_bytes,
        }

    @staticmethod
    def _derive_key(material: bytes, label: bytes) -> bytes:
        return hmac.new(material, label, hashlib.sha256).digest()

    @classmethod
    def _crypt(cls, material: bytes, nonce: bytes, data: bytes) -> bytes:
        """XOR data with an HMAC-SHA256 counter-mode keystream."""
        enc_key = cls._derive_key(material, b"envelope-kms/encryption")
        output = bytearray(len(data))
        counter = 0
        offset = 0
        while offset < len(data):
            block = hmac.new(
                enc_key,
                b"envelope-kms/stream" + nonce + counter.to_bytes(8, "big"),
                hashlib.sha256,
            ).digest()
            take = min(len(block), len(data) - offset)
            for index in range(take):
                output[offset + index] = data[offset + index] ^ block[index]
            offset += take
            counter += 1
        return bytes(output)

    @staticmethod
    def _pack_text(value: str) -> bytes:
        encoded = value.encode("utf-8")
        return len(encoded).to_bytes(4, "big") + encoded

    @classmethod
    def _tag(cls, material: bytes, key_id: str, tenant: str, version: int,
             nonce: bytes, ciphertext: bytes) -> bytes:
        mac_key = cls._derive_key(material, b"envelope-kms/integrity")
        message = b"".join((
            b"envelope-kms/tag/v1",
            cls._pack_text(key_id),
            cls._pack_text(tenant),
            version.to_bytes(8, "big"),
            nonce,
            ciphertext,
        ))
        return hmac.new(mac_key, message, hashlib.sha256).digest()

    def _verify_parsed(self, parsed: dict) -> bool:
        record = self._keys.get(parsed["tenant"], {}).get(parsed["key_id"])
        if record is None:
            return False
        material = record.versions.get(parsed["version"])
        if material is None:
            return False
        expected = self._tag(
            material,
            parsed["key_id"],
            parsed["tenant"],
            parsed["version"],
            parsed["nonce"],
            parsed["ciphertext"],
        )
        return hmac.compare_digest(expected, parsed["tag"])

    def register_tenant(self, tenant: str) -> None:
        with self._lock:
            if not isinstance(tenant, str) or not tenant:
                raise EnvelopeKmsError("TENANT_UNKNOWN", {"tenant": tenant})
            self._tenants.add(tenant)

    def register_service(self, service_id: str, *, tenant: str,
                         can_unwrap: bool = True) -> None:
        with self._lock:
            self._require_tenant(tenant)
            if not isinstance(service_id, str) or not service_id:
                raise EnvelopeKmsError("SERVICE_UNKNOWN",
                                       {"service_id": service_id})
            existing = self._services.get(service_id)
            if existing is not None and existing["tenant"] != tenant:
                raise EnvelopeKmsError("SERVICE_CONFLICT",
                                       {"service_id": service_id})
            self._services[service_id] = {
                "tenant": tenant,
                "can_unwrap": bool(can_unwrap),
            }

    def create_data_key(self, tenant: str, *, key_id: str,
                        now: str | None = None) -> KeyView:
        with self._lock:
            self._require_tenant(tenant)
            if not isinstance(key_id, str) or not key_id:
                raise EnvelopeKmsError("KEY_NOT_FOUND", {"key_id": key_id})
            tenant_keys = self._keys.setdefault(tenant, {})
            if key_id in tenant_keys:
                raise EnvelopeKmsError("KEY_EXISTS", {"key_id": key_id})
            record = _KeyRecord(
                key_id=key_id,
                tenant=tenant,
                version=1,
                status="active",
                created_at=self._now(now),
                versions={1: os.urandom(self._KEY_BYTES)},
            )
            tenant_keys[key_id] = record
            return self._view(record)

    def describe_key(self, tenant: str, key_id: str) -> KeyView:
        with self._lock:
            self._require_tenant(tenant)
            return self._view(self._get_key(tenant, key_id))

    @staticmethod
    def _view(record: _KeyRecord) -> KeyView:
        return KeyView(
            key_id=record.key_id,
            tenant=record.tenant,
            version=record.version,
            status=record.status,
            created_at=record.created_at,
        )

    def wrap(self, *, tenant: str, key_id: str, plaintext: bytes,
             service_id: str, now: str | None = None) -> dict:
        with self._lock:
            audit_key_id = self._audit_text(key_id)
            audit_service_id = self._audit_text(service_id)
            try:
                if not isinstance(plaintext, bytes) or not plaintext:
                    raise EnvelopeKmsError("PLAINTEXT_INVALID",
                                           "plaintext must be non-empty bytes")
                if len(plaintext) > self.max_plaintext:
                    raise EnvelopeKmsError(
                        "PAYLOAD_TOO_LARGE",
                        {"size": len(plaintext), "limit": self.max_plaintext},
                    )
                if not self._has_service_identity(service_id):
                    raise EnvelopeKmsError("AUDIT_INDETERMINATE",
                                           {"service_id": service_id})

                tenant = self._require_tenant(tenant)
                self._authorize_service(service_id, tenant)
                record = self._get_key(tenant, key_id)
                if record.status == "revoked":
                    raise EnvelopeKmsError("KEY_REVOKED", {"key_id": key_id})

                material = record.versions[record.version]
                nonce = os.urandom(self._NONCE_BYTES)
                ciphertext = self._crypt(material, nonce, plaintext)
                tag = self._tag(
                    material,
                    record.key_id,
                    record.tenant,
                    record.version,
                    nonce,
                    ciphertext,
                )
                envelope = {
                    "key_id": record.key_id,
                    "tenant": record.tenant,
                    "version": record.version,
                    "nonce": nonce.hex(),
                    "ciphertext": ciphertext.hex(),
                    "tag": tag.hex(),
                }
                self._stats["wraps"] += 1
                self._record("wrap", tenant, audit_key_id, audit_service_id,
                             "ok", None)
                return envelope
            except EnvelopeKmsError as exc:
                self._deny("wrap", tenant, audit_key_id, audit_service_id,
                           exc.code)
                raise

    def unwrap(self, envelope: dict, *, tenant: str, service_id: str,
               now: str | None = None) -> bytes:
        with self._lock:
            audit_key_id = (
                self._audit_text(envelope.get("key_id"))
                if isinstance(envelope, dict)
                else None
            )
            audit_service_id = self._audit_text(service_id)
            try:
                if not self._has_service_identity(service_id):
                    raise EnvelopeKmsError("AUDIT_INDETERMINATE",
                                           {"service_id": service_id})

                tenant = self._require_tenant(tenant)
                self._authorize_service(service_id, tenant)
                parsed = self._parse_envelope(envelope)
                audit_key_id = self._audit_text(parsed["key_id"])

                if parsed["tenant"] != tenant:
                    raise EnvelopeKmsError("KEY_NOT_FOUND",
                                           {"key_id": parsed["key_id"]})

                record = self._get_key(tenant, parsed["key_id"])
                if record.tenant != parsed["tenant"]:
                    raise EnvelopeKmsError("KEY_NOT_FOUND",
                                           {"key_id": parsed["key_id"]})
                if record.status == "revoked":
                    raise EnvelopeKmsError("KEY_REVOKED",
                                           {"key_id": parsed["key_id"]})

                material = record.versions.get(parsed["version"])
                if material is None:
                    raise EnvelopeKmsError("INTEGRITY_FAILED",
                                           {"version": parsed["version"]})
                expected = self._tag(
                    material,
                    parsed["key_id"],
                    parsed["tenant"],
                    parsed["version"],
                    parsed["nonce"],
                    parsed["ciphertext"],
                )
                if not hmac.compare_digest(expected, parsed["tag"]):
                    raise EnvelopeKmsError("INTEGRITY_FAILED",
                                           {"key_id": parsed["key_id"]})

                plaintext = self._crypt(
                    material, parsed["nonce"], parsed["ciphertext"])
                self._stats["unwraps"] += 1
                self._record("unwrap", tenant, audit_key_id,
                             audit_service_id, "ok", None)
                return plaintext
            except EnvelopeKmsError as exc:
                self._deny("unwrap", tenant, audit_key_id, audit_service_id,
                           exc.code)
                raise

    def rotate(self, *, tenant: str, key_id: str,
               now: str | None = None) -> int:
        with self._lock:
            audit_key_id = self._audit_text(key_id)
            try:
                tenant = self._require_tenant(tenant)
                record = self._get_key(tenant, key_id)
                if record.status == "revoked":
                    raise EnvelopeKmsError("KEY_REVOKED", {"key_id": key_id})

                version = record.version + 1
                material = os.urandom(self._KEY_BYTES)
                record.versions[version] = material
                record.version = version
                self._stats["rotations"] += 1
                self._record("rotate", tenant, audit_key_id, None, "ok", None)
                return version
            except EnvelopeKmsError as exc:
                self._deny("rotate", tenant, audit_key_id, None, exc.code)
                raise

    def revoke_key(self, *, tenant: str, key_id: str,
                   now: str | None = None) -> None:
        with self._lock:
            audit_key_id = self._audit_text(key_id)
            try:
                tenant = self._require_tenant(tenant)
                record = self._get_key(tenant, key_id)
                if record.status == "revoked":
                    return

                record.status = "revoked"
                self._stats["revoked"] += 1
                self._record("revoke", tenant, audit_key_id, None, "ok", None)
            except EnvelopeKmsError as exc:
                self._deny("revoke", tenant, audit_key_id, None, exc.code)
                raise

    def verify_envelope(self, envelope: dict) -> bool:
        with self._lock:
            try:
                parsed = self._parse_envelope(envelope)
            except EnvelopeKmsError:
                return False
            return self._verify_parsed(parsed)

    def audit_entries(self) -> list[dict]:
        with self._lock:
            return [copy.deepcopy(entry) for entry in self._audit]

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def snapshot(self) -> dict:
        with self._lock:
            keys = []
            for tenant in sorted(self._keys):
                for key_id in sorted(self._keys[tenant]):
                    record = self._keys[tenant][key_id]
                    keys.append({
                        "tenant": record.tenant,
                        "key_id": record.key_id,
                        "version": record.version,
                        "status": record.status,
                        "created_at": record.created_at,
                        "versions": {
                            str(version): record.versions[version].hex()
                            for version in sorted(record.versions)
                        },
                    })

            services = {
                service_id: {
                    "tenant": self._services[service_id]["tenant"],
                    "can_unwrap": self._services[service_id]["can_unwrap"],
                }
                for service_id in sorted(self._services)
            }
            return {
                "schema": self._SCHEMA,
                "tenants": sorted(self._tenants),
                "services": services,
                "keys": keys,
                "audit": [copy.deepcopy(entry) for entry in self._audit],
                "stats": dict(self._stats),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                parsed = self._parse_snapshot(state)
            except Exception as exc:
                if isinstance(exc, EnvelopeKmsError):
                    raise
                raise EnvelopeKmsError("SNAPSHOT_INVALID", str(exc)) from None

            self._tenants = parsed["tenants"]
            self._services = parsed["services"]
            self._keys = parsed["keys"]
            self._audit = parsed["audit"]
            self._next_seq = parsed["next_seq"]
            self._stats = parsed["stats"]

    def _parse_snapshot(self, state: object) -> dict:
        if not isinstance(state, dict):
            raise EnvelopeKmsError("SNAPSHOT_INVALID", "state must be a dict")
        if set(state) != self._SNAPSHOT_FIELDS:
            raise EnvelopeKmsError("SNAPSHOT_INVALID",
                                   "snapshot keys do not match schema")
        if not self._is_int(state["schema"]) or state["schema"] != self._SCHEMA:
            raise EnvelopeKmsError("SNAPSHOT_INVALID", "unsupported schema")

        tenants_raw = state["tenants"]
        if not isinstance(tenants_raw, list):
            raise EnvelopeKmsError("SNAPSHOT_INVALID", "tenants must be a list")
        tenants: set[str] = set()
        for tenant in tenants_raw:
            if not isinstance(tenant, str) or not tenant or tenant in tenants:
                raise EnvelopeKmsError("SNAPSHOT_INVALID", "invalid tenant")
            tenants.add(tenant)

        services_raw = state["services"]
        if not isinstance(services_raw, dict):
            raise EnvelopeKmsError("SNAPSHOT_INVALID",
                                   "services must be a dict")
        services: dict[str, dict[str, object]] = {}
        for service_id, service in services_raw.items():
            if (not isinstance(service_id, str) or not service_id
                    or not isinstance(service, dict)
                    or set(service) != {"tenant", "can_unwrap"}):
                raise EnvelopeKmsError("SNAPSHOT_INVALID", "invalid service")
            tenant = service["tenant"]
            can_unwrap = service["can_unwrap"]
            if tenant not in tenants or not isinstance(can_unwrap, bool):
                raise EnvelopeKmsError("SNAPSHOT_INVALID", "invalid service")
            services[service_id] = {
                "tenant": tenant,
                "can_unwrap": can_unwrap,
            }

        keys_raw = state["keys"]
        if not isinstance(keys_raw, list):
            raise EnvelopeKmsError("SNAPSHOT_INVALID", "keys must be a list")
        keys: dict[str, dict[str, _KeyRecord]] = {}
        for item in keys_raw:
            if (not isinstance(item, dict)
                    or set(item) != {"tenant", "key_id", "version",
                                     "status", "created_at", "versions"}):
                raise EnvelopeKmsError("SNAPSHOT_INVALID", "invalid key record")
            tenant = item["tenant"]
            key_id = item["key_id"]
            version = item["version"]
            status = item["status"]
            created_at = item["created_at"]
            versions_raw = item["versions"]

            if (tenant not in tenants or not isinstance(key_id, str)
                    or not key_id or not self._is_int(version) or version < 1
                    or status not in {"active", "revoked"}
                    or not isinstance(created_at, str)
                    or not isinstance(versions_raw, dict)):
                raise EnvelopeKmsError("SNAPSHOT_INVALID", "invalid key record")
            if key_id in keys.get(tenant, {}):
                raise EnvelopeKmsError("SNAPSHOT_INVALID", "duplicate key")

            versions: dict[int, bytes] = {}
            for version_text, material_hex in versions_raw.items():
                if (not isinstance(version_text, str)
                        or not version_text.isdigit()
                        or str(int(version_text)) != version_text
                        or not isinstance(material_hex, str)
                        or len(material_hex) != self._KEY_BYTES * 2
                        or not self._is_hex(material_hex)):
                    raise EnvelopeKmsError("SNAPSHOT_INVALID",
                                           "invalid key material")
                parsed_version = int(version_text)
                if parsed_version < 1 or parsed_version > version:
                    raise EnvelopeKmsError("SNAPSHOT_INVALID",
                                           "invalid key version")
                versions[parsed_version] = bytes.fromhex(material_hex)
            if set(versions) != set(range(1, version + 1)):
                raise EnvelopeKmsError("SNAPSHOT_INVALID",
                                       "key versions must be contiguous")

            keys.setdefault(tenant, {})[key_id] = _KeyRecord(
                key_id=key_id,
                tenant=tenant,
                version=version,
                status=status,
                created_at=created_at,
                versions=versions,
            )

        audit_raw = state["audit"]
        if not isinstance(audit_raw, list):
            raise EnvelopeKmsError("SNAPSHOT_INVALID", "audit must be a list")
        if len(audit_raw) > self.max_audit_entries:
            raise EnvelopeKmsError("SNAPSHOT_INVALID",
                                   "audit exceeds configured limit")
        audit: list[dict] = []
        previous_seq = 0
        for entry in audit_raw:
            if not isinstance(entry, dict) or set(entry) != self._AUDIT_FIELDS:
                raise EnvelopeKmsError("SNAPSHOT_INVALID",
                                       "invalid audit entry")
            seq = entry["seq"]
            operation = entry["operation"]
            outcome = entry["outcome"]
            code = entry["code"]
            if (not self._is_int(seq) or seq <= previous_seq
                    or not isinstance(operation, str) or not operation
                    or outcome not in {"ok", "denied"}):
                raise EnvelopeKmsError("SNAPSHOT_INVALID",
                                       "invalid audit entry")
            for field in ("tenant", "key_id", "service_id"):
                value = entry[field]
                if value is not None and not isinstance(value, str):
                    raise EnvelopeKmsError("SNAPSHOT_INVALID",
                                           "invalid audit entry")
            if outcome == "ok" and code is not None:
                raise EnvelopeKmsError("SNAPSHOT_INVALID",
                                       "successful audit has code")
            if outcome == "denied" and (
                    not isinstance(code, str) or not code):
                raise EnvelopeKmsError("SNAPSHOT_INVALID",
                                       "denied audit lacks code")
            previous_seq = seq
            audit.append(copy.deepcopy(entry))

        stats_raw = state["stats"]
        if (not isinstance(stats_raw, dict)
                or set(stats_raw) != self._STATS_FIELDS):
            raise EnvelopeKmsError("SNAPSHOT_INVALID", "invalid stats")
        stats = {}
        for name in self._STATS_FIELDS:
            value = stats_raw[name]
            if not self._is_int(value) or value < 0:
                raise EnvelopeKmsError("SNAPSHOT_INVALID", "invalid stats")
            stats[name] = value

        return {
            "tenants": tenants,
            "services": services,
            "keys": keys,
            "audit": audit,
            "next_seq": previous_seq + 1,
            "stats": stats,
        }
