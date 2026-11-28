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
BLOCK_MODULO = 65536
SNAPSHOT_VERSION = 1

STATE_ACTIVE = "active"
STATE_DONE = "done"
STATE_ABORTED = "aborted"

STAT_KEYS = ("transfers_started", "transfers_completed", "transfers_aborted",
             "duplicate_blocks", "bytes_accepted")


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


@dataclass
class _Transfer:
    """台账内部的可变记录，对外只暴露冻结的 TransferInfo。"""

    transfer_id: str
    client_id: str
    client_tid: int
    server_tid: int
    path: str
    mode: str
    blksize: int
    timeout: int
    state: str = STATE_ACTIVE
    expected_block: int = 1
    bytes_received: int = 0
    last_block: int | None = None
    last_block_size: int = 0

    def info(self) -> TransferInfo:
        return TransferInfo(
            transfer_id=self.transfer_id,
            client_id=self.client_id,
            client_tid=self.client_tid,
            server_tid=self.server_tid,
            path=self.path,
            mode=self.mode,
            blksize=self.blksize,
            timeout=self.timeout,
            state=self.state,
            expected_block=self.expected_block,
            bytes_received=self.bytes_received,
        )


def _parse_decimal(value: object, code: str) -> int:
    if isinstance(value, bool):
        raise TftpError(code, value)
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text or any(ch < "0" or ch > "9" for ch in text):
        raise TftpError(code, value)
    return int(text)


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
        self._transfers: dict[str, _Transfer] = {}
        self._next_transfer_seq = 1
        self._next_port_seq = 0
        self._budget_used = 0
        self._stats = {key: 0 for key in STAT_KEYS}

    @staticmethod
    def _validate_path(path: str) -> str:
        if not isinstance(path, str) or not path.strip():
            raise TftpError("TFTP_BAD_PATH", path)
        segments = path.replace("\\", "/").split("/")
        if any(segment == ".." for segment in segments):
            raise TftpError("TFTP_BAD_PATH", path)
        return path

    def negotiate_options(self, options: dict | None = None) -> dict:
        negotiated = {"blksize": self.default_blksize,
                      "timeout": DEFAULT_TIMEOUT}
        if not options:
            return negotiated
        if "blksize" in options:
            blksize = _parse_decimal(options["blksize"], "TFTP_BAD_OPTION")
            if not MIN_BLKSIZE <= blksize <= MAX_BLKSIZE:
                raise TftpError("TFTP_BAD_OPTION", options["blksize"])
            negotiated["blksize"] = blksize
        if "timeout" in options:
            timeout = _parse_decimal(options["timeout"], "TFTP_BAD_OPTION")
            if not MIN_TIMEOUT <= timeout <= MAX_TIMEOUT:
                raise TftpError("TFTP_BAD_OPTION", options["timeout"])
            negotiated["timeout"] = timeout
        return negotiated

    def begin_transfer(self, *, client_id: str, client_tid: int, path: str,
                       mode: str = "octet", options: dict | None = None,
                       now: int = 0) -> TransferInfo:
        self._validate_path(path)
        if mode not in MODES:
            raise TftpError("TFTP_BAD_MODE", mode)
        negotiated = self.negotiate_options(options)
        with self._lock:
            active = sum(1 for row in self._transfers.values()
                         if row.client_id == client_id
                         and row.state == STATE_ACTIVE)
            if active >= self.max_concurrent_per_client:
                raise TftpError("TFTP_TOO_MANY_TRANSFERS", client_id)
            transfer_id = "t-%d" % self._next_transfer_seq
            self._next_transfer_seq += 1
            server_tid = self.port_base + self._next_port_seq
            self._next_port_seq += 1
            row = _Transfer(transfer_id=transfer_id, client_id=client_id,
                            client_tid=client_tid, server_tid=server_tid,
                            path=path, mode=mode,
                            blksize=negotiated["blksize"],
                            timeout=negotiated["timeout"])
            self._transfers[transfer_id] = row
            self._stats["transfers_started"] += 1
            return row.info()

    def _lookup(self, transfer_id: str) -> _Transfer:
        row = self._transfers.get(transfer_id)
        if row is None:
            raise TftpError("TFTP_UNKNOWN_TRANSFER", transfer_id)
        return row

    def accept_data(self, *, transfer_id: str, block: int, payload: bytes,
                    client_tid: int, now: int = 0) -> DataAck:
        payload = bytes(payload)
        with self._lock:
            row = self._lookup(transfer_id)
            if row.state != STATE_ACTIVE:
                raise TftpError("TFTP_TRANSFER_CLOSED", transfer_id)
            if client_tid != row.client_tid:
                raise TftpError("TFTP_BAD_TID", client_tid)
            if len(payload) > row.blksize:
                raise TftpError("TFTP_OVERSIZE_BLOCK", len(payload))
            if block == row.expected_block:
                if row.bytes_received + len(payload) > self.max_file_bytes:
                    raise TftpError("TFTP_QUOTA_EXCEEDED", row.bytes_received)
                if self._budget_used + len(payload) > self.total_byte_budget:
                    raise TftpError("TFTP_QUOTA_EXCEEDED", self._budget_used)
                row.bytes_received += len(payload)
                self._budget_used += len(payload)
                self._stats["bytes_accepted"] += len(payload)
                row.last_block = block
                row.last_block_size = len(payload)
                row.expected_block = (row.expected_block + 1) % BLOCK_MODULO
                return DataAck(transfer_id=transfer_id, accepted=True,
                               block=block, next_block=row.expected_block,
                               bytes_received=row.bytes_received,
                               duplicate=False, code="TFTP_ACK")
            if row.last_block is not None and block == row.last_block:
                self._stats["duplicate_blocks"] += 1
                return DataAck(transfer_id=transfer_id, accepted=False,
                               block=block, next_block=row.expected_block,
                               bytes_received=row.bytes_received,
                               duplicate=True, code="TFTP_DUPLICATE")
            raise TftpError("TFTP_OUT_OF_ORDER", block)

    def server_tid_for(self, transfer_id: str) -> int:
        with self._lock:
            return self._lookup(transfer_id).server_tid

    def transfer_info(self, transfer_id: str) -> TransferInfo:
        with self._lock:
            return self._lookup(transfer_id).info()

    def _release(self, row: _Transfer, state: str) -> None:
        row.state = state
        self._budget_used -= row.bytes_received

    def complete_transfer(self, transfer_id: str) -> TransferInfo:
        with self._lock:
            row = self._lookup(transfer_id)
            if row.state != STATE_ACTIVE:
                raise TftpError("TFTP_TRANSFER_CLOSED", transfer_id)
            if row.last_block is not None and row.last_block_size == row.blksize:
                raise TftpError("TFTP_INCOMPLETE_TRANSFER", transfer_id)
            self._release(row, STATE_DONE)
            self._stats["transfers_completed"] += 1
            return row.info()

    def abort_transfer(self, transfer_id: str, reason: str = "") -> bool:
        with self._lock:
            row = self._lookup(transfer_id)
            if row.state != STATE_ACTIVE:
                return False
            self._release(row, STATE_ABORTED)
            self._stats["transfers_aborted"] += 1
            return True

    def active_transfers(self, client_id: str | None = None) -> list[TransferInfo]:
        with self._lock:
            return [row.info() for row in self._transfers.values()
                    if row.state == STATE_ACTIVE
                    and (client_id is None or row.client_id == client_id)]

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": SNAPSHOT_VERSION,
                "transfers": [
                    {"transfer_id": row.transfer_id,
                     "client_id": row.client_id,
                     "client_tid": row.client_tid,
                     "server_tid": row.server_tid,
                     "path": row.path,
                     "mode": row.mode,
                     "blksize": row.blksize,
                     "timeout": row.timeout,
                     "state": row.state,
                     "expected_block": row.expected_block,
                     "bytes_received": row.bytes_received,
                     "last_block": row.last_block,
                     "last_block_size": row.last_block_size}
                    for row in self._transfers.values()
                ],
                "budget": {"used": self._budget_used,
                           "total": self.total_byte_budget},
                "counters": {"next_transfer_seq": self._next_transfer_seq,
                             "next_port_seq": self._next_port_seq,
                             "stats": dict(self._stats)},
            }

    @staticmethod
    def _snapshot_invalid(detail: object) -> TftpError:
        return TftpError("TFTP_SNAPSHOT_INVALID", detail)

    def restore(self, state: dict) -> None:
        invalid = self._snapshot_invalid
        if not isinstance(state, dict):
            raise invalid(state)
        if state.get("version") != SNAPSHOT_VERSION:
            raise invalid(state.get("version"))
        raw_transfers = state.get("transfers")
        budget = state.get("budget")
        counters = state.get("counters")
        if not isinstance(raw_transfers, list):
            raise invalid("transfers")
        if not isinstance(budget, dict) or not isinstance(counters, dict):
            raise invalid("budget/counters")

        required = {"transfer_id": str, "client_id": str,
                    "client_tid": int, "server_tid": int, "path": str,
                    "mode": str, "blksize": int, "timeout": int,
                    "state": str, "expected_block": int,
                    "bytes_received": int, "last_block_size": int}
        transfers: dict[str, _Transfer] = {}
        active_bytes = 0
        for entry in raw_transfers:
            if not isinstance(entry, dict):
                raise invalid(entry)
            for field, kind in required.items():
                if not isinstance(entry.get(field), kind):
                    raise invalid(entry)
            last_block = entry.get("last_block")
            if last_block is not None and not isinstance(last_block, int):
                raise invalid(entry)
            if entry["state"] not in (STATE_ACTIVE, STATE_DONE, STATE_ABORTED):
                raise invalid(entry)
            if entry["mode"] not in MODES:
                raise invalid(entry)
            if entry["transfer_id"] in transfers:
                raise invalid(entry)
            row = _Transfer(
                transfer_id=entry["transfer_id"],
                client_id=entry["client_id"],
                client_tid=entry["client_tid"],
                server_tid=entry["server_tid"],
                path=entry["path"],
                mode=entry["mode"],
                blksize=entry["blksize"],
                timeout=entry["timeout"],
                state=entry["state"],
                expected_block=entry["expected_block"],
                bytes_received=entry["bytes_received"],
                last_block=last_block,
                last_block_size=entry["last_block_size"],
            )
            transfers[row.transfer_id] = row
            if row.state == STATE_ACTIVE:
                active_bytes += row.bytes_received

        used = budget.get("used")
        if not isinstance(used, int) or isinstance(used, bool) or used < 0:
            raise invalid(budget)
        if used != active_bytes:
            raise invalid(budget)

        next_transfer_seq = counters.get("next_transfer_seq")
        next_port_seq = counters.get("next_port_seq")
        stats = counters.get("stats")
        for value in (next_transfer_seq, next_port_seq):
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise invalid(counters)
        if not isinstance(stats, dict) or set(stats) != set(STAT_KEYS):
            raise invalid(counters)
        if any(not isinstance(stats[key], int) or isinstance(stats[key], bool)
               or stats[key] < 0 for key in STAT_KEYS):
            raise invalid(counters)

        with self._lock:
            self._transfers = transfers
            self._budget_used = used
            self._next_transfer_seq = next_transfer_seq
            self._next_port_seq = next_port_seq
            self._stats = dict(stats)

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
