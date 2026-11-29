"""Per-service log rate limiting: burst windows, suppression, priority bypass."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass

PRIO_EMERGENCY = 0
PRIO_ALERT = 1
PRIO_CRITICAL = 2
PRIO_ERR = 3
PRIO_WARNING = 4
PRIO_NOTICE = 5
PRIO_INFO = 6
PRIO_DEBUG = 7

PRIORITY_NAMES = ("emergency", "alert", "critical", "error",
                  "warning", "notice", "info", "debug")
BYPASS_PRIORITIES = (PRIO_EMERGENCY, PRIO_ALERT)
SNAPSHOT_VERSION = 1

REASON_ADMITTED = "SYSLOG_ADMITTED"
REASON_RATE_LIMITED = "SYSLOG_RATE_LIMITED"
REASON_SUPPRESSED = "SYSLOG_SUPPRESSED"

_SERVICE_NAME_RE = re.compile(r"[a-z0-9._-]{1,64}")
_CONFIG_FIELDS = ("burst", "window_seconds", "suppress_seconds")
_COUNTER_FIELDS = ("admitted", "limited", "suppressed_dropped", "summaries")


class SyslogGuardError(ValueError):
    """Raised when a service name, a priority or a config value is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Admission:
    service: str
    priority: int
    admitted: bool
    reason: str
    window_start: int
    window_used: int


@dataclass(frozen=True)
class SuppressionSummary:
    service: str
    started_at: int
    ended_at: int
    dropped: int


