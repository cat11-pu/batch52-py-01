"""FUSE mount governor: option checks, daemon health probing, orphan sweeps."""

from __future__ import annotations

import copy
import math
import re
import threading
import time

KNOWN_OPTIONS = (
    "allow_other",
    "allow_root",
    "async_read",
    "default_permissions",
    "nodev",
    "noexec",
    "nosuid",
    "ro",
    "rw",
    "sync_read",
)

SPEC_FIELDS = ("user", "mountpoint", "source", "options", "daemon")

_STAT_KEYS = ("mounts", "umounts", "busy_rejections", "probes", "sweeps")
_MOUNT_ID_RE = re.compile(r"m-([1-9][0-9]*)\Z")


class MountError(ValueError):
    """Raised when a mount request is refused."""

    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


class FuseMountGovernor:
    """Govern user space filesystem mounts, daemon health and cleanup."""

    def __init__(self, *, max_mounts_per_user=8, probe_timeout=5.0,
                 allow_other_enabled=False):
        self.max_mounts_per_user = max_mounts_per_user
        self.probe_timeout = probe_timeout
        self.allow_other_enabled = allow_other_enabled
        self._lock = threading.RLock()
        self._mounts = {}
        self._daemons = {}
        self._stats = {key: 0 for key in _STAT_KEYS}
        self._blocked_mountpoints = set()
        self._next_mount_number = 1

    def check_options(self, opts):
        """Return a normalized, sorted option tuple."""
        if isinstance(opts, dict):
            raise MountError(
                "FUSE_OPTION_UNKNOWN", "options must be an iterable of names"
            )
        if isinstance(opts, str):
            values = opts.split(",")
        else:
            try:
                values = list(opts)
            except (TypeError, ValueError):
                raise MountError(
                    "FUSE_OPTION_UNKNOWN", "options must be an iterable of names"
                ) from None

        normalized = set()
        for option in values:
            if not isinstance(option, str):
                raise MountError(
                    "FUSE_OPTION_UNKNOWN", "option names must be strings"
                )
            name = option.strip()
            if name not in KNOWN_OPTIONS:
                raise MountError("FUSE_OPTION_UNKNOWN", name or "<blank>")
            normalized.add(name)

        if "allow_other" in normalized and "allow_root" in normalized:
            raise MountError(
                "FUSE_OPTION_CONFLICT",
                "allow_other and allow_root are mutually exclusive",
            )
        if "allow_other" in normalized and not self.allow_other_enabled:
            raise MountError(
                "FUSE_ALLOW_OTHER_DISABLED",
                "allow_other is disabled at the system level",
            )

        normalized.add("default_permissions")
        return tuple(sorted(normalized))

    def mount(self, spec):
        """Validate and record a mount request."""
        with self._lock:
            normalized_spec = self._normalize_spec(spec)
            options = self.check_options(normalized_spec["options"])
            mountpoint = normalized_spec["mountpoint"]

            if mountpoint in self._blocked_mountpoints:
                raise MountError(
                    "FUSE_MOUNTPOINT_BUSY", "mountpoint is isolated"
                )
            if any(
                record["status"] == "mounted"
                and record["mountpoint"] == mountpoint
                for record in self._mounts.values()
            ):
                raise MountError(
                    "FUSE_MOUNTPOINT_BUSY", "mountpoint already has a mount"
                )

            user = normalized_spec["user"]
            user_mounts = sum(
                record["status"] == "mounted" and record["user"] == user
                for record in self._mounts.values()
            )
            if user_mounts >= self.max_mounts_per_user:
                raise MountError(
                    "FUSE_USER_MOUNT_LIMIT", "per-user mount limit reached"
                )

            mount_id = f"m-{self._next_mount_number}"
            daemon_id = normalized_spec["daemon"]
            record = {
                "mount_id": mount_id,
                "user": user,
                "mountpoint": mountpoint,
                "source": normalized_spec["source"],
                "options": options,
                "daemon": daemon_id,
                "status": "mounted",
                "busy": False,
                "isolated": False,
            }

            self._next_mount_number += 1
            self._mounts[mount_id] = record
            if daemon_id not in self._daemons:
                self._daemons[daemon_id] = time.monotonic()
            self._stats["mounts"] += 1
            return mount_id

    def probe(self, daemon_id, *, now=None):
        """Probe a daemon and reclaim its mounts if its heartbeat is stale."""
        with self._lock:
            self._stats["probes"] += 1
            if not self._known_daemon(daemon_id):
                raise MountError("FUSE_DAEMON_UNKNOWN", daemon_id)

            current = (
                time.monotonic()
                if now is None
                else self._valid_timestamp(now, "now")
            )
            last_beat = self._daemons[daemon_id]
            if last_beat is not None and current - last_beat <= self.probe_timeout:
                return "healthy"

            for mount_id in self._sorted_mount_ids():
                record = self._mounts[mount_id]
                if (
                    record["status"] == "mounted"
                    and record["daemon"] == daemon_id
                ):
                    self._reclaim(record, isolate=True)
            return "stale"

    def beat(self, daemon_id, at):
        """Record the latest heartbeat for a known daemon."""
        with self._lock:
            if not self._known_daemon(daemon_id):
                raise MountError("FUSE_DAEMON_UNKNOWN", daemon_id)
            self._daemons[daemon_id] = self._valid_timestamp(at, "at")

    def umount(self, mount_id, *, lazy=False):
        """Unmount a mount unless it is busy and this is not a lazy unmount."""
        with self._lock:
            record = self._get_mount(mount_id)
            if record["status"] != "mounted":
                return True
            if record["busy"] and not lazy:
                self._stats["busy_rejections"] += 1
                raise MountError(
                    "FUSE_UMOUNT_BUSY", "mountpoint has active users"
                )
            self._reclaim(record, isolate=False)
            return True

    def sweep_orphans(self, *, now=None):
        """Lazily reclaim mounted records whose daemon heartbeat is stale."""
        with self._lock:
            current = (
                time.monotonic()
                if now is None
                else self._valid_timestamp(now, "now")
            )
            active = [
                record
                for record in self._mounts.values()
                if record["status"] == "mounted"
            ]
            known_beats = [
                self._daemons[record["daemon"]]
                for record in active
                if self._daemons.get(record["daemon"]) is not None
            ]
            newest_beat = max(known_beats) if known_beats else None
            spread = (
                max(known_beats) - min(known_beats) if known_beats else 0
            )

            candidates = []
            for record in active:
                last_beat = self._daemons.get(record["daemon"])
                if (
                    last_beat is None
                    or current - last_beat
                    > self._sweep_timeout(last_beat, newest_beat, spread)
                ):
                    candidates.append(
                        (
                            record["mount_id"],
                            record["user"],
                            record["daemon"],
                            record["mountpoint"],
                        )
                    )

            reclaimed = []
            for mount_id, user, daemon_id, mountpoint in sorted(
                candidates, key=lambda item: self._mount_number(item[0])
            ):
                record = self._mounts.get(mount_id)
                if record is None:
                    continue
                # Cleanup identifies a mount by ID and its creator, never by
                # mountpoint alone: another user may own the same path.
                if (
                    record["status"] != "mounted"
                    or record["user"] != user
                    or record["daemon"] != daemon_id
                    or record["mountpoint"] != mountpoint
                ):
                    continue
                self._reclaim(record, isolate=True)
                self._stats["sweeps"] += 1
                reclaimed.append(mount_id)
            return tuple(reclaimed)

    def mounts_for(self, user):
        """Return a snapshot of a user's active mount records."""
        with self._lock:
            if isinstance(user, str):
                user = user.strip()
            records = [
                copy.deepcopy(record)
                for record in self._mounts.values()
                if record["status"] == "mounted" and record["user"] == user
            ]
            records.sort(key=lambda record: self._mount_number(record["mount_id"]))
            return tuple(records)

    def state(self, mount_id):
        """Return the current state of a mount."""
        with self._lock:
            return self._get_mount(mount_id)["status"]

    def mark_busy(self, mount_id, busy=True):
        """Mark whether a mounted path currently has active users."""
        with self._lock:
            record = self._get_mount(mount_id)
            record["busy"] = bool(busy)

    def snapshot(self):
        """Return a deep, self-contained copy of the governor state."""
        with self._lock:
            return {
                "mounts": copy.deepcopy(self._mounts),
                "daemons": copy.deepcopy(self._daemons),
                "stats": copy.deepcopy(self._stats),
            }

    def restore(self, state):
        """Atomically replace state from a snapshot."""
        with self._lock:
            mounts, daemons, stats, blocked = self._validate_snapshot(state)
            self._mounts = mounts
            self._daemons = daemons
            self._stats = stats
            self._blocked_mountpoints = blocked
            numbers = [
                self._mount_number(mount_id) for mount_id in self._mounts
            ]
            self._next_mount_number = max(numbers, default=0) + 1

    def stats(self):
        """Return a copy of the operation counters."""
        with self._lock:
            return dict(self._stats)

    def _normalize_spec(self, spec):
        if not isinstance(spec, dict):
            raise MountError("FUSE_SPEC_INVALID", "spec must be a dictionary")
        if any(field not in spec for field in SPEC_FIELDS):
            raise MountError("FUSE_SPEC_INVALID", "spec is missing required fields")

        normalized = {}
        for field in ("user", "mountpoint", "source", "daemon"):
            value = spec[field]
            if not isinstance(value, str) or not value.strip():
                raise MountError(
                    "FUSE_SPEC_INVALID", f"{field} must be a non-empty string"
                )
            normalized[field] = value.strip()

        options = spec["options"]
        if isinstance(options, str):
            option_values = options.split(",")
        elif isinstance(options, (list, tuple)):
            option_values = options
        else:
            raise MountError(
                "FUSE_SPEC_INVALID", "options must be a sequence of names"
            )
        for option in option_values:
            if not isinstance(option, str) or not option.strip():
                raise MountError(
                    "FUSE_SPEC_INVALID",
                    "options must contain non-empty strings",
                )
        normalized["options"] = tuple(option_values)
        return normalized

    def _get_mount(self, mount_id):
        try:
            record = self._mounts.get(mount_id)
        except TypeError:
            record = None
        if record is None:
            raise MountError("FUSE_MOUNT_UNKNOWN", mount_id)
        return record

    def _known_daemon(self, daemon_id):
        try:
            return daemon_id in self._daemons
        except TypeError:
            return False

    @staticmethod
    def _valid_timestamp(value, field):
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise MountError(
                "FUSE_SPEC_INVALID", f"{field} must be a finite number"
            )
        return value

    def _reclaim(self, record, *, isolate):
        record["status"] = "unmounted"
        record["busy"] = False
        if isolate:
            record["isolated"] = True
            self._blocked_mountpoints.add(record["mountpoint"])
        self._stats["umounts"] += 1

    def _sorted_mount_ids(self):
        return sorted(self._mounts, key=self._mount_number)

    def _sweep_timeout(self, heartbeat, newest_beat, spread):
        timeout = self.probe_timeout
        # A batch sweep may race a heartbeat flush. When daemon clocks are
        # visibly skewed, grant the newest heartbeat one extra lease interval;
        # older peers still expire against the normal hard timeout.
        if (
            newest_beat is not None
            and spread > self.probe_timeout
            and heartbeat >= newest_beat
        ):
            timeout *= 2
        return timeout

    @staticmethod
    def _mount_number(mount_id):
        match = _MOUNT_ID_RE.fullmatch(mount_id) if isinstance(
            mount_id, str
        ) else None
        return int(match.group(1)) if match else float("inf")

    def _validate_snapshot(self, state):
        invalid = MountError(
            "FUSE_SNAPSHOT_INVALID", "snapshot has an invalid structure"
        )
        if not isinstance(state, dict):
            raise invalid
        if set(state) != {"mounts", "daemons", "stats"}:
            raise invalid

        raw_mounts = state["mounts"]
        raw_daemons = state["daemons"]
        raw_stats = state["stats"]
        if not isinstance(raw_mounts, (dict, list)):
            raise invalid
        if not isinstance(raw_daemons, dict):
            raise invalid
        if not isinstance(raw_stats, dict):
            raise invalid
        if set(raw_stats) != set(_STAT_KEYS):
            raise invalid

        stats = {}
        for key in _STAT_KEYS:
            value = raw_stats[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise invalid
            stats[key] = value

        daemons = {}
        for daemon_id, last_beat in raw_daemons.items():
            if not isinstance(daemon_id, str) or not daemon_id.strip():
                raise invalid
            if isinstance(last_beat, bool) or not isinstance(
                last_beat, (int, float)
            ):
                raise invalid
            if not math.isfinite(last_beat):
                raise invalid
            daemons[daemon_id] = last_beat

        record_fields = {
            "mount_id",
            "user",
            "mountpoint",
            "source",
            "options",
            "daemon",
            "status",
            "busy",
            "isolated",
        }
        required_fields = record_fields - {"busy", "isolated"}
        mounts = {}
        blocked = set()
        if isinstance(raw_mounts, dict):
            raw_items = list(raw_mounts.items())
        else:
            raw_items = []
            for raw_record in raw_mounts:
                if not isinstance(raw_record, dict):
                    raise invalid
                if "mount_id" not in raw_record:
                    raise invalid
                raw_items.append((raw_record["mount_id"], raw_record))

        for mount_id, raw_record in raw_items:
            if not isinstance(mount_id, str) or not _MOUNT_ID_RE.fullmatch(mount_id):
                raise invalid
            if not isinstance(raw_record, dict):
                raise invalid
            if not required_fields.issubset(raw_record):
                raise invalid
            if not set(raw_record).issubset(record_fields):
                raise invalid
            if raw_record["mount_id"] != mount_id:
                raise invalid
            if mount_id in mounts:
                raise invalid

            for field in ("user", "mountpoint", "source", "daemon"):
                value = raw_record[field]
                if not isinstance(value, str) or not value.strip():
                    raise invalid
            if raw_record["daemon"] not in daemons:
                raise invalid
            if raw_record["status"] not in ("mounted", "unmounted"):
                raise invalid
            if "busy" in raw_record and not isinstance(raw_record["busy"], bool):
                raise invalid
            if "isolated" in raw_record and not isinstance(
                raw_record["isolated"], bool
            ):
                raise invalid

            options = raw_record["options"]
            if not isinstance(options, (list, tuple)):
                raise invalid
            normalized_options = []
            for option in options:
                if not isinstance(option, str) or not option.strip():
                    raise invalid
                name = option.strip()
                if name not in KNOWN_OPTIONS:
                    raise invalid
                normalized_options.append(name)
            if len(normalized_options) != len(set(normalized_options)):
                raise invalid

            record = {
                "mount_id": mount_id,
                "user": raw_record["user"],
                "mountpoint": raw_record["mountpoint"],
                "source": raw_record["source"],
                "options": tuple(normalized_options),
                "daemon": raw_record["daemon"],
                "status": raw_record["status"],
                "busy": raw_record.get("busy", False),
                "isolated": raw_record.get("isolated", False),
            }
            mounts[mount_id] = record
            if record["isolated"]:
                blocked.add(record["mountpoint"])

        return mounts, daemons, stats, blocked
