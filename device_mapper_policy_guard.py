"""Device mapper policy guard: row checks, capacity checks, atomic table swap."""

from __future__ import annotations

import copy
import threading

DEFAULT_TARGETS = ("crypt", "linear", "striped", "thin")
ROW_FIELDS = ("start", "length", "target", "params")
SECTOR_ALIGNMENT = 8
STATS_FIELDS = ("loads", "suspends", "resumes", "refusals")
DEVICE_FIELDS = ("tenant", "sectors", "state", "active", "pending")
DEVICE_STATES = ("empty", "active", "suspended")


class TableError(ValueError):
    """Raised when a mapping table is refused."""

    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


class DeviceMapperPolicyGuard:
    """Validate mapping tables and switch inactive tables atomically."""

    def __init__(self, *, max_devices_per_tenant=4, allowed_targets=DEFAULT_TARGETS):
        self.max_devices_per_tenant = max_devices_per_tenant
        self._allowed = tuple(allowed_targets)
        self._lock = threading.RLock()
        self._devices = {}
        self._tenants = {}
        self._stats = {name: 0 for name in STATS_FIELDS}

    def _refuse(self, code, detail=None):
        self._stats["refusals"] += 1
        raise TableError(code, detail)

    @staticmethod
    def _is_int(value):
        return isinstance(value, int) and not isinstance(value, bool)

    def _require_device(self, dev):
        record = self._devices.get(dev)
        if record is None:
            self._refuse("DM_DEVICE_UNKNOWN", f"device {dev!r} is not registered")
        return record

    def allowed_targets(self):
        with self._lock:
            return self._allowed

    def register_device(self, dev, tenant, sectors):
        with self._lock:
            if dev in self._devices:
                self._refuse("DM_DEVICE_EXISTS", f"device {dev!r} already registered")
            if not self._is_int(sectors) or sectors < 0:
                self._refuse("DM_ROW_INVALID", "device capacity must be a non-negative integer")
            owned = self._tenants.setdefault(tenant, [])
            if len(owned) >= self.max_devices_per_tenant:
                self._refuse(
                    "DM_DEVICE_LIMIT",
                    f"tenant {tenant!r} already has {len(owned)} device(s)",
                )
            self._devices[dev] = {
                "tenant": tenant,
                "sectors": sectors,
                "state": "empty",
                "active": (),
                "pending": (),
            }
            owned.append(dev)

    def capacity(self, dev):
        with self._lock:
            return self._require_device(dev)["sectors"]

    def state(self, dev):
        with self._lock:
            return self._require_device(dev)["state"]

    def devices_for(self, tenant):
        with self._lock:
            return tuple(self._tenants.get(tenant, ()))

    def validate_rows(self, rows):
        with self._lock:
            if not isinstance(rows, (list, tuple)) or len(rows) == 0:
                self._refuse("DM_ROW_INVALID", "table must contain at least one row")

            normalized = []
            expected_start = 0
            for index, row in enumerate(rows):
                if not isinstance(row, dict):
                    self._refuse("DM_ROW_INVALID", f"row {index} is not a mapping")
                missing = [field for field in ROW_FIELDS if field not in row]
                if missing:
                    self._refuse(
                        "DM_ROW_INVALID",
                        f"row {index} missing field(s): {', '.join(missing)}",
                    )

                start = row["start"]
                length = row["length"]
                target = row["target"]

                if not self._is_int(start) or start < 0:
                    self._refuse("DM_ROW_INVALID", f"row {index} has an invalid start sector")
                if not self._is_int(length) or length <= 0:
                    self._refuse("DM_ROW_INVALID", f"row {index} has an invalid length")
                if start != expected_start:
                    self._refuse(
                        "DM_ROW_INVALID",
                        f"row {index} starts at {start}, expected {expected_start}",
                    )
                if length % SECTOR_ALIGNMENT != 0:
                    self._refuse(
                        "DM_ROW_INVALID",
                        f"row {index} length {length} is not aligned to {SECTOR_ALIGNMENT}",
                    )
                if not isinstance(target, str) or target not in self._allowed:
                    self._refuse(
                        "DM_TARGET_NOT_ALLOWED",
                        f"target {target!r} is not in the whitelist",
                    )

                normalized.append(
                    {
                        "start": start,
                        "length": length,
                        "target": target,
                        "params": row["params"],
                    }
                )
                expected_start = start + length

            return tuple(normalized)

    def load_table(self, dev, rows):
        with self._lock:
            record = self._require_device(dev)
            table = self.validate_rows(rows)
            total = sum(row["length"] for row in table)
            current = sum(row["length"] for row in record["active"])
            if total < current:
                self._refuse(
                    "DM_SHRINK_REFUSED",
                    f"new table covers {total} sectors, active table covers "
                    f"{current}; resize the upper filesystem first",
                )
            record["pending"] = table
            self._stats["loads"] += 1
            return total

    def pending_table(self, dev):
        with self._lock:
            return copy.deepcopy(self._require_device(dev)["pending"])

    def active_table(self, dev):
        with self._lock:
            return copy.deepcopy(self._require_device(dev)["active"])

    def suspend(self, dev):
        with self._lock:
            record = self._require_device(dev)
            if not record["active"]:
                self._refuse("DM_NO_ACTIVE_TABLE", f"device {dev!r} has no active table")
            record["state"] = "suspended"
            self._stats["suspends"] += 1

    def resume(self, dev):
        with self._lock:
            record = self._require_device(dev)
            if record["pending"]:
                record["active"] = record["pending"]
                record["pending"] = ()
                record["state"] = "active"
            elif record["active"]:
                record["state"] = "active"
            self._stats["resumes"] += 1
            return sum(row["length"] for row in record["active"])

    def snapshot(self):
        with self._lock:
            return {
                "devices": copy.deepcopy(self._devices),
                "stats": copy.deepcopy(self._stats),
            }

    def _build_restore(self, state):
        if not isinstance(state, dict) or set(state) != {"devices", "stats"}:
            self._refuse("DM_SNAPSHOT_INVALID", "snapshot must contain devices and stats")

        raw_devices = state["devices"]
        raw_stats = state["stats"]
        if not isinstance(raw_devices, dict) or not isinstance(raw_stats, dict):
            self._refuse("DM_SNAPSHOT_INVALID", "devices and stats must be mappings")
        if set(raw_stats) != set(STATS_FIELDS) or not all(
            self._is_int(value) and value >= 0 for value in raw_stats.values()
        ):
            self._refuse("DM_SNAPSHOT_INVALID", "stats counters are malformed")

        devices = {}
        tenants = {}
        for dev, record in raw_devices.items():
            if not isinstance(dev, str) or not isinstance(record, dict):
                self._refuse("DM_SNAPSHOT_INVALID", f"device {dev!r} entry is malformed")
            if set(record) != set(DEVICE_FIELDS):
                self._refuse("DM_SNAPSHOT_INVALID", f"device {dev!r} has malformed fields")

            tenant = record["tenant"]
            sectors = record["sectors"]
            device_state = record["state"]
            active = record["active"]
            pending = record["pending"]

            if not isinstance(tenant, str):
                self._refuse("DM_SNAPSHOT_INVALID", f"device {dev!r} has a malformed tenant")
            if not self._is_int(sectors) or sectors < 0:
                self._refuse("DM_SNAPSHOT_INVALID", f"device {dev!r} has a malformed capacity")
            if device_state not in DEVICE_STATES:
                self._refuse("DM_SNAPSHOT_INVALID", f"device {dev!r} has a malformed state")
            if not isinstance(active, tuple) or not isinstance(pending, tuple):
                self._refuse("DM_SNAPSHOT_INVALID", f"device {dev!r} tables must be tuples")
            if device_state == "empty" and (active or pending):
                self._refuse("DM_SNAPSHOT_INVALID", f"device {dev!r} state/table mismatch")
            if device_state in ("active", "suspended") and not active:
                self._refuse("DM_SNAPSHOT_INVALID", f"device {dev!r} state/table mismatch")
            for label, table in (("active", active), ("pending", pending)):
                for row in table:
                    if not isinstance(row, dict) or any(
                        field not in row for field in ROW_FIELDS
                    ):
                        self._refuse(
                            "DM_SNAPSHOT_INVALID",
                            f"device {dev!r} {label} table has a malformed row",
                        )

            devices[dev] = {
                "tenant": tenant,
                "sectors": sectors,
                "state": device_state,
                "active": copy.deepcopy(active),
                "pending": copy.deepcopy(pending),
            }
            tenants.setdefault(tenant, []).append(dev)

        return devices, tenants, copy.deepcopy(raw_stats)

    def restore(self, state):
        with self._lock:
            devices, tenants, stats = self._build_restore(state)
            self._devices = devices
            self._tenants = tenants
            self._stats = stats

    def stats(self):
        with self._lock:
            return copy.deepcopy(self._stats)
