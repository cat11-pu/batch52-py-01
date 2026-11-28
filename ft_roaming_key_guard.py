"""802.11r 快速漫游密钥持有者：PMK-R0 与 PMK-R1 命名、域一致性校验与缓存老化。"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any


_SNAPSHOT_VERSION = 1
_STAT_KEYS = (
    "registered",
    "accepted",
    "rejected",
    "evicted",
    "purged",
    "restored",
    "flows",
)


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


@dataclass
class _Holder:
    sta_mac: str
    pmk_r0: bytes
    pmk_r0_name: str
    mdid: str
    ssid: str
    rsnxe: str
    created_at: int
    last_used_at: int
    uses: int

    def info(self) -> HolderInfo:
        return HolderInfo(
            sta_mac=self.sta_mac,
            pmk_r0_name=self.pmk_r0_name,
            mdid=self.mdid,
            ssid=self.ssid,
            rsnxe=self.rsnxe,
            created_at=self.created_at,
            last_used_at=self.last_used_at,
            uses=self.uses,
        )


def _as_bytes(value: Any, field: str) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    if isinstance(value, memoryview):
        return value.tobytes()
    if isinstance(value, str):
        return value.encode("utf-8")
    raise FtRoamingError("FT_INVALID_ARGUMENT", field)


def _wire(value: str | bytes) -> bytes:
    """Length-prefix a field so concatenated KDF inputs remain unambiguous."""
    if isinstance(value, bytes):
        encoded = value
    elif isinstance(value, str):
        encoded = value.encode("utf-8")
    else:
        encoded = str(value).encode("utf-8")
    return len(encoded).to_bytes(4, "big") + encoded


def _canonical_id(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise FtRoamingError("FT_INVALID_ARGUMENT", field)
    return value.strip().lower()


def _normalise_rsnxe(value: Any) -> str:
    if not isinstance(value, str):
        raise FtRoamingError("FT_INVALID_ARGUMENT", "rsnxe")
    return value.strip().lower()


class FtRoamingGuard:
    """AP 侧的 FT 密钥持有者缓存与认证校验。"""

    def __init__(self, *, mdid: str, r0kh_id: str, r1kh_id: str = "",
                 capacity: int = 16, idle_timeout: int = 600) -> None:
        if capacity < 1:
            raise ValueError("capacity must be at least 1")
        if idle_timeout < 0:
            raise ValueError("idle_timeout must be non-negative")

        self.mdid = _canonical_id(mdid, "mdid")
        self.r0kh_id = r0kh_id
        self.r1kh_id = r1kh_id
        self.capacity = int(capacity)
        self.idle_timeout = int(idle_timeout)

        self._state_lock = threading.RLock()
        self._sta_locks_guard = threading.Lock()
        self._sta_locks: dict[str, threading.RLock] = {}

        self._holders: OrderedDict[str, _Holder] = OrderedDict()
        self._flows: dict[str, str] = {}
        self._counters = {
            "registered": 0,
            "accepted": 0,
            "rejected": 0,
            "evicted": 0,
            "purged": 0,
            "restored": 0,
        }

    def _lock_for(self, sta_mac: str) -> threading.RLock:
        with self._sta_locks_guard:
            lock = self._sta_locks.get(sta_mac)
            if lock is None:
                lock = threading.RLock()
                self._sta_locks[sta_mac] = lock
            return lock

    @staticmethod
    def _r0_material(mdid: str, ssid: str, sta_mac: str, r0kh_id: str) -> bytes:
        return b"FT-PMK-R0\x00" + b"".join(
            _wire(part) for part in (sta_mac, mdid, ssid, r0kh_id)
        )

    def derive_pmk_r0(self, sta_mac: str, mdid: str, ssid: str,
                      pmk: str | bytes) -> bytes:
        sta = _canonical_id(sta_mac, "sta_mac")
        mdid_value = _canonical_id(mdid, "mdid")
        if not isinstance(ssid, str):
            raise FtRoamingError("FT_INVALID_ARGUMENT", "ssid")
        material = self._r0_material(mdid_value, ssid, sta, self.r0kh_id)
        return hmac.new(
            _as_bytes(pmk, "pmk"), material, hashlib.sha256
        ).digest()

    def pmk_r0_name(self, sta_mac: str, mdid: str, ssid: str) -> str:
        sta = _canonical_id(sta_mac, "sta_mac")
        mdid_value = _canonical_id(mdid, "mdid")
        if not isinstance(ssid, str):
            raise FtRoamingError("FT_INVALID_ARGUMENT", "ssid")
        material = b"FT-PMK-R0-NAME\x00" + b"".join(
            _wire(part) for part in (sta, mdid_value, ssid, self.r0kh_id)
        )
        return hashlib.sha256(material).hexdigest()

    def _r1_material(self, pmk_r0_name: str, target_bssid: str) -> bytes:
        name = pmk_r0_name.strip().lower()
        bssid = _canonical_id(target_bssid, "target_bssid")
        return b"FT-PMK-R1\x00" + b"".join(
            _wire(part) for part in (
                name, bssid, self.r0kh_id, self.r1kh_id
            )
        )

    def derive_pmk_r1(self, pmk_r0_name: str, target_bssid: str) -> bytes:
        if not isinstance(pmk_r0_name, str):
            raise FtRoamingError("FT_INVALID_ARGUMENT", "pmk_r0_name")
        material = self._r1_material(pmk_r0_name, target_bssid)
        try:
            key = bytes.fromhex(pmk_r0_name.strip())
        except ValueError:
            key = pmk_r0_name.strip().lower().encode("utf-8")
        return hmac.new(key, material, hashlib.sha256).digest()

    def pmk_r1_name(self, pmk_r0_name: str, target_bssid: str) -> str:
        key = self.derive_pmk_r1(pmk_r0_name, target_bssid)
        return hashlib.sha256(b"FT-PMK-R1-NAME\x00" + key).hexdigest()

    def _evict_one_if_needed(self) -> None:
        active = set(self._flows.values())
        while len(self._holders) >= self.capacity:
            victim = next(
                (sta for sta in self._holders if sta not in active),
                None,
            )
            if victim is None:
                break
            del self._holders[victim]
            self._counters["evicted"] += 1

    def register_pmk_r0(self, sta_mac: str, pmk_r0: bytes, mdid: str,
                        ssid: str, rsnxe: str, now: int = 0) -> HolderInfo:
        sta = _canonical_id(sta_mac, "sta_mac")
        mdid_value = _canonical_id(mdid, "mdid")
        if not isinstance(ssid, str):
            raise FtRoamingError("FT_INVALID_ARGUMENT", "ssid")
        rsnxe_value = _normalise_rsnxe(rsnxe)
        if not isinstance(pmk_r0, (bytes, bytearray, memoryview)):
            raise FtRoamingError("FT_INVALID_PMK_R0")
        key = bytes(pmk_r0)
        if len(key) != 32:
            raise FtRoamingError("FT_INVALID_PMK_R0")
        timestamp = int(now)
        name = self.pmk_r0_name(sta, mdid_value, ssid)

        holder = _Holder(
            sta_mac=sta,
            pmk_r0=key,
            pmk_r0_name=name,
            mdid=mdid_value,
            ssid=ssid,
            rsnxe=rsnxe_value,
            created_at=timestamp,
            last_used_at=timestamp,
            uses=0,
        )

        with self._lock_for(sta):
            with self._state_lock:
                if sta in self._holders:
                    del self._holders[sta]
                else:
                    self._evict_one_if_needed()
                self._holders[sta] = holder
                self._counters["registered"] += 1
                return holder.info()

    def holder_for(self, sta_mac: str) -> HolderInfo | None:
        sta = _canonical_id(sta_mac, "sta_mac")
        with self._state_lock:
            holder = self._holders.get(sta)
            return holder.info() if holder is not None else None

    @staticmethod
    def _rejected(code: str, target_bssid: str) -> FtAuthResult:
        return FtAuthResult(
            accepted=False,
            code=code,
            pmk_r1_name=None,
            target_bssid=target_bssid,
            requires_full_auth=True,
        )

    def handle_ft_auth(self, sta_mac: str, mdid: str, ssid: str, rsnxe: str,
                       target_bssid: str, now: int = 0) -> FtAuthResult:
        sta = _canonical_id(sta_mac, "sta_mac")
        mdid_value = _canonical_id(mdid, "mdid")
        target = _canonical_id(target_bssid, "target_bssid")
        target_result = target_bssid.strip()
        rsnxe_value = _normalise_rsnxe(rsnxe)
        timestamp = int(now)

        with self._lock_for(sta):
            with self._state_lock:
                if mdid_value != self.mdid:
                    self._counters["rejected"] += 1
                    return self._rejected("FT_MDID_MISMATCH", target_result)

                holder = self._holders.get(sta)
                if holder is None:
                    self._counters["rejected"] += 1
                    return self._rejected("FT_UNKNOWN_STA", target_result)

                if holder.mdid != mdid_value:
                    self._counters["rejected"] += 1
                    return self._rejected("FT_MDID_MISMATCH", target_result)

                if not isinstance(ssid, str) or holder.ssid != ssid:
                    self._counters["rejected"] += 1
                    return self._rejected("FT_SSID_MISMATCH", target_result)

                if holder.rsnxe != rsnxe_value:
                    self._counters["rejected"] += 1
                    return self._rejected("FT_RSNXE_MISMATCH", target_result)

                holder.uses += 1
                holder.last_used_at = timestamp
                self._holders.move_to_end(sta)
                self._counters["accepted"] += 1
                r0_name = holder.pmk_r0_name

            r1_name = self.pmk_r1_name(r0_name, target)
            return FtAuthResult(
                accepted=True,
                code="FT_OK",
                pmk_r1_name=r1_name,
                target_bssid=target_result,
                requires_full_auth=False,
            )

    def begin_ft_flow(self, sta_mac: str) -> str:
        sta = _canonical_id(sta_mac, "sta_mac")
        with self._state_lock:
            while True:
                handle = secrets.token_hex(16)
                if handle not in self._flows:
                    break
            self._flows[handle] = sta
            return handle

    def end_ft_flow(self, handle: str) -> bool:
        with self._state_lock:
            return self._flows.pop(handle, None) is not None

    def purge_idle(self, now: int = 0) -> int:
        timestamp = int(now)
        removed = 0
        with self._state_lock:
            for sta, holder in list(self._holders.items()):
                if timestamp - holder.last_used_at >= self.idle_timeout:
                    del self._holders[sta]
                    removed += 1
            self._counters["purged"] += removed
        return removed

    def _snapshot_secret(self) -> bytes:
        material = b"FT-SNAPSHOT-KEY\x00" + b"".join(
            _wire(part) for part in (self.mdid, self.r0kh_id)
        )
        return hashlib.sha256(material).digest()

    def _wrap_pmk_r0(self, pmk_r0: bytes, sta_mac: str) -> dict[str, str]:
        nonce = os.urandom(16)
        secret = self._snapshot_secret()
        pad = hmac.new(
            secret,
            b"FT-SNAPSHOT-STREAM\x00" + nonce + _wire(sta_mac),
            hashlib.sha256,
        ).digest()
        ciphertext = bytes(a ^ b for a, b in zip(pmk_r0, pad))
        tag = hmac.new(
            secret,
            b"FT-SNAPSHOT-TAG\x00" + nonce + _wire(sta_mac) + ciphertext,
            hashlib.sha256,
        ).digest()[:16]
        return {
            "alg": "xor-hmac-sha256",
            "nonce": nonce.hex(),
            "ciphertext": ciphertext.hex(),
            "tag": tag.hex(),
        }

    def _unwrap_pmk_r0(self, wrapped: Any, sta_mac: str) -> bytes:
        try:
            if set(wrapped) != {"alg", "nonce", "ciphertext", "tag"}:
                raise ValueError
            if wrapped["alg"] != "xor-hmac-sha256":
                raise ValueError
            nonce = bytes.fromhex(wrapped["nonce"])
            ciphertext = bytes.fromhex(wrapped["ciphertext"])
            tag = bytes.fromhex(wrapped["tag"])
            if len(nonce) != 16 or len(ciphertext) != 32 or len(tag) != 16:
                raise ValueError
            secret = self._snapshot_secret()
            expected = hmac.new(
                secret,
                b"FT-SNAPSHOT-TAG\x00" + nonce + _wire(sta_mac) + ciphertext,
                hashlib.sha256,
            ).digest()[:16]
            if not hmac.compare_digest(tag, expected):
                raise ValueError
            pad = hmac.new(
                secret,
                b"FT-SNAPSHOT-STREAM\x00" + nonce + _wire(sta_mac),
                hashlib.sha256,
            ).digest()
            return bytes(a ^ b for a, b in zip(ciphertext, pad))
        except (KeyError, TypeError, ValueError) as exc:
            raise FtRoamingError("FT_SNAPSHOT_INVALID") from exc

    def snapshot(self) -> dict:
        with self._state_lock:
            holders = []
            for sta, holder in self._holders.items():
                holders.append({
                    "sta_mac": holder.sta_mac,
                    "pmk_r0_name": holder.pmk_r0_name,
                    "mdid": holder.mdid,
                    "ssid": holder.ssid,
                    "rsnxe": holder.rsnxe,
                    "created_at": holder.created_at,
                    "last_used_at": holder.last_used_at,
                    "uses": holder.uses,
                    "active_flows": [
                        handle for handle, flow_sta in self._flows.items()
                        if flow_sta == sta
                    ],
                    "wrapped_pmk_r0": self._wrap_pmk_r0(holder.pmk_r0, sta),
                })
            counters = self.stats()
            return {
                "version": _SNAPSHOT_VERSION,
                "holders": holders,
                "counters": counters,
            }

    @staticmethod
    def _snapshot_invalid() -> FtRoamingError:
        return FtRoamingError("FT_SNAPSHOT_INVALID")

    def _decode_counters(self, counters: Any) -> dict[str, int]:
        if not isinstance(counters, dict) or set(counters) != set(_STAT_KEYS):
            raise self._snapshot_invalid()
        decoded: dict[str, int] = {}
        for key in _STAT_KEYS:
            value = counters[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise self._snapshot_invalid()
            decoded[key] = value
        return decoded

    def _decode_state(
        self, state: Any
    ) -> tuple[OrderedDict[str, _Holder], dict[str, str], dict[str, int]]:
        if not isinstance(state, dict) or set(state) != {
            "version", "holders", "counters"
        }:
            raise self._snapshot_invalid()
        if (isinstance(state["version"], bool)
                or not isinstance(state["version"], int)
                or state["version"] != _SNAPSHOT_VERSION):
            raise self._snapshot_invalid()
        if not isinstance(state["holders"], list):
            raise self._snapshot_invalid()

        counters = self._decode_counters(state["counters"])
        holders: OrderedDict[str, _Holder] = OrderedDict()
        flows: dict[str, str] = {}
        required = {
            "sta_mac",
            "pmk_r0_name",
            "mdid",
            "ssid",
            "rsnxe",
            "created_at",
            "last_used_at",
            "uses",
            "active_flows",
            "wrapped_pmk_r0",
        }

        for item in state["holders"]:
            if not isinstance(item, dict) or set(item) != required:
                raise self._snapshot_invalid()
            try:
                sta = _canonical_id(item["sta_mac"], "sta_mac")
                mdid = _canonical_id(item["mdid"], "mdid")
            except FtRoamingError as exc:
                raise self._snapshot_invalid() from exc
            if sta in holders or mdid != self.mdid:
                raise self._snapshot_invalid()
            if not isinstance(item["ssid"], str):
                raise self._snapshot_invalid()
            try:
                rsnxe = _normalise_rsnxe(item["rsnxe"])
            except FtRoamingError as exc:
                raise self._snapshot_invalid() from exc
            if not isinstance(item["pmk_r0_name"], str):
                raise self._snapshot_invalid()
            pmk_r0_name = item["pmk_r0_name"].strip().lower()
            if len(pmk_r0_name) != 64:
                raise self._snapshot_invalid()
            try:
                int(pmk_r0_name, 16)
            except ValueError as exc:
                raise self._snapshot_invalid() from exc
            if pmk_r0_name != self.pmk_r0_name(sta, mdid, item["ssid"]):
                raise self._snapshot_invalid()

            times: dict[str, int] = {}
            for field in ("created_at", "last_used_at", "uses"):
                value = item[field]
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise self._snapshot_invalid()
                times[field] = value

            active = item["active_flows"]
            if not isinstance(active, list):
                raise self._snapshot_invalid()
            for handle in active:
                if not isinstance(handle, str) or not handle or handle in flows:
                    raise self._snapshot_invalid()
                flows[handle] = sta

            pmk_r0 = self._unwrap_pmk_r0(item["wrapped_pmk_r0"], sta)
            holders[sta] = _Holder(
                sta_mac=sta,
                pmk_r0=pmk_r0,
                pmk_r0_name=pmk_r0_name,
                mdid=mdid,
                ssid=item["ssid"],
                rsnxe=rsnxe,
                created_at=times["created_at"],
                last_used_at=times["last_used_at"],
                uses=times["uses"],
            )

        counters["flows"] = len(flows)
        return holders, flows, counters

    def restore(self, state: dict) -> None:
        try:
            holders, flows, counters = self._decode_state(state)
        except FtRoamingError as exc:
            if exc.code == "FT_SNAPSHOT_INVALID":
                raise
            raise self._snapshot_invalid() from exc
        except Exception as exc:
            raise self._snapshot_invalid() from exc

        with self._state_lock:
            self._holders = holders
            self._flows = flows
            self._counters = {
                key: counters[key] for key in _STAT_KEYS if key != "flows"
            }
            self._counters["restored"] += 1

    def stats(self) -> dict[str, int]:
        with self._state_lock:
            result = {key: self._counters[key] for key in _STAT_KEYS[:-1]}
            result["flows"] = len(self._flows)
            return result
