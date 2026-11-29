"""DNS64 AAAA synthesis guard with DNSSEC awareness and NAT64 prefix transition."""

from __future__ import annotations

import copy
import ipaddress
import threading
from dataclasses import dataclass

DNSSEC_SECURE = "secure"
DNSSEC_INSECURE = "insecure"
DNSSEC_BOGUS = "bogus"

STATUS_SYNTHESIZED = "synthesized"
STATUS_NODATA = "nodata"
STATUS_EXCLUDED = "excluded"
STATUS_BOGUS = "bogus"

SNAPSHOT_VERSION = 1


class Nat64Error(ValueError):
    """Raised when a synthesis request or a configuration change is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class SynthesisResult:
    name: str
    status: str
    answers: tuple[str, ...]
    prefix: str
    ttl: int
    reason: str
    cached: bool


class Nat64SynthesisGuard:
    """Decide when a DNS64 resolver may synthesize AAAA answers and from which prefix."""

    def __init__(self, *, prefixes: tuple[str, ...] = ("64:ff9b::/96",),
                 transition_prefixes: tuple[str, ...] = (),
                 excluded_suffixes: tuple[str, ...] = (),
                 ttl_cap: int = 600) -> None:
        self.ttl_cap = ttl_cap
        self._lock = threading.RLock()
        self._validate_prefixes(prefixes)
        self._validate_prefixes(transition_prefixes)
        self._prefixes = tuple(prefixes)
        self._transition_prefixes = tuple(transition_prefixes)
        self._excluded = tuple(self._normalize_name(s) for s in excluded_suffixes
                               if self._normalize_name(s))
        # cache key: (normalized name, sorted tuple of IPv4 numeric values)
        self._cache: dict[tuple, dict] = {}
        self._stats = {key: 0 for key in (
            "synthesized", "nodata", "excluded", "bogus", "cache_hits", "purged")}

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _normalize_name(value: object) -> str:
        name = value.strip().rstrip(".").lower() if isinstance(value, str) else value
        return name if isinstance(name, str) else ""

    @staticmethod
    def _validate_name(value: object) -> str:
        name = value.strip().rstrip(".").lower() if isinstance(value, str) else ""
        if not name:
            raise Nat64Error("NAT64_INVALID_NAME", value)
        return name

    @staticmethod
    def _validate_prefixes(prefixes) -> None:
        if not isinstance(prefixes, (tuple, list)):
            raise Nat64Error("NAT64_PREFIX_INVALID", prefixes)
        for prefix in prefixes:
            if not isinstance(prefix, str):
                raise Nat64Error("NAT64_PREFIX_INVALID", prefix)
            try:
                network = ipaddress.IPv6Network(prefix, strict=False)
            except ValueError:
                raise Nat64Error("NAT64_PREFIX_INVALID", prefix) from None
            if network.prefixlen not in (64, 96):
                raise Nat64Error("NAT64_PREFIX_INVALID", prefix)

    @staticmethod
    def _embed_ipv4(prefix: str, value: int) -> str:
        network = ipaddress.IPv6Network(prefix, strict=False)
        groups = network.network_address.exploded.split(":")
        ip_groups = (
            f"{(value >> 16) & 0xffff:04x}",
            f"{value & 0xffff:04x}",
        )
        if network.prefixlen == 96:
            groups[6:] = list(ip_groups)
        else:  # /64: /64 prefix + 32 zero bits + 32 bit IPv4
            groups[4:] = ["0000", "0000", *ip_groups]
        return ":".join(groups)

    @staticmethod
    def _parse_a_records(a_records):
        values = set()
        for record in a_records:
            try:
                values.add(int(ipaddress.IPv4Address(record)))
            except (ValueError, TypeError, ipaddress.AddressValueError):
                return None
        return tuple(sorted(values))

    def _match_excluded(self, name: str) -> bool:
        for suffix in self._excluded:
            if name == suffix or name.endswith("." + suffix):
                return True
        return False

    def _cache_key(self, name: str, values: tuple[int, ...]):
        return name, values

    def _lookup_cache(self, key, now: float):
        entry = self._cache.get(key)
        if entry is None:
            return None
        remaining = int(entry["expires_at"] - now)
        if remaining <= 0:
            del self._cache[key]
            return None
        self._stats["cache_hits"] += 1
        return SynthesisResult(
            name=key[0],
            status=STATUS_SYNTHESIZED,
            answers=tuple(entry["answers"]),
            prefix=entry["prefix"],
            ttl=remaining,
            reason="",
            cached=True,
        )

    def configure(self, *, prefixes=None, transition_prefixes=None) -> None:
        with self._lock:
            if prefixes is not None:
                self._validate_prefixes(prefixes)
            if transition_prefixes is not None:
                self._validate_prefixes(transition_prefixes)
            if prefixes is not None:
                self._prefixes = tuple(prefixes)
            if transition_prefixes is not None:
                self._transition_prefixes = tuple(transition_prefixes)

    def add_exclusion(self, suffix: str) -> int:
        with self._lock:
            name = self._validate_name(suffix)
            if name not in self._excluded:
                self._excluded = (*self._excluded, name)
            return len(self._excluded)

    def is_excluded(self, name: str) -> bool:
        with self._lock:
            normalized = self._normalize_name(name)
            return bool(normalized) and self._match_excluded(normalized)

    def prefix_for_new_connections(self) -> str:
        with self._lock:
            return self._prefixes[0]

    def prefixes_for_resolution(self) -> tuple[str, ...]:
        with self._lock:
            return self._prefixes + self._transition_prefixes

    def synthesize(self, name: str, a_records, dnssec_status: str = DNSSEC_INSECURE,
                   ttl: int = 300, now: float = 0.0) -> SynthesisResult:
        normalized = self._validate_name(name)
        with self._lock:
            # Bogus data is refused before any other policy decision and never cached.
            if dnssec_status == DNSSEC_BOGUS:
                self._stats["bogus"] += 1
                return SynthesisResult(
                    name=normalized, status=STATUS_BOGUS, answers=(),
                    prefix="", ttl=0, reason="dnssec_bogus", cached=False)

            if self._match_excluded(normalized):
                self._stats["excluded"] += 1
                return SynthesisResult(
                    name=normalized, status=STATUS_EXCLUDED, answers=(),
                    prefix="", ttl=0, reason="excluded_suffix", cached=False)

            values = self._parse_a_records(a_records)

            # Secure names without a signed AAAA must never be synthesized.
            if dnssec_status == DNSSEC_SECURE:
                self._stats["nodata"] += 1
                return SynthesisResult(
                    name=normalized, status=STATUS_NODATA, answers=(),
                    prefix="", ttl=0, reason="secure_without_aaaa", cached=False)

            key = self._cache_key(normalized, values or ())
            hit = self._lookup_cache(key, now)
            if hit is not None:
                return hit

            if not values:
                self._stats["nodata"] += 1
                return SynthesisResult(
                    name=normalized, status=STATUS_NODATA, answers=(),
                    prefix="", ttl=0, reason="", cached=False)

            if not all(ipaddress.IPv4Address(value).is_global for value in values):
                self._stats["nodata"] += 1
                return SynthesisResult(
                    name=normalized, status=STATUS_NODATA, answers=(),
                    prefix="", ttl=0, reason="not_global", cached=False)

            if not self._prefixes:
                raise Nat64Error("NAT64_PREFIX_INVALID", "no prefix configured")

            effective_ttl = max(0, min(int(ttl), int(self.ttl_cap)))
            prefix = self._prefixes[0]
            answers = tuple(self._embed_ipv4(prefix, value) for value in values)
            self._cache[key] = {
                "name": normalized,
                "a_values": list(values),
                "answers": list(answers),
                "prefix": prefix,
                "ttl": effective_ttl,
                "expires_at": now + effective_ttl,
            }
            self._stats["synthesized"] += 1
            return SynthesisResult(
                name=normalized, status=STATUS_SYNTHESIZED, answers=answers,
                prefix=prefix, ttl=effective_ttl, reason="", cached=False)

    def synthesize_many(self, requests, now: float = 0.0) -> list[SynthesisResult]:
        results = []
        for request in requests:
            results.append(self.synthesize(
                request["name"],
                request["a_records"],
                dnssec_status=request.get("dnssec_status", DNSSEC_INSECURE),
                ttl=request.get("ttl", 300),
                now=now,
            ))
        return results

    def cache_entries(self) -> int:
        with self._lock:
            return len(self._cache)

    def purge_expired(self, now: float) -> int:
        with self._lock:
            expired = [key for key, entry in self._cache.items()
                       if entry["expires_at"] <= now]
            for key in expired:
                del self._cache[key]
            self._stats["purged"] += len(expired)
            return len(expired)

    def reset_counters(self) -> None:
        with self._lock:
            for key in self._stats:
                self._stats[key] = 0

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": SNAPSHOT_VERSION,
                "prefixes": list(self._prefixes),
                "transition_prefixes": list(self._transition_prefixes),
                "excluded": list(self._excluded),
                "cache": copy.deepcopy(self._cache),
                "stats": copy.deepcopy(self._stats),
            }

    def _validate_snapshot(self, state) -> None:
        if not isinstance(state, dict):
            raise Nat64Error("NAT64_SNAPSHOT_INVALID", "state must be a dict")
        required = {"version", "prefixes", "transition_prefixes",
                    "excluded", "cache", "stats"}
        if set(state) != required or state.get("version") != SNAPSHOT_VERSION:
            raise Nat64Error("NAT64_SNAPSHOT_INVALID", "bad version or keys")
        if not isinstance(state["prefixes"], (tuple, list)):
            raise Nat64Error("NAT64_SNAPSHOT_INVALID", "prefixes must be a list")
        if not isinstance(state["transition_prefixes"], (tuple, list)):
            raise Nat64Error("NAT64_SNAPSHOT_INVALID",
                             "transition_prefixes must be a list")
        if not isinstance(state["excluded"], list):
            raise Nat64Error("NAT64_SNAPSHOT_INVALID", "excluded must be a list")
        if not isinstance(state["cache"], dict):
            raise Nat64Error("NAT64_SNAPSHOT_INVALID", "cache must be a dict")
        if not isinstance(state["stats"], dict):
            raise Nat64Error("NAT64_SNAPSHOT_INVALID", "stats must be a dict")

        expected_stats = {"synthesized", "nodata", "excluded",
                          "bogus", "cache_hits", "purged"}
        if set(state["stats"]) != expected_stats:
            raise Nat64Error("NAT64_SNAPSHOT_INVALID", "bad stats keys")
        if not all(isinstance(value, int) and value >= 0
                   for value in state["stats"].values()):
            raise Nat64Error("NAT64_SNAPSHOT_INVALID", "bad stats values")

        try:
            self._validate_prefixes(state["prefixes"])
            self._validate_prefixes(state["transition_prefixes"])
        except Nat64Error:
            raise Nat64Error("NAT64_SNAPSHOT_INVALID", "bad prefixes") from None

        for suffix in state["excluded"]:
            if not isinstance(suffix, str) or not suffix:
                raise Nat64Error("NAT64_SNAPSHOT_INVALID", "bad excluded entry")

        for key, entry in state["cache"].items():
            if (not isinstance(key, tuple) or len(key) != 2
                    or not isinstance(key[0], str) or not key[0]
                    or not isinstance(key[1], tuple)
                    or not all(isinstance(v, int) for v in key[1])):
                raise Nat64Error("NAT64_SNAPSHOT_INVALID", "bad cache key")
            if not isinstance(entry, dict):
                raise Nat64Error("NAT64_SNAPSHOT_INVALID", "bad cache entry")
            fields = {"name", "a_values", "answers", "prefix",
                      "ttl", "expires_at"}
            if set(entry) != fields:
                raise Nat64Error("NAT64_SNAPSHOT_INVALID", "bad cache fields")
            if entry["name"] != key[0]:
                raise Nat64Error("NAT64_SNAPSHOT_INVALID", "cache name mismatch")
            if tuple(entry["a_values"]) != key[1]:
                raise Nat64Error("NAT64_SNAPSHOT_INVALID", "cache values mismatch")
            if not isinstance(entry["answers"], list) or not entry["answers"]:
                raise Nat64Error("NAT64_SNAPSHOT_INVALID", "bad cached answers")
            if not isinstance(entry["prefix"], str):
                raise Nat64Error("NAT64_SNAPSHOT_INVALID", "bad cached prefix")
            if not isinstance(entry["ttl"], int) or entry["ttl"] < 0:
                raise Nat64Error("NAT64_SNAPSHOT_INVALID", "bad cached ttl")
            if not isinstance(entry["expires_at"], (int, float)):
                raise Nat64Error("NAT64_SNAPSHOT_INVALID", "bad expiry")

    def restore(self, state: dict) -> None:
        with self._lock:
            self._validate_snapshot(state)
            new_cache = copy.deepcopy(state["cache"])
            self._prefixes = tuple(state["prefixes"])
            self._transition_prefixes = tuple(state["transition_prefixes"])
            self._excluded = tuple(state["excluded"])
            self._cache = new_cache
            self._stats = dict(state["stats"])
