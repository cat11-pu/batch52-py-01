"""注销账号标识的墓碑保留：变体归一、按类型分期限与司法保留优先。"""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace

DAY_SECONDS = 86400
DEFAULT_KIND_RETENTION = {"email": 180, "username": 90}


class TombstoneError(ValueError):
    """墓碑操作被拒绝时抛出，调用方按 code 分支处理。"""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Tombstone:
    tombstone_id: str
    identifier: str
    kind: str
    owner_account: str | None
    reason: str
    created_at: int
    closed_at: int
    expires_at: int
    released_at: int | None
    legal_hold: bool
    hold_case: str | None


@dataclass(frozen=True)
class ReservationVerdict:
    identifier: str
    kind: str
    status: str
    remaining_seconds: int
    tombstone: Tombstone | None


@dataclass(frozen=True)
class ReleaseRecord:
    tombstone_id: str
    identifier: str
    kind: str
    released_at: int
    reason: str


class IdentifierTombstoneRegistry:
    """登记注销标识的墓碑，并在注册入口判定占用。"""

    def __init__(
        self,
        *,
        kind_retention: dict | None = None,
        max_tombstones: int = 1000,
    ) -> None:
        if kind_retention is None:
            retention = dict(DEFAULT_KIND_RETENTION)
        else:
            if not isinstance(kind_retention, dict):
                raise TombstoneError("TOMB_INVALID_INPUT", "kind_retention")
            retention = {}
            for kind, days in kind_retention.items():
                if not isinstance(kind, str) or not kind.strip():
                    raise TombstoneError("TOMB_INVALID_INPUT", "kind")
                if isinstance(days, bool) or not isinstance(days, int) or days <= 0:
                    raise TombstoneError("TOMB_INVALID_INPUT", kind)
                retention[kind] = days
        if (
            isinstance(max_tombstones, bool)
            or not isinstance(max_tombstones, int)
            or max_tombstones <= 0
        ):
            raise TombstoneError("TOMB_INVALID_INPUT", "max_tombstones")

        self.kind_retention = retention
        self.max_tombstones = max_tombstones
        self._lock = threading.RLock()
        self._tombstones: dict[tuple[str, str], Tombstone] = {}
        self._release_records: list[ReleaseRecord] = []
        self._counters = {
            "refreshed": 0,
            "released": 0,
            "holds": 0,
            "extended": 0,
            "rejected": 0,
        }
        self._next_tombstone_seq = 1

    def _fail(self, code: str, detail: object = None) -> None:
        self._counters["rejected"] += 1
        raise TombstoneError(code, detail)

    def _validate_identifier(self, identifier: object) -> str:
        if not isinstance(identifier, str) or not identifier.strip():
            self._fail("TOMB_INVALID_INPUT", "identifier")
        return identifier.strip()

    def _validate_kind(self, kind: object) -> str:
        if not isinstance(kind, str) or kind not in self.kind_retention:
            self._fail("TOMB_UNKNOWN_KIND", kind)
        return kind

    def _validate_time(self, value: object, name: str) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            self._fail("TOMB_INVALID_INPUT", name)
        return value

    def _validate_text(self, value: object, name: str) -> str:
        if not isinstance(value, str) or not value.strip():
            self._fail("TOMB_INVALID_INPUT", name)
        return value.strip()

    def _normalize_identifier(self, identifier: str, kind: str) -> str:
        normalized = identifier.strip().casefold()
        if kind == "email" and "@" in normalized:
            local, domain = normalized.split("@", 1)
            local = local.split("+", 1)[0].strip()
            normalized = f"{local}@{domain.strip().casefold()}"
        return normalized

    def _key(self, identifier: str, kind: str) -> tuple[str, str]:
        return kind, self._normalize_identifier(identifier, kind)

    def _new_tombstone_id(self) -> str:
        tombstone_id = f"tomb-{self._next_tombstone_seq:06d}"
        self._next_tombstone_seq += 1
        return tombstone_id

    def _is_logically_released(self, row: Tombstone, at: int) -> bool:
        if row.released_at is not None:
            return True
        return not row.legal_hold and at >= row.expires_at

    def _stats_locked(self) -> dict:
        reserved = sum(
            1 for row in self._tombstones.values() if row.released_at is None
        )
        return {
            "reserved": reserved,
            "refreshed": self._counters["refreshed"],
            "released": self._counters["released"],
            "holds": self._counters["holds"],
            "extended": self._counters["extended"],
            "rejected": self._counters["rejected"],
        }

    def reserve(
        self,
        identifier: str,
        *,
        kind: str,
        closed_at: int,
        owner_account: str | None = None,
        reason: str = "account_closed",
    ) -> Tombstone:
        with self._lock:
            raw_identifier = self._validate_identifier(identifier)
            kind = self._validate_kind(kind)
            closed_at = self._validate_time(closed_at, "closed_at")
            if owner_account is not None and (
                not isinstance(owner_account, str) or not owner_account.strip()
            ):
                self._fail("TOMB_INVALID_INPUT", "owner_account")
            reason = self._validate_text(reason, "reason")

            key = self._key(raw_identifier, kind)
            normalized = key[1]
            existing = self._tombstones.get(key)
            if existing is not None:
                if existing.released_at is not None:
                    self._fail("TOMB_ALREADY_RELEASED", existing.tombstone_id)
                updated = replace(
                    existing,
                    owner_account=(
                        owner_account
                        if owner_account is not None
                        else existing.owner_account
                    ),
                    reason=reason,
                    closed_at=closed_at,
                    expires_at=closed_at + self.kind_retention[kind] * DAY_SECONDS,
                )
                self._tombstones[key] = updated
                self._counters["refreshed"] += 1
                return updated

            if len(self._tombstones) >= self.max_tombstones:
                self._fail("TOMB_LIMIT_REACHED", self.max_tombstones)

            row = Tombstone(
                tombstone_id=self._new_tombstone_id(),
                identifier=normalized,
                kind=kind,
                owner_account=owner_account,
                reason=reason,
                created_at=closed_at,
                closed_at=closed_at,
                expires_at=closed_at + self.kind_retention[kind] * DAY_SECONDS,
                released_at=None,
                legal_hold=False,
                hold_case=None,
            )
            self._tombstones[key] = row
            return row

    def is_reserved(self, identifier: str, *, kind: str, at: int) -> bool:
        return self.check_registration(identifier, kind=kind, at=at).status == "reserved"

    def check_registration(self, identifier: str, *, kind: str, at: int) -> ReservationVerdict:
        with self._lock:
            raw_identifier = self._validate_identifier(identifier)
            kind = self._validate_kind(kind)
            at = self._validate_time(at, "at")
            normalized = self._normalize_identifier(raw_identifier, kind)
            row = self._tombstones.get((kind, normalized))
            reserved = row is not None and not self._is_logically_released(row, at)
            if not reserved:
                return ReservationVerdict(
                    identifier=normalized,
                    kind=kind,
                    status="available",
                    remaining_seconds=0,
                    tombstone=None,
                )
            return ReservationVerdict(
                identifier=normalized,
                kind=kind,
                status="reserved",
                remaining_seconds=max(0, row.expires_at - at),
                tombstone=row,
            )

    def retention_for(self, kind: str) -> int:
        with self._lock:
            kind = self._validate_kind(kind)
            return self.kind_retention[kind]

    def mark_legal_hold(self, identifier: str, *, kind: str, case_id: str, at: int) -> Tombstone:
        with self._lock:
            raw_identifier = self._validate_identifier(identifier)
            kind = self._validate_kind(kind)
            case_id = self._validate_text(case_id, "case_id")
            at = self._validate_time(at, "at")
            key = self._key(raw_identifier, kind)
            row = self._tombstones.get(key)
            if row is None:
                self._fail("TOMB_NOT_FOUND", raw_identifier)
            if self._is_logically_released(row, at):
                self._fail("TOMB_ALREADY_RELEASED", row.tombstone_id)

            updated = replace(row, legal_hold=True, hold_case=case_id)
            self._tombstones[key] = updated
            self._counters["holds"] += 1
            return updated

    def extend(
        self,
        identifier: str,
        *,
        kind: str,
        until: int,
        reason: str,
        authority: str,
        at: int,
    ) -> Tombstone:
        with self._lock:
            raw_identifier = self._validate_identifier(identifier)
            kind = self._validate_kind(kind)
            until = self._validate_time(until, "until")
            reason = self._validate_text(reason, "reason")
            authority = self._validate_text(authority, "authority")
            at = self._validate_time(at, "at")
            key = self._key(raw_identifier, kind)
            row = self._tombstones.get(key)
            if row is None:
                self._fail("TOMB_NOT_FOUND", raw_identifier)
            if self._is_logically_released(row, at):
                self._fail("TOMB_ALREADY_RELEASED", row.tombstone_id)
            if until <= row.expires_at:
                self._fail(
                    "TOMB_INVALID_INPUT",
                    {"until": until, "expires_at": row.expires_at},
                )

            updated = replace(row, expires_at=until)
            self._tombstones[key] = updated
            self._counters["extended"] += 1
            return updated

    def release_expired(self, at: int) -> tuple:
        with self._lock:
            at = self._validate_time(at, "at")
            candidates = sorted(
                self._tombstones.items(),
                key=lambda item: (
                    item[1].created_at,
                    item[1].closed_at,
                    item[1].tombstone_id,
                ),
            )
            released: list[ReleaseRecord] = []
            for key, row in candidates:
                if (
                    row.released_at is not None
                    or row.legal_hold
                    or row.expires_at > at
                ):
                    continue
                updated = replace(row, released_at=at)
                self._tombstones[key] = updated
                record = ReleaseRecord(
                    tombstone_id=row.tombstone_id,
                    identifier=row.identifier,
                    kind=row.kind,
                    released_at=at,
                    reason="expired",
                )
                self._release_records.append(record)
                self._counters["released"] += 1
                released.append(record)
            return tuple(released)

    def release_records(self, *, identifier: str | None = None) -> tuple:
        with self._lock:
            if identifier is None:
                return tuple(self._release_records)
            raw_identifier = self._validate_identifier(identifier)
            candidates = {
                self._normalize_identifier(raw_identifier, "username")
            }
            if "@" in raw_identifier:
                candidates.add(self._normalize_identifier(raw_identifier, "email"))

            matches = []
            for record in self._release_records:
                stored = self._normalize_identifier(record.identifier, record.kind)
                if record.identifier in candidates or stored in candidates:
                    matches.append(record)
            return tuple(matches)

    def mine(self, owner_account: str) -> tuple:
        with self._lock:
            if not isinstance(owner_account, str):
                self._fail("TOMB_INVALID_INPUT", "owner_account")
            rows = [
                row
                for row in self._tombstones.values()
                if row.owner_account == owner_account
            ]
            rows.sort(
                key=lambda row: (
                    row.closed_at,
                    row.created_at,
                    row.tombstone_id,
                )
            )
            return tuple(rows)

    def tombstone_for(self, identifier: str, *, kind: str) -> Tombstone:
        with self._lock:
            raw_identifier = self._validate_identifier(identifier)
            kind = self._validate_kind(kind)
            key = self._key(raw_identifier, kind)
            row = self._tombstones.get(key)
            if row is None:
                self._fail("TOMB_NOT_FOUND", raw_identifier)
            return row

    def snapshot(self) -> dict:
        with self._lock:
            tombstones = [
                {
                    "tombstone_id": row.tombstone_id,
                    "identifier": row.identifier,
                    "kind": row.kind,
                    "owner_account": row.owner_account,
                    "reason": row.reason,
                    "created_at": row.created_at,
                    "closed_at": row.closed_at,
                    "expires_at": row.expires_at,
                    "released_at": row.released_at,
                    "legal_hold": row.legal_hold,
                    "hold_case": row.hold_case,
                }
                for row in sorted(
                    self._tombstones.values(),
                    key=lambda item: (
                        item.created_at,
                        item.closed_at,
                        item.tombstone_id,
                    ),
                )
            ]
            records = [
                {
                    "tombstone_id": record.tombstone_id,
                    "identifier": record.identifier,
                    "kind": record.kind,
                    "released_at": record.released_at,
                    "reason": record.reason,
                }
                for record in self._release_records
            ]
            return {
                "version": 1,
                "tombstones": tombstones,
                "release_records": records,
                "stats": self._stats_locked(),
                "next_tombstone_seq": self._next_tombstone_seq,
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            def invalid(detail: object = None) -> None:
                raise TombstoneError("TOMB_SNAPSHOT_INVALID", detail)

            if (
                not isinstance(state, dict)
                or isinstance(state.get("version"), bool)
                or state.get("version") != 1
            ):
                invalid("version")
            raw_tombstones = state.get("tombstones")
            raw_records = state.get("release_records")
            raw_stats = state.get("stats")
            next_seq = state.get("next_tombstone_seq")
            if not isinstance(raw_tombstones, list) or not isinstance(raw_records, list):
                invalid("rows")
            if not isinstance(raw_stats, dict):
                invalid("stats")
            if (
                "next_tombstone_seq" in state
                and (
                    isinstance(next_seq, bool)
                    or not isinstance(next_seq, int)
                    or next_seq <= 0
                )
            ):
                invalid("next_tombstone_seq")
            if len(raw_tombstones) > self.max_tombstones:
                invalid("capacity")

            tombstones: dict[tuple[str, str], Tombstone] = {}
            rows_by_id: dict[str, Tombstone] = {}
            for raw in raw_tombstones:
                if not isinstance(raw, dict):
                    invalid("tombstone")
                try:
                    tombstone_id = raw["tombstone_id"]
                    identifier = raw["identifier"]
                    kind = raw["kind"]
                    owner_account = raw["owner_account"]
                    reason = raw["reason"]
                    created_at = raw["created_at"]
                    closed_at = raw["closed_at"]
                    expires_at = raw["expires_at"]
                    released_at = raw["released_at"]
                    legal_hold = raw["legal_hold"]
                    hold_case = raw["hold_case"]
                except KeyError:
                    invalid("tombstone_fields")

                if (
                    not isinstance(tombstone_id, str)
                    or not tombstone_id.startswith("tomb-")
                    or tombstone_id in rows_by_id
                ):
                    invalid("tombstone_id")
                if (
                    not isinstance(identifier, str)
                    or not identifier.strip()
                    or not isinstance(kind, str)
                    or kind not in self.kind_retention
                    or not isinstance(reason, str)
                    or not reason.strip()
                ):
                    invalid("tombstone_text")
                if owner_account is not None and (
                    not isinstance(owner_account, str)
                    or not owner_account.strip()
                ):
                    invalid("owner_account")
                if (
                    isinstance(created_at, bool)
                    or not isinstance(created_at, int)
                    or isinstance(closed_at, bool)
                    or not isinstance(closed_at, int)
                    or isinstance(expires_at, bool)
                    or not isinstance(expires_at, int)
                    or expires_at <= closed_at
                ):
                    invalid("tombstone_times")
                if (
                    released_at is not None
                    and (
                        isinstance(released_at, bool)
                        or not isinstance(released_at, int)
                        or released_at < expires_at
                    )
                ):
                    invalid("released_at")
                if not isinstance(legal_hold, bool):
                    invalid("legal_hold")
                if legal_hold:
                    if not isinstance(hold_case, str) or not hold_case.strip():
                        invalid("hold_case")
                    if released_at is not None:
                        invalid("held_release")
                elif hold_case is not None:
                    invalid("hold_case")

                normalized = self._normalize_identifier(identifier, kind)
                key = (kind, normalized)
                if key in tombstones:
                    invalid("duplicate_tombstone")
                row = Tombstone(
                    tombstone_id=tombstone_id,
                    identifier=normalized,
                    kind=kind,
                    owner_account=owner_account,
                    reason=reason,
                    created_at=created_at,
                    closed_at=closed_at,
                    expires_at=expires_at,
                    released_at=released_at,
                    legal_hold=legal_hold,
                    hold_case=hold_case,
                )
                tombstones[key] = row
                rows_by_id[tombstone_id] = row

            max_tombstone_seq = 0
            for tombstone_id in rows_by_id:
                suffix = tombstone_id.removeprefix("tomb-")
                if suffix.isdigit():
                    max_tombstone_seq = max(max_tombstone_seq, int(suffix))
            if next_seq is None:
                next_seq = max_tombstone_seq + 1
            elif next_seq <= max_tombstone_seq:
                invalid("next_tombstone_seq")

            records: list[ReleaseRecord] = []
            record_ids: set[str] = set()
            for raw in raw_records:
                if not isinstance(raw, dict):
                    invalid("release_record")
                try:
                    tombstone_id = raw["tombstone_id"]
                    identifier = raw["identifier"]
                    kind = raw["kind"]
                    released_at = raw["released_at"]
                    reason = raw["reason"]
                except KeyError:
                    invalid("release_record_fields")
                if (
                    not isinstance(tombstone_id, str)
                    or tombstone_id not in rows_by_id
                    or tombstone_id in record_ids
                    or not isinstance(identifier, str)
                    or not identifier.strip()
                    or not isinstance(kind, str)
                    or kind not in self.kind_retention
                    or isinstance(released_at, bool)
                    or not isinstance(released_at, int)
                    or not isinstance(reason, str)
                    or not reason.strip()
                ):
                    invalid("release_record")
                row = rows_by_id[tombstone_id]
                if (
                    row.released_at != released_at
                    or row.kind != kind
                    or row.identifier
                    != self._normalize_identifier(identifier, kind)
                ):
                    invalid("release_record_mismatch")
                records.append(
                    ReleaseRecord(
                        tombstone_id=tombstone_id,
                        identifier=row.identifier,
                        kind=kind,
                        released_at=released_at,
                        reason=reason,
                    )
                )
                record_ids.add(tombstone_id)

            released_rows = {
                row.tombstone_id
                for row in tombstones.values()
                if row.released_at is not None
            }
            if released_rows != record_ids:
                invalid("release_records")

            counter_names = (
                "refreshed",
                "holds",
                "extended",
                "rejected",
            )
            counters = {}
            for name in counter_names:
                value = raw_stats.get(name)
                if (
                    isinstance(value, bool)
                    or not isinstance(value, int)
                    or value < 0
                ):
                    invalid(f"stats.{name}")
                counters[name] = value
            released_count = raw_stats.get("released")
            if (
                isinstance(released_count, bool)
                or not isinstance(released_count, int)
                or released_count < 0
                or released_count != len(records)
            ):
                invalid("stats.released")
            counters["released"] = released_count
            reserved_count = sum(
                1 for row in tombstones.values() if row.released_at is None
            )
            snapshot_reserved = raw_stats.get("reserved")
            if (
                isinstance(snapshot_reserved, bool)
                or not isinstance(snapshot_reserved, int)
                or snapshot_reserved != reserved_count
            ):
                invalid("stats.reserved")

            self._tombstones = tombstones
            self._release_records = records
            self._counters = counters
            self._next_tombstone_seq = next_seq

    def stats(self) -> dict:
        with self._lock:
            return self._stats_locked()
