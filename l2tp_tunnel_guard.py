"""L2TP 控制连接治理：隧道与会话状态机、AVP 校验、序号窗口与隐藏 AVP 还原。"""

from __future__ import annotations

import threading
from dataclasses import dataclass

CONTROL_TYPES = ("SCCRQ", "SCCRP", "SCCCN", "ICRQ", "ICRP", "ICCN",
                 "HELLO", "StopCCN")

TUNNEL_IDLE = "idle"
TUNNEL_OPENING = "opening"
TUNNEL_ESTABLISHED = "established"
TUNNEL_CLOSED = "closed"


class L2tpError(ValueError):
    """控制连接操作被拒绝时抛出，code 为稳定原因码。"""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class TunnelState:
    tunnel_id: int
    peer_tunnel_id: int
    state: str
    expected_ns: int
    sessions: tuple[int, ...]


@dataclass(frozen=True)
class ControlAck:
    tunnel_id: int
    msg_type: str
    ns: int
    nr: int
    expected_ns: int
    accepted: bool
    code: str


class L2tpTunnelGuard:
    """按端点维护 L2TP 控制连接、会话与序号窗口。"""

    def __init__(self, *, endpoint_id: str = "lns", shared_secret: str | None = None,
                 max_tunnels: int = 8, max_sessions_per_tunnel: int = 4) -> None:
        self.endpoint_id = endpoint_id
        self.shared_secret = shared_secret
        self.max_tunnels = max_tunnels
        self.max_sessions_per_tunnel = max_sessions_per_tunnel
        self._lock = threading.RLock()

    def begin_tunnel(self, *, tunnel_id: int, peer_tunnel_id: int,
                     peer_host: str, now=None) -> TunnelState:
        raise NotImplementedError

    def accept_control(self, *, tunnel_id: int, msg_type: str, ns: int, nr: int,
                       avps: dict | None = None, hidden_avps=(),
                       now=None) -> ControlAck:
        raise NotImplementedError

    def required_avps(self, msg_type: str) -> tuple[str, ...]:
        raise NotImplementedError

    def hide_avp(self, *, plaintext: str, vector_hex: str) -> str:
        raise NotImplementedError

    def restore_hidden(self, ciphertext_hex: str) -> str:
        raise NotImplementedError

    def allocate_tunnel_id(self) -> int:
        raise NotImplementedError

    def allocate_session_id(self, tunnel_id: int) -> int:
        raise NotImplementedError

    def open_session(self, *, tunnel_id: int, session_id: int,
                     call_serial: int) -> int:
        raise NotImplementedError

    def close_session(self, *, tunnel_id: int, session_id: int) -> bool:
        raise NotImplementedError

    def stop_tunnel(self, tunnel_id: int, *, result_code: int = 1) -> int:
        raise NotImplementedError

    def tunnel_state(self, tunnel_id: int) -> str:
        raise NotImplementedError

    def sessions_for(self, tunnel_id: int) -> list[int]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
