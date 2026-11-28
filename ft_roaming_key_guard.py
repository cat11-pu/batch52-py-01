"""802.11r 快速漫游密钥持有者：PMK-R0 与 PMK-R1 命名、域一致性校验与缓存老化。"""

from __future__ import annotations

import threading
from dataclasses import dataclass


class FtRoamingError(ValueError):
    """FT 请求被拒绝时抛出，code 为稳定原因码。"""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class HolderInfo:
    sta_mac: str
    pmk_r0_name: str
    mdid: str
    ssid: str
    rsnxe: str
    created_at: int
    last_used_at: int
    uses: int


@dataclass(frozen=True)
class FtAuthResult:
    accepted: bool
    code: str
    pmk_r1_name: str | None
    target_bssid: str
    requires_full_auth: bool


class FtRoamingGuard:
    """AP 侧的 FT 密钥持有者缓存与认证校验。"""

    def __init__(self, *, mdid: str, r0kh_id: str, r1kh_id: str = "",
                 capacity: int = 16, idle_timeout: int = 600) -> None:
        self.mdid = mdid
        self.r0kh_id = r0kh_id
        self.r1kh_id = r1kh_id
        self.capacity = capacity
        self.idle_timeout = idle_timeout
        self._lock = threading.RLock()

    def derive_pmk_r0(self, *, sta_mac: str, mdid: str, ssid: str,
                      pmk: str) -> bytes:
        raise NotImplementedError

    def pmk_r0_name(self, *, sta_mac: str, mdid: str, ssid: str) -> str:
        raise NotImplementedError

    def derive_pmk_r1(self, *, pmk_r0_name: str, target_bssid: str) -> bytes:
        raise NotImplementedError

    def pmk_r1_name(self, *, pmk_r0_name: str, target_bssid: str) -> str:
        raise NotImplementedError

    def register_pmk_r0(self, *, sta_mac: str, pmk_r0: bytes, mdid: str,
                        ssid: str, rsnxe: str, now: int = 0) -> HolderInfo:
        raise NotImplementedError

    def holder_for(self, sta_mac: str) -> HolderInfo | None:
        raise NotImplementedError

    def handle_ft_auth(self, *, sta_mac: str, mdid: str, ssid: str, rsnxe: str,
                       target_bssid: str, now: int = 0) -> FtAuthResult:
        raise NotImplementedError

    def begin_ft_flow(self, sta_mac: str) -> str:
        raise NotImplementedError

    def end_ft_flow(self, handle: str) -> bool:
        raise NotImplementedError

    def purge_idle(self, now: int = 0) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
