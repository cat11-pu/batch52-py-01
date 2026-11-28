"""SSDP discovery proxy: M-SEARCH parsing, response caching, LOCATION checks."""

from __future__ import annotations

import threading


class SsdpGuardError(ValueError):
    """Raised when an SSDP discovery step is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class SsdpDiscoveryGuard:
    """Cache SSDP responses for an IoT gateway and vet description locations."""

    def __init__(self, *, subnets=("192.168.0.0/16", "10.0.0.0/8"),
                 schemes=("http",), age_cap: int = 1800, limit: int = 3,
                 window: int = 10, cache_cap: int = 256) -> None:
        self.subnets = tuple(subnets)
        self.schemes = tuple(schemes)
        self.age_cap = age_cap
        self.limit = limit
        self.window = window
        self.cache_cap = cache_cap
        self._lock = threading.RLock()

    def parse_search(self, *, src, raw):
        raise NotImplementedError

    def allow_search(self, *, src, now):
        raise NotImplementedError

    def register_response(self, *, usn, st, location, max_age, src, now,
                          target=None):
        raise NotImplementedError

    def notify(self, *, usn, st, location, max_age, nts, src, now, target=None):
        raise NotImplementedError

    def fetch_description(self, *, usn, now):
        raise NotImplementedError

    def devices(self, now):
        raise NotImplementedError

    def cache_size(self):
        raise NotImplementedError

    def expire_cache(self, now):
        raise NotImplementedError

    def stats(self):
        raise NotImplementedError

    def snapshot(self):
        raise NotImplementedError

    def restore(self, state):
        raise NotImplementedError
