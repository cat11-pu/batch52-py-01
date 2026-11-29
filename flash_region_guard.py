"""SPI flash region guard: table validation, write-range checks, ticketed unlock and receipts."""

from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import dataclass

FLASH_MAX = 0x1000000
BLOCK_SIZE = 0x1000
SNAPSHOT_VERSION = 1

_TICKET_RE = re.compile(r"WO-[0-9]{6,}\Z")
_STAT_KEYS = (
    "regions",
    "writes",
    "check_failures",
    "unlocks",
    "restored",
    "readback_failures",
    "leases",
    "restores",
)
_COUNTER_KEYS = (
    "writes",
    "check_failures",
    "unlocks",
    "restored",
    "readback_failures",
    "restores",
)


class FlashRegionError(ValueError):
    """Raised when a flash region operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class FlashRegion:
    name: str
    start: int
    end: int
    writable: bool = True
    protected: bool = False


@dataclass(frozen=True)
class RegionCheck:
    allowed: bool
    region: str | None
    overrun_bytes: int
    code: str | None


@dataclass(frozen=True)
class UnlockRecord:
    region: str
    ticket: str
    expires_at: int
    active: bool


@dataclass(frozen=True)
class WriteLease:
    lease_id: str
    start: int
    length: int
    region: str


@dataclass(frozen=True)
class WriteReceipt:
    lease_id: str
    start: int
    length: int
    region: str
    sha256: str
    verified: bool


class FlashRegionGuard:
    """Own the flash region table, write admission, temporary unlocks and snapshots."""

    def __init__(self, *, flash_size: int = FLASH_MAX, max_regions: int = 16,
                 max_write_bytes: int = 0x100000, max_leases: int = 8,
                 unlock_ttl: int = 60) -> None:
        self.flash_size = flash_size
        self.max_regions = max_regions
        self.max_write_bytes = max_write_bytes
        self.max_leases = max_leases
        self.unlock_ttl = unlock_ttl
        self._lock = threading.RLock()
        self._regions: tuple[FlashRegion, ...] = ()
        self._region_by_name: dict[str, FlashRegion] = {}
        self._unlocks: dict[str, UnlockRecord] = {}
        self._leases: dict[str, WriteLease] = {}
        self._next_lease_seq = 1
        self._repair_needed: set[str] = set()
        self._counters = {
            "writes": 0,
            "check_failures": 0,
            "unlocks": 0,
            "restored": 0,
            "readback_failures": 0,
            "restores": 0,
        }

    @staticmethod
    def _is_int(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    @staticmethod
    def _now(now: int | None) -> int:
        return 0 if now is None else now

    @staticmethod
    def _validate_ticket(ticket: object) -> str:
        if not isinstance(ticket, str) or _TICKET_RE.fullmatch(ticket) is None:
            raise FlashRegionError("FREG_TICKET_INVALID", ticket)
        return ticket

    def _validate_regions(self, regions) -> tuple[FlashRegion, ...]:
        """Validate a complete table without touching the live state."""
        try:
            entries = list(regions)
        except TypeError as exc:
            raise FlashRegionError("FREG_TABLE_INVALID", regions) from exc

        if not entries or len(entries) > self.max_regions:
            raise FlashRegionError("FREG_TABLE_INVALID", len(entries))

        seen_names: set[str] = set()
        checked: list[FlashRegion] = []
        for entry in entries:
            if not isinstance(entry, FlashRegion):
                raise FlashRegionError("FREG_TABLE_INVALID", entry)
            if not isinstance(entry.name, str) or not entry.name.strip():
                raise FlashRegionError("FREG_TABLE_INVALID", entry.name)
            if entry.name in seen_names:
                raise FlashRegionError("FREG_TABLE_INVALID", entry.name)
            if not self._is_int(entry.start) or not self._is_int(entry.end):
                raise FlashRegionError("FREG_TABLE_INVALID", entry)
            if not 0 <= entry.start < entry.end <= self.flash_size:
                raise FlashRegionError("FREG_TABLE_INVALID", entry)
            if entry.start % BLOCK_SIZE or entry.end % BLOCK_SIZE:
                raise FlashRegionError("FREG_TABLE_INVALID", entry)
            if not isinstance(entry.writable, bool) or not isinstance(
                    entry.protected, bool):
                raise FlashRegionError("FREG_TABLE_INVALID", entry)
            seen_names.add(entry.name)
            checked.append(entry)

        checked.sort(key=lambda region: region.start)
        for previous, current in zip(checked, checked[1:]):
            if current.start < previous.end:
                raise FlashRegionError("FREG_TABLE_INVALID", current)
        return tuple(checked)

    def _region_for_locked(self, offset: int) -> FlashRegion | None:
        for region in self._regions:
            if region.start <= offset < region.end:
                return region
        return None

    def _active_unlock_locked(self, region: str, now: int | None) -> bool:
        record = self._unlocks.get(region)
        if record is None or not record.active:
            return False
        return record.expires_at > self._now(now)

    def _grant_unlock_locked(self, region: str, ticket: str, ttl: int,
                             now: int | None) -> UnlockRecord:
        record = UnlockRecord(
            region=region,
            ticket=ticket,
            expires_at=self._now(now) + ttl,
            active=True,
        )
        self._unlocks[region] = record
        self._counters["unlocks"] += 1
        return record

    def _check_locked(self, start: int, length: int,
                      now: int | None) -> RegionCheck:
        if (not self._is_int(start) or start < 0
                or not self._is_int(length) or length <= 0
                or start + length > self.flash_size):
            raise FlashRegionError("FREG_RANGE_INVALID", (start, length))

        region = self._region_for_locked(start)
        if region is None:
            self._counters["check_failures"] += 1
            return RegionCheck(False, None, 0, "FREG_OUTSIDE_REGION")

        end = start + length
        if end > region.end:
            overrun = end - region.end
            # A range ending in an unmapped gap is malformed, not an attempt
            # to write an adjacent region.  Any actual region overlap is a
            # cross-region write and gets the stable FREG_CROSS_REGION code.
            if not any(other.start < end and other.end > region.end
                       for other in self._regions):
                raise FlashRegionError("FREG_RANGE_INVALID", (start, length))
            self._counters["check_failures"] += 1
            return RegionCheck(False, region.name, overrun, "FREG_CROSS_REGION")

        if not region.writable:
            self._counters["check_failures"] += 1
            return RegionCheck(False, region.name, 0, "FREG_REGION_READONLY")

        if region.protected and not self._active_unlock_locked(region.name, now):
            self._counters["check_failures"] += 1
            return RegionCheck(False, region.name, 0, "FREG_WRITE_PROTECTED")

        return RegionCheck(True, region.name, 0, None)

    def _stats_locked(self) -> dict:
        return {
            "regions": len(self._regions),
            "writes": self._counters["writes"],
            "check_failures": self._counters["check_failures"],
            "unlocks": self._counters["unlocks"],
            "restored": self._counters["restored"],
            "readback_failures": self._counters["readback_failures"],
            "leases": len(self._leases),
            "restores": self._counters["restores"],
        }

    def _backup_region_locked(self, target: str) -> FlashRegion | None:
        for region in self._regions:
            if region.name != target and region.name.upper() == "BACKUP":
                return region
        return None

    def _attempt_backup_restore_locked(self, lease: WriteLease) -> bool:
        backup = self._backup_region_locked(lease.region)
        if backup is None or backup.end - backup.start < lease.length:
            return False
        self._repair_needed.discard(lease.region)
        self._counters["restored"] += 1
        return True

    def load_regions(self, regions) -> tuple[FlashRegion, ...]:
        with self._lock:
            checked = self._validate_regions(regions)
            self._regions = checked
            self._region_by_name = {region.name: region for region in checked}

            # Keep only dependent records that are still valid for the new
            # table.  Re-loading the same table therefore preserves them.
            self._unlocks = {
                name: record for name, record in self._unlocks.items()
                if name in self._region_by_name
            }
            self._leases = {
                lease_id: lease for lease_id, lease in self._leases.items()
                if lease.region in self._region_by_name
                and self._region_by_name[lease.region].start <= lease.start
                and lease.start + lease.length
                <= self._region_by_name[lease.region].end
            }
            self._repair_needed.intersection_update(self._region_by_name)
            return checked

    def region_table(self) -> tuple[FlashRegion, ...]:
        with self._lock:
            return self._regions

    def region_for(self, offset: int) -> FlashRegion | None:
        with self._lock:
            if (not self._is_int(offset)
                    or not 0 <= offset < self.flash_size):
                raise FlashRegionError("FREG_RANGE_INVALID", offset)
            return self._region_for_locked(offset)

    def check_region(self, start: int, length: int, *, now: int | None = None) -> RegionCheck:
        with self._lock:
            return self._check_locked(start, length, now)

    def begin_write(self, start: int, length: int, *, ticket: str | None = None,
                    now: int | None = None) -> WriteLease:
        with self._lock:
            if not self._is_int(length):
                raise FlashRegionError("FREG_RANGE_INVALID", (start, length))
            if length > self.max_write_bytes:
                raise FlashRegionError("FREG_WRITE_TOO_LARGE", length)
            if len(self._leases) >= self.max_leases:
                raise FlashRegionError("FREG_LEASE_CAPACITY", len(self._leases))

            verdict = self._check_locked(start, length, now)
            region = self._region_by_name.get(verdict.region)

            if not verdict.allowed:
                if verdict.code != "FREG_WRITE_PROTECTED":
                    raise FlashRegionError(verdict.code, verdict.region)
                if ticket is None:
                    raise FlashRegionError("FREG_WRITE_PROTECTED", verdict.region)
                self._validate_ticket(ticket)
                if region is None or not region.protected:
                    raise FlashRegionError("FREG_WRITE_PROTECTED", verdict.region)
                self._grant_unlock_locked(region.name, ticket,
                                          self.unlock_ttl, now)
            elif region is not None and region.protected and ticket is not None:
                self._validate_ticket(ticket)
                self._grant_unlock_locked(region.name, ticket,
                                          self.unlock_ttl, now)

            lease_id = "lease-%04d" % self._next_lease_seq
            while lease_id in self._leases:
                self._next_lease_seq += 1
                lease_id = "lease-%04d" % self._next_lease_seq
            self._next_lease_seq += 1

            lease = WriteLease(
                lease_id=lease_id,
                start=start,
                length=length,
                region=verdict.region,
            )
            self._leases[lease_id] = lease
            return lease

    def commit_write(self, lease_id: str, payload: bytes, *,
                     readback: bytes | None = None,
                     now: int | None = None) -> WriteReceipt:
        with self._lock:
            lease = self._leases.get(lease_id)
            if lease is None:
                raise FlashRegionError("FREG_LEASE_UNKNOWN", lease_id)
            if not isinstance(payload, bytes):
                raise FlashRegionError("FREG_REQUEST_INVALID", payload)
            if len(payload) != lease.length:
                raise FlashRegionError("FREG_LENGTH_MISMATCH", len(payload))
            if readback is None:
                readback = payload
            elif not isinstance(readback, bytes):
                raise FlashRegionError("FREG_REQUEST_INVALID", readback)

            verified = readback == payload
            digest = hashlib.sha256(payload).hexdigest()
            del self._leases[lease_id]

            if verified:
                self._counters["writes"] += 1
            else:
                self._counters["readback_failures"] += 1
                self._repair_needed.add(lease.region)
                self._attempt_backup_restore_locked(lease)

            return WriteReceipt(
                lease_id=lease.lease_id,
                start=lease.start,
                length=lease.length,
                region=lease.region,
                sha256=digest,
                verified=verified,
            )

    def unlock(self, region: str, ticket: str, *, ttl: int | None = None,
               now: int | None = None) -> UnlockRecord:
        with self._lock:
            target = self._region_by_name.get(region)
            if target is None:
                raise FlashRegionError("FREG_UNKNOWN_REGION", region)
            if not target.protected:
                raise FlashRegionError("FREG_REGION_NOT_PROTECTED", region)

            effective_ttl = self.unlock_ttl if ttl is None else ttl
            if not self._is_int(effective_ttl) or effective_ttl <= 0:
                raise FlashRegionError("FREG_UNLOCK_INVALID", effective_ttl)
            self._validate_ticket(ticket)
            return self._grant_unlock_locked(region, ticket, effective_ttl, now)

    def restore_protection(self, now: int | None = None) -> tuple[str, ...]:
        with self._lock:
            timestamp = self._now(now)
            restored: list[str] = []
            for region in self._regions:
                if not region.protected:
                    continue
                record = self._unlocks.get(region.name)
                if (record is not None and record.active
                        and record.expires_at <= timestamp):
                    self._unlocks[region.name] = UnlockRecord(
                        region=record.region,
                        ticket=record.ticket,
                        expires_at=record.expires_at,
                        active=False,
                    )
                    restored.append(region.name)
            return tuple(restored)

    def protection_state(self) -> dict:
        with self._lock:
            state: dict[str, str] = {}
            for region in self._regions:
                record = self._unlocks.get(region.name)
                unlocked = (record is not None and record.active)
                state[region.name] = (
                    "UNPROTECTED"
                    if not region.protected or unlocked
                    else "PROTECTED"
                )
            return state

    def pending_expiries(self, now: int | None = None) -> tuple[str, ...]:
        with self._lock:
            timestamp = self._now(now)
            pending: list[str] = []
            for region in self._regions:
                record = self._unlocks.get(region.name)
                if (record is not None and record.active
                        and record.expires_at <= timestamp):
                    pending.append(region.name)
            return tuple(pending)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": SNAPSHOT_VERSION,
                "flash_size": self.flash_size,
                "regions": [
                    {
                        "name": region.name,
                        "start": region.start,
                        "end": region.end,
                        "writable": region.writable,
                        "protected": region.protected,
                    }
                    for region in self._regions
                ],
                "unlocks": {
                    name: {
                        "ticket": record.ticket,
                        "expires_at": record.expires_at,
                        "active": record.active,
                    }
                    for name, record in self._unlocks.items()
                },
                "leases": {
                    lease_id: {
                        "start": lease.start,
                        "length": lease.length,
                        "region": lease.region,
                    }
                    for lease_id, lease in self._leases.items()
                },
                "stats": self._stats_locked(),
            }

    def restore(self, state: dict) -> None:
        def invalid(detail: object = None) -> FlashRegionError:
            return FlashRegionError("FREG_SNAPSHOT_INVALID", detail)

        if not isinstance(state, dict):
            raise invalid(state)
        required = {"version", "flash_size", "regions", "unlocks", "leases",
                    "stats"}
        if set(state) != required:
            raise invalid("fields")
        version = state["version"]
        if not self._is_int(version) or version != SNAPSHOT_VERSION:
            raise invalid(version)
        flash_size = state["flash_size"]
        if (not self._is_int(flash_size) or flash_size <= 0
                or flash_size != self.flash_size):
            raise invalid(flash_size)

        raw_regions = state["regions"]
        if not isinstance(raw_regions, list):
            raise invalid("regions")
        if not raw_regions or len(raw_regions) > self.max_regions:
            raise invalid("regions")

        decoded_regions: list[FlashRegion] = []
        for entry in raw_regions:
            if not isinstance(entry, dict):
                raise invalid(entry)
            if not {"name", "start", "end", "writable",
                    "protected"}.issubset(entry):
                raise invalid(entry)
            name = entry["name"]
            start = entry["start"]
            end = entry["end"]
            writable = entry["writable"]
            protected = entry["protected"]
            if (not isinstance(name, str) or not name.strip()
                    or not self._is_int(start) or not self._is_int(end)
                    or not isinstance(writable, bool)
                    or not isinstance(protected, bool)):
                raise invalid(entry)
            decoded_regions.append(FlashRegion(
                name=name,
                start=start,
                end=end,
                writable=writable,
                protected=protected,
            ))
        try:
            new_regions = self._validate_regions(decoded_regions)
        except FlashRegionError as exc:
            raise invalid(exc.detail) from exc
        region_by_name = {region.name: region for region in new_regions}

        raw_unlocks = state["unlocks"]
        if not isinstance(raw_unlocks, dict):
            raise invalid("unlocks")
        new_unlocks: dict[str, UnlockRecord] = {}
        for name, entry in raw_unlocks.items():
            if not isinstance(name, str) or name not in region_by_name:
                raise invalid(name)
            if not isinstance(entry, dict):
                raise invalid(entry)
            if "ticket" not in entry or "expires_at" not in entry:
                raise invalid(entry)
            ticket = entry["ticket"]
            expires_at = entry["expires_at"]
            active = entry.get("active", True)
            if (not isinstance(ticket, str)
                    or _TICKET_RE.fullmatch(ticket) is None
                    or not self._is_int(expires_at)
                    or not isinstance(active, bool)):
                raise invalid(entry)
            if "region" in entry and entry["region"] != name:
                raise invalid(entry)
            new_unlocks[name] = UnlockRecord(
                region=name,
                ticket=ticket,
                expires_at=expires_at,
                active=active,
            )

        raw_leases = state["leases"]
        if not isinstance(raw_leases, dict):
            raise invalid("leases")
        if len(raw_leases) > self.max_leases:
            raise invalid("leases")
        new_leases: dict[str, WriteLease] = {}
        max_lease_seq = 0
        for lease_id, entry in raw_leases.items():
            if not isinstance(lease_id, str) or not lease_id:
                raise invalid(lease_id)
            if not isinstance(entry, dict):
                raise invalid(entry)
            if not {"start", "length", "region"}.issubset(entry):
                raise invalid(entry)
            start = entry["start"]
            length = entry["length"]
            region_name = entry["region"]
            if (not self._is_int(start) or start < 0
                    or not self._is_int(length) or length <= 0
                    or not isinstance(region_name, str)
                    or region_name not in region_by_name):
                raise invalid(entry)
            if "lease_id" in entry and entry["lease_id"] != lease_id:
                raise invalid(entry)
            region = region_by_name[region_name]
            if (start < region.start
                    or start + length > region.end
                    or start + length > flash_size):
                raise invalid(entry)
            new_leases[lease_id] = WriteLease(
                lease_id=lease_id,
                start=start,
                length=length,
                region=region_name,
            )
            match = re.fullmatch(r"lease-([0-9]+)", lease_id)
            if match is not None:
                max_lease_seq = max(max_lease_seq, int(match.group(1)))

        raw_stats = state["stats"]
        if (not isinstance(raw_stats, dict)
                or set(raw_stats) != set(_STAT_KEYS)):
            raise invalid("stats")
        stats_values: dict[str, int] = {}
        for key in _STAT_KEYS:
            value = raw_stats[key]
            if not self._is_int(value) or value < 0:
                raise invalid(key)
            stats_values[key] = value

        new_counters = {
            key: stats_values[key] for key in _COUNTER_KEYS
        }
        # Every issued lease is either still active or was consumed by a
        # successful write / readback failure.  This keeps IDs monotonic
        # across a snapshot round trip without adding snapshot fields.
        derived_next = (stats_values["writes"]
                        + stats_values["readback_failures"]
                        + len(new_leases) + 1)
        new_next_lease_seq = max(derived_next, max_lease_seq + 1)
        new_counters["restores"] = stats_values["restores"] + 1

        with self._lock:
            self._regions = new_regions
            self._region_by_name = region_by_name
            self._unlocks = new_unlocks
            self._leases = new_leases
            self._next_lease_seq = new_next_lease_seq
            self._counters = new_counters
            self._repair_needed.clear()

    def stats(self) -> dict:
        with self._lock:
            return self._stats_locked()
