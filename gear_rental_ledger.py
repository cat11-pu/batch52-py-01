"""Gear rental ledger: deposit escrow, daily rent, renewals and overdue confiscation."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class RentalError(ValueError):
    """Raised when a rental operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Gear:
    gear_id: str
    owner: str
    durability: int
    max_durability: int
    status: str


@dataclass(frozen=True)
class Quote:
    gear_id: str
    days: int
    rent_total: int
    deposit_total: int


@dataclass(frozen=True)
class Lease:
    lease_id: str
    gear_id: str
    renter: str
    owner: str
    days: int
    rented_at: str
    due_at: str
    deposit: int
    rent_paid: int
    renewal_count: int
    status: str


@dataclass(frozen=True)
class ReturnResult:
    lease_id: str
    status: str
    elapsed_days: int
    overdue_days: int
    deposit_returned: int
    deposit_forfeited: int
    maintenance_fee: int
    duplicate: bool = False


@dataclass(frozen=True)
class OverdueResult:
    lease_id: str
    status: str
    deposit_forfeited: int
    gear_status: str
    duplicate: bool = False


class GearRentalLedger:
    """Track gear leases, prepaid rent, deposits and overdue confiscation."""

    def __init__(self, *, daily_rent: int = 50, deposit: int = 200,
                 grace_days: int = 1, max_renewals: int = 2,
                 maintenance_per_point: int = 5, max_leases: int = 16,
                 max_durability: int = 100) -> None:
        self.daily_rent = daily_rent
        self.deposit = deposit
        self.grace_days = grace_days
        self.max_renewals = max_renewals
        self.maintenance_per_point = maintenance_per_point
        self.max_leases = max_leases
        self.max_durability = max_durability
        self._lock = threading.RLock()

    def credit(self, player: str, amount: int) -> int:
        raise NotImplementedError

    def balance(self, player: str) -> int:
        raise NotImplementedError

    def register_gear(self, *, gear_id: str, owner: str,
                      durability: int = 100) -> Gear:
        raise NotImplementedError

    def gear(self, gear_id: str) -> Gear:
        raise NotImplementedError

    def quote(self, *, gear_id: str, days: int) -> Quote:
        raise NotImplementedError

    def rent(self, *, request_id: str, gear_id: str, renter: str, days: int,
             now: str) -> Lease:
        raise NotImplementedError

    def renew(self, *, request_id: str, lease_id: str, days: int,
              now: str) -> Lease:
        raise NotImplementedError

    def return_gear(self, *, lease_id: str, now: str) -> ReturnResult:
        raise NotImplementedError

    def settle_overdue(self, *, lease_id: str, now: str) -> OverdueResult:
        raise NotImplementedError

    def apply_wear(self, *, gear_id: str, points: int) -> int:
        raise NotImplementedError

    def lease(self, lease_id: str) -> Lease:
        raise NotImplementedError

    def active_leases(self) -> tuple[str, ...]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
