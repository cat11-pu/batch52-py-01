"""EDNS Client Subnet privacy guard for recursive resolvers."""

from __future__ import annotations

import copy
import ipaddress
import threading
from dataclasses import dataclass

MODE_FORWARD = "forward"
MODE_STRIP = "strip"
MODE_OPT_OUT = "opt_out"

SNAPSHOT_VERSION = 1
DEFAULT_DOMAIN = "*"
_VALID_MODES = frozenset({MODE_FORWARD, MODE_STRIP, MODE_OPT_OUT})
_STAT_KEYS = (
    "queries",
    "forwarded",
    "stripped",
    "opt_out",
    "cache_hits",
    "cache_misses",
    "invalidated",
    "purged",
)


class EcsError(ValueError):
    """Raised when an ECS policy or cache request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class EcsPolicy:
    domain: str
    mode: str
    max_prefix_v4: int
    max_prefix_v6: int


@dataclass(frozen=True)
class EcsDecision:
    domain: str
    mode: str
    upstream_ecs: str | None
    family: str


@dataclass(frozen=True)
class _CacheEntry:
    payload: object
    expires_at: float
    sequence: int


class EcsPrivacyGuard:
    """Decide per domain whether ECS is forwarded and how cache keys are scoped."""

    def __init__(self, *, default_prefix_v4: int = 24, default_prefix_v6: int = 56,
                 max_cache_entries: int = 1024) -> None:
        self.default_prefix_v4 = self._validate_prefix(
            default_prefix_v4, 32, "default_prefix_v4", "ECS_INVALID_POLICY"
        )
        self.default_prefix_v6 = self._validate_prefix(
            default_prefix_v6, 128, "default_prefix_v6", "ECS_INVALID_POLICY"
        )
        if (isinstance(max_cache_entries, bool)
                or not isinstance(max_cache_entries, int)
                or max_cache_entries < 0):
            raise EcsError(
                "ECS_INVALID_POLICY",
                "max_cache_entries must be a non-negative integer",
            )

        self.max_cache_entries = max_cache_entries
        self._lock = threading.RLock()
        self._default_policy = EcsPolicy(
            DEFAULT_DOMAIN,
            MODE_FORWARD,
            self.default_prefix_v4,
            self.default_prefix_v6,
        )
        self._policies: dict[str, EcsPolicy] = {}
        self._cache: dict[str, _CacheEntry] = {}
        self._stats = {key: 0 for key in _STAT_KEYS}
        self._sequence = 0

    def set_default_policy(self, *, mode: str = MODE_FORWARD,
                           max_prefix_v4: int | None = None,
                           max_prefix_v6: int | None = None) -> EcsPolicy:
        with self._lock:
            policy = self._make_policy(
                DEFAULT_DOMAIN,
                mode,
                max_prefix_v4,
                max_prefix_v6,
                self.default_prefix_v4,
                self.default_prefix_v6,
                "ECS_INVALID_POLICY",
            )
            changed = policy != self._default_policy
            self._default_policy = policy
            if changed:
                self._invalidate_unconfigured_locked()
            return policy

    def set_policy(self, domain: str, *, mode: str, max_prefix_v4: int | None = None,
                   max_prefix_v6: int | None = None) -> int:
        normalized = self._normalize_domain(domain, "ECS_INVALID_POLICY")
        with self._lock:
            policy = self._make_policy(
                normalized,
                mode,
                max_prefix_v4,
                max_prefix_v6,
                self._default_policy.max_prefix_v4,
                self._default_policy.max_prefix_v6,
                "ECS_INVALID_POLICY",
            )
            self._policies[normalized] = policy
            return self._invalidate_domain_locked(normalized)

    def remove_policy(self, domain: str) -> int:
        normalized = self._normalize_domain(domain, "ECS_INVALID_POLICY")
        with self._lock:
            self._policies.pop(normalized, None)
            return self._invalidate_domain_locked(normalized)

    def policy_for(self, domain: str) -> EcsPolicy:
        normalized = self._normalize_domain(domain, "ECS_INVALID_REQUEST")
        with self._lock:
            return self._policies.get(normalized, self._default_policy)

    def plan_query(self, domain: str, client_addr: str) -> EcsDecision:
        normalized = self._normalize_domain(domain, "ECS_INVALID_REQUEST")
        address = self._parse_address(client_addr)
        family = self._family(address)

        with self._lock:
            policy = self._policies.get(normalized, self._default_policy)
            if policy.mode == MODE_FORWARD:
                prefix = (
                    policy.max_prefix_v4
                    if family == "v4"
                    else policy.max_prefix_v6
                )
                network = str(
                    ipaddress.ip_network((address, prefix), strict=False)
                )
                upstream_ecs = f"ip{family[1:]}:{network}"
                self._stats["forwarded"] += 1
            else:
                upstream_ecs = None
                if policy.mode == MODE_STRIP:
                    self._stats["stripped"] += 1
                else:
                    self._stats["opt_out"] += 1
            self._stats["queries"] += 1

        return EcsDecision(normalized, policy.mode, upstream_ecs, family)

    def cache_key(self, *, domain: str, qtype: str, client_addr: str,
                  scope_prefix: int) -> str:
        normalized = self._normalize_domain(domain, "ECS_INVALID_REQUEST")
        address = self._parse_address(client_addr)
        family = self._family(address)
        normalized_type = self._normalize_qtype(qtype)
        scope = self._validate_prefix(
            scope_prefix,
            32 if family == "v4" else 128,
            "scope_prefix",
            "ECS_INVALID_REQUEST",
        )

        with self._lock:
            policy = self._policies.get(normalized, self._default_policy)
            if policy.mode != MODE_FORWARD or scope == 0:
                network_text = "shared"
            else:
                cap = (
                    policy.max_prefix_v4
                    if family == "v4"
                    else policy.max_prefix_v6
                )
                effective_scope = min(scope, cap)
                network_text = str(
                    ipaddress.ip_network(
                        (address, effective_scope), strict=False
                    )
                )

        return f"{normalized}|{normalized_type}|{family}|{network_text}"

    def cache_store(self, key: str, payload, ttl: int, now: float = 0.0) -> None:
        if not isinstance(key, str) or not key:
            raise EcsError("ECS_INVALID_REQUEST", "cache key must be non-empty")
        if isinstance(ttl, bool) or not isinstance(ttl, (int, float)):
            raise EcsError("ECS_INVALID_REQUEST", "ttl must be numeric")
        if isinstance(now, bool) or not isinstance(now, (int, float)):
            raise EcsError("ECS_INVALID_REQUEST", "now must be numeric")

        with self._lock:
            self._sequence += 1
            self._cache[key] = _CacheEntry(
                payload=payload,
                expires_at=now + ttl,
                sequence=self._sequence,
            )
            self._evict_to_capacity_locked(self._cache)

    def cache_get(self, key: str, now: float = 0.0):
        with self._lock:
            entry = self._cache.get(key)
            if entry is None or entry.expires_at <= now:
                if entry is not None:
                    del self._cache[key]
                self._stats["cache_misses"] += 1
                return None
            self._stats["cache_hits"] += 1
            return entry.payload

    def cache_entries(self) -> int:
        with self._lock:
            return len(self._cache)

    def invalidate_domain(self, domain: str) -> int:
        normalized = self._normalize_domain(domain, "ECS_INVALID_REQUEST")
        with self._lock:
            return self._invalidate_domain_locked(normalized)

    def purge_expired(self, now: float) -> int:
        with self._lock:
            expired = [
                key
                for key, entry in self._cache.items()
                if entry.expires_at <= now
            ]
            for key in expired:
                del self._cache[key]
            self._stats["purged"] += len(expired)
            return len(expired)

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def snapshot(self) -> dict:
        with self._lock:
            state = {
                "version": SNAPSHOT_VERSION,
                "default_policy": self._policy_state(self._default_policy),
                "policies": {
                    domain: self._policy_state(policy)
                    for domain, policy in self._policies.items()
                },
                "cache": {
                    key: {
                        "payload": copy.deepcopy(entry.payload),
                        "expires_at": entry.expires_at,
                        "sequence": entry.sequence,
                    }
                    for key, entry in self._cache.items()
                },
                "stats": dict(self._stats),
            }
            return copy.deepcopy(state)

    def restore(self, state: dict) -> None:
        with self._lock:
            default_policy, policies, cache, stats, sequence = (
                self._parse_snapshot(state)
            )
            self._default_policy = default_policy
            self._policies = policies
            self._cache = cache
            self._stats = stats
            self._sequence = sequence

    @staticmethod
    def _validate_prefix(value: int, maximum: int, name: str,
                         code: str) -> int:
        if (isinstance(value, bool)
                or not isinstance(value, int)
                or value < 0
                or value > maximum):
            raise EcsError(code, f"{name} must be between 0 and {maximum}")
        return value

    @staticmethod
    def _normalize_domain(domain: str, code: str) -> str:
        if not isinstance(domain, str):
            raise EcsError(code, "domain must be a string")
        normalized = domain.strip().rstrip(".").lower()
        if not normalized:
            raise EcsError(code, "domain must not be empty")
        return normalized

    @staticmethod
    def _normalize_qtype(qtype: str) -> str:
        if not isinstance(qtype, str) or not qtype.strip():
            raise EcsError("ECS_INVALID_REQUEST", "qtype must be non-empty")
        return qtype.strip().upper()

    @staticmethod
    def _parse_address(client_addr: str):
        if not isinstance(client_addr, str):
            raise EcsError(
                "ECS_INVALID_REQUEST", "client address must be a string"
            )
        candidate = client_addr.strip()
        if not candidate or "%" in candidate:
            raise EcsError("ECS_INVALID_REQUEST", "invalid client address")
        try:
            return ipaddress.ip_address(candidate)
        except ValueError as exc:
            raise EcsError(
                "ECS_INVALID_REQUEST", "invalid client address"
            ) from exc

    @staticmethod
    def _family(address) -> str:
        return "v4" if address.version == 4 else "v6"

    @classmethod
    def _make_policy(cls, domain: str, mode: str,
                     max_prefix_v4: int | None,
                     max_prefix_v6: int | None,
                     default_v4: int, default_v6: int,
                     code: str) -> EcsPolicy:
        if not isinstance(mode, str) or mode not in _VALID_MODES:
            raise EcsError(code, "unknown ECS mode")
        v4 = (
            default_v4
            if max_prefix_v4 is None
            else cls._validate_prefix(
                max_prefix_v4, 32, "max_prefix_v4", code
            )
        )
        v6 = (
            default_v6
            if max_prefix_v6 is None
            else cls._validate_prefix(
                max_prefix_v6, 128, "max_prefix_v6", code
            )
        )
        return EcsPolicy(domain, mode, v4, v6)

    @staticmethod
    def _policy_state(policy: EcsPolicy) -> dict:
        return {
            "domain": policy.domain,
            "mode": policy.mode,
            "max_prefix_v4": policy.max_prefix_v4,
            "max_prefix_v6": policy.max_prefix_v6,
        }

    @staticmethod
    def _cache_key_domain(key: str) -> str | None:
        if not isinstance(key, str):
            return None
        return key.split("|", 1)[0].strip().rstrip(".").lower() or None

    def _invalidate_domain_locked(self, domain: str) -> int:
        keys = [
            key
            for key in self._cache
            if self._cache_key_domain(key) == domain
        ]
        for key in keys:
            del self._cache[key]
        self._stats["invalidated"] += len(keys)
        return len(keys)

    def _invalidate_unconfigured_locked(self) -> int:
        keys = [
            key
            for key in self._cache
            if self._cache_key_domain(key) not in self._policies
        ]
        for key in keys:
            del self._cache[key]
        self._stats["invalidated"] += len(keys)
        return len(keys)

    def _evict_to_capacity_locked(self, cache: dict[str, _CacheEntry]) -> None:
        while len(cache) > self.max_cache_entries:
            victim = min(
                cache,
                key=lambda key: (
                    cache[key].expires_at,
                    cache[key].sequence,
                    key,
                ),
            )
            del cache[victim]

    @staticmethod
    def _snapshot_error(detail: object) -> EcsError:
        return EcsError("ECS_SNAPSHOT_INVALID", detail)

    def _parse_snapshot(self, state: dict):
        expected_keys = {
            "version",
            "default_policy",
            "policies",
            "cache",
            "stats",
        }
        if not isinstance(state, dict) or set(state) != expected_keys:
            raise self._snapshot_error("invalid snapshot structure")
        if type(state["version"]) is not int or state["version"] != SNAPSHOT_VERSION:
            raise self._snapshot_error("unsupported snapshot version")

        default_policy = self._parse_policy_state(
            state["default_policy"], None, is_default=True
        )

        raw_policies = state["policies"]
        if not isinstance(raw_policies, dict):
            raise self._snapshot_error("policies must be a dict")
        policies: dict[str, EcsPolicy] = {}
        for domain, raw_policy in raw_policies.items():
            if not isinstance(domain, str):
                raise self._snapshot_error("policy domain must be a string")
            try:
                normalized = self._normalize_domain(
                    domain, "ECS_SNAPSHOT_INVALID"
                )
            except EcsError as exc:
                raise self._snapshot_error(exc.detail) from exc
            if normalized in policies:
                raise self._snapshot_error("duplicate normalized policy domain")
            policies[normalized] = self._parse_policy_state(
                raw_policy, normalized, is_default=False
            )

        raw_cache = state["cache"]
        if not isinstance(raw_cache, dict):
            raise self._snapshot_error("cache must be a dict")
        cache: dict[str, _CacheEntry] = {}
        sequence = 0
        for key, raw_entry in raw_cache.items():
            if not isinstance(key, str) or not key:
                raise self._snapshot_error("cache key must be non-empty")
            if (not isinstance(raw_entry, dict)
                    or set(raw_entry) != {"payload", "expires_at", "sequence"}):
                raise self._snapshot_error("invalid cache entry")
            expires_at = raw_entry["expires_at"]
            entry_sequence = raw_entry["sequence"]
            if (isinstance(expires_at, bool)
                    or not isinstance(expires_at, (int, float))):
                raise self._snapshot_error("invalid cache expiry")
            if (isinstance(entry_sequence, bool)
                    or not isinstance(entry_sequence, int)
                    or entry_sequence < 0):
                raise self._snapshot_error("invalid cache sequence")
            try:
                payload = copy.deepcopy(raw_entry["payload"])
            except Exception as exc:
                raise self._snapshot_error("cache payload is not copyable") from exc
            cache[key] = _CacheEntry(
                payload=payload,
                expires_at=expires_at,
                sequence=entry_sequence,
            )
            sequence = max(sequence, entry_sequence)

        raw_stats = state["stats"]
        if not isinstance(raw_stats, dict) or set(raw_stats) != set(_STAT_KEYS):
            raise self._snapshot_error("invalid stats structure")
        stats: dict[str, int] = {}
        for key in _STAT_KEYS:
            value = raw_stats[key]
            if type(value) is not int or value < 0:
                raise self._snapshot_error("invalid stat value")
            stats[key] = value

        self._evict_to_capacity_locked(cache)
        return default_policy, policies, cache, stats, sequence

    def _parse_policy_state(self, raw: dict, domain: str | None,
                            *, is_default: bool) -> EcsPolicy:
        if not isinstance(raw, dict):
            raise self._snapshot_error("policy must be a dict")
        if (not {"mode", "max_prefix_v4", "max_prefix_v6"} <= set(raw)
                or not set(raw) <= {
                    "domain",
                    "mode",
                    "max_prefix_v4",
                    "max_prefix_v6",
                }):
            raise self._snapshot_error("invalid policy structure")

        mode = raw["mode"]
        if not isinstance(mode, str) or mode not in _VALID_MODES:
            raise self._snapshot_error("invalid policy mode")

        try:
            v4 = self._validate_prefix(
                raw["max_prefix_v4"],
                32,
                "max_prefix_v4",
                "ECS_SNAPSHOT_INVALID",
            )
            v6 = self._validate_prefix(
                raw["max_prefix_v6"],
                128,
                "max_prefix_v6",
                "ECS_SNAPSHOT_INVALID",
            )
        except EcsError as exc:
            raise self._snapshot_error(exc.detail) from exc

        if "domain" in raw:
            if not isinstance(raw["domain"], str):
                raise self._snapshot_error("policy domain must be a string")
            try:
                policy_domain = self._normalize_domain(
                    raw["domain"], "ECS_SNAPSHOT_INVALID"
                )
            except EcsError as exc:
                raise self._snapshot_error(exc.detail) from exc
            if domain is not None and policy_domain != domain:
                raise self._snapshot_error("policy domain does not match key")
        elif domain is not None:
            policy_domain = domain
        elif is_default:
            policy_domain = DEFAULT_DOMAIN
        else:
            raise self._snapshot_error("missing policy domain")

        return EcsPolicy(policy_domain, mode, v4, v6)
