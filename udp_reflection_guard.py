"""UDP reflection mitigation: request/response pairing, amplification ratio, bans."""

from __future__ import annotations

import threading


class UdpReflectionError(ValueError):
    """Raised when a reflection mitigation step is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class UdpReflectionGuard:
    """Pair datagram requests with their responses and judge amplification."""

    def __init__(self, *, ratio: float = 10.0,
                 min_bytes: int = 512, ttl: int = 30,
                 ban_ttl: int = 60, ban_cap: int = 256,
                 whitelist=()) -> None:
        self.ratio = ratio
        self.min_bytes = min_bytes
        self.ttl = ttl
        self.ban_ttl = ban_ttl
        self.ban_cap = ban_cap
        self.whitelist = tuple(whitelist)
        self._lock = threading.RLock()

    def classify(self, *, service, req_bytes, resp_bytes):
        raise NotImplementedError

    def note_request(self, *, src, dst, sport, dport, service,
                     req_bytes, now):
        raise NotImplementedError

    def note_response(self, *, token, resp_bytes, now):
        raise NotImplementedError

    def note_unsolicited(self, *, src, dst, dport, resp_bytes, now):
        raise NotImplementedError

    def expire_pairs(self, now):
        raise NotImplementedError

    def is_banned(self, *, src, now):
        raise NotImplementedError

    def banned_sources(self, now):
        raise NotImplementedError

    def pending_pairs(self):
        raise NotImplementedError

    def stats(self):
        raise NotImplementedError

    def snapshot(self):
        raise NotImplementedError

    def restore(self, state):
        raise NotImplementedError
