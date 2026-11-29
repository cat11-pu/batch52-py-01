"""SSDP discovery proxy: M-SEARCH parsing, response caching, LOCATION checks."""

from __future__ import annotations

import copy
import ipaddress
import threading
from collections import deque
from urllib.parse import urlsplit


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
        self.subnets = tuple(ipaddress.ip_network(str(net), strict=False)
                             for net in subnets)
        self.schemes = tuple(str(scheme).lower() for scheme in schemes)
        self.age_cap = age_cap
        self.limit = limit
        self.window = window
        self.cache_cap = cache_cap
        self._lock = threading.RLock()
        # key: (usn.lower(), st.lower()) -> cached entry, including expiry.
        self._cache: dict[tuple[str, str], dict] = {}
        # src -> deque[timestamps] of accepted M-SEARCH requests.
        self._search_log: dict[str, deque] = {}
        self._stats = {"searches": 0, "rate_limited": 0,
                       "registered": 0, "expired": 0}

    @staticmethod
    def _entry_key(usn: str, st: str) -> tuple[str, str]:
        return str(usn).lower(), str(st).lower()

    def _public_entry(self, entry: dict) -> dict:
        return {key: value for key, value in entry.items()
                if key != "expires_at"}

    def parse_search(self, *, src, raw):
        """Validate an M-SEARCH datagram and return its header fields."""
        if not isinstance(raw, (str, bytes)):
            raise SsdpGuardError("SSDP_SEARCH", "raw must be text")
        if isinstance(raw, bytes):
            try:
                text = raw.decode("utf-8", errors="strict")
            except UnicodeDecodeError as exc:
                raise SsdpGuardError("SSDP_SEARCH", "undecodable request") from exc
        else:
            text = raw

        lines = text.split("\r\n")
        if len(lines) < 2 or lines[-1] != "" or lines[-2] != "":
            raise SsdpGuardError("SSDP_SEARCH", "malformed line ending")

        request_line = lines[0].rstrip()
        if request_line != "M-SEARCH * HTTP/1.1":
            raise SsdpGuardError("SSDP_SEARCH", "bad request line")

        headers = {}
        for line in lines[1:-2]:
            if line == "":
                raise SsdpGuardError("SSDP_SEARCH", "blank header line")
            if ":" not in line:
                raise SsdpGuardError("SSDP_SEARCH", "malformed header line")
            name, _, value = line.partition(":")
            if name.strip() == "":
                raise SsdpGuardError("SSDP_SEARCH", "empty header name")
            headers[name.strip().lower()] = value.strip()

        man = headers.get("man", "")
        if len(man) >= 2 and man.startswith('"') and man.endswith('"'):
            man = man[1:-1]
        if man.lower() != "ssdp:discover":
            raise SsdpGuardError("SSDP_SEARCH", "MAN must be ssdp:discover")

        mx_raw = headers.get("mx", "")
        try:
            mx = int(mx_raw)
        except (TypeError, ValueError):
            raise SsdpGuardError("SSDP_SEARCH", "MX must be an integer")
        if not 1 <= mx <= 5:
            raise SsdpGuardError("SSDP_SEARCH", "MX out of 1..5 range")

        st = headers.get("st", "")
        if st == "":
            raise SsdpGuardError("SSDP_SEARCH", "ST is required")

        host = headers.get("host", "")
        if host == "":
            raise SsdpGuardError("SSDP_SEARCH", "HOST is required")

        return {"mx": mx, "man": man, "st": st, "host": host}

    def allow_search(self, *, src, now):
        """Sliding-window per-source rate limit for M-SEARCH datagrams."""
        source = str(src)
        with self._lock:
            bucket = self._search_log.setdefault(source, deque())
            cutoff = now - self.window
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.limit:
                self._stats["rate_limited"] += 1
                raise SsdpGuardError("SSDP_RATE", source)
            bucket.append(now)
            self._stats["searches"] += 1

    def _check_location(self, location) -> None:
        """Allow only http(s)-scheme LOCATIONs inside the configured subnets."""
        if not isinstance(location, str) or not location:
            raise SsdpGuardError("SSDP_LOCATION", "location must be text")
        try:
            parsed = urlsplit(location)
        except ValueError as exc:
            raise SsdpGuardError("SSDP_LOCATION", "unparseable location") from exc
        if parsed.scheme.lower() not in self.schemes:
            raise SsdpGuardError("SSDP_LOCATION", "scheme not allowed")
        host = parsed.hostname
        if not host:
            raise SsdpGuardError("SSDP_LOCATION", "location has no host")
        try:
            address = ipaddress.ip_address(host)
        except ValueError as exc:
            # No DNS resolution: hostnames cannot be proven local.
            raise SsdpGuardError("SSDP_LOCATION", "host is not an IP") from exc
        if not any(address in network for network in self.subnets):
            raise SsdpGuardError("SSDP_LOCATION", "host outside local subnets")

    @staticmethod
    def _coerce_max_age(max_age):
        if isinstance(max_age, bool) or not isinstance(max_age, int):
            raise SsdpGuardError("SSDP_MAXAGE", "max_age must be an integer")
        if max_age <= 0:
            raise SsdpGuardError("SSDP_MAXAGE", "max_age must be positive")
        return max_age

    def _upsert(self, *, usn, st, location, max_age, now) -> dict:
        key = self._entry_key(usn, st)
        entry = {
            "usn": usn,
            "st": st,
            "location": location,
            "max_age": max_age,
            "expires_at": now + max_age,
        }
        self._cache[key] = entry
        self._evict_earliest()
        return self._public_entry(entry)

    def _evict_earliest(self) -> None:
        while len(self._cache) > self.cache_cap:
            oldest_key = min(self._cache,
                             key=lambda item:
                             (self._cache[item]["expires_at"], item))
            del self._cache[oldest_key]

    def register_response(self, *, usn, st, location, max_age, src, now,
                          target=None):
        """Vet and cache a unicast/multicast SSDP response entry."""
        max_age = self._coerce_max_age(max_age)
        with self._lock:
            # Source check happens before anything touches the cache.
            if target is not None and str(src) != str(target):
                return None
            self._check_location(location)
            capped = min(max_age, self.age_cap)
            entry = self._upsert(usn=usn, st=st, location=location,
                                 max_age=capped, now=now)
            self._stats["registered"] += 1
            return entry

    def notify(self, *, usn, st, location, max_age, nts, src, now, target=None):
        """Apply ssdp:alive / ssdp:byebye NOTIFY lifecycle events."""
        with self._lock:
            if target is not None and str(src) != str(target):
                return None
            nts_value = str(nts).lower()
            if nts_value == "ssdp:byebye":
                removed = 0
                for key in [key for key in self._cache if key[0] == str(usn).lower()]:
                    del self._cache[key]
                    removed += 1
                return {"removed": removed}
            if nts_value != "ssdp:alive":
                raise SsdpGuardError("SSDP_NOTIFY", "unsupported NTS")

            max_age = self._coerce_max_age(max_age)
            capped = min(max_age, self.age_cap)
            matching = [entry for entry in self._cache.values()
                        if entry["usn"].lower() == str(usn).lower()]
            if matching:
                # Same-USN NOTIFY shortens the lifetime, never extends it.
                effective = min(capped,
                                min(entry["max_age"] for entry in matching))
            else:
                self._check_location(location)
                effective = capped
            entry = self._upsert(usn=usn, st=st, location=location,
                                 max_age=effective, now=now)
            self._stats["registered"] += 1
            return entry

    def fetch_description(self, *, usn, now):
        """Return the vetted LOCATION for a USN; redirects are never followed."""
        with self._lock:
            for entry in self._cache.values():
                if entry["usn"] == usn and entry["expires_at"] > now:
                    return self._public_entry(entry)
            raise SsdpGuardError("SSDP_NOT_FOUND", usn)

    def devices(self, now):
        with self._lock:
            live = [self._public_entry(entry) for entry in self._cache.values()
                    if entry["expires_at"] > now]
            live.sort(key=lambda entry: (entry["usn"], entry["st"]))
            return live

    def cache_size(self):
        with self._lock:
            return len(self._cache)

    def expire_cache(self, now):
        with self._lock:
            stale = [key for key, entry in self._cache.items()
                     if entry["expires_at"] <= now]
            for key in stale:
                del self._cache[key]
            self._stats["expired"] += len(stale)
            return len(stale)

    def stats(self):
        with self._lock:
            return dict(self._stats)

    def snapshot(self):
        with self._lock:
            return {
                "version": 1,
                "cache": copy.deepcopy({
                    "|".join(key): dict(entry)
                    for key, entry in self._cache.items()
                }),
                "search_log": copy.deepcopy({
                    source: list(timestamps)
                    for source, timestamps in self._search_log.items()
                }),
                "stats": copy.deepcopy(self._stats),
            }

    @staticmethod
    def _require_int(value) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    def _parse_snapshot(self, state):
        if not isinstance(state, dict):
            raise SsdpGuardError("SSDP_SNAPSHOT", "state must be a mapping")
        if state.get("version") != 1:
            raise SsdpGuardError("SSDP_SNAPSHOT", "unsupported version")
        if not set(state) >= {"version", "cache", "search_log", "stats"}:
            raise SsdpGuardError("SSDP_SNAPSHOT", "missing snapshot fields")

        cache_state = state["cache"]
        log_state = state["search_log"]
        stats_state = state["stats"]
        if not isinstance(cache_state, dict) or not isinstance(log_state, dict):
            raise SsdpGuardError("SSDP_SNAPSHOT", "bad container type")
        if not isinstance(stats_state, dict):
            raise SsdpGuardError("SSDP_SNAPSHOT", "bad stats type")
        if not set(stats_state) >= {"searches", "rate_limited",
                                    "registered", "expired"}:
            raise SsdpGuardError("SSDP_SNAPSHOT", "stats fields incomplete")
        if not all(self._require_int(value) for value in stats_state.values()):
            raise SsdpGuardError("SSDP_SNAPSHOT", "stats values must be ints")

        cache: dict[tuple[str, str], dict] = {}
        for raw_key, entry in cache_state.items():
            if not isinstance(raw_key, str) or "|" not in raw_key:
                raise SsdpGuardError("SSDP_SNAPSHOT", "bad cache key")
            if not isinstance(entry, dict):
                raise SsdpGuardError("SSDP_SNAPSHOT", "bad cache entry")
            if not set(entry) >= {"usn", "st", "location",
                                  "max_age", "expires_at"}:
                raise SsdpGuardError("SSDP_SNAPSHOT", "cache entry incomplete")
            usn_key, st_key = raw_key.split("|", 1)
            cache[(usn_key, st_key)] = dict(entry)

        search_log: dict[str, deque] = {}
        for source, timestamps in log_state.items():
            if not isinstance(source, str) or not isinstance(timestamps, list):
                raise SsdpGuardError("SSDP_SNAPSHOT", "bad search log")
            if not all(self._require_int(timestamp)
                       or isinstance(timestamp, float)
                       for timestamp in timestamps):
                raise SsdpGuardError("SSDP_SNAPSHOT", "bad log timestamp")
            search_log[source] = deque(timestamps)

        return cache, search_log, dict(stats_state)

    def restore(self, state):
        with self._lock:
            cache, search_log, stats = self._parse_snapshot(state)
            self._cache = copy.deepcopy(cache)
            self._search_log = copy.deepcopy(search_log)
            self._stats = copy.deepcopy(stats)
