"""UDP reflection mitigation: request/response pairing, amplification ratio, bans."""

from __future__ import annotations

import copy
import ipaddress
import math
import secrets
import threading
from collections.abc import Mapping
from fractions import Fraction
from numbers import Integral, Real


# UDP services which are commonly abused by reflection/amplification attacks.
_SERVICE_PORTS = {
    "chargen": 19,
    "cldap": 389,
    "dns": 53,
    "mdns": 5353,
    "memcached": 11211,
    "netbios": 137,
    "ntp": 123,
    "quic": 443,
    "snmp": 161,
    "ssdp": 1900,
    "tftp": 69,
}

_STAT_KEYS = ("requests", "responses", "dropped", "allowed")
_PAIR_FIELDS = (
    "src", "dst", "sport", "dport", "service", "req_bytes", "expires_at"
)


class UdpReflectionError(ValueError):
    """Raised when a reflection mitigation step is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class UdpReflectionGuard:
    """Pair datagram requests with their responses and judge amplification."""

    PAIR_CAPACITY = 4096

    def __init__(self, *, ratio: float = 10.0,
                 min_bytes: int = 512, ttl: int = 30,
                 ban_ttl: int = 60, ban_cap: int = 256,
                 whitelist=()) -> None:
        if (isinstance(ratio, bool) or not isinstance(ratio, Real)
                or not math.isfinite(float(ratio)) or ratio <= 1):
            raise UdpReflectionError("UDP_CONFIG", "ratio")
        if not self._valid_int(min_bytes, minimum=0):
            raise UdpReflectionError("UDP_CONFIG", "min_bytes")
        if not self._valid_int(ttl, minimum=1):
            raise UdpReflectionError("UDP_CONFIG", "ttl")
        if not self._valid_int(ban_ttl, minimum=1):
            raise UdpReflectionError("UDP_CONFIG", "ban_ttl")
        if not self._valid_int(ban_cap, minimum=1):
            raise UdpReflectionError("UDP_CONFIG", "ban_cap")

        self.ratio = float(ratio)
        self.min_bytes = int(min_bytes)
        self.ttl = int(ttl)
        self.ban_ttl = int(ban_ttl)
        self.ban_cap = int(ban_cap)
        # Compare against the decimal value the caller supplied (for example
        # 1.1 means 11/10), not its binary floating-point approximation.
        self._ratio = Fraction(str(self.ratio))
        self.pair_cap = self.PAIR_CAPACITY
        self._whitelist = self._parse_whitelist(whitelist)
        self.whitelist = tuple(
            (service, str(network)) for service, network in self._whitelist
        )

        self._lock = threading.RLock()
        self._pairs: dict[str, dict[str, object]] = {}
        self._bans: dict[str, float] = {}
        self._stats = {key: 0 for key in _STAT_KEYS}

    @staticmethod
    def _valid_int(value, *, minimum=None):
        if isinstance(value, bool) or not isinstance(value, Integral):
            return False
        if minimum is not None and value < minimum:
            return False
        return True

    @staticmethod
    def _valid_now(value):
        return (not isinstance(value, bool) and isinstance(value, Real)
                and math.isfinite(float(value)))

    @classmethod
    def _check_now(cls, now):
        if not cls._valid_now(now):
            raise UdpReflectionError("UDP_CONFIG", "now")
        return now

    @classmethod
    def _check_bytes(cls, value, field):
        if (isinstance(value, bool) or not isinstance(value, Integral)
                or value < 0):
            raise UdpReflectionError("UDP_BYTES", field)
        return int(value)

    @classmethod
    def _check_text(cls, value, field):
        if not isinstance(value, str) or not value:
            raise UdpReflectionError("UDP_CONFIG", field)
        return value

    @classmethod
    def _check_port(cls, value, field):
        if (isinstance(value, bool) or not isinstance(value, Integral)
                or value < 0 or value > 65535):
            raise UdpReflectionError("UDP_CONFIG", field)
        return int(value)

    @classmethod
    def _check_service(cls, service):
        if not isinstance(service, str):
            raise UdpReflectionError("UDP_SERVICE", service)
        canonical = service.strip().lower()
        if canonical not in _SERVICE_PORTS:
            raise UdpReflectionError("UDP_SERVICE", service)
        return canonical

    @classmethod
    def _check_service_port(cls, service, dport):
        canonical = cls._check_service(service)
        if not cls._valid_int(dport) or dport != _SERVICE_PORTS[canonical]:
            raise UdpReflectionError("UDP_SERVICE", (service, dport))
        return canonical

    @classmethod
    def _parse_whitelist(cls, whitelist):
        if whitelist is None:
            return ()
        if isinstance(whitelist, Mapping):
            entries = []
            for service, networks in whitelist.items():
                if isinstance(networks, str):
                    networks = (networks,)
                try:
                    entries.extend((service, network) for network in networks)
                except TypeError as exc:
                    raise UdpReflectionError(
                        "UDP_CONFIG", "whitelist"
                    ) from exc
        else:
            try:
                entries = list(whitelist)
            except TypeError as exc:
                raise UdpReflectionError("UDP_CONFIG", "whitelist") from exc
            if (len(entries) == 2
                    and isinstance(entries[0], str)
                    and isinstance(entries[1], str)
                    and ("/" in entries[0] or "/" in entries[1])):
                entries = [tuple(entries)]

        parsed = []
        for entry in entries:
            service = None
            network = None
            port = None
            if isinstance(entry, Mapping):
                service = entry.get("service")
                network = entry.get(
                    "network",
                    entry.get("net", entry.get("cidr", entry.get("subnet"))),
                )
                port = entry.get("port", entry.get("dport"))
            elif isinstance(entry, str):
                if "|" in entry:
                    service, network = entry.split("|", 1)
            else:
                try:
                    parts = tuple(entry)
                except TypeError as exc:
                    raise UdpReflectionError(
                        "UDP_CONFIG", "whitelist"
                    ) from exc
                if len(parts) == 2:
                    service, network = parts
                    if (isinstance(service, str) and "/" in service
                            and isinstance(network, str)
                            and "/" not in network):
                        service, network = network, service
                elif len(parts) == 3:
                    service, second, third = parts
                    if isinstance(second, str):
                        network, port = second, third
                    else:
                        port, network = second, third
                else:
                    raise UdpReflectionError("UDP_CONFIG", "whitelist")

            canonical = cls._check_service(service)
            if port is not None and port != _SERVICE_PORTS[canonical]:
                raise UdpReflectionError("UDP_SERVICE", (service, port))
            if not isinstance(network, str):
                raise UdpReflectionError("UDP_CONFIG", "whitelist")
            try:
                prefix = ipaddress.ip_network(network, strict=False)
            except ValueError as exc:
                raise UdpReflectionError("UDP_CONFIG", network) from exc
            parsed.append((canonical, prefix))
        return tuple(parsed)

    def _whitelist_allows(self, source, service=None):
        try:
            address = ipaddress.ip_address(source)
        except ValueError:
            return False

        best_prefix = -1
        best_services = set()
        for entry_service, network in self._whitelist:
            if network.version != address.version or address not in network:
                continue
            if network.prefixlen > best_prefix:
                best_prefix = network.prefixlen
                best_services = {entry_service}
            elif network.prefixlen == best_prefix:
                best_services.add(entry_service)
        if best_prefix < 0:
            return False
        if service is None:
            return True
        return service in best_services

    def _classify_bytes(self, req_bytes, resp_bytes):
        if resp_bytes < self.min_bytes:
            return "normal"
        if req_bytes == 0:
            return "normal" if resp_bytes == 0 else "reflection"
        if (resp_bytes * self._ratio.denominator
                >= req_bytes * self._ratio.numerator):
            return "reflection"
        return "normal"

    def classify(self, *, service, req_bytes, resp_bytes):
        req_bytes = self._check_bytes(req_bytes, "req_bytes")
        resp_bytes = self._check_bytes(resp_bytes, "resp_bytes")
        self._check_service(service)
        return self._classify_bytes(req_bytes, resp_bytes)

    def note_request(self, *, src, dst, sport, dport, service,
                     req_bytes, now):
        src = self._check_text(src, "src")
        dst = self._check_text(dst, "dst")
        sport = self._check_port(sport, "sport")
        dport = self._check_port(dport, "dport")
        service = self._check_service_port(service, dport)
        req_bytes = self._check_bytes(req_bytes, "req_bytes")
        now = self._check_now(now)

        with self._lock:
            token = secrets.token_hex(16)
            while token in self._pairs:
                token = secrets.token_hex(16)

            self._purge_expired_pairs_locked(now)
            if len(self._pairs) >= self.pair_cap:
                oldest = min(
                    self._pairs,
                    key=lambda key: (self._pairs[key]["expires_at"], key),
                )
                del self._pairs[oldest]

            self._pairs[token] = {
                "src": src,
                "dst": dst,
                "sport": sport,
                "dport": dport,
                "service": service,
                "req_bytes": req_bytes,
                "expires_at": now + self.ttl,
            }
            self._stats["requests"] += 1
            return token

    def note_response(self, *, token, resp_bytes, now):
        resp_bytes = self._check_bytes(resp_bytes, "resp_bytes")
        now = self._check_now(now)
        if not isinstance(token, str):
            raise UdpReflectionError("UDP_PAIR", token)

        with self._lock:
            pair = self._pairs.get(token)
            if pair is None:
                raise UdpReflectionError("UDP_PAIR", token)
            if now >= pair["expires_at"]:
                raise UdpReflectionError("UDP_PAIR", token)

            service = pair["service"]
            verdict = self._classify_bytes(pair["req_bytes"], resp_bytes)
            whitelisted = (
                verdict == "reflection"
                and (
                    self._whitelist_allows(pair["src"], service)
                    or self._whitelist_allows(pair["dst"], service)
                )
            )
            drop = verdict == "reflection" and not whitelisted
            if drop:
                self._ban_locked(pair["src"], now)

            del self._pairs[token]
            self._stats["responses"] += 1
            self._stats["dropped" if drop else "allowed"] += 1
            return {"verdict": verdict, "drop": drop}

    def note_unsolicited(self, *, src, dst, dport, resp_bytes, now):
        src = self._check_text(src, "src")
        dst = self._check_text(dst, "dst")
        dport = self._check_port(dport, "dport")
        resp_bytes = self._check_bytes(resp_bytes, "resp_bytes")
        now = self._check_now(now)

        with self._lock:
            drop = resp_bytes >= self.min_bytes
            if drop:
                self._ban_locked(src, now)
            self._stats["responses"] += 1
            self._stats["dropped" if drop else "allowed"] += 1
            return {"verdict": "unsolicited", "drop": drop}

    def _purge_expired_pairs_locked(self, now):
        expired = [
            token for token, pair in self._pairs.items()
            if now >= pair["expires_at"]
        ]
        for token in expired:
            del self._pairs[token]
        return len(expired)

    def expire_pairs(self, now):
        now = self._check_now(now)
        with self._lock:
            return self._purge_expired_pairs_locked(now)

    def _purge_expired_bans_locked(self, now):
        expired = [
            source for source, expires_at in self._bans.items()
            if now >= expires_at
        ]
        for source in expired:
            del self._bans[source]
        return len(expired)

    def _ban_locked(self, source, now):
        self._purge_expired_bans_locked(now)
        expires_at = now + self.ban_ttl
        current = self._bans.get(source)
        if current is not None and current >= expires_at:
            return
        if current is None and len(self._bans) >= self.ban_cap:
            oldest = min(
                self._bans,
                key=lambda key: (self._bans[key], key),
            )
            del self._bans[oldest]
        self._bans[source] = expires_at

    def is_banned(self, *, src, now):
        now = self._check_now(now)
        with self._lock:
            self._purge_expired_bans_locked(now)
            return src in self._bans

    def banned_sources(self, now):
        now = self._check_now(now)
        with self._lock:
            self._purge_expired_bans_locked(now)
            return sorted(self._bans)

    def pending_pairs(self):
        with self._lock:
            return len(self._pairs)

    def stats(self):
        with self._lock:
            return dict(self._stats)

    def snapshot(self):
        with self._lock:
            return {
                "version": 1,
                "pairs": copy.deepcopy(self._pairs),
                "bans": copy.deepcopy(self._bans),
                "stats": copy.deepcopy(self._stats),
            }

    def restore(self, state):
        try:
            state = copy.deepcopy(state)
        except Exception as exc:
            raise UdpReflectionError("UDP_SNAPSHOT", "state") from exc

        if not isinstance(state, Mapping):
            raise UdpReflectionError("UDP_SNAPSHOT", "state")
        if any(key not in state for key in ("version", "pairs", "bans", "stats")):
            raise UdpReflectionError("UDP_SNAPSHOT", "structure")
        version = state["version"]
        if isinstance(version, bool) or version != 1 or not isinstance(version, int):
            raise UdpReflectionError("UDP_SNAPSHOT", "version")

        pairs = self._validate_snapshot_pairs(state["pairs"])
        bans = self._validate_snapshot_bans(state["bans"])
        stats = self._validate_snapshot_stats(state["stats"])

        with self._lock:
            self._pairs = pairs
            self._bans = bans
            self._stats = stats

    def _validate_snapshot_pairs(self, pairs):
        if not isinstance(pairs, Mapping) or len(pairs) > self.pair_cap:
            raise UdpReflectionError("UDP_SNAPSHOT", "pairs")
        validated = {}
        for token, raw_pair in pairs.items():
            if not isinstance(token, str) or not token:
                raise UdpReflectionError("UDP_SNAPSHOT", "pairs")
            if not isinstance(raw_pair, Mapping):
                raise UdpReflectionError("UDP_SNAPSHOT", "pairs")
            if any(field not in raw_pair for field in _PAIR_FIELDS):
                raise UdpReflectionError("UDP_SNAPSHOT", "pairs")

            src = raw_pair["src"]
            dst = raw_pair["dst"]
            sport = raw_pair["sport"]
            dport = raw_pair["dport"]
            service = raw_pair["service"]
            req_bytes = raw_pair["req_bytes"]
            expires_at = raw_pair["expires_at"]
            if not isinstance(src, str) or not src:
                raise UdpReflectionError("UDP_SNAPSHOT", "pairs")
            if not isinstance(dst, str) or not dst:
                raise UdpReflectionError("UDP_SNAPSHOT", "pairs")
            self._check_snapshot_port(sport)
            self._check_snapshot_port(dport)
            service = self._check_snapshot_service_port(service, dport)
            req_bytes = self._check_snapshot_bytes(req_bytes)
            self._check_snapshot_time(expires_at)
            validated[token] = {
                "src": src,
                "dst": dst,
                "sport": sport,
                "dport": dport,
                "service": service,
                "req_bytes": req_bytes,
                "expires_at": expires_at,
            }
        return validated

    def _validate_snapshot_bans(self, bans):
        if not isinstance(bans, Mapping) or len(bans) > self.ban_cap:
            raise UdpReflectionError("UDP_SNAPSHOT", "bans")
        validated = {}
        for source, raw_expires in bans.items():
            if not isinstance(source, str) or not source:
                raise UdpReflectionError("UDP_SNAPSHOT", "bans")
            if isinstance(raw_expires, Mapping):
                if "expires_at" not in raw_expires:
                    raise UdpReflectionError("UDP_SNAPSHOT", "bans")
                raw_expires = raw_expires["expires_at"]
            self._check_snapshot_time(raw_expires)
            validated[source] = raw_expires
        return validated

    def _validate_snapshot_stats(self, stats):
        if not isinstance(stats, Mapping):
            raise UdpReflectionError("UDP_SNAPSHOT", "stats")
        if any(key not in stats for key in _STAT_KEYS):
            raise UdpReflectionError("UDP_SNAPSHOT", "stats")
        validated = {}
        for key in _STAT_KEYS:
            value = stats[key]
            if (isinstance(value, bool) or not isinstance(value, Integral)
                    or value < 0):
                raise UdpReflectionError("UDP_SNAPSHOT", "stats")
            validated[key] = int(value)
        return validated

    @classmethod
    def _check_snapshot_port(cls, port):
        if not cls._valid_int(port, minimum=0) or port > 65535:
            raise UdpReflectionError("UDP_SNAPSHOT", "pairs")

    @classmethod
    def _check_snapshot_service_port(cls, service, dport):
        if (not isinstance(service, str)
                or service not in _SERVICE_PORTS
                or dport != _SERVICE_PORTS[service]):
            raise UdpReflectionError("UDP_SNAPSHOT", "pairs")
        return service

    @classmethod
    def _check_snapshot_bytes(cls, value):
        if (isinstance(value, bool) or not isinstance(value, Integral)
                or value < 0):
            raise UdpReflectionError("UDP_SNAPSHOT", "pairs")
        return int(value)

    @classmethod
    def _check_snapshot_time(cls, value):
        if not cls._valid_now(value):
            raise UdpReflectionError("UDP_SNAPSHOT", "time")
        return value