class SyslogBurstGuard:
    """Keep a rate window per service unit and decide what reaches the forwarder."""

    def __init__(self, *, burst: int = 5, window_seconds: int = 10,
                 suppress_seconds: int = 30) -> None:
        for name, value in (("burst", burst),
                            ("window_seconds", window_seconds),
                            ("suppress_seconds", suppress_seconds)):
            self._validate_positive(name, value)

        self.burst = burst
        self.window_seconds = window_seconds
        self.suppress_seconds = suppress_seconds
        self._lock = threading.RLock()
        self._configs: dict[str, dict[str, int]] = {}
        self._buckets: dict[str, dict] = {}
        self._summaries: dict[str, SuppressionSummary] = {}
        self._stats = {field: 0 for field in _COUNTER_FIELDS}

    @staticmethod
    def _validate_service(service: object) -> None:
        if (not isinstance(service, str)
                or _SERVICE_NAME_RE.fullmatch(service) is None):
            raise SyslogGuardError("SYSLOG_INVALID_SERVICE",
                                   {"service": service})

    @staticmethod
    def _validate_priority(priority: object) -> None:
        if (not isinstance(priority, int) or isinstance(priority, bool)
                or not 0 <= priority < len(PRIORITY_NAMES)):
            raise SyslogGuardError("SYSLOG_INVALID_PRIORITY",
                                   {"priority": priority})

    @staticmethod
    def _validate_positive(name: str, value: object) -> None:
        if (not isinstance(value, int) or isinstance(value, bool)
                or value <= 0):
            raise SyslogGuardError("SYSLOG_INVALID_CONFIG",
                                   {"field": name, "value": value})

    @staticmethod
    def _validate_non_negative(name: str, value: object) -> None:
        if (not isinstance(value, int) or isinstance(value, bool)
                or value < 0):
            raise ValueError(name)

    def _default_config(self) -> dict[str, int]:
        return {"burst": self.burst,
                "window_seconds": self.window_seconds,
                "suppress_seconds": self.suppress_seconds}

    def _config_for(self, service: str) -> dict[str, int]:
        cfg = self._configs.get(service)
        if cfg is None:
            return {"burst": self.burst,
                    "window_seconds": self.window_seconds}
        return cfg

    @staticmethod
    def _new_bucket() -> dict:
        return {
            "window_start": None,
            "used": 0,
            "dropped": 0,
            "dropped_total": 0,
            "suppressed": False,
            "suppressed_until": None,
            "suppress_started_at": None,
            "suppress_dropped": 0,
            "last_now": None,
        }

    @staticmethod
    def _aligned_start(now: int, window_seconds: int) -> int:
        return (now // window_seconds) * window_seconds

    def _roll_window(self, bucket: dict, now: int, window_seconds: int) -> int:
        window_start = self._aligned_start(now, window_seconds)
        if bucket["window_start"] != window_start:
            bucket["window_start"] = window_start
            bucket["used"] = 0
            bucket["dropped"] = 0
        bucket["last_now"] = now
        return window_start

    def _sync_window_boundary(self, service: str) -> None:
        bucket = self._buckets.get(service)
        if bucket is None or bucket["window_start"] is None:
            return
        now = bucket["last_now"]
        if now is None:
            return
        window_seconds = self._config_for(service)["window_seconds"]
        bucket["window_start"] = self._aligned_start(now, window_seconds)

    def _finish_suppression(self, service: str, bucket: dict) -> None:
        summary = SuppressionSummary(
            service=service,
            started_at=bucket["suppress_started_at"],
            ended_at=bucket["suppressed_until"],
            dropped=bucket["suppress_dropped"],
        )
        self._summaries[service] = summary
        self._stats["summaries"] += 1
        bucket["suppressed"] = False
        bucket["suppressed_until"] = None
        bucket["suppress_started_at"] = None
        bucket["suppress_dropped"] = 0

    def priority_name(self, priority: int) -> str:
        self._validate_priority(priority)
        return PRIORITY_NAMES[priority]

    def services(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._buckets))

    def configure(self, service: str, *, burst: int | None = None,
                  window_seconds: int | None = None) -> dict:
        self._validate_service(service)
        if burst is not None:
            self._validate_positive("burst", burst)
        if window_seconds is not None:
            self._validate_positive("window_seconds", window_seconds)

        with self._lock:
            cfg = dict(self._config_for(service))
            if burst is not None:
                cfg["burst"] = burst
            if window_seconds is not None:
                cfg["window_seconds"] = window_seconds
            self._configs[service] = cfg
            self._sync_window_boundary(service)
            return dict(cfg)

    @staticmethod
    def _parse_config(value: object, *, allow_suppress: bool) -> dict[str, int]:
        if not isinstance(value, dict):
            raise SyslogGuardError("SYSLOG_INVALID_CONFIG",
                                   {"config": value})
        parsed: dict[str, int] = {}
        for field in _CONFIG_FIELDS:
            if field not in value:
                continue
            if field == "suppress_seconds" and not allow_suppress:
                raise SyslogGuardError("SYSLOG_INVALID_CONFIG",
                                       {"field": field,
                                        "value": value[field]})
            SyslogBurstGuard._validate_positive(field, value[field])
            parsed[field] = value[field]
        return parsed

    def reload_config(self, overrides: dict) -> dict:
        if not isinstance(overrides, dict):
            raise SyslogGuardError("SYSLOG_INVALID_CONFIG",
                                   {"overrides": overrides})

        with self._lock:
            defaults_update: dict[str, int] = {}
            services_update: dict[str, dict[str, int]] = {}

            def add_defaults(value: object) -> None:
                defaults_update.update(
                    self._parse_config(value, allow_suppress=True))

            def add_service(name: object, value: object) -> None:
                self._validate_service(name)
                services_update[name] = self._parse_config(
                    value, allow_suppress=False)

            for key, value in overrides.items():
                if key in ("defaults", "config"):
                    add_defaults(value)
                elif key == "services":
                    if not isinstance(value, dict):
                        raise SyslogGuardError(
                            "SYSLOG_INVALID_CONFIG",
                            {"field": key, "value": value})
                    for name, params in value.items():
                        add_service(name, params)
                elif key in _CONFIG_FIELDS:
                    self._validate_positive(key, value)
                    defaults_update[key] = value
                else:
                    add_service(key, value)

            new_defaults = self._default_config()
            new_defaults.update(defaults_update)
            new_configs = {name: dict(cfg)
                           for name, cfg in self._configs.items()}
            applied: dict[str, dict[str, int]] = {}
            for name, params in services_update.items():
                cfg = dict(new_configs.get(name, {
                    "burst": new_defaults["burst"],
                    "window_seconds": new_defaults["window_seconds"],
                }))
                cfg.update(params)
                new_configs[name] = cfg
                applied[name] = dict(cfg)

            self.burst = new_defaults["burst"]
            self.window_seconds = new_defaults["window_seconds"]
            self.suppress_seconds = new_defaults["suppress_seconds"]
            self._configs = new_configs
            for name in self._buckets:
                self._sync_window_boundary(name)

            return {"defaults": dict(new_defaults), "services": applied}

    def admit(self, service: str, priority: int, now: int) -> Admission:
        self._validate_service(service)
        self._validate_priority(priority)

        with self._lock:
            cfg = self._config_for(service)
            bucket = self._buckets.get(service)
            if bucket is None:
                bucket = self._new_bucket()
                self._buckets[service] = bucket

            window_start = self._roll_window(
                bucket, now, cfg["window_seconds"])

            if (bucket["suppressed"]
                    and now >= bucket["suppressed_until"]):
                self._finish_suppression(service, bucket)

            if priority in BYPASS_PRIORITIES:
                self._stats["admitted"] += 1
                return Admission(service, priority, True, REASON_ADMITTED,
                                 window_start, bucket["used"])

            if bucket["suppressed"]:
                bucket["dropped"] += 1
                bucket["dropped_total"] += 1
                bucket["suppress_dropped"] += 1
                self._stats["suppressed_dropped"] += 1
                return Admission(service, priority, False, REASON_SUPPRESSED,
                                 window_start, bucket["used"])

            if bucket["used"] < cfg["burst"]:
                bucket["used"] += 1
                self._stats["admitted"] += 1
                return Admission(service, priority, True, REASON_ADMITTED,
                                 window_start, bucket["used"])

            bucket["dropped"] += 1
            bucket["dropped_total"] += 1
            self._stats["limited"] += 1
            if bucket["dropped"] >= cfg["burst"]:
                bucket["suppressed"] = True
                bucket["suppressed_until"] = now + self.suppress_seconds
                bucket["suppress_started_at"] = now
                bucket["suppress_dropped"] = 0
            return Admission(service, priority, False, REASON_RATE_LIMITED,
                             window_start, bucket["used"])

    def state(self, service: str) -> dict:
        self._validate_service(service)
        with self._lock:
            cfg = self._config_for(service)
            bucket = self._buckets.get(service)
            result = {
                "service": service,
                "burst": cfg["burst"],
                "window_seconds": cfg["window_seconds"],
                "window_start": None,
                "used": 0,
                "dropped": 0,
                "dropped_total": 0,
                "suppressed": False,
                "suppressed_until": None,
            }
            if bucket is not None:
                result.update({
                    "window_start": bucket["window_start"],
                    "used": bucket["used"],
                    "dropped": bucket["dropped"],
                    "dropped_total": bucket["dropped_total"],
                    "suppressed": bucket["suppressed"],
                    "suppressed_until": bucket["suppressed_until"],
                })
            return result

    def suppression_summary(self, service: str) -> SuppressionSummary | None:
        self._validate_service(service)
        with self._lock:
            return self._summaries.get(service)

    def snapshot(self) -> dict:
        with self._lock:
            services: dict[str, dict] = {}
            for name in sorted(set(self._configs) | set(self._buckets)):
                bucket = self._buckets.get(name)
                summary = self._summaries.get(name)
                services[name] = {
                    "config": dict(self._config_for(name)),
                    "bucket": dict(bucket) if bucket is not None else None,
                    "summary": (None if summary is None else {
                        "service": summary.service,
                        "started_at": summary.started_at,
                        "ended_at": summary.ended_at,
                        "dropped": summary.dropped,
                    }),
                }
            return {
                "version": SNAPSHOT_VERSION,
                "config": self._default_config(),
                "services": services,
                "stats": {"services": len(self._buckets), **self._stats},
            }

    @staticmethod
    def _snapshot_int(value: object, *, nullable: bool = False) -> int | None:
        if value is None and nullable:
            return None
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError("expected integer")
        return value

    def restore(self, state: dict) -> None:
        invalid = SyslogGuardError("SYSLOG_SNAPSHOT_INVALID",
                                   {"state": state})
        if not isinstance(state, dict):
            raise invalid
        version = state.get("version")
        if (not isinstance(version, int) or isinstance(version, bool)
                or version != SNAPSHOT_VERSION):
            raise invalid

        config = state.get("config")
        services = state.get("services")
        stats = state.get("stats")
        if (not isinstance(config, dict) or not isinstance(services, dict)
                or not isinstance(stats, dict)):
            raise invalid

        try:
            new_defaults: dict[str, int] = {}
            for field in _CONFIG_FIELDS:
                value = config[field]
                self._validate_positive(field, value)
                new_defaults[field] = value

            new_configs: dict[str, dict[str, int]] = {}
            new_buckets: dict[str, dict] = {}
            new_summaries: dict[str, SuppressionSummary] = {}

            for name, entry in services.items():
                self._validate_service(name)
                if not isinstance(entry, dict):
                    raise ValueError("invalid service entry")

                raw_config = entry.get("config")
                if raw_config is None:
                    raw_config = {
                        "burst": entry["burst"],
                        "window_seconds": entry["window_seconds"],
                    }
                if not isinstance(raw_config, dict):
                    raise ValueError("invalid service config")
                cfg = {
                    "burst": raw_config["burst"],
                    "window_seconds": raw_config["window_seconds"],
                }
                self._validate_positive("burst", cfg["burst"])
                self._validate_positive("window_seconds", cfg["window_seconds"])
                new_configs[name] = cfg

                raw_bucket = entry.get("bucket")
                if raw_bucket is None and "window_start" in entry:
                    raw_bucket = entry
                if raw_bucket is not None:
                    if not isinstance(raw_bucket, dict):
                        raise ValueError("invalid bucket")
                    bucket = {
                        "window_start": self._snapshot_int(
                            raw_bucket["window_start"], nullable=True),
                        "used": self._snapshot_int(raw_bucket["used"]),
                        "dropped": self._snapshot_int(raw_bucket["dropped"]),
                        "dropped_total": self._snapshot_int(
                            raw_bucket["dropped_total"]),
                        "suppressed": raw_bucket["suppressed"],
                        "suppressed_until": self._snapshot_int(
                            raw_bucket["suppressed_until"], nullable=True),
                        "suppress_started_at": self._snapshot_int(
                            raw_bucket.get("suppress_started_at"),
                            nullable=True),
                        "suppress_dropped": self._snapshot_int(
                            raw_bucket.get("suppress_dropped", 0)),
                        "last_now": self._snapshot_int(
                            raw_bucket.get("last_now"), nullable=True),
                    }
                    if not isinstance(bucket["suppressed"], bool):
                        raise ValueError("invalid suppression flag")
                    for field in ("used", "dropped", "dropped_total",
                                  "suppress_dropped"):
                        self._validate_non_negative(field, bucket[field])
                    if bucket["suppressed"]:
                        if (bucket["suppressed_until"] is None
                                or bucket["suppress_started_at"] is None
                                or bucket["suppressed_until"]
                                < bucket["suppress_started_at"]):
                            raise ValueError("invalid suppression state")
                    elif (bucket["suppressed_until"] is not None
                          or bucket["suppress_started_at"] is not None
                          or bucket["suppress_dropped"] != 0):
                        raise ValueError("inconsistent suppression state")
                    if bucket["suppress_dropped"] > bucket["dropped_total"]:
                        raise ValueError("invalid suppression drop count")
                    if bucket["window_start"] is None:
                        if bucket["used"] or bucket["dropped"]:
                            raise ValueError("invalid empty window")
                    else:
                        window_seconds = cfg["window_seconds"]
                        if bucket["window_start"] % window_seconds != 0:
                            raise ValueError("unaligned window start")
                        if (bucket["last_now"] is not None
                                and self._aligned_start(
                                    bucket["last_now"], window_seconds)
                                != bucket["window_start"]):
                            raise ValueError("window does not match last event")
                    new_buckets[name] = bucket

                raw_summary = entry.get("summary")
                if raw_summary is not None:
                    if not isinstance(raw_summary, dict):
                        raise ValueError("invalid summary")
                    summary_service = raw_summary.get("service", name)
                    if summary_service != name:
                        raise ValueError("summary service mismatch")
                    summary = SuppressionSummary(
                        service=name,
                        started_at=self._snapshot_int(
                            raw_summary["started_at"]),
                        ended_at=self._snapshot_int(
                            raw_summary["ended_at"]),
                        dropped=self._snapshot_int(
                            raw_summary["dropped"]),
                    )
                    self._validate_non_negative(
                        "summary_dropped", summary.dropped)
                    if summary.ended_at < summary.started_at:
                        raise ValueError("invalid summary interval")
                    new_summaries[name] = summary

            new_stats: dict[str, int] = {}
            for field in _COUNTER_FIELDS:
                value = stats[field]
                self._validate_non_negative(field, value)
                new_stats[field] = value
            if "services" in stats:
                snapshot_services = stats["services"]
                self._validate_non_negative("services", snapshot_services)
                if snapshot_services != len(new_buckets):
                    raise ValueError("services count mismatch")
        except (KeyError, TypeError, ValueError, AttributeError):
            raise invalid from None

        with self._lock:
            self.burst = new_defaults["burst"]
            self.window_seconds = new_defaults["window_seconds"]
            self.suppress_seconds = new_defaults["suppress_seconds"]
            self._configs = new_configs
            self._buckets = new_buckets
            self._summaries = new_summaries
            self._stats = new_stats
        return None

    def stats(self) -> dict:
        with self._lock:
            return {
                "services": len(self._buckets),
                "admitted": self._stats["admitted"],
                "limited": self._stats["limited"],
                "suppressed_dropped": self._stats["suppressed_dropped"],
                "summaries": self._stats["summaries"],
            }
