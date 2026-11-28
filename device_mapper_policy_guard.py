"""Device mapper policy guard: row checks, capacity checks, atomic table swap."""

from __future__ import annotations

import threading

DEFAULT_TARGETS = ("crypt", "linear", "striped", "thin")
ROW_FIELDS = ("start", "length", "target", "params")
SECTOR_ALIGNMENT = 8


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

    def allowed_targets(self):
        raise NotImplementedError

    def register_device(self, dev, tenant, sectors):
        raise NotImplementedError

    def capacity(self, dev):
        raise NotImplementedError

    def state(self, dev):
        raise NotImplementedError

    def devices_for(self, tenant):
        raise NotImplementedError

    def validate_rows(self, rows):
        raise NotImplementedError

    def load_table(self, dev, rows):
        raise NotImplementedError

    def pending_table(self, dev):
        raise NotImplementedError

    def active_table(self, dev):
        raise NotImplementedError

    def suspend(self, dev):
        raise NotImplementedError

    def resume(self, dev):
        raise NotImplementedError

    def snapshot(self):
        raise NotImplementedError

    def restore(self, state):
        raise NotImplementedError

    def stats(self):
        raise NotImplementedError
