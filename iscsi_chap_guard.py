"""iSCSI login guard: CSG/NSG stages, CHAP challenge-response, mutual CHAP, initiator ACLs."""

from __future__ import annotations

import threading


class IscsiLoginError(ValueError):
    """Raised when an iSCSI login step is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class IscsiChapGuard:
    """Keep per-connection login state for one iSCSI target portal."""

    def __init__(self, *, target_name: str, target_secret: str,
                 initiator_acls: dict, max_failures: int = 3,
                 ban_seconds: int = 300,
                 max_sessions: int = 4) -> None:
        self.target_name = target_name
        self.target_secret = target_secret
        self.initiator_acls = dict(initiator_acls)
        self.max_failures = max_failures
        self.ban_seconds = ban_seconds
        self.max_sessions = max_sessions
        self._lock = threading.RLock()

    def begin_login(self, *, cid, initiator_name, offered_auth=("CHAP", "None"),
                    header_digest="CRC32C", data_digest="None", now=None):
        raise NotImplementedError

    def negotiate(self, *, cid, header_digest, data_digest):
        raise NotImplementedError

    def chap_challenge(self, *, cid, now=None):
        raise NotImplementedError

    def chap_verify(self, *, cid, response, now=None):
        raise NotImplementedError

    def mutual_response(self, *, cid):
        raise NotImplementedError

    def advance(self, *, cid):
        raise NotImplementedError

    def stage(self, cid):
        raise NotImplementedError

    def session_state(self, cid):
        raise NotImplementedError

    def close_session(self, *, cid, now=None):
        raise NotImplementedError

    def active_sessions(self, initiator_name=None):
        raise NotImplementedError

    def failures(self, initiator_name):
        raise NotImplementedError

    def is_banned(self, *, initiator_name, now=None):
        raise NotImplementedError

    def snapshot(self):
        raise NotImplementedError

    def restore(self, state):
        raise NotImplementedError

    def stats(self):
        raise NotImplementedError
