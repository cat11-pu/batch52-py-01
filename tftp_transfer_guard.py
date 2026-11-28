"""TFTP 传输治理：请求校验、选项协商、块号跟踪与额度封顶。"""

from __future__ import annotations

import threading
from dataclasses import dataclass

MODES = ("octet", "netascii")
DEFAULT_BLKSIZE = 512
DEFAULT_TIMEOUT = 5
MIN_BLKSIZE = 8
MAX_BLKSIZE = 65464
MIN_TIMEOUT = 1
MAX_TIMEOUT = 255


class TftpError(ValueError):
    """传输操作被拒绝时抛出，code 为稳定原因码。"""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class TransferInfo:
    transfer_id: str
    client_id: str
    client_tid: int
    server_tid: int
    path: str
    mode: str
    blksize: int
    timeout: int
    state: str
    expected_block: int
    bytes_received: int


@dataclass(frozen=True)
class DataAck:
    transfer_id: str
    accepted: bool
    block: int
    next_block: int
    bytes_received: int
    duplicate: bool
    code: str


class TftpTransferGuard:
    """维护并发传输台账、选项边界与字节额度。"""

    def __init__(self, *, max_concurrent_per_client: int = 4,
                 max_file_bytes: int = 1_000_000,
                 total_byte_budget: int = 10_000_000,
                 default_blksize: int = DEFAULT_BLKSIZE,
                 port_base: int = 40000) -> None:
        self.max_concurrent_per_client = max_concurrent_per_client
        self.max_file_bytes = max_file_bytes
        self.total_byte_budget = total_byte_budget
        self.default_blksize = default_blksize
        self.port_base = port_base
        self._lock = threading.RLock()

    def negotiate_options(self, options: dict | None = None) -> dict:
        raise NotImplementedError

    def begin_transfer(self, *, client_id: str, client_tid: int, path: str,
                       mode: str = "octet", options: dict | None = None,
                       now: int = 0) -> TransferInfo:
        raise NotImplementedError

    def accept_data(self, *, transfer_id: str, block: int, payload: bytes,
                    client_tid: int, now: int = 0) -> DataAck:
        raise NotImplementedError

    def server_tid_for(self, transfer_id: str) -> int:
        raise NotImplementedError

    def transfer_info(self, transfer_id: str) -> TransferInfo:
        raise NotImplementedError

    def complete_transfer(self, transfer_id: str) -> TransferInfo:
        raise NotImplementedError

    def abort_transfer(self, transfer_id: str, reason: str = "") -> bool:
        raise NotImplementedError

    def active_transfers(self, client_id: str | None = None) -> list[TransferInfo]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
