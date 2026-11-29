"""破窗账号激活：双人审批去重、时限封存与账号级冷却。"""

from __future__ import annotations

import threading
from dataclasses import asdict, dataclass, replace

ACTIVATION_HOURS = 2
COOLDOWN_SECONDS = 3600
MAX_FAILED_ATTEMPTS = 3
REVIEW_WINDOW_HOURS = 24
AUDIT_CAP = 200

SECONDS_PER_HOUR = 3600
_AUDIT_ACTIONS = frozenset({"enroll", "activate", "use", "seal", "review"})


class BreakglassError(ValueError):
    """破窗操作被拒绝时抛出，调用方按 code 分支处理。"""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Account:
    account_id: str
    password_version: int
    state: str
    activation_id: str | None
    enrolled_at: int
    failures: int
    cooldown_until: int
    ever_activated: bool


@dataclass(frozen=True)
class Activation:
    activation_id: str
    account_id: str
    requester: str
    approvers: tuple
    reason: str
    ticket: str
    activated_at: int
    expires_at: int
    sealed_at: int | None
    forced_password_change: bool


@dataclass(frozen=True)
class UseRecord:
    use_id: str
    account_id: str
    activation_id: str
    actor: str
    action: str
    at: int
    post_review: bool
    reviewed: bool


@dataclass(frozen=True)
class CredentialState:
    account_id: str
    state: str
    activation_id: str | None
    expires_at: int | None
    forced_password_change: bool


@dataclass(frozen=True)
class AuditEntry:
    at: int
    action: str
    account_id: str
    actor: str
    detail: str


class _SnapshotInvalid(Exception):
    pass


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_int(value: object, name: str, *, minimum: int | None = None) -> int:
    if not _is_int(value) or (minimum is not None and value < minimum):
        raise BreakglassError("BG_INVALID_INPUT", f"{name} must be an integer")
    return value


