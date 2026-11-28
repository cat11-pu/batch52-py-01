"""Server-Sent Events stream guard: sequence numbers, replay by Last-Event-ID, buffering."""

from __future__ import annotations

import threading


class SseStreamError(ValueError):
    """Raised when a stream operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class SseStreamGuard:
    """Keep per-channel event buffers and per-connection delivery cursors."""

    def __init__(self, *, buffer_limit: int = 1024,
                 max_streams_per_account: int = 4) -> None:
        self.buffer_limit = buffer_limit
        self.max_streams_per_account = max_streams_per_account
        self._lock = threading.RLock()

    def publish(self, *, channel, data, now=None):
        raise NotImplementedError

    def subscribe(self, *, sid, account, channel, token_expires_at, now=None):
        raise NotImplementedError

    def poll(self, *, sid, now=None):
        raise NotImplementedError

    def resume(self, *, sid, last_id, now=None):
        raise NotImplementedError

    def close(self, *, sid, reason="client"):
        raise NotImplementedError

    def active(self, sid):
        raise NotImplementedError

    def refresh_token(self, *, sid, token_expires_at, now=None):
        raise NotImplementedError

    def token_state(self, *, sid, now=None):
        raise NotImplementedError

    def buffered(self, channel):
        raise NotImplementedError

    def oldest_seq(self, channel):
        raise NotImplementedError

    def latest_seq(self, channel):
        raise NotImplementedError

    def snapshot(self):
        raise NotImplementedError

    def restore(self, state):
        raise NotImplementedError

    def stats(self):
        raise NotImplementedError
