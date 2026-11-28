"""FUSE mount governor: option checks, daemon health probing, orphan sweeps."""

from __future__ import annotations

import threading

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

    def check_options(self, opts):
        raise NotImplementedError

    def mount(self, spec):
        raise NotImplementedError

    def probe(self, daemon_id, *, now=None):
        raise NotImplementedError

    def beat(self, daemon_id, at):
        raise NotImplementedError

    def umount(self, mount_id, *, lazy=False):
        raise NotImplementedError

    def sweep_orphans(self, *, now=None):
        raise NotImplementedError

    def mounts_for(self, user):
        raise NotImplementedError

    def state(self, mount_id):
        raise NotImplementedError

    def mark_busy(self, mount_id, busy=True):
        raise NotImplementedError

    def snapshot(self):
        raise NotImplementedError

    def restore(self, state):
        raise NotImplementedError

    def stats(self):
        raise NotImplementedError
