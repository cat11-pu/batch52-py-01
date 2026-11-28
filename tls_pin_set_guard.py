"""TLS certificate pin sets: current and backup SPKI hashes, rotation, violation reports."""

from __future__ import annotations

import threading


class TlsPinError(ValueError):
    """Raised when a pin set operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class TlsPinSetGuard:
    """Keep per-host pin sets and judge presented certificate chains."""

    def __init__(self, *, mode: str = "enforce") -> None:
        self.mode = mode
        self._lock = threading.RLock()

    def add_pin_set(self, *, host, version, pins, not_before, not_after,
                    backup=False):
        raise NotImplementedError

    def pin_sets(self, host):
        raise NotImplementedError

    def current_version(self, host):
        raise NotImplementedError

    def promote_backup(self, *, host, version, not_before, not_after):
        raise NotImplementedError

    def set_mode(self, *, host, mode):
        raise NotImplementedError

    def verify_chain(self, *, host, spki_sha256, now):
        raise NotImplementedError

    def violations(self, host=None):
        raise NotImplementedError

    def stats(self):
        raise NotImplementedError

    def snapshot(self):
        raise NotImplementedError

    def restore(self, state):
        raise NotImplementedError
