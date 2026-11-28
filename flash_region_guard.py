"""SPI flash region guard: table validation, write-range checks, ticketed unlock and receipts."""

from __future__ import annotations

import threading
from dataclasses import dataclass

FLASH_MAX = 0x1000000
BLOCK_SIZE = 0x1000
SNAPSHOT_VERSION = 1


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
        self._unlocks: dict[str, UnlockRecord] = {}
        self._leases: dict[str, WriteLease] = {}
        self._counters = {
            "writes": 0,
            "check_failures": 0,
            "unlocks": 0,
            "restored": 0,
            "readback_failures": 0,
            "restores": 0,
        }

    def load_regions(self, regions) -> tuple[FlashRegion, ...]:
        raise NotImplementedError

    def region_table(self) -> tuple[FlashRegion, ...]:
        raise NotImplementedError

    def region_for(self, offset: int) -> FlashRegion | None:
        raise NotImplementedError

    def check_region(self, start: int, length: int, *, now: int | None = None) -> RegionCheck:
        raise NotImplementedError

    def begin_write(self, start: int, length: int, *, ticket: str | None = None,
                    now: int | None = None) -> WriteLease:
        raise NotImplementedError

    def commit_write(self, lease_id: str, payload: bytes, *,
                     readback: bytes | None = None,
                     now: int | None = None) -> WriteReceipt:
        raise NotImplementedError

    def unlock(self, region: str, ticket: str, *, ttl: int | None = None,
               now: int | None = None) -> UnlockRecord:
        raise NotImplementedError

    def restore_protection(self, now: int | None = None) -> tuple[str, ...]:
        raise NotImplementedError

    def protection_state(self) -> dict:
        raise NotImplementedError

    def pending_expiries(self, now: int | None = None) -> tuple[str, ...]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
