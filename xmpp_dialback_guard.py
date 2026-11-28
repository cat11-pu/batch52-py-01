"""XMPP 服务端互联的拨号回拨校验：流隔离、拨号键与节投递授权。"""

from __future__ import annotations

import threading
from dataclasses import dataclass

STANZA_KINDS = ("message", "iq", "presence")
STREAM_OPENING = "opening"
STREAM_VERIFIED = "verified"
STREAM_CLOSED = "closed"


class DialbackError(ValueError):
    """拨号回拨流程被拒绝时抛出，code 为稳定原因码。"""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class StreamInfo:
    local_domain: str
    remote_domain: str
    stream_id: str
    state: str
    opened_at: str
    bytes_in: int
    authorized: bool


@dataclass(frozen=True)
class DialbackResult:
    accepted: bool
    code: str
    state: str
    reason: str


class XmppDialbackGuard:
    """按本端域、对端域与流 ID 隔离的拨号回拨台账。"""

    def __init__(self, *, local_domain: str, stream_secret: str = "",
                 max_streams_per_peer: int = 4, clock=None) -> None:
        self.local_domain = local_domain
        self.stream_secret = stream_secret
        self.max_streams_per_peer = max_streams_per_peer
        self._clock = clock
        self._lock = threading.RLock()

    def register_domain_key(self, domain: str, key: str) -> None:
        raise NotImplementedError

    def expected_key(self, from_domain: str, to_domain: str,
                     stream_id: str) -> str:
        raise NotImplementedError

    def open_stream(self, *, stream_id: str, from_domain: str,
                    to_domain: str, now=None) -> StreamInfo:
        raise NotImplementedError

    def verify_dialback(self, *, stream_id: str, from_domain: str,
                        to_domain: str, key: str, now=None) -> DialbackResult:
        raise NotImplementedError

    def accept_stanza(self, *, stream_id: str, remote_domain: str,
                      stanza: dict, now=None) -> int:
        raise NotImplementedError

    def record_bytes(self, *, stream_id: str, remote_domain: str,
                     count: int) -> int:
        raise NotImplementedError

    def close_stream(self, stream_id: str, remote_domain: str) -> bool:
        raise NotImplementedError

    def stream_state(self, stream_id: str, remote_domain: str) -> str:
        raise NotImplementedError

    def streams_for(self, remote_domain: str) -> list[StreamInfo]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
