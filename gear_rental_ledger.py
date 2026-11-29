"""Gear rental ledger: deposit escrow, daily rent, renewals and overdue confiscation."""

from __future__ import annotations

import copy
import threading
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta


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
    start_durability: int = 0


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

    _STATS_KEYS = ("registered", "rented", "renewed", "returned",
                   "confiscated", "rent_collected")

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
        self._gears: dict[str, Gear] = {}
        self._leases: dict[str, Lease] = {}
        self._balances: dict[str, int] = {}
        self._requests: dict[str, Lease] = {}
        self._stats: dict[str, int] = {key: 0 for key in self._STATS_KEYS}

    @staticmethod
    def _is_positive_int(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value > 0

    @staticmethod
    def _prepaid_days(days: int) -> int:
        # Prepaid rent bills the first day at the daily rate and any further
        # days per started two-day block (1->1, 2->3, 3->3, 4->5, ...).
        return days if days % 2 else days + 1

    @staticmethod
    def _parse_time(value: object) -> datetime:
        if not isinstance(value, str):
            raise RentalError("GEAR_INVALID", value)
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            raise RentalError("GEAR_INVALID", value) from None
        if parsed.tzinfo is None:
            raise RentalError("GEAR_INVALID", value)
        return parsed

    def credit(self, player: str, amount: int) -> int:
        with self._lock:
            if not isinstance(player, str) or not player.strip():
                raise RentalError("GEAR_INVALID", player)
            if not isinstance(amount, int) or isinstance(amount, bool):
                raise RentalError("GEAR_INVALID", amount)
            self._balances[player] = self._balances.get(player, 0) + amount
            return self._balances[player]

    def balance(self, player: str) -> int:
        with self._lock:
            return self._balances.get(player, 0)

    def register_gear(self, *, gear_id: str, owner: str,
                      durability: int = 100) -> Gear:
        with self._lock:
            if not isinstance(gear_id, str) or not gear_id.strip():
                raise RentalError("GEAR_INVALID", gear_id)
            if not isinstance(owner, str) or not owner.strip():
                raise RentalError("GEAR_INVALID", owner)
            if gear_id in self._gears:
                raise RentalError("GEAR_DUPLICATE", gear_id)
            if (not isinstance(durability, int) or isinstance(durability, bool)
                    or not 1 <= durability <= self.max_durability):
                raise RentalError("GEAR_INVALID", durability)
            gear = Gear(gear_id=gear_id, owner=owner, durability=durability,
                        max_durability=self.max_durability, status="available")
            self._gears[gear_id] = gear
            self._stats["registered"] += 1
            return gear

    def gear(self, gear_id: str) -> Gear:
        with self._lock:
            gear = self._gears.get(gear_id)
            if gear is None:
                raise RentalError("GEAR_UNKNOWN", gear_id)
            return gear

    def quote(self, *, gear_id: str, days: int) -> Quote:
        with self._lock:
            if gear_id not in self._gears:
                raise RentalError("GEAR_UNKNOWN", gear_id)
            if not self._is_positive_int(days):
                raise RentalError("GEAR_INVALID", days)
            return Quote(gear_id=gear_id, days=days,
                         rent_total=days * self.daily_rent,
                         deposit_total=self.deposit)

    def rent(self, *, request_id: str, gear_id: str, renter: str, days: int,
             now: str) -> Lease:
        with self._lock:
            if request_id in self._requests:
                return self._requests[request_id]
            gear = self._gears.get(gear_id)
            if gear is None:
                raise RentalError("GEAR_UNKNOWN", gear_id)
            if not self._is_positive_int(days):
                raise RentalError("GEAR_INVALID", days)
            if not isinstance(renter, str) or not renter.strip():
                raise RentalError("GEAR_INVALID", renter)
            if renter == gear.owner:
                raise RentalError("GEAR_INVALID", "owner cannot rent own gear")
            if gear.status != "available":
                raise RentalError("GEAR_BUSY", gear_id)
            active = sum(1 for lease in self._leases.values()
                         if lease.status == "active")
            if active >= self.max_leases:
                raise RentalError("GEAR_CAPACITY", self.max_leases)
            rented_at = self._parse_time(now)
            rent_total = self._prepaid_days(days) * self.daily_rent
            total = rent_total + self.deposit
            if self._balances.get(renter, 0) < total:
                raise RentalError("GEAR_INSUFFICIENT", renter)
            due_at = rented_at + timedelta(days=days)
            lease = Lease(lease_id=request_id, gear_id=gear_id, renter=renter,
                          owner=gear.owner, days=days,
                          rented_at=rented_at.isoformat(),
                          due_at=due_at.isoformat(), deposit=self.deposit,
                          rent_paid=rent_total, renewal_count=0,
                          status="active", start_durability=gear.durability)
            self._balances[renter] -= total
            self._balances[gear.owner] = (self._balances.get(gear.owner, 0)
                                          + rent_total)
            self._gears[gear_id] = replace(gear, status="rented")
            self._leases[lease.lease_id] = lease
            self._requests[request_id] = lease
            self._stats["rented"] += 1
            self._stats["rent_collected"] += rent_total
            return lease

    def renew(self, *, request_id: str, lease_id: str, days: int,
              now: str) -> Lease:
        with self._lock:
            if request_id in self._requests:
                return self._requests[request_id]
            lease = self._leases.get(lease_id)
            if lease is None:
                raise RentalError("GEAR_UNKNOWN", lease_id)
            if lease.status != "active":
                raise RentalError("GEAR_NOT_ACTIVE", lease_id)
            if not self._is_positive_int(days):
                raise RentalError("GEAR_INVALID", days)
            if lease.renewal_count >= self.max_renewals:
                raise RentalError("GEAR_RENEWAL_LIMIT", lease_id)
            self._parse_time(now)
            rent_total = days * self.daily_rent
            if self._balances.get(lease.renter, 0) < rent_total:
                raise RentalError("GEAR_INSUFFICIENT", lease.renter)
            due_at = datetime.fromisoformat(lease.due_at) + timedelta(days=days)
            updated = replace(lease, due_at=due_at.isoformat(),
                              rent_paid=lease.rent_paid + rent_total,
                              renewal_count=lease.renewal_count + 1)
            self._balances[lease.renter] -= rent_total
            self._balances[lease.owner] = (self._balances.get(lease.owner, 0)
                                           + rent_total)
            self._leases[lease_id] = updated
            self._requests[request_id] = updated
            self._stats["renewed"] += 1
            self._stats["rent_collected"] += rent_total
            return updated

    def return_gear(self, *, lease_id: str, now: str) -> ReturnResult:
        with self._lock:
            lease = self._leases.get(lease_id)
            if lease is None:
                raise RentalError("GEAR_UNKNOWN", lease_id)
            if lease.status != "active":
                raise RentalError("GEAR_NOT_ACTIVE", lease_id)
            moment = self._parse_time(now)
            rented_at = datetime.fromisoformat(lease.rented_at)
            due_at = datetime.fromisoformat(lease.due_at)
            elapsed_days = max(0, (moment - rented_at).days)
            overdue_days = max(0, (moment - due_at).days)
            overdue_fee = min(lease.deposit, overdue_days * self.daily_rent)
            gear = self._gears[lease.gear_id]
            wear = max(0, lease.start_durability - gear.durability)
            maintenance_fee = min(lease.deposit - overdue_fee,
                                  wear * self.maintenance_per_point)
            forfeited = overdue_fee + maintenance_fee
            deposit_returned = lease.deposit - forfeited
            self._balances[lease.renter] = (self._balances.get(lease.renter, 0)
                                            + deposit_returned)
            self._balances[lease.owner] = (self._balances.get(lease.owner, 0)
                                           + forfeited)
            self._gears[lease.gear_id] = replace(gear, status="available",
                                                 owner=lease.owner)
            self._leases[lease_id] = replace(lease, status="returned")
            self._stats["returned"] += 1
            self._stats["rent_collected"] += overdue_fee
            return ReturnResult(lease_id=lease_id, status="returned",
                                elapsed_days=elapsed_days,
                                overdue_days=overdue_days,
                                deposit_returned=deposit_returned,
                                deposit_forfeited=forfeited,
                                maintenance_fee=maintenance_fee)

    def settle_overdue(self, *, lease_id: str, now: str) -> OverdueResult:
        with self._lock:
            lease = self._leases.get(lease_id)
            if lease is None:
                raise RentalError("GEAR_UNKNOWN", lease_id)
            if lease.status == "confiscated":
                gear = self._gears[lease.gear_id]
                return OverdueResult(lease_id=lease_id, status="confiscated",
                                     deposit_forfeited=lease.deposit,
                                     gear_status=gear.status, duplicate=True)
            if lease.status != "active":
                raise RentalError("GEAR_NOT_ACTIVE", lease_id)
            moment = self._parse_time(now)
            due_at = datetime.fromisoformat(lease.due_at)
            if moment <= due_at + timedelta(days=self.grace_days):
                raise RentalError("GEAR_NOT_OVERDUE", lease_id)
            gear = self._gears[lease.gear_id]
            self._balances[lease.owner] = (self._balances.get(lease.owner, 0)
                                           + lease.deposit)
            self._gears[lease.gear_id] = replace(gear, status="damaged")
            self._leases[lease_id] = replace(lease, status="confiscated")
            self._stats["confiscated"] += 1
            return OverdueResult(lease_id=lease_id, status="confiscated",
                                 deposit_forfeited=lease.deposit,
                                 gear_status="damaged")

    def apply_wear(self, *, gear_id: str, points: int) -> int:
        with self._lock:
            gear = self._gears.get(gear_id)
            if gear is None:
                raise RentalError("GEAR_UNKNOWN", gear_id)
            if not self._is_positive_int(points):
                raise RentalError("GEAR_INVALID", points)
            if gear.status != "rented":
                raise RentalError("GEAR_NOT_RENTED", gear_id)
            durability = max(0, gear.durability - points)
            self._gears[gear_id] = replace(gear, durability=durability)
            return durability

    def lease(self, lease_id: str) -> Lease:
        with self._lock:
            lease = self._leases.get(lease_id)
            if lease is None:
                raise RentalError("GEAR_UNKNOWN", lease_id)
            return lease

    def active_leases(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(lease_id for lease_id, lease in self._leases.items()
                         if lease.status == "active")

    def snapshot(self) -> dict:
        with self._lock:
            return copy.deepcopy({
                "version": 1,
                "gears": {gear_id: asdict(gear)
                          for gear_id, gear in self._gears.items()},
                "leases": {lease_id: asdict(lease)
                           for lease_id, lease in self._leases.items()},
                "balances": dict(self._balances),
                "requests": {request_id: asdict(lease)
                             for request_id, lease in self._requests.items()},
                "stats": dict(self._stats),
            })

    def restore(self, state: dict) -> None:
        with self._lock:
            if not isinstance(state, dict) or state.get("version") != 1:
                raise RentalError("GEAR_SNAPSHOT_INVALID", state)
            gears = state.get("gears")
            leases = state.get("leases")
            balances = state.get("balances")
            requests = state.get("requests")
            stats = state.get("stats")
            for section in (gears, leases, balances, requests, stats):
                if not isinstance(section, dict):
                    raise RentalError("GEAR_SNAPSHOT_INVALID", state)
            if (any(key not in stats for key in self._STATS_KEYS)
                    or any(not isinstance(stats[key], int)
                           or isinstance(stats[key], bool)
                           for key in self._STATS_KEYS)):
                raise RentalError("GEAR_SNAPSHOT_INVALID", state)
            if any(not isinstance(player, str)
                   or not isinstance(amount, int)
                   or isinstance(amount, bool)
                   for player, amount in balances.items()):
                raise RentalError("GEAR_SNAPSHOT_INVALID", state)
            try:
                new_gears = {gear_id: Gear(**record)
                             for gear_id, record in gears.items()}
                new_leases = {lease_id: Lease(**record)
                              for lease_id, record in leases.items()}
                new_requests = {request_id: Lease(**record)
                                for request_id, record in requests.items()}
            except (TypeError, ValueError, AttributeError):
                raise RentalError("GEAR_SNAPSHOT_INVALID", state) from None
            if any(not isinstance(gear_id, str) for gear_id in new_gears):
                raise RentalError("GEAR_SNAPSHOT_INVALID", state)
            self._gears = new_gears
            self._leases = new_leases
            self._balances = dict(balances)
            self._requests = new_requests
            self._stats = {key: stats[key] for key in self._STATS_KEYS}

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
