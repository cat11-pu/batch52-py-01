"""X.509 attribute certificate role broker.

Keeps the certificates a CA issued for subjects, binds each certificate to a
holder key, expands nested roles and joins revocation-list state so bastion
hosts and gateways can decide authorisation from a role set.
"""

from __future__ import annotations

import string
import threading
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone

STATE_VERSION = 1
DEFAULT_MAX_DEPTH = 8
DEFAULT_MAX_CERTIFICATES = 1000
SHA256_HEX_LENGTH = 64


class AttributeCertError(ValueError):
    """Refused attribute certificate operation."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class CertRecord:
    issuer: str
    serial: str
    subject: str
    holder_spki_sha256: str
    not_before: str
    not_after: str
    roles: tuple[str, ...]
    revoked: bool


@dataclass(frozen=True)
class HolderBinding:
    issuer: str
    serial: str
    holder_spki_sha256: str
    role_count: int


class AttributeCertRoleBroker:
    """Registry of attribute certificates plus derived role and permission views."""

    def __init__(self, *, max_depth: int = DEFAULT_MAX_DEPTH,
                 max_certificates: int = DEFAULT_MAX_CERTIFICATES,
                 require_crl: bool = False, clock=None) -> None:
        if not isinstance(max_depth, int) or isinstance(max_depth, bool) or max_depth < 0:
            raise AttributeCertError("ATTRIBUTE_CERT_INVALID")
        if (not isinstance(max_certificates, int)
                or isinstance(max_certificates, bool)
                or max_certificates < 0):
            raise AttributeCertError("ATTRIBUTE_CERT_INVALID")
        self.max_depth = max_depth
        self.max_certificates = max_certificates
        self.require_crl = bool(require_crl)
        self._clock = clock
        self._lock = threading.RLock()
        self._certificates: dict[tuple[str, str], CertRecord] = {}
        self._bindings: dict[tuple[str, str], HolderBinding] = {}
        self._role_implies: dict[str, tuple[str, ...]] = {}
        self._role_permissions: dict[str, tuple[str, ...]] = {}
        self._revoked: dict[tuple[str, str], str] = {}
        self._crl_version: int | None = None
        self._stats = {
            "registered": 0,
            "duplicates": 0,
            "revoked": 0,
            "imported": 0,
            "crl_applied": 0,
        }
        self._role_cache: dict[tuple[str, str, int | None], tuple[str, ...]] = {}

    @staticmethod
    def _text(value: object, *, field: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise AttributeCertError("ATTRIBUTE_CERT_INVALID", field)
        return value.strip()

    @staticmethod
    def _digest(value: object) -> str:
        if not isinstance(value, str):
            raise AttributeCertError("ATTRIBUTE_CERT_INVALID",
                                     "holder_spki_sha256")
        digest = value.strip().lower()
        if (len(digest) != SHA256_HEX_LENGTH
                or any(character not in string.hexdigits for character in digest)):
            raise AttributeCertError("ATTRIBUTE_CERT_INVALID",
                                     "holder_spki_sha256")
        return digest

    @staticmethod
    def _moment(value: object, *, field: str) -> datetime:
        if isinstance(value, datetime):
            moment = value
        elif isinstance(value, str) and value.strip():
            text = value.strip()
            if text.endswith(("Z", "z")):
                text = text[:-1] + "+00:00"
            try:
                moment = datetime.fromisoformat(text)
            except (TypeError, ValueError) as exc:
                raise AttributeCertError("ATTRIBUTE_CERT_INVALID", field) from exc
        else:
            raise AttributeCertError("ATTRIBUTE_CERT_INVALID", field)

        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc)

    @classmethod
    def _certificate_time(cls, value: object, *, field: str) -> str:
        cls._moment(value, field=field)
        if isinstance(value, datetime):
            return value.isoformat()
        return value.strip()

    def _resolve_now(self, now=None) -> datetime:
        if now is not None:
            return self._moment(now, field="now")
        if self._clock is None:
            value = datetime.now(timezone.utc)
        elif callable(self._clock):
            value = self._clock()
        else:
            value = self._clock
        return self._moment(value, field="now")

    def _validate_optional_now(self, now=None) -> None:
        if now is not None:
            self._moment(now, field="now")

    @classmethod
    def _roles(cls, roles: object, *, allow_empty: bool) -> tuple[str, ...]:
        if isinstance(roles, (str, bytes)) or not isinstance(roles, Iterable):
            raise AttributeCertError("ATTRIBUTE_CERT_INVALID", "roles")
        normalised: set[str] = set()
        for role in roles:
            normalised.add(cls._text(role, field="role"))
        if not normalised and not allow_empty:
            raise AttributeCertError("ATTRIBUTE_CERT_INVALID", "roles")
        return tuple(sorted(normalised))

    @classmethod
    def _permissions(cls, permissions: object) -> tuple[str, ...]:
        if isinstance(permissions, (str, bytes)) or not isinstance(permissions, Iterable):
            raise AttributeCertError("ATTRIBUTE_CERT_INVALID", "permissions")
        values: set[str] = set()
        for permission in permissions:
            values.add(cls._text(permission, field="permission"))
        return tuple(sorted(values))

    @staticmethod
    def _same_certificate(left: CertRecord, right: CertRecord) -> bool:
        return (
            left.issuer == right.issuer
            and left.serial == right.serial
            and left.subject == right.subject
            and left.holder_spki_sha256 == right.holder_spki_sha256
            and AttributeCertRoleBroker._moment(left.not_before, field="not_before")
            == AttributeCertRoleBroker._moment(right.not_before, field="not_before")
            and AttributeCertRoleBroker._moment(left.not_after, field="not_after")
            == AttributeCertRoleBroker._moment(right.not_after, field="not_after")
            and left.roles == right.roles
        )

    def _record_view(self, record: CertRecord) -> CertRecord:
        if record.revoked == ((record.issuer, record.serial) in self._revoked):
            return record
        return CertRecord(
            issuer=record.issuer,
            serial=record.serial,
            subject=record.subject,
            holder_spki_sha256=record.holder_spki_sha256,
            not_before=record.not_before,
            not_after=record.not_after,
            roles=record.roles,
            revoked=(record.issuer, record.serial) in self._revoked,
        )

    def _expand_roles_locked(self, roles: tuple[str, ...]) -> tuple[str, ...]:
        if not roles:
            return ()

        visited: set[str] = set()
        expanded: set[str] = set()
        pending = deque((role, 0) for role in roles)
        while pending:
            role, depth = pending.popleft()
            if role in visited:
                continue
            if depth > self.max_depth:
                raise AttributeCertError("ATTRIBUTE_CERT_DEPTH_EXCEEDED",
                                         self.max_depth)
            visited.add(role)
            expanded.add(role)
            for implied in self._role_implies.get(role, ()):
                if implied not in visited:
                    pending.append((implied, depth + 1))
        return tuple(sorted(expanded))

    @staticmethod
    def _valid_at(record: CertRecord, now: datetime) -> bool:
        not_before = AttributeCertRoleBroker._moment(
            record.not_before, field="not_before")
        not_after = AttributeCertRoleBroker._moment(
            record.not_after, field="not_after")
        return not_before <= now < not_after

    def _register_locked(self, *, issuer: str, serial: str, subject: str,
                         holder_spki_sha256: str, not_before: str,
                         not_after: str, roles: tuple[str, ...],
                         records: dict[tuple[str, str], CertRecord],
                         stats: dict[str, int]) -> tuple[CertRecord, bool]:
        key = (issuer, serial)
        record = CertRecord(
            issuer=issuer,
            serial=serial,
            subject=subject,
            holder_spki_sha256=holder_spki_sha256,
            not_before=not_before,
            not_after=not_after,
            roles=roles,
            revoked=False,
        )
        existing = records.get(key)
        if existing is not None:
            if not self._same_certificate(existing, record):
                raise AttributeCertError("ATTRIBUTE_CERT_DUPLICATE", key)
            stats["duplicates"] += 1
            return self._record_view(existing), False
        if len(records) >= self.max_certificates:
            raise AttributeCertError("ATTRIBUTE_CERT_CAPACITY_EXCEEDED",
                                     self.max_certificates)
        records[key] = record
        stats["registered"] += 1
        return record, True

    def register_certificate(self, *, issuer: str, serial: str, subject: str,
                             holder_spki_sha256: str, not_before: str,
                             not_after: str, roles, now=None) -> CertRecord:
        issuer = self._text(issuer, field="issuer")
        serial = self._text(serial, field="serial")
        subject = self._text(subject, field="subject")
        holder_spki_sha256 = self._digest(holder_spki_sha256)
        not_before = self._certificate_time(not_before, field="not_before")
        not_after = self._certificate_time(not_after, field="not_after")
        if self._moment(not_before, field="not_before") >= self._moment(
                not_after, field="not_after"):
            raise AttributeCertError("ATTRIBUTE_CERT_INVALID", "validity_window")
        normalised_roles = self._roles(roles, allow_empty=False)

        with self._lock:
            self._validate_optional_now(now)
            record, _ = self._register_locked(
                issuer=issuer,
                serial=serial,
                subject=subject,
                holder_spki_sha256=holder_spki_sha256,
                not_before=not_before,
                not_after=not_after,
                roles=normalised_roles,
                records=self._certificates,
                stats=self._stats,
            )
            return self._record_view(record)

    def bind_holder(self, *, issuer: str, serial: str,
                    holder_spki_sha256: str, now=None) -> HolderBinding:
        issuer = self._text(issuer, field="issuer")
        serial = self._text(serial, field="serial")
        holder_spki_sha256 = self._digest(holder_spki_sha256)
        with self._lock:
            self._validate_optional_now(now)
            key = (issuer, serial)
            record = self._certificates.get(key)
            if record is None:
                raise AttributeCertError("ATTRIBUTE_CERT_UNKNOWN", key)
            if record.holder_spki_sha256 != holder_spki_sha256:
                raise AttributeCertError("ATTRIBUTE_CERT_HOLDER_CONFLICT", key)
            binding = self._bindings.get(key)
            if binding is not None:
                if binding.holder_spki_sha256 != holder_spki_sha256:
                    raise AttributeCertError(
                        "ATTRIBUTE_CERT_HOLDER_CONFLICT", key)
                return binding
            binding = HolderBinding(
                issuer=issuer,
                serial=serial,
                holder_spki_sha256=holder_spki_sha256,
                role_count=len(record.roles),
            )
            self._bindings[key] = binding
            return binding

    def define_role(self, role: str, *, implies=(), permissions=()) -> None:
        role = self._text(role, field="role")
        implies = self._roles(implies, allow_empty=True)
        permissions = self._permissions(permissions)
        with self._lock:
            self._role_implies[role] = implies
            self._role_permissions[role] = permissions
            self._role_cache.clear()

    def expand_roles(self, roles, now=None) -> tuple[str, ...]:
        normalised_roles = self._roles(roles, allow_empty=True)
        with self._lock:
            if now is not None:
                self._resolve_now(now)
            return self._expand_roles_locked(normalised_roles)

    def roles_for_subject(self, subject: str, now=None) -> tuple[str, ...]:
        subject = self._text(subject, field="subject")
        with self._lock:
            now_value = self._resolve_now(now)
            if self.require_crl and self._crl_version is None:
                raise AttributeCertError(
                    "ATTRIBUTE_CERT_REVOCATION_UNAVAILABLE")

            merged: set[str] = set()
            for key in sorted(self._certificates):
                record = self._certificates[key]
                if record.subject != subject or key in self._revoked:
                    continue
                if not self._valid_at(record, now_value):
                    continue
                cache_key = (record.issuer, record.serial, self._crl_version)
                role_set = self._role_cache.get(cache_key)
                if role_set is None:
                    role_set = self._expand_roles_locked(record.roles)
                    self._role_cache[cache_key] = role_set
                merged.update(role_set)
            return tuple(sorted(merged))

    def permissions_for_subject(self, subject: str, now=None) -> tuple[str, ...]:
        subject = self._text(subject, field="subject")
        with self._lock:
            roles = self.roles_for_subject(subject, now=now)
            permissions: set[str] = set()
            for role in roles:
                permissions.update(self._role_permissions.get(role, ()))
            return tuple(sorted(permissions))

    def revoke_certificate(self, *, issuer: str, serial: str, reason: str,
                           now=None) -> int:
        issuer = self._text(issuer, field="issuer")
        serial = self._text(serial, field="serial")
        reason = self._text(reason, field="reason")
        with self._lock:
            self._validate_optional_now(now)
            key = (issuer, serial)
            if key not in self._certificates:
                raise AttributeCertError("ATTRIBUTE_CERT_UNKNOWN", key)
            if key in self._revoked:
                return 0
            self._revoked[key] = reason
            self._stats["revoked"] += 1
            for cache_key in tuple(self._role_cache):
                if cache_key[:2] == key:
                    del self._role_cache[cache_key]
            return 1

    def apply_crl(self, crl, now=None) -> int:
        if not isinstance(crl, Mapping):
            raise AttributeCertError("ATTRIBUTE_CERT_INVALID", "crl")
        version = crl.get("version")
        if not isinstance(version, int) or isinstance(version, bool) or version < 0:
            raise AttributeCertError("ATTRIBUTE_CERT_INVALID", "crl.version")

        with self._lock:
            self._validate_optional_now(now)
            if self._crl_version is not None and version <= self._crl_version:
                raise AttributeCertError("ATTRIBUTE_CERT_CRL_STALE", version)

            if "issued_at" in crl:
                self._moment(crl["issued_at"], field="crl.issued_at")
            entries = crl.get("revoked")
            if isinstance(entries, (str, bytes)) or not isinstance(entries, Iterable):
                raise AttributeCertError("ATTRIBUTE_CERT_INVALID", "crl.revoked")

            parsed_entries: list[tuple[str, str, str]] = []
            for entry in entries:
                if not isinstance(entry, Mapping):
                    raise AttributeCertError(
                        "ATTRIBUTE_CERT_INVALID", "crl.revoked.entry")
                entry_issuer = self._text(entry.get("issuer"), field="issuer")
                entry_serial = self._text(entry.get("serial"), field="serial")
                reason = entry.get("reason", "crl")
                reason = self._text(reason, field="reason")
                parsed_entries.append((entry_issuer, entry_serial, reason))

            new_revocations = 0
            for entry_issuer, entry_serial, reason in parsed_entries:
                key = (entry_issuer, entry_serial)
                if key not in self._revoked:
                    self._revoked[key] = reason
                    new_revocations += 1

            self._crl_version = version
            self._stats["revoked"] = len(self._revoked)
            self._stats["crl_applied"] += 1
            self._role_cache.clear()
            return new_revocations

    def is_revoked(self, issuer: str, serial: str, now=None) -> bool:
        issuer = self._text(issuer, field="issuer")
        serial = self._text(serial, field="serial")
        with self._lock:
            self._validate_optional_now(now)
            return (issuer, serial) in self._revoked

    def import_certificates(self, rows, now=None) -> int:
        if isinstance(rows, (str, bytes)) or not isinstance(rows, Iterable):
            raise AttributeCertError("ATTRIBUTE_CERT_INVALID", "rows")

        with self._lock:
            self._validate_optional_now(now)
            staged_records = dict(self._certificates)
            staged_stats = dict(self._stats)
            imported = 0
            try:
                for row in rows:
                    if not isinstance(row, Mapping):
                        raise AttributeCertError(
                            "ATTRIBUTE_CERT_INVALID", "row")
                    issuer = self._text(row.get("issuer"), field="issuer")
                    serial = self._text(row.get("serial"), field="serial")
                    subject = self._text(row.get("subject"), field="subject")
                    holder_spki_sha256 = self._digest(
                        row.get("holder_spki_sha256"))
                    not_before = self._certificate_time(
                        row.get("not_before"), field="not_before")
                    not_after = self._certificate_time(
                        row.get("not_after"), field="not_after")
                    if self._moment(not_before, field="not_before") >= self._moment(
                            not_after, field="not_after"):
                        raise AttributeCertError(
                            "ATTRIBUTE_CERT_INVALID", "validity_window")
                    roles = self._roles(row.get("roles"), allow_empty=False)
                    _, created = self._register_locked(
                        issuer=issuer,
                        serial=serial,
                        subject=subject,
                        holder_spki_sha256=holder_spki_sha256,
                        not_before=not_before,
                        not_after=not_after,
                        roles=roles,
                        records=staged_records,
                        stats=staged_stats,
                    )
                    if created:
                        imported += 1
            except Exception:
                raise

            staged_stats["imported"] += imported
            self._certificates = staged_records
            self._stats = staged_stats
            return imported

    def records_for_subject(self, subject: str) -> list[CertRecord]:
        subject = self._text(subject, field="subject")
        with self._lock:
            records = [
                self._record_view(record)
                for key, record in sorted(self._certificates.items())
                if record.subject == subject
            ]
            return records

    def snapshot(self) -> dict:
        with self._lock:
            certificates = []
            for key in sorted(self._certificates):
                record = self._record_view(self._certificates[key])
                certificates.append({
                    "issuer": record.issuer,
                    "serial": record.serial,
                    "subject": record.subject,
                    "holder_spki_sha256": record.holder_spki_sha256,
                    "not_before": record.not_before,
                    "not_after": record.not_after,
                    "roles": list(record.roles),
                    "revoked": record.revoked,
                })

            bindings = []
            for key in sorted(self._bindings):
                binding = self._bindings[key]
                bindings.append({
                    "issuer": binding.issuer,
                    "serial": binding.serial,
                    "holder_spki_sha256": binding.holder_spki_sha256,
                    "role_count": binding.role_count,
                })

            role_names = sorted(set(self._role_implies) | set(self._role_permissions))
            roles = {
                role: {
                    "implies": list(self._role_implies.get(role, ())),
                    "permissions": list(self._role_permissions.get(role, ())),
                }
                for role in role_names
            }
            stats = dict(self._stats)
            pending_revocations = [
                {"issuer": issuer, "serial": serial, "reason": reason}
                for (issuer, serial), reason in sorted(self._revoked.items())
                if (issuer, serial) not in self._certificates
            ]
            if pending_revocations:
                stats["_revocations"] = pending_revocations
            return {
                "version": STATE_VERSION,
                "certificates": certificates,
                "bindings": bindings,
                "roles": roles,
                "crl_version": self._crl_version,
                "stats": stats,
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            self._restore_locked(state)

    def _restore_locked(self, state: dict) -> None:
        try:
            if not isinstance(state, Mapping):
                raise ValueError("state")
            expected_keys = {
                "version", "certificates", "bindings", "roles",
                "crl_version", "stats",
            }
            if set(state) != expected_keys:
                raise ValueError("keys")
            version = state["version"]
            if (not isinstance(version, int) or isinstance(version, bool)
                    or version != STATE_VERSION):
                raise ValueError("version")

            raw_certificates = state["certificates"]
            raw_bindings = state["bindings"]
            raw_roles = state["roles"]
            raw_stats = state["stats"]
            crl_version = state["crl_version"]
            if (not isinstance(raw_certificates, list)
                    or not isinstance(raw_bindings, list)
                    or not isinstance(raw_roles, Mapping)
                    or not isinstance(raw_stats, Mapping)):
                raise ValueError("shape")
            if crl_version is not None and (
                    not isinstance(crl_version, int)
                    or isinstance(crl_version, bool)
                    or crl_version < 0):
                raise ValueError("crl_version")

            certificates: dict[tuple[str, str], CertRecord] = {}
            revoked: dict[tuple[str, str], str] = {}
            for item in raw_certificates:
                if not isinstance(item, Mapping):
                    raise ValueError("certificate")
                issuer = self._text(item.get("issuer"), field="issuer")
                serial = self._text(item.get("serial"), field="serial")
                subject = self._text(item.get("subject"), field="subject")
                holder = self._digest(item.get("holder_spki_sha256"))
                not_before = self._certificate_time(
                    item.get("not_before"), field="not_before")
                not_after = self._certificate_time(
                    item.get("not_after"), field="not_after")
                if self._moment(not_before, field="not_before") >= self._moment(
                        not_after, field="not_after"):
                    raise ValueError("validity_window")
                roles = self._roles(item.get("roles"), allow_empty=False)
                is_revoked = item.get("revoked")
                if not isinstance(is_revoked, bool):
                    raise ValueError("revoked")
                key = (issuer, serial)
                if key in certificates:
                    raise ValueError("duplicate_certificate")
                record = CertRecord(
                    issuer=issuer,
                    serial=serial,
                    subject=subject,
                    holder_spki_sha256=holder,
                    not_before=not_before,
                    not_after=not_after,
                    roles=roles,
                    revoked=is_revoked,
                )
                certificates[key] = record
                if is_revoked:
                    revoked[key] = "snapshot"
            if len(certificates) > self.max_certificates:
                raise AttributeCertError(
                    "ATTRIBUTE_CERT_CAPACITY_EXCEEDED", self.max_certificates)

            bindings: dict[tuple[str, str], HolderBinding] = {}
            for item in raw_bindings:
                if not isinstance(item, Mapping):
                    raise ValueError("binding")
                issuer = self._text(item.get("issuer"), field="issuer")
                serial = self._text(item.get("serial"), field="serial")
                holder = self._digest(item.get("holder_spki_sha256"))
                role_count = item.get("role_count")
                if (not isinstance(role_count, int)
                        or isinstance(role_count, bool)
                        or role_count < 0):
                    raise ValueError("role_count")
                key = (issuer, serial)
                record = certificates.get(key)
                if record is None or record.holder_spki_sha256 != holder:
                    raise ValueError("binding_certificate")
                if key in bindings:
                    raise ValueError("duplicate_binding")
                bindings[key] = HolderBinding(
                    issuer=issuer,
                    serial=serial,
                    holder_spki_sha256=holder,
                    role_count=role_count,
                )
                if role_count != len(record.roles):
                    raise ValueError("role_count")

            implies: dict[str, tuple[str, ...]] = {}
            permissions: dict[str, tuple[str, ...]] = {}
            if "implies" in raw_roles and "permissions" in raw_roles:
                imply_map = raw_roles["implies"]
                permission_map = raw_roles["permissions"]
                if not isinstance(imply_map, Mapping) or not isinstance(
                        permission_map, Mapping):
                    raise ValueError("roles")
                role_names = set(imply_map) | set(permission_map)
                for role in role_names:
                    role = self._text(role, field="role")
                    implies[role] = self._roles(
                        imply_map.get(role, ()), allow_empty=True)
                    permissions[role] = self._permissions(
                        permission_map.get(role, ()))
            else:
                for raw_role, spec in raw_roles.items():
                    role = self._text(raw_role, field="role")
                    if isinstance(spec, Mapping):
                        raw_implies = spec.get("implies", ())
                        raw_permissions = spec.get("permissions", ())
                    else:
                        raw_implies = spec
                        raw_permissions = ()
                    implies[role] = self._roles(
                        raw_implies, allow_empty=True)
                    permissions[role] = self._permissions(raw_permissions)

            stats: dict[str, int] = {}
            for key in ("registered", "duplicates", "revoked",
                        "imported", "crl_applied"):
                value = raw_stats.get(key)
                if (not isinstance(value, int) or isinstance(value, bool)
                        or value < 0):
                    raise ValueError("stats")
                stats[key] = value
            pending_revocations = raw_stats.get("_revocations", ())
            if (isinstance(pending_revocations, (str, bytes))
                    or not isinstance(pending_revocations, Iterable)):
                raise ValueError("revocations")
            for item in pending_revocations:
                if not isinstance(item, Mapping):
                    raise ValueError("revocation")
                issuer = self._text(item.get("issuer"), field="issuer")
                serial = self._text(item.get("serial"), field="serial")
                reason = self._text(item.get("reason"), field="reason")
                revoked.setdefault((issuer, serial), reason)
            if stats["registered"] != len(certificates):
                raise ValueError("registered")
            if stats["revoked"] < len(revoked):
                raise ValueError("revoked")
        except AttributeCertError as exc:
            if exc.code == "ATTRIBUTE_CERT_CAPACITY_EXCEEDED":
                raise
            raise AttributeCertError(
                "ATTRIBUTE_CERT_SNAPSHOT_INVALID") from exc
        except (AttributeError, TypeError, ValueError) as exc:
            raise AttributeCertError(
                "ATTRIBUTE_CERT_SNAPSHOT_INVALID") from exc

        self._certificates = certificates
        self._bindings = bindings
        self._role_implies = implies
        self._role_permissions = permissions
        self._revoked = revoked
        self._crl_version = crl_version
        self._stats = stats
        self._role_cache = {}

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
