"""认证器清单完整性：账号上限、最后可用因子保护与恢复码整包再生。"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
from dataclasses import dataclass

AUTHENTICATOR_KINDS = ("totp", "security_key", "push")
MAX_LABEL_LENGTH = 64
STEP_UP_TTL = 300
AUDIT_CAP = 200

_SNAPSHOT_VERSION = 1
_AUDIT_ACTIONS = frozenset(
    {"register", "confirm", "rename", "remove", "recovery_issue", "recovery_redeem"}
)
_STAT_KEYS = (
    "registered",
    "confirmed",
    "renamed",
    "removed",
    "recovery_issued",
    "codes_redeemed",
    "rejected",
    "step_ups",
)
_RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")


class InventoryError(ValueError):
    """认证器操作被拒绝时抛出，调用方按 code 分支处理。"""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Authenticator:
    account_id: str
    authenticator_id: str
    kind: str
    label: str
    credential_id: str | None
    confirmed: bool
    created_at: int


@dataclass(frozen=True)
class AuditEntry:
    at: int
    action: str
    account_id: str
    authenticator_id: str | None
    detail: str


def _invalid(detail: object = None) -> InventoryError:
    return InventoryError("AUTH_INVALID_INPUT", detail)


def _snapshot_invalid(detail: object = None) -> InventoryError:
    return InventoryError("AUTH_SNAPSHOT_INVALID", detail)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _normalize_account_id(account_id: object) -> str:
    if not isinstance(account_id, str):
        raise _invalid("account_id must be a string")
    normalized = account_id.strip()
    if not normalized:
        raise _invalid("account_id must not be empty")
    return normalized


def _normalize_label(label: object) -> str:
    if not isinstance(label, str):
        raise _invalid("label must be a string")
    normalized = label.strip()
    if not normalized:
        raise _invalid("label must not be empty")
    if len(normalized) > MAX_LABEL_LENGTH:
        raise _invalid("label is too long")
    return normalized


def _validate_kind(kind: object) -> str:
    if not isinstance(kind, str) or kind not in AUTHENTICATOR_KINDS:
        raise _invalid("unsupported authenticator kind")
    return kind


def _validate_now(now: object) -> int:
    if not _is_int(now):
        raise _invalid("now must be an integer epoch timestamp")
    return now


def _validate_credential_id(credential_id: object) -> str | None:
    if credential_id is not None and not isinstance(credential_id, str):
        raise _invalid("credential_id must be a string or None")
    return credential_id


def _code_digest(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


class AuthenticatorInventoryGuard:
    """维护每个账号的认证器清单、二次认证凭据与恢复码整包。"""

    def __init__(
        self,
        *,
        max_authenticators: int = 5,
        max_security_keys: int = 3,
        recovery_code_count: int = 10,
        recovery_code_length: int = 10,
        audit_cap: int = 200,
    ) -> None:
        limits = (
            ("max_authenticators", max_authenticators, 1),
            ("max_security_keys", max_security_keys, 0),
            ("recovery_code_count", recovery_code_count, 0),
            ("recovery_code_length", recovery_code_length, 1),
            ("audit_cap", audit_cap, 0),
        )
        for name, value, minimum in limits:
            if not _is_int(value) or value < minimum:
                raise _invalid(f"{name} is invalid")
        if recovery_code_count > len(_RECOVERY_ALPHABET) ** recovery_code_length:
            raise _invalid("recovery code space is too small")

        self.max_authenticators = max_authenticators
        self.max_security_keys = max_security_keys
        self.recovery_code_count = recovery_code_count
        self.recovery_code_length = recovery_code_length
        self.audit_cap = audit_cap
        self._lock = threading.RLock()

        self._authenticators: dict[str, list[Authenticator]] = {}
        self._recovery_codes: dict[str, list[str]] = {}
        self._step_ups: dict[str, tuple[str, int]] = {}
        self._audit: dict[str, list[AuditEntry]] = {}
        self._stats = {key: 0 for key in _STAT_KEYS}
        self._next_authenticator = 1

    def _reject(self, error: InventoryError) -> None:
        self._stats["rejected"] += 1
        raise error

    def _new_authenticator_id(self) -> str:
        while True:
            authenticator_id = f"auth-{self._next_authenticator:08d}"
            self._next_authenticator += 1
            if not any(
                record.authenticator_id == authenticator_id
                for records in self._authenticators.values()
                for record in records
            ):
                return authenticator_id

    def _find_authenticator(
        self, account_id: str, authenticator_id: object
    ) -> tuple[int, Authenticator]:
        if not isinstance(authenticator_id, str):
            raise InventoryError("AUTH_NOT_FOUND", "authenticator not found")
        for index, record in enumerate(self._authenticators.get(account_id, ())):
            if record.authenticator_id == authenticator_id:
                return index, record
        raise InventoryError("AUTH_NOT_FOUND", "authenticator not found")

    def _account_exists(self, account_id: str) -> bool:
        return (
            bool(self._authenticators.get(account_id))
            or bool(self._recovery_codes.get(account_id))
            or bool(self._audit.get(account_id))
        )

    def _consume_step_up(self, account_id: str, proof: object, now: int) -> None:
        if not isinstance(proof, str) or not proof:
            raise InventoryError("AUTH_REAUTH_REQUIRED", "step-up proof required")
        issued = self._step_ups.get(proof)
        if issued is None or issued[0] != account_id:
            raise InventoryError("AUTH_REAUTH_REQUIRED", "step-up proof is invalid")

        issued_at = issued[1]
        if now < issued_at or now - issued_at > STEP_UP_TTL:
            self._step_ups.pop(proof, None)
            raise InventoryError("AUTH_REAUTH_REQUIRED", "step-up proof has expired")
        self._step_ups.pop(proof, None)

    def _append_audit(
        self,
        account_id: str,
        at: int,
        action: str,
        authenticator_id: str | None,
        detail: str,
    ) -> None:
        entries = self._audit.setdefault(account_id, [])
        entries.append(
            AuditEntry(
                at=at,
                action=action,
                account_id=account_id,
                authenticator_id=authenticator_id,
                detail=detail,
            )
        )
        if self.audit_cap == 0:
            entries.clear()
        elif len(entries) > self.audit_cap:
            del entries[: len(entries) - self.audit_cap]

    def register_authenticator(
        self,
        account_id: str,
        *,
        kind: str,
        label: str,
        credential_id: str | None = None,
        confirmed: bool = False,
        now: int,
    ) -> Authenticator:
        with self._lock:
            try:
                account_id = _normalize_account_id(account_id)
                kind = _validate_kind(kind)
                label = _normalize_label(label)
                credential_id = _validate_credential_id(credential_id)
                now = _validate_now(now)
                if not isinstance(confirmed, bool):
                    raise _invalid("confirmed must be a boolean")

                records = self._authenticators.get(account_id, [])
                folded_label = label.casefold()
                if any(record.label.casefold() == folded_label for record in records):
                    raise InventoryError(
                        "AUTH_DUPLICATE_LABEL", "label already exists in account"
                    )

                if kind == "security_key":
                    security_key_count = sum(
                        record.kind == "security_key" for record in records
                    )
                    if security_key_count >= self.max_security_keys:
                        raise InventoryError(
                            "AUTH_SECURITY_KEY_LIMIT",
                            "security key limit reached",
                        )
                if len(records) >= self.max_authenticators:
                    raise InventoryError(
                        "AUTH_LIMIT_REACHED", "authenticator limit reached"
                    )

                record = Authenticator(
                    account_id=account_id,
                    authenticator_id=self._new_authenticator_id(),
                    kind=kind,
                    label=label,
                    credential_id=credential_id,
                    confirmed=confirmed,
                    created_at=now,
                )
                if account_id not in self._authenticators:
                    self._authenticators[account_id] = []
                self._authenticators[account_id].append(record)
                self._stats["registered"] += 1
                self._append_audit(
                    account_id,
                    now,
                    "register",
                    record.authenticator_id,
                    f"kind={record.kind}; label={record.label}",
                )
                return record
            except InventoryError as exc:
                self._reject(exc)

    def confirm_authenticator(
        self, account_id: str, authenticator_id: str, *, now: int
    ) -> Authenticator:
        with self._lock:
            try:
                account_id = _normalize_account_id(account_id)
                now = _validate_now(now)
                index, record = self._find_authenticator(account_id, authenticator_id)
                confirmed = Authenticator(
                    account_id=record.account_id,
                    authenticator_id=record.authenticator_id,
                    kind=record.kind,
                    label=record.label,
                    credential_id=record.credential_id,
                    confirmed=True,
                    created_at=record.created_at,
                )
                self._authenticators[account_id][index] = confirmed
                self._stats["confirmed"] += 1
                self._append_audit(
                    account_id,
                    now,
                    "confirm",
                    record.authenticator_id,
                    f"label={record.label}",
                )
                return confirmed
            except InventoryError as exc:
                self._reject(exc)

    def rename_authenticator(
        self, account_id: str, authenticator_id: str, label: str, *, now: int
    ) -> Authenticator:
        with self._lock:
            try:
                account_id = _normalize_account_id(account_id)
                now = _validate_now(now)
                index, record = self._find_authenticator(account_id, authenticator_id)
                new_label = _normalize_label(label)
                folded_label = new_label.casefold()
                if any(
                    other_index != index and other.label.casefold() == folded_label
                    for other_index, other in enumerate(
                        self._authenticators[account_id]
                    )
                ):
                    raise InventoryError(
                        "AUTH_DUPLICATE_LABEL", "label already exists in account"
                    )

                renamed = Authenticator(
                    account_id=record.account_id,
                    authenticator_id=record.authenticator_id,
                    kind=record.kind,
                    label=new_label,
                    credential_id=record.credential_id,
                    confirmed=record.confirmed,
                    created_at=record.created_at,
                )
                self._authenticators[account_id][index] = renamed
                self._stats["renamed"] += 1
                self._append_audit(
                    account_id,
                    now,
                    "rename",
                    record.authenticator_id,
                    f"old_label={record.label}; new_label={new_label}",
                )
                return renamed
            except InventoryError as exc:
                self._reject(exc)

    def remove_authenticator(
        self, account_id: str, authenticator_id: str, *, proof: str, now: int
    ) -> int:
        with self._lock:
            try:
                account_id = _normalize_account_id(account_id)
                now = _validate_now(now)
                index, record = self._find_authenticator(account_id, authenticator_id)
                self._consume_step_up(account_id, proof, now)

                records = self._authenticators[account_id]
                remaining = sum(
                    other.confirmed
                    for other_index, other in enumerate(records)
                    if other_index != index
                )
                if remaining < 1:
                    raise InventoryError(
                        "AUTH_LAST_FACTOR",
                        "at least one confirmed authenticator must remain",
                    )

                del records[index]
                self._stats["removed"] += 1
                self._append_audit(
                    account_id,
                    now,
                    "remove",
                    record.authenticator_id,
                    f"kind={record.kind}; label={record.label}",
                )
                return remaining
            except InventoryError as exc:
                self._reject(exc)

    def list_authenticators(self, account_id: str) -> tuple:
        with self._lock:
            try:
                account_id = _normalize_account_id(account_id)
            except InventoryError as exc:
                self._reject(exc)
            return tuple(self._authenticators.get(account_id, ()))

    def usable_factor_count(self, account_id: str) -> int:
        with self._lock:
            try:
                account_id = _normalize_account_id(account_id)
            except InventoryError as exc:
                self._reject(exc)
            return sum(
                record.confirmed
                for record in self._authenticators.get(account_id, ())
            )

    def begin_step_up(self, account_id: str, *, now: int) -> str:
        with self._lock:
            try:
                account_id = _normalize_account_id(account_id)
                now = _validate_now(now)
                for proof, (_, issued_at) in list(self._step_ups.items()):
                    if now < issued_at or now - issued_at > STEP_UP_TTL:
                        del self._step_ups[proof]

                proof = secrets.token_urlsafe(32)
                while proof in self._step_ups:
                    proof = secrets.token_urlsafe(32)
                self._step_ups[proof] = (account_id, now)
                self._stats["step_ups"] += 1
                return proof
            except InventoryError as exc:
                self._reject(exc)

    def _generate_recovery_codes(self) -> tuple[str, ...]:
        codes: list[str] = []
        seen: set[str] = set()
        while len(codes) < self.recovery_code_count:
            code = "".join(
                secrets.choice(_RECOVERY_ALPHABET)
                for _ in range(self.recovery_code_length)
            )
            if code not in seen:
                seen.add(code)
                codes.append(code)
        return tuple(codes)

    def issue_recovery_codes(
        self, account_id: str, *, proof: str, now: int
    ) -> tuple:
        with self._lock:
            try:
                account_id = _normalize_account_id(account_id)
                now = _validate_now(now)
                if not self._account_exists(account_id):
                    raise InventoryError("AUTH_NOT_FOUND", "account not found")
                self._consume_step_up(account_id, proof, now)

                codes = self._generate_recovery_codes()
                self._recovery_codes[account_id] = [
                    _code_digest(code) for code in codes
                ]
                self._stats["recovery_issued"] += 1
                self._append_audit(
                    account_id,
                    now,
                    "recovery_issue",
                    None,
                    f"issued={len(codes)}",
                )
                return codes
            except InventoryError as exc:
                self._reject(exc)

    def redeem_recovery_code(
        self, account_id: str, code: str, *, now: int
    ) -> bool:
        with self._lock:
            if (
                not isinstance(account_id, str)
                or not account_id.strip()
                or not isinstance(code, str)
                or not code
            ):
                return False
            try:
                account_id = _normalize_account_id(account_id)
                now = _validate_now(now)
            except InventoryError as exc:
                self._reject(exc)

            digests = self._recovery_codes.get(account_id)
            if not digests:
                return False

            digest = _code_digest(code)
            matched_index = None
            for index, stored_digest in enumerate(digests):
                if hmac.compare_digest(stored_digest, digest):
                    matched_index = index
                    break
            if matched_index is None:
                return False

            del digests[matched_index]
            self._stats["codes_redeemed"] += 1
            self._append_audit(
                account_id,
                now,
                "recovery_redeem",
                None,
                "recovery code redeemed",
            )
            return True

    def recovery_codes_remaining(self, account_id: str) -> int:
        with self._lock:
            try:
                account_id = _normalize_account_id(account_id)
            except InventoryError as exc:
                self._reject(exc)
            return len(self._recovery_codes.get(account_id, ()))

    def audit_log(self, account_id: str, *, limit: int | None = None) -> tuple:
        with self._lock:
            try:
                account_id = _normalize_account_id(account_id)
                if limit is not None and not _is_int(limit):
                    raise _invalid("limit must be an integer or None")
            except InventoryError as exc:
                self._reject(exc)
            entries = tuple(self._audit.get(account_id, ()))
            if limit is None:
                return entries
            if limit <= 0:
                return ()
            return entries[-limit:]

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": _SNAPSHOT_VERSION,
                "authenticators": {
                    account_id: [
                        {
                            "account_id": record.account_id,
                            "authenticator_id": record.authenticator_id,
                            "kind": record.kind,
                            "label": record.label,
                            "credential_id": record.credential_id,
                            "confirmed": record.confirmed,
                            "created_at": record.created_at,
                        }
                        for record in records
                    ]
                    for account_id, records in self._authenticators.items()
                },
                "recovery_codes": {
                    account_id: list(digests)
                    for account_id, digests in self._recovery_codes.items()
                },
                "step_ups": {
                    proof: {
                        "account_id": account_id,
                        "issued_at": issued_at,
                    }
                    for proof, (account_id, issued_at) in self._step_ups.items()
                },
                "audit": {
                    account_id: [
                        {
                            "at": entry.at,
                            "action": entry.action,
                            "account_id": entry.account_id,
                            "authenticator_id": entry.authenticator_id,
                            "detail": entry.detail,
                        }
                        for entry in entries
                    ]
                    for account_id, entries in self._audit.items()
                },
                "stats": dict(self._stats),
                "next_authenticator": self._next_authenticator,
            }

    @staticmethod
    def _snapshot_account(account_id: object) -> str:
        if not isinstance(account_id, str) or not account_id.strip():
            raise _snapshot_invalid("invalid account id")
        if account_id != account_id.strip():
            raise _snapshot_invalid("account id is not normalized")
        return account_id

    def _parse_snapshot(
        self, state: object
    ) -> tuple[
        dict[str, list[Authenticator]],
        dict[str, list[str]],
        dict[str, tuple[str, int]],
        dict[str, list[AuditEntry]],
        dict[str, int],
        int,
    ]:
        if not isinstance(state, dict) or state.get("version") != _SNAPSHOT_VERSION:
            raise _snapshot_invalid("unsupported snapshot")

        required = {
            "authenticators",
            "recovery_codes",
            "step_ups",
            "audit",
            "stats",
            "next_authenticator",
        }
        if not required.issubset(state):
            raise _snapshot_invalid("snapshot is incomplete")

        authenticators_blob = state["authenticators"]
        recovery_blob = state["recovery_codes"]
        step_ups_blob = state["step_ups"]
        audit_blob = state["audit"]
        stats_blob = state["stats"]
        next_authenticator = state["next_authenticator"]

        if (
            not isinstance(authenticators_blob, dict)
            or not isinstance(recovery_blob, dict)
            or not isinstance(step_ups_blob, dict)
            or not isinstance(audit_blob, dict)
            or not isinstance(stats_blob, dict)
            or not _is_int(next_authenticator)
            or next_authenticator < 1
        ):
            raise _snapshot_invalid("invalid snapshot containers")

        authenticators: dict[str, list[Authenticator]] = {}
        all_ids: set[str] = set()
        max_id_suffix = 0
        for raw_account, raw_records in authenticators_blob.items():
            account_id = self._snapshot_account(raw_account)
            if account_id in authenticators or not isinstance(raw_records, list):
                raise _snapshot_invalid("invalid authenticator account")
            records: list[Authenticator] = []
            labels: set[str] = set()
            security_keys = 0
            for raw_record in raw_records:
                if not isinstance(raw_record, dict):
                    raise _snapshot_invalid("invalid authenticator record")
                record_keys = {
                    "account_id",
                    "authenticator_id",
                    "kind",
                    "label",
                    "credential_id",
                    "confirmed",
                    "created_at",
                }
                if not record_keys.issubset(raw_record):
                    raise _snapshot_invalid("incomplete authenticator record")

                if raw_record["account_id"] != account_id:
                    raise _snapshot_invalid("authenticator account mismatch")
                authenticator_id = raw_record["authenticator_id"]
                if (
                    not isinstance(authenticator_id, str)
                    or not authenticator_id.startswith("auth-")
                    or authenticator_id in all_ids
                ):
                    raise _snapshot_invalid("invalid authenticator id")
                kind = raw_record["kind"]
                if not isinstance(kind, str) or kind not in AUTHENTICATOR_KINDS:
                    raise _snapshot_invalid("invalid authenticator kind")
                label = raw_record["label"]
                if not isinstance(label, str):
                    raise _snapshot_invalid("invalid authenticator label")
                try:
                    normalized_label = _normalize_label(label)
                except InventoryError as exc:
                    raise _snapshot_invalid(exc.detail) from exc
                if normalized_label != label or label.casefold() in labels:
                    raise _snapshot_invalid("duplicate or unnormalized label")
                credential_id = raw_record["credential_id"]
                if credential_id is not None and not isinstance(credential_id, str):
                    raise _snapshot_invalid("invalid credential id")
                confirmed = raw_record["confirmed"]
                created_at = raw_record["created_at"]
                if not isinstance(confirmed, bool) or not _is_int(created_at):
                    raise _snapshot_invalid("invalid authenticator metadata")

                all_ids.add(authenticator_id)
                labels.add(label.casefold())
                if kind == "security_key":
                    security_keys += 1
                if authenticator_id.startswith("auth-"):
                    suffix = authenticator_id[5:]
                    if suffix.isdigit():
                        max_id_suffix = max(max_id_suffix, int(suffix))
                records.append(
                    Authenticator(
                        account_id=account_id,
                        authenticator_id=authenticator_id,
                        kind=kind,
                        label=label,
                        credential_id=credential_id,
                        confirmed=confirmed,
                        created_at=created_at,
                    )
                )

            if (
                len(records) > self.max_authenticators
                or security_keys > self.max_security_keys
            ):
                raise _snapshot_invalid("authenticator limits exceeded")
            authenticators[account_id] = records

        if next_authenticator <= max_id_suffix:
            raise _snapshot_invalid("authenticator id sequence is inconsistent")

        recovery_codes: dict[str, list[str]] = {}
        for raw_account, raw_digests in recovery_blob.items():
            account_id = self._snapshot_account(raw_account)
            if account_id in recovery_codes or not isinstance(raw_digests, list):
                raise _snapshot_invalid("invalid recovery code account")
            digests: list[str] = []
            seen_digests: set[str] = set()
            for digest in raw_digests:
                if (
                    not isinstance(digest, str)
                    or _DIGEST_RE.fullmatch(digest) is None
                    or digest in seen_digests
                ):
                    raise _snapshot_invalid("invalid recovery code digest")
                seen_digests.add(digest)
                digests.append(digest)
            recovery_codes[account_id] = digests

        step_ups: dict[str, tuple[str, int]] = {}
        for raw_proof, raw_step_up in step_ups_blob.items():
            if not isinstance(raw_proof, str) or not raw_proof:
                raise _snapshot_invalid("invalid step-up proof")
            if not isinstance(raw_step_up, dict):
                raise _snapshot_invalid("invalid step-up record")
            if "account_id" not in raw_step_up or "issued_at" not in raw_step_up:
                raise _snapshot_invalid("incomplete step-up record")
            account_id = self._snapshot_account(raw_step_up["account_id"])
            issued_at = raw_step_up["issued_at"]
            if not _is_int(issued_at):
                raise _snapshot_invalid("invalid step-up timestamp")
            step_ups[raw_proof] = (account_id, issued_at)

        audit: dict[str, list[AuditEntry]] = {}
        for raw_account, raw_entries in audit_blob.items():
            account_id = self._snapshot_account(raw_account)
            if account_id in audit or not isinstance(raw_entries, list):
                raise _snapshot_invalid("invalid audit account")
            entries: list[AuditEntry] = []
            for raw_entry in raw_entries:
                if not isinstance(raw_entry, dict):
                    raise _snapshot_invalid("invalid audit entry")
                entry_keys = {
                    "at",
                    "action",
                    "account_id",
                    "authenticator_id",
                    "detail",
                }
                if not entry_keys.issubset(raw_entry):
                    raise _snapshot_invalid("incomplete audit entry")
                at = raw_entry["at"]
                action = raw_entry["action"]
                entry_account = raw_entry["account_id"]
                authenticator_id = raw_entry["authenticator_id"]
                detail = raw_entry["detail"]
                if (
                    not _is_int(at)
                    or not isinstance(action, str)
                    or action not in _AUDIT_ACTIONS
                    or entry_account != account_id
                    or (
                        authenticator_id is not None
                        and not isinstance(authenticator_id, str)
                    )
                    or not isinstance(detail, str)
                ):
                    raise _snapshot_invalid("invalid audit entry")
                entries.append(
                    AuditEntry(
                        at=at,
                        action=action,
                        account_id=account_id,
                        authenticator_id=authenticator_id,
                        detail=detail,
                    )
                )
            if self.audit_cap == 0:
                entries = []
            elif len(entries) > self.audit_cap:
                entries = entries[-self.audit_cap :]
            audit[account_id] = entries

        stats: dict[str, int] = {}
        for key in _STAT_KEYS:
            value = stats_blob.get(key)
            if not _is_int(value) or value < 0:
                raise _snapshot_invalid("invalid statistics")
            stats[key] = value

        return (
            authenticators,
            recovery_codes,
            step_ups,
            audit,
            stats,
            next_authenticator,
        )

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                (
                    authenticators,
                    recovery_codes,
                    step_ups,
                    audit,
                    stats,
                    next_authenticator,
                ) = self._parse_snapshot(state)
            except InventoryError as exc:
                if exc.code == "AUTH_SNAPSHOT_INVALID":
                    raise
                raise _snapshot_invalid(exc.detail) from exc
            except (AttributeError, KeyError, TypeError, ValueError) as exc:
                raise _snapshot_invalid("malformed snapshot") from exc

            self._authenticators = authenticators
            self._recovery_codes = recovery_codes
            self._step_ups = step_ups
            self._audit = audit
            self._stats = stats
            self._next_authenticator = next_authenticator

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