def _require_text(value: object, name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise BreakglassError(
            "BG_INVALID_INPUT", f"{name} must be a non-empty string"
        )
    return value


def _snap_int(value: object, *, minimum: int | None = None) -> int:
    if not _is_int(value) or (minimum is not None and value < minimum):
        raise _SnapshotInvalid
    return value


def _snap_bool(value: object) -> bool:
    if type(value) is not bool:
        raise _SnapshotInvalid
    return value


def _snap_text(value: object, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise _SnapshotInvalid
    return value


def _snap_dict(value: object) -> dict:
    if not isinstance(value, dict):
        raise _SnapshotInvalid
    return value


def _snap_list(value: object) -> list:
    if not isinstance(value, list):
        raise _SnapshotInvalid
    return value


def _numeric_suffix(value: str, prefix: str) -> int:
    if not value.startswith(prefix):
        return 0
    suffix = value[len(prefix) :]
    return int(suffix) if suffix.isdigit() else 0


class BreakglassActivationLedger:
    """维护封存账号、激活实例、使用流水与事后复核队列。"""

    def __init__(
        self,
        *,
        activation_hours: int = ACTIVATION_HOURS,
        cooldown_seconds: int = COOLDOWN_SECONDS,
        max_failed_attempts: int = MAX_FAILED_ATTEMPTS,
        review_window_hours: int = REVIEW_WINDOW_HOURS,
        audit_cap: int = AUDIT_CAP,
    ) -> None:
        self.activation_hours = _require_int(
            activation_hours, "activation_hours", minimum=0
        )
        self.cooldown_seconds = _require_int(
            cooldown_seconds, "cooldown_seconds", minimum=0
        )
        self.max_failed_attempts = _require_int(
            max_failed_attempts, "max_failed_attempts", minimum=1
        )
        self.review_window_hours = _require_int(
            review_window_hours, "review_window_hours", minimum=0
        )
        self.audit_cap = _require_int(audit_cap, "audit_cap", minimum=0)

        self._lock = threading.RLock()
        self._accounts: dict[str, Account] = {}
        self._activations: dict[str, Activation] = {}
        self._uses: dict[str, list[UseRecord]] = {}
        self._audits: dict[str, list[AuditEntry]] = {}
        self._next_activation = 1
        self._next_use = 1
        self._stats = {
            "enrolled": 0,
            "activated": 0,
            "sealed": 0,
            "expired_seals": 0,
            "uses": 0,
            "reviews": 0,
            "rejected": 0,
        }

    @staticmethod
    def _now(value: object) -> int:
        return _require_int(value, "now")

    def _get_account_locked(self, account_id: object) -> Account:
        account_id = _require_text(account_id, "account_id")
        account = self._accounts.get(account_id)
        if account is None:
            raise BreakglassError(
                "BG_UNKNOWN_ACCOUNT", f"unknown account: {account_id}"
            )
        return account

    def _append_audit_locked(
        self, account_id: str, at: int, action: str, actor: str, detail: str
    ) -> None:
        if self.audit_cap <= 0:
            return
        entries = self._audits.setdefault(account_id, [])
        entries.append(
            AuditEntry(
                at=at,
                action=action,
                account_id=account_id,
                actor=actor,
                detail=detail,
            )
        )
        if len(entries) > self.audit_cap:
            del entries[: len(entries) - self.audit_cap]

    def _append_use_locked(self, record: UseRecord) -> None:
        if self.audit_cap <= 0:
            return
        records = self._uses.setdefault(record.account_id, [])
        records.append(record)
        if len(records) > self.audit_cap:
            del records[: len(records) - self.audit_cap]

    def _seal_expired_locked(
        self, account: Account, activation: Activation, now: int
    ) -> Account:
        sealed_activation = replace(activation, sealed_at=now)
        self._activations[activation.activation_id] = sealed_activation
        sealed_account = replace(account, state="sealed", activation_id=None)
        self._accounts[account.account_id] = sealed_account
        self._stats["expired_seals"] += 1
        self._append_audit_locked(
            account.account_id,
            now,
            "seal",
            "system",
            "activation expired",
        )
        return sealed_account

    def _maybe_expire_locked(self, account: Account, now: int) -> Account:
        if account.state != "active" or account.activation_id is None:
            return account

        activation = self._activations.get(account.activation_id)
        if activation is None:
            sealed = replace(account, state="sealed", activation_id=None)
            self._accounts[account.account_id] = sealed
            return sealed

        if activation.sealed_at is not None or now >= activation.expires_at:
            return self._seal_expired_locked(account, activation, now)
        return account

    def _reject_activation_locked(
        self,
        account: Account,
        now: int,
        code: str,
        detail: str,
        *,
        count_failure: bool = True,
    ) -> None:
        self._stats["rejected"] += 1
        if count_failure:
            failures = account.failures + 1
            cooldown_until = account.cooldown_until
            if failures >= self.max_failed_attempts:
                cooldown_until = max(
                    cooldown_until, now + self.cooldown_seconds
                )
            self._accounts[account.account_id] = replace(
                account,
                failures=failures,
                cooldown_until=cooldown_until,
            )
        raise BreakglassError(code, detail)

    def enroll_account(
        self, account_id: str, *, password_version: int = 1, now: int
    ) -> Account:
        account_id = _require_text(account_id, "account_id")
        password_version = _require_int(
            password_version, "password_version", minimum=1
        )
        now = self._now(now)

        with self._lock:
            if account_id in self._accounts:
                raise BreakglassError(
                    "BG_INVALID_INPUT",
                    f"account already enrolled: {account_id}",
                )
            account = Account(
                account_id=account_id,
                password_version=password_version,
                state="sealed",
                activation_id=None,
                enrolled_at=now,
                failures=0,
                cooldown_until=0,
                ever_activated=False,
            )
            self._accounts[account_id] = account
            self._stats["enrolled"] += 1
            self._append_audit_locked(
                account_id,
                now,
                "enroll",
                "system",
                f"password_version={password_version}",
            )
            return account

    def request_activation(
        self,
        account_id: str,
        *,
        requester: str,
        approvers,
        reason: str,
        ticket: str,
        now: int,
    ) -> Activation:
        now = self._now(now)
        if not isinstance(account_id, str) or not account_id.strip():
            raise BreakglassError("BG_INVALID_INPUT", "account_id is required")

        with self._lock:
            account = self._accounts.get(account_id)
            if account is None:
                self._stats["rejected"] += 1
                raise BreakglassError(
                    "BG_UNKNOWN_ACCOUNT", f"unknown account: {account_id}"
                )

            account = self._maybe_expire_locked(account, now)
            if account.state == "active":
                self._reject_activation_locked(
                    account,
                    now,
                    "BG_ALREADY_ACTIVE",
                    "account already has an active activation",
                )

            remaining = account.cooldown_until - now
            if remaining > 0:
                self._reject_activation_locked(
                    account,
                    now,
                    "BG_COOLDOWN",
                    f"cooldown active for {remaining} seconds",
                    count_failure=False,
                )

            try:
                requester = _require_text(requester, "requester")
            except BreakglassError as exc:
                self._reject_activation_locked(
                    account, now, exc.code, str(exc.detail)
                )

            if not isinstance(reason, str) or not reason.strip():
                self._reject_activation_locked(
                    account,
                    now,
                    "BG_INVALID_INPUT",
                    "activation reason is required",
                )

            if ticket is None:
                self._reject_activation_locked(
                    account,
                    now,
                    "BG_TICKET_REQUIRED",
                    "activation ticket is required",
                )
            if not isinstance(ticket, str):
                self._reject_activation_locked(
                    account,
                    now,
                    "BG_INVALID_INPUT",
                    "ticket must be a string",
                )
            if not ticket.strip():
                self._reject_activation_locked(
                    account,
                    now,
                    "BG_TICKET_REQUIRED",
                    "activation ticket is required",
                )

            if approvers is None:
                self._reject_activation_locked(
                    account,
                    now,
                    "BG_APPROVERS_INSUFFICIENT",
                    "two approvers are required",
                )
            if isinstance(approvers, (str, bytes)):
                self._reject_activation_locked(
                    account,
                    now,
                    "BG_INVALID_INPUT",
                    "approvers must be a collection of account ids",
                )
            try:
                approved_by = tuple(approvers)
            except (TypeError, ValueError):
                self._reject_activation_locked(
                    account,
                    now,
                    "BG_INVALID_INPUT",
                    "approvers must be a collection of account ids",
                )

            if len(approved_by) < 2:
                self._reject_activation_locked(
                    account,
                    now,
                    "BG_APPROVERS_INSUFFICIENT",
                    "two approvers are required",
                )
            if len(approved_by) > 2:
                self._reject_activation_locked(
                    account,
                    now,
                    "BG_INVALID_INPUT",
                    "exactly two approvers are required",
                )
            for approver in approved_by:
                if not isinstance(approver, str) or not approver.strip():
                    self._reject_activation_locked(
                        account,
                        now,
                        "BG_INVALID_INPUT",
                        "approver ids must be non-empty strings",
                    )
            if len(set(approved_by)) != len(approved_by):
                self._reject_activation_locked(
                    account,
                    now,
                    "BG_APPROVER_DUPLICATE",
                    "approvers must be distinct",
                )
            if requester in approved_by:
                self._reject_activation_locked(
                    account,
                    now,
                    "BG_APPROVER_IS_REQUESTER",
                    "requester cannot approve their own activation",
                )

            activation_id = f"act-{self._next_activation}"
            self._next_activation += 1
            activation = Activation(
                activation_id=activation_id,
                account_id=account_id,
                requester=requester,
                approvers=tuple(sorted(approved_by)),
                reason=reason,
                ticket=ticket,
                activated_at=now,
                expires_at=now + self.activation_hours * SECONDS_PER_HOUR,
                sealed_at=None,
                forced_password_change=True,
            )
            self._activations[activation_id] = activation
            self._accounts[account_id] = replace(
                account,
                state="active",
                activation_id=activation_id,
                failures=0,
                cooldown_until=0,
                ever_activated=True,
            )
            self._stats["activated"] += 1
            self._append_audit_locked(
                account_id,
                now,
                "activate",
                requester,
                (
                    f"ticket={ticket}; reason={reason}; "
                    f"approvers={','.join(activation.approvers)}"
                ),
            )
            return activation

    def check_credential(self, account_id: str, *, now: int) -> CredentialState:
        now = self._now(now)
        with self._lock:
            account = self._get_account_locked(account_id)
            account = self._maybe_expire_locked(account, now)
            if account.state == "active" and account.activation_id is not None:
                activation = self._activations.get(account.activation_id)
                expires_at = (
                    activation.expires_at if activation is not None else None
                )
                return CredentialState(
                    account_id=account.account_id,
                    state="active",
                    activation_id=account.activation_id,
                    expires_at=expires_at,
                    forced_password_change=account.ever_activated,
                )
            return CredentialState(
                account_id=account.account_id,
                state="sealed",
                activation_id=None,
                expires_at=None,
                forced_password_change=account.ever_activated,
            )

    def use(
        self, account_id: str, *, actor: str, action: str, now: int
    ) -> UseRecord:
        now = self._now(now)
        with self._lock:
            account = self._get_account_locked(account_id)
            account = self._maybe_expire_locked(account, now)
            if account.state != "active" or account.activation_id is None:
                raise BreakglassError(
                    "BG_SEALED",
                    f"account is not active: {account.account_id}",
                )

            activation = self._activations.get(account.activation_id)
            if activation is None:
                raise BreakglassError(
                    "BG_SEALED",
                    f"account is not active: {account.account_id}",
                )
            if not (activation.activated_at <= now < activation.expires_at):
                raise BreakglassError(
                    "BG_SEALED",
                    "credential is outside its activation window",
                )

            actor = _require_text(actor, "actor")
            action = _require_text(action, "action")
            record = UseRecord(
                use_id=f"use-{self._next_use}",
                account_id=account.account_id,
                activation_id=activation.activation_id,
                actor=actor,
                action=action,
                at=now,
                post_review=True,
                reviewed=False,
            )
            self._next_use += 1
            self._append_use_locked(record)
            self._stats["uses"] += 1
            self._append_audit_locked(
                account.account_id,
                now,
                "use",
                actor,
                action,
            )
            return record

    def seal(
        self,
        account_id: str,
        *,
        actor: str,
        now: int,
        note: str | None = None,
    ) -> Activation:
        now = self._now(now)
        actor = _require_text(actor, "actor")
        if note is not None and not isinstance(note, str):
            raise BreakglassError("BG_INVALID_INPUT", "note must be a string")

        with self._lock:
            account = self._get_account_locked(account_id)
            account = self._maybe_expire_locked(account, now)
            if account.state != "active" or account.activation_id is None:
                raise BreakglassError(
                    "BG_NOT_ACTIVE",
                    f"account is not active: {account.account_id}",
                )

            activation = self._activations.get(account.activation_id)
            if activation is None:
                raise BreakglassError(
                    "BG_NOT_ACTIVE",
                    f"account is not active: {account.account_id}",
                )
            if now < activation.activated_at:
                raise BreakglassError(
                    "BG_INVALID_INPUT", "seal time precedes activation"
                )

            sealed_activation = replace(activation, sealed_at=now)
            self._activations[activation.activation_id] = sealed_activation
            self._accounts[account.account_id] = replace(
                account, state="sealed", activation_id=None
            )
            self._stats["sealed"] += 1
            detail = "manual seal" if not note else f"manual seal: {note}"
            self._append_audit_locked(
                account.account_id,
                now,
                "seal",
                actor,
                detail,
            )
            return sealed_activation

    def reconcile(self, now: int) -> tuple:
        now = self._now(now)
        sealed_accounts = []
        with self._lock:
            for account_id in sorted(self._accounts):
                account = self._accounts[account_id]
                if account.state != "active" or account.activation_id is None:
                    continue
                activation = self._activations.get(account.activation_id)
                if (
                    activation is None
                    or activation.sealed_at is not None
                    or now >= activation.expires_at
                ):
                    self._maybe_expire_locked(account, now)
                    if self._accounts[account_id].state == "sealed":
                        sealed_accounts.append(account_id)
        return tuple(sealed_accounts)

    def active_activation(
        self, account_id: str, *, now: int
    ) -> Activation | None:
        now = self._now(now)
        with self._lock:
            account = self._get_account_locked(account_id)
            account = self._maybe_expire_locked(account, now)
            if account.state != "active" or account.activation_id is None:
                return None
            activation = self._activations.get(account.activation_id)
            if activation is None or activation.sealed_at is not None:
                return None
            return activation

    def complete_review(
        self, account_id: str, *, reviewer: str, now: int
    ) -> int:
        now = self._now(now)
        reviewer = _require_text(reviewer, "reviewer")
        with self._lock:
            account = self._get_account_locked(account_id)
            records = self._uses.get(account.account_id, [])
            reviewed_count = 0
            updated_records = []
            for record in records:
                if record.post_review and not record.reviewed:
                    updated_records.append(replace(record, reviewed=True))
                    reviewed_count += 1
                else:
                    updated_records.append(record)

            if reviewed_count:
                self._uses[account.account_id] = updated_records
                self._stats["reviews"] += reviewed_count
                self._append_audit_locked(
                    account.account_id,
                    now,
                    "review",
                    reviewer,
                    f"reviewed={reviewed_count}",
                )
            return reviewed_count

    def pending_reviews(self, *, now: int) -> tuple:
        self._now(now)
        with self._lock:
            pending = []
            for account_id in sorted(self._uses):
                if any(
                    record.post_review and not record.reviewed
                    for record in self._uses[account_id]
                ):
                    pending.append(account_id)
            return tuple(pending)

    def failed_attempts(self, account_id: str) -> int:
        with self._lock:
            return self._get_account_locked(account_id).failures

    def cooldown_remaining(self, account_id: str, *, now: int) -> int:
        now = self._now(now)
        with self._lock:
            account = self._get_account_locked(account_id)
            return max(0, account.cooldown_until - now)

    def history(self, account_id: str) -> tuple:
        with self._lock:
            account = self._get_account_locked(account_id)
            return tuple(self._audits.get(account.account_id, ()))

    def snapshot(self) -> dict:
        with self._lock:
            accounts = [
                asdict(self._accounts[account_id])
                for account_id in sorted(self._accounts)
            ]
            activations = [
                asdict(self._activations[activation_id])
                for activation_id in sorted(self._activations)
            ]
            uses = [
                asdict(record)
                for account_id in sorted(self._uses)
                for record in self._uses[account_id]
            ]
            audits = [
                asdict(entry)
                for account_id in sorted(self._audits)
                for entry in self._audits[account_id]
            ]
            return {
                "version": 1,
                "config": {
                    "activation_hours": self.activation_hours,
                    "cooldown_seconds": self.cooldown_seconds,
                    "max_failed_attempts": self.max_failed_attempts,
                    "review_window_hours": self.review_window_hours,
                    "audit_cap": self.audit_cap,
                },
                "accounts": accounts,
                "activations": activations,
                "uses": uses,
                "audits": audits,
                "next_activation": self._next_activation,
                "next_use": self._next_use,
                "stats": dict(self._stats),
            }

    def _parse_snapshot(
        self, state: object
    ) -> tuple[
        int,
        int,
        int,
        int,
        int,
        dict[str, Account],
        dict[str, Activation],
        dict[str, list[UseRecord]],
        dict[str, list[AuditEntry]],
        int,
        int,
        dict[str, int],
    ]:
        raw = _snap_dict(state)
        if raw.get("version") != 1:
            raise _SnapshotInvalid

        config = _snap_dict(raw.get("config"))
        activation_hours = _snap_int(
            config.get("activation_hours"), minimum=0
        )
        cooldown_seconds = _snap_int(
            config.get("cooldown_seconds"), minimum=0
        )
        max_failed_attempts = _snap_int(
            config.get("max_failed_attempts"), minimum=1
        )
        review_window_hours = _snap_int(
            config.get("review_window_hours"), minimum=0
        )
        audit_cap = _snap_int(config.get("audit_cap"), minimum=0)

        accounts: dict[str, Account] = {}
        for item in _snap_list(raw.get("accounts")):
            item = _snap_dict(item)
            account_id = _snap_text(item.get("account_id"))
            if account_id in accounts:
                raise _SnapshotInvalid
            state_value = item.get("state")
            if state_value not in ("sealed", "active"):
                raise _SnapshotInvalid
            activation_id = item.get("activation_id")
            if activation_id is not None:
                activation_id = _snap_text(activation_id)
            account = Account(
                account_id=account_id,
                password_version=_snap_int(
                    item.get("password_version"), minimum=1
                ),
                state=state_value,
                activation_id=activation_id,
                enrolled_at=_snap_int(item.get("enrolled_at")),
                failures=_snap_int(item.get("failures"), minimum=0),
                cooldown_until=_snap_int(
                    item.get("cooldown_until"), minimum=0
                ),
                ever_activated=_snap_bool(item.get("ever_activated")),
            )
            if account.state == "sealed" and account.activation_id is not None:
                raise _SnapshotInvalid
            if account.state == "active" and account.activation_id is None:
                raise _SnapshotInvalid
            accounts[account_id] = account

        activations: dict[str, Activation] = {}
        for item in _snap_list(raw.get("activations")):
            item = _snap_dict(item)
            activation_id = _snap_text(item.get("activation_id"))
            if (
                not activation_id.startswith("act-")
                or activation_id in activations
            ):
                raise _SnapshotInvalid
            account_id = _snap_text(item.get("account_id"))
            if account_id not in accounts:
                raise _SnapshotInvalid
            requester = _snap_text(item.get("requester"))
            raw_approvers = item.get("approvers")
            if not isinstance(raw_approvers, (list, tuple)):
                raise _SnapshotInvalid
            approvers = tuple(_snap_text(value) for value in raw_approvers)
            if len(approvers) != 2 or len(set(approvers)) != 2:
                raise _SnapshotInvalid
            if requester in approvers:
                raise _SnapshotInvalid
            reason = _snap_text(item.get("reason"))
            ticket = _snap_text(item.get("ticket"))
            activated_at = _snap_int(item.get("activated_at"))
            expires_at = _snap_int(item.get("expires_at"))
            if expires_at < activated_at:
                raise _SnapshotInvalid
            sealed_at = item.get("sealed_at")
            if sealed_at is not None:
                sealed_at = _snap_int(sealed_at)
                if sealed_at < activated_at:
                    raise _SnapshotInvalid
            activation = Activation(
                activation_id=activation_id,
                account_id=account_id,
                requester=requester,
                approvers=tuple(sorted(approvers)),
                reason=reason,
                ticket=ticket,
                activated_at=activated_at,
                expires_at=expires_at,
                sealed_at=sealed_at,
                forced_password_change=_snap_bool(
                    item.get("forced_password_change")
                ),
            )
            activations[activation_id] = activation

        unsealed_by_account: dict[str, Activation] = {}
        for activation in activations.values():
            if activation.sealed_at is not None:
                continue
            if activation.account_id in unsealed_by_account:
                raise _SnapshotInvalid
            unsealed_by_account[activation.account_id] = activation

        activation_accounts = {
            value.account_id for value in activations.values()
        }
        for account_id, account in list(accounts.items()):
            if account.state == "active":
                activation = unsealed_by_account.get(account_id)
                if (
                    activation is None
                    or account.activation_id != activation.activation_id
                ):
                    raise _SnapshotInvalid
            else:
                if account_id in unsealed_by_account:
                    raise _SnapshotInvalid
                if account.activation_id is not None:
                    raise _SnapshotInvalid
            if account_id in activation_accounts and not account.ever_activated:
                accounts[account_id] = replace(
                    account, ever_activated=True
                )

        uses: dict[str, list[UseRecord]] = {}
        use_ids = set()
        for item in _snap_list(raw.get("uses")):
            item = _snap_dict(item)
            use_id = _snap_text(item.get("use_id"))
            if use_id in use_ids:
                raise _SnapshotInvalid
            use_ids.add(use_id)
            account_id = _snap_text(item.get("account_id"))
            activation_id = _snap_text(item.get("activation_id"))
            if account_id not in accounts or activation_id not in activations:
                raise _SnapshotInvalid
            activation = activations[activation_id]
            if activation.account_id != account_id:
                raise _SnapshotInvalid
            record = UseRecord(
                use_id=use_id,
                account_id=account_id,
                activation_id=activation_id,
                actor=_snap_text(item.get("actor")),
                action=_snap_text(item.get("action")),
                at=_snap_int(item.get("at")),
                post_review=_snap_bool(item.get("post_review")),
                reviewed=_snap_bool(item.get("reviewed")),
            )
            uses.setdefault(account_id, []).append(record)
        if any(len(values) > audit_cap for values in uses.values()):
            raise _SnapshotInvalid

        audits: dict[str, list[AuditEntry]] = {}
        for item in _snap_list(raw.get("audits")):
            item = _snap_dict(item)
            account_id = _snap_text(item.get("account_id"))
            if account_id not in accounts:
                raise _SnapshotInvalid
            action = item.get("action")
            if action not in _AUDIT_ACTIONS:
                raise _SnapshotInvalid
            entry = AuditEntry(
                at=_snap_int(item.get("at")),
                action=action,
                account_id=account_id,
                actor=_snap_text(item.get("actor")),
                detail=_snap_text(item.get("detail"), allow_empty=True),
            )
            audits.setdefault(account_id, []).append(entry)
        if any(len(values) > audit_cap for values in audits.values()):
            raise _SnapshotInvalid

        next_activation = _snap_int(raw.get("next_activation"), minimum=1)
        next_use = _snap_int(raw.get("next_use"), minimum=1)
        for activation_id in activations:
            next_activation = max(
                next_activation,
                _numeric_suffix(activation_id, "act-") + 1,
            )
        for use_id in use_ids:
            next_use = max(
                next_use, _numeric_suffix(use_id, "use-") + 1
            )

        raw_stats = _snap_dict(raw.get("stats"))
        stat_names = (
            "enrolled",
            "activated",
            "sealed",
            "expired_seals",
            "uses",
            "reviews",
            "rejected",
        )
        stats = {
            name: _snap_int(raw_stats.get(name), minimum=0)
            for name in stat_names
        }

        return (
            activation_hours,
            cooldown_seconds,
            max_failed_attempts,
            review_window_hours,
            audit_cap,
            accounts,
            activations,
            uses,
            audits,
            next_activation,
            next_use,
            stats,
        )

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                parsed = self._parse_snapshot(state)
            except Exception:
                raise BreakglassError(
                    "BG_SNAPSHOT_INVALID", "invalid snapshot"
                ) from None

            (
                self.activation_hours,
                self.cooldown_seconds,
                self.max_failed_attempts,
                self.review_window_hours,
                self.audit_cap,
                self._accounts,
                self._activations,
                self._uses,
                self._audits,
                self._next_activation,
                self._next_use,
                self._stats,
            ) = parsed

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
