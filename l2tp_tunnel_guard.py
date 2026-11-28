"""L2TP 控制连接治理：隧道与会话状态机、AVP 校验、序号窗口与隐藏 AVP 还原。"""

from __future__ import annotations

import copy
import hashlib
import hmac
import threading
from dataclasses import dataclass

CONTROL_TYPES = ("SCCRQ", "SCCRP", "SCCCN", "ICRQ", "ICRP", "ICCN",
                 "HELLO", "StopCCN")

TUNNEL_IDLE = "idle"
TUNNEL_OPENING = "opening"
TUNNEL_ESTABLISHED = "established"
TUNNEL_CLOSED = "closed"

SNAPSHOT_VERSION = 1
STAT_KEYS = ("tunnels_opened", "tunnels_closed", "control_accepted",
             "control_dropped", "sessions_opened", "sessions_closed",
             "hidden_restored")

_REQUIRED_AVPS = {
    "SCCRQ": ("Message Type", "Host Name", "Assigned Tunnel ID"),
    "SCCRP": ("Message Type", "Host Name", "Assigned Tunnel ID"),
    "SCCCN": ("Message Type",),
    "ICRQ": ("Message Type", "Assigned Session ID", "Call Serial Number"),
    "ICRP": ("Message Type", "Assigned Session ID"),
    "ICCN": ("Message Type",),
    "HELLO": ("Message Type",),
    "StopCCN": ("Message Type", "Result Code"),
}

_TUNNEL_STATES = (TUNNEL_IDLE, TUNNEL_OPENING, TUNNEL_ESTABLISHED,
                  TUNNEL_CLOSED)
_SESSION_TYPES = ("ICRQ", "ICRP", "ICCN")
_NS_MODULUS = 1 << 16
_MAX_ID = 0xFFFF
_MAX_AVP_VALUE = 255
_VECTOR_BYTES = 16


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
        self._tunnels: dict[int, dict] = {}
        self._sessions: dict[int, dict] = {}
        self._reserved_tunnels: set[int] = set()
        self._reserved_sessions: dict[int, int] = {}
        self._counters = {name: 0 for name in STAT_KEYS}

    # ------------------------------------------------------------------
    # Validation and small helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _valid_id(value: object) -> bool:
        return (isinstance(value, int) and not isinstance(value, bool)
                and value > 0)

    def _require_id(self, value: object, label: str) -> int:
        if not self._valid_id(value):
            raise L2tpError("L2TP_INVALID_ID", {
                "id": value, "field": label, "missing": "positive integer id",
            })
        return int(value)

    @staticmethod
    def _valid_sequence(value: object) -> bool:
        return (isinstance(value, int) and not isinstance(value, bool)
                and 0 <= value < _NS_MODULUS)

    def _require_tunnel(self, tunnel_id: object) -> dict:
        tunnel_id = self._require_id(tunnel_id, "tunnel_id")
        record = self._tunnels.get(tunnel_id)
        if record is None or record["state"] == TUNNEL_CLOSED:
            raise L2tpError("L2TP_TUNNEL_UNKNOWN", {
                "tunnel_id": tunnel_id, "missing": "live tunnel",
            })
        return record

    @staticmethod
    def _next_ns(ns: int) -> int:
        return (ns + 1) % _NS_MODULUS

    @staticmethod
    def _sequence_relation(expected: int, received: int) -> str:
        if received == expected:
            return "in_order"
        distance = (received - expected) % _NS_MODULUS
        if 0 < distance < (_NS_MODULUS // 2):
            return "gap"
        return "duplicate"

    @staticmethod
    def _avp_length(value: object) -> int:
        if isinstance(value, bytes):
            return len(value)
        if isinstance(value, (bytearray, memoryview)):
            return len(value)
        if isinstance(value, str):
            return len(value)
        return len(str(value))

    def _check_avp_value(self, name: object, value: object) -> None:
        length = self._avp_length(value)
        if length > _MAX_AVP_VALUE:
            raise L2tpError("L2TP_INVALID_AVP", {
                "avp": name, "length": length, "max_length": _MAX_AVP_VALUE,
                "missing": "AVP value no longer than 255 octets",
            })

    @staticmethod
    def _normalise_avps(avps: object) -> dict:
        if avps is None:
            return {}
        if not isinstance(avps, dict):
            raise L2tpError("L2TP_INVALID_AVP", {
                "avps": type(avps).__name__, "missing": "AVP mapping",
            })
        return dict(avps)

    def _secret_bytes(self) -> bytes:
        if isinstance(self.shared_secret, bytes):
            return self.shared_secret
        return str(self.shared_secret).encode("utf-8")

    def _keystream(self, vector: bytes, length: int) -> bytes:
        key = self._secret_bytes()
        output = bytearray()
        counter = 0
        while len(output) < length:
            block = hmac.new(
                key, vector + counter.to_bytes(4, "big"), hashlib.sha256
            ).digest()
            output.extend(block)
            counter += 1
        return bytes(output[:length])

    def _restore_hidden_locked(self, ciphertext_hex: object) -> str:
        if not self.shared_secret:
            raise L2tpError("L2TP_HIDDEN_AVP", {
                "missing": "shared secret for hidden AVP",
            })
        if not isinstance(ciphertext_hex, str):
            raise L2tpError("L2TP_HIDDEN_AVP", {
                "ciphertext": type(ciphertext_hex).__name__,
                "missing": "hex encoded hidden AVP",
            })
        try:
            raw = bytes.fromhex(ciphertext_hex)
        except ValueError as exc:
            raise L2tpError("L2TP_HIDDEN_AVP", {
                "ciphertext": ciphertext_hex, "error": str(exc),
                "missing": "valid hex encoded hidden AVP",
            }) from exc
        if len(raw) < _VECTOR_BYTES:
            raise L2tpError("L2TP_HIDDEN_AVP", {
                "length": len(raw),
                "missing": "%d-byte random vector" % _VECTOR_BYTES,
            })
        vector = raw[:_VECTOR_BYTES]
        body = raw[_VECTOR_BYTES:]
        stream = self._keystream(vector, len(body))
        plaintext = bytes(left ^ right for left, right in zip(body, stream))
        try:
            text = plaintext.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise L2tpError("L2TP_HIDDEN_AVP", {
                "error": str(exc),
                "missing": "UTF-8 hidden AVP plaintext",
            }) from exc
        self._counters["hidden_restored"] += 1
        return text

    def _merge_hidden_avps(self, avps: dict, hidden_avps: object) -> dict:
        if hidden_avps is None:
            return avps
        if isinstance(hidden_avps, dict):
            items = list(hidden_avps.items())
        elif isinstance(hidden_avps, str):
            items = [(None, hidden_avps)]
        else:
            if isinstance(hidden_avps, (bytes, bytearray)):
                raise L2tpError("L2TP_HIDDEN_AVP", {
                    "hidden_avps": type(hidden_avps).__name__,
                    "missing": "iterable of hidden AVP ciphertexts",
                })
            try:
                items = []
                for item in hidden_avps:
                    if (isinstance(item, (tuple, list)) and len(item) == 2
                            and isinstance(item[0], str)):
                        items.append((item[0], item[1]))
                    else:
                        items.append((None, item))
            except TypeError as exc:
                raise L2tpError("L2TP_HIDDEN_AVP", {
                    "hidden_avps": type(hidden_avps).__name__,
                    "missing": "iterable of hidden AVP ciphertexts",
                }) from exc
        if not items:
            return avps
        if not self.shared_secret:
            raise L2tpError("L2TP_HIDDEN_AVP", {
                "missing": "shared secret for hidden AVP",
            })
        merged = dict(avps)
        for name, ciphertext in items:
            plaintext = self._restore_hidden_locked(ciphertext)
            if name is None:
                if "=" not in plaintext:
                    raise L2tpError("L2TP_HIDDEN_AVP", {
                        "plaintext": plaintext,
                        "missing": "AVP name and value",
                    })
                name, value = plaintext.split("=", 1)
            else:
                value = plaintext
            if not isinstance(name, str) or not name.strip():
                raise L2tpError("L2TP_INVALID_AVP", {
                    "avp": name, "missing": "non-empty AVP name",
                })
            self._check_avp_value(name, value)
            merged[name] = value
        return merged

    @staticmethod
    def _parse_int_avp(name: str, value: object) -> int:
        if isinstance(value, bool):
            raise L2tpError("L2TP_INVALID_AVP", {
                "avp": name, "value": value, "missing": "integer AVP value",
            })
        if isinstance(value, int):
            return value
        if isinstance(value, str):
            try:
                return int(value, 10)
            except ValueError:
                pass
        raise L2tpError("L2TP_INVALID_AVP", {
            "avp": name, "value": value, "missing": "integer AVP value",
        })

    # ------------------------------------------------------------------
    # Tunnel lifecycle
    # ------------------------------------------------------------------
    def begin_tunnel(self, *, tunnel_id: int, peer_tunnel_id: int,
                     peer_host: str, now=None) -> TunnelState:
        tunnel_id = self._require_id(tunnel_id, "tunnel_id")
        with self._lock:
            existing = self._tunnels.get(tunnel_id)
            if existing is not None and existing["state"] != TUNNEL_CLOSED:
                raise L2tpError("L2TP_TUNNEL_EXISTS", {
                    "tunnel_id": tunnel_id, "missing": "unused tunnel id",
                })
            live = sum(1 for record in self._tunnels.values()
                       if record["state"] != TUNNEL_CLOSED)
            if live >= self.max_tunnels:
                raise L2tpError("L2TP_TUNNEL_LIMIT", {
                    "live": live, "max_tunnels": self.max_tunnels,
                    "missing": "free tunnel slot",
                })
            self._reserved_tunnels.discard(tunnel_id)
            record = {
                "tunnel_id": tunnel_id,
                "peer_tunnel_id": peer_tunnel_id,
                "peer_host": peer_host,
                "state": TUNNEL_IDLE,
                "expected_ns": 0,
                "peer_nr": 0,
                "sessions": set(),
                "created_at": now,
                "result_code": None,
            }
            self._tunnels[tunnel_id] = record
            self._counters["tunnels_opened"] += 1
            return TunnelState(
                tunnel_id=tunnel_id,
                peer_tunnel_id=peer_tunnel_id,
                state=record["state"],
                expected_ns=record["expected_ns"],
                sessions=(),
            )

    # ------------------------------------------------------------------
    # Control messages and sequence window
    # ------------------------------------------------------------------
    def accept_control(self, *, tunnel_id: int, msg_type: str, ns: int, nr: int,
                       avps: dict | None = None, hidden_avps=(),
                       now=None) -> ControlAck:
        with self._lock:
            try:
                if msg_type not in CONTROL_TYPES:
                    raise L2tpError("L2TP_BAD_MESSAGE_TYPE", {
                        "msg_type": msg_type, "allowed": list(CONTROL_TYPES),
                        "missing": "recognized control message type",
                    })
                record = self._require_tunnel(tunnel_id)
                tunnel_id = record["tunnel_id"]
                merged = self._normalise_avps(avps)
                merged = self._merge_hidden_avps(merged, hidden_avps)
                for name, value in merged.items():
                    self._check_avp_value(name, value)

                required = _REQUIRED_AVPS[msg_type]
                missing = [name for name in required if name not in merged]
                if missing:
                    raise L2tpError("L2TP_MISSING_AVP", {
                        "msg_type": msg_type, "missing": missing,
                    })

                if not self._valid_sequence(ns) or not self._valid_sequence(nr):
                    raise L2tpError("L2TP_INVALID_SEQUENCE", {
                        "ns": ns, "nr": nr,
                        "missing": "16-bit sequence numbers",
                    })

                relation = self._sequence_relation(record["expected_ns"], ns)
                if relation != "in_order":
                    self._counters["control_dropped"] += 1
                    return ControlAck(
                        tunnel_id=tunnel_id,
                        msg_type=msg_type,
                        ns=ns,
                        nr=record["expected_ns"],
                        expected_ns=record["expected_ns"],
                        accepted=False,
                        code=("L2TP_NS_GAP" if relation == "gap"
                              else "L2TP_NS_DUPLICATE"),
                    )

                if msg_type in _SESSION_TYPES:
                    if record["state"] != TUNNEL_ESTABLISHED:
                        raise L2tpError("L2TP_TUNNEL_NOT_OPEN", {
                            "tunnel_id": tunnel_id, "state": record["state"],
                            "missing": "established tunnel for session control",
                        })

                icrq = None
                if msg_type == "ICRQ":
                    session_id = self._require_id(
                        self._parse_int_avp(
                            "Assigned Session ID", merged["Assigned Session ID"]
                        ),
                        "session_id",
                    )
                    call_serial = self._parse_int_avp(
                        "Call Serial Number", merged["Call Serial Number"]
                    )
                    self._check_session_open_allowed(record, session_id)
                    icrq = (session_id, call_serial)
                result_code = None
                if msg_type == "StopCCN":
                    result_code = self._parse_int_avp(
                        "Result Code", merged["Result Code"]
                    )

                new_expected = self._next_ns(record["expected_ns"])
                record["expected_ns"] = new_expected
                record["peer_nr"] = nr
                self._counters["control_accepted"] += 1

                if msg_type in ("SCCRQ", "SCCRP"):
                    if record["state"] in (TUNNEL_IDLE, TUNNEL_OPENING):
                        record["state"] = TUNNEL_OPENING
                elif msg_type == "SCCCN":
                    record["state"] = TUNNEL_ESTABLISHED
                elif msg_type == "ICRQ":
                    self._open_session_locked(record, icrq[0], icrq[1])
                elif msg_type == "StopCCN":
                    record["result_code"] = result_code
                    self._stop_tunnel_locked(record)

                return ControlAck(
                    tunnel_id=tunnel_id,
                    msg_type=msg_type,
                    ns=ns,
                    nr=new_expected,
                    expected_ns=new_expected,
                    accepted=True,
                    code="L2TP_ACK",
                )
            except L2tpError:
                self._counters["control_dropped"] += 1
                raise

    def required_avps(self, msg_type: str) -> tuple[str, ...]:
        if msg_type not in _REQUIRED_AVPS:
            raise L2tpError("L2TP_BAD_MESSAGE_TYPE", {
                "msg_type": msg_type, "allowed": list(CONTROL_TYPES),
                "missing": "recognized control message type",
            })
        return _REQUIRED_AVPS[msg_type]

    # ------------------------------------------------------------------
    # Hidden AVP transport
    # ------------------------------------------------------------------
    def hide_avp(self, *, plaintext: str, vector_hex: str) -> str:
        if not self.shared_secret:
            raise L2tpError("L2TP_HIDDEN_AVP", {
                "missing": "shared secret for hidden AVP",
            })
        if not isinstance(vector_hex, str):
            raise L2tpError("L2TP_HIDDEN_AVP", {
                "vector": type(vector_hex).__name__,
                "missing": "hex encoded random vector",
            })
        try:
            vector = bytes.fromhex(vector_hex)
        except ValueError as exc:
            raise L2tpError("L2TP_HIDDEN_AVP", {
                "vector": vector_hex, "error": str(exc),
                "missing": "valid hex encoded random vector",
            }) from exc
        if len(vector) != _VECTOR_BYTES:
            raise L2tpError("L2TP_HIDDEN_AVP", {
                "length": len(vector),
                "missing": "%d-byte random vector" % _VECTOR_BYTES,
            })
        if isinstance(plaintext, bytes):
            payload = plaintext
        elif isinstance(plaintext, str):
            payload = plaintext.encode("utf-8")
        else:
            raise L2tpError("L2TP_INVALID_AVP", {
                "plaintext": type(plaintext).__name__,
                "missing": "string AVP plaintext",
            })
        stream = self._keystream(vector, len(payload))
        ciphertext = bytes(left ^ right
                           for left, right in zip(payload, stream))
        return vector.hex() + ciphertext.hex()

    def restore_hidden(self, ciphertext_hex: str) -> str:
        with self._lock:
            return self._restore_hidden_locked(ciphertext_hex)

    # ------------------------------------------------------------------
    # Session lifecycle
    # ------------------------------------------------------------------
    def allocate_tunnel_id(self) -> int:
        with self._lock:
            live = {tunnel_id for tunnel_id, record in self._tunnels.items()
                    if record["state"] != TUNNEL_CLOSED}
            for candidate in range(1, self.max_tunnels + 1):
                if (candidate not in live
                        and candidate not in self._reserved_tunnels):
                    self._reserved_tunnels.add(candidate)
                    return candidate
            raise L2tpError("L2TP_TUNNEL_LIMIT", {
                "live": len(live), "reserved": len(self._reserved_tunnels),
                "max_tunnels": self.max_tunnels,
                "missing": "free tunnel id",
            })

    def _session_reservations_for(self, tunnel_id: int) -> int:
        return sum(1 for owner in self._reserved_sessions.values()
                   if owner == tunnel_id)

    def _check_session_open_allowed(self, record: dict, session_id: int) -> None:
        owner = self._sessions.get(session_id)
        if owner is not None:
            raise L2tpError("L2TP_SESSION_EXISTS", {
                "session_id": session_id, "tunnel_id": record["tunnel_id"],
                "owner_tunnel_id": owner["tunnel_id"],
                "missing": "unused session id",
            })
        reserved_owner = self._reserved_sessions.get(session_id)
        if reserved_owner is not None and reserved_owner != record["tunnel_id"]:
            raise L2tpError("L2TP_SESSION_EXISTS", {
                "session_id": session_id, "tunnel_id": record["tunnel_id"],
                "owner_tunnel_id": reserved_owner,
                "missing": "unused session id",
            })
        active = len(record["sessions"])
        reserved = self._session_reservations_for(record["tunnel_id"])
        if reserved_owner == record["tunnel_id"]:
            if active >= self.max_sessions_per_tunnel:
                raise L2tpError("L2TP_SESSION_LIMIT", {
                    "tunnel_id": record["tunnel_id"], "active": active,
                    "max_sessions_per_tunnel": self.max_sessions_per_tunnel,
                    "missing": "free session slot",
                })
        elif active + reserved >= self.max_sessions_per_tunnel:
            raise L2tpError("L2TP_SESSION_LIMIT", {
                "tunnel_id": record["tunnel_id"], "active": active,
                "reserved": reserved,
                "max_sessions_per_tunnel": self.max_sessions_per_tunnel,
                "missing": "free session slot",
            })

    def _open_session_locked(self, record: dict, session_id: int,
                             call_serial: int) -> int:
        self._check_session_open_allowed(record, session_id)
        if self._reserved_sessions.get(session_id) == record["tunnel_id"]:
            del self._reserved_sessions[session_id]
        record["sessions"].add(session_id)
        self._sessions[session_id] = {
            "session_id": session_id,
            "tunnel_id": record["tunnel_id"],
            "call_serial": call_serial,
        }
        self._counters["sessions_opened"] += 1
        return session_id

    def allocate_session_id(self, tunnel_id: int) -> int:
        tunnel_id = self._require_id(tunnel_id, "tunnel_id")
        with self._lock:
            record = self._require_tunnel(tunnel_id)
            if record["state"] != TUNNEL_ESTABLISHED:
                raise L2tpError("L2TP_TUNNEL_NOT_OPEN", {
                    "tunnel_id": tunnel_id, "state": record["state"],
                    "missing": "established tunnel for session allocation",
                })
            active = len(record["sessions"])
            reserved = self._session_reservations_for(tunnel_id)
            if active + reserved >= self.max_sessions_per_tunnel:
                raise L2tpError("L2TP_SESSION_LIMIT", {
                    "tunnel_id": tunnel_id, "active": active,
                    "reserved": reserved,
                    "max_sessions_per_tunnel": self.max_sessions_per_tunnel,
                    "missing": "free session slot",
                })
            for candidate in range(1, _MAX_ID + 1):
                if (candidate not in self._sessions
                        and candidate not in self._reserved_sessions):
                    self._reserved_sessions[candidate] = tunnel_id
                    return candidate
            raise L2tpError("L2TP_SESSION_LIMIT", {
                "tunnel_id": tunnel_id, "max_session_id": _MAX_ID,
                "missing": "free session id",
            })

    def open_session(self, *, tunnel_id: int, session_id: int,
                     call_serial: int) -> int:
        tunnel_id = self._require_id(tunnel_id, "tunnel_id")
        session_id = self._require_id(session_id, "session_id")
        with self._lock:
            record = self._require_tunnel(tunnel_id)
            if record["state"] != TUNNEL_ESTABLISHED:
                raise L2tpError("L2TP_TUNNEL_NOT_OPEN", {
                    "tunnel_id": tunnel_id, "state": record["state"],
                    "missing": "established tunnel for session",
                })
            return self._open_session_locked(record, session_id, call_serial)

    def close_session(self, *, tunnel_id: int, session_id: int) -> bool:
        tunnel_id = self._require_id(tunnel_id, "tunnel_id")
        session_id = self._require_id(session_id, "session_id")
        with self._lock:
            record = self._tunnels.get(tunnel_id)
            if record is None:
                raise L2tpError("L2TP_TUNNEL_UNKNOWN", {
                    "tunnel_id": tunnel_id, "missing": "tunnel record",
                })
            if record["state"] == TUNNEL_CLOSED:
                return False
            session = self._sessions.get(session_id)
            if session is not None:
                if session["tunnel_id"] != tunnel_id:
                    return False
                del self._sessions[session_id]
                record["sessions"].discard(session_id)
                self._counters["sessions_closed"] += 1
                return True
            if self._reserved_sessions.get(session_id) == tunnel_id:
                del self._reserved_sessions[session_id]
            return False

    def _stop_tunnel_locked(self, record: dict) -> int:
        tunnel_id = record["tunnel_id"]
        if record["state"] == TUNNEL_CLOSED:
            return 0
        closed_sessions = 0
        for session_id in list(record["sessions"]):
            session = self._sessions.get(session_id)
            if session is not None and session["tunnel_id"] == tunnel_id:
                del self._sessions[session_id]
                closed_sessions += 1
        record["sessions"].clear()
        for session_id, owner in list(self._reserved_sessions.items()):
            if owner == tunnel_id:
                del self._reserved_sessions[session_id]
        record["state"] = TUNNEL_CLOSED
        self._counters["tunnels_closed"] += 1
        self._counters["sessions_closed"] += closed_sessions
        return closed_sessions

    def stop_tunnel(self, tunnel_id: int, *, result_code: int = 1) -> int:
        tunnel_id = self._require_id(tunnel_id, "tunnel_id")
        with self._lock:
            record = self._tunnels.get(tunnel_id)
            if record is None:
                raise L2tpError("L2TP_TUNNEL_UNKNOWN", {
                    "tunnel_id": tunnel_id, "missing": "tunnel record",
                })
            if record["state"] == TUNNEL_CLOSED:
                return 0
            record["result_code"] = result_code
            return self._stop_tunnel_locked(record)

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------
    def tunnel_state(self, tunnel_id: int) -> str:
        tunnel_id = self._require_id(tunnel_id, "tunnel_id")
        with self._lock:
            record = self._tunnels.get(tunnel_id)
            if record is None:
                raise L2tpError("L2TP_TUNNEL_UNKNOWN", {
                    "tunnel_id": tunnel_id, "missing": "tunnel record",
                })
            return record["state"]

    def sessions_for(self, tunnel_id: int) -> list[int]:
        tunnel_id = self._require_id(tunnel_id, "tunnel_id")
        with self._lock:
            record = self._tunnels.get(tunnel_id)
            if record is None:
                raise L2tpError("L2TP_TUNNEL_UNKNOWN", {
                    "tunnel_id": tunnel_id, "missing": "tunnel record",
                })
            return sorted(record["sessions"])

    # ------------------------------------------------------------------
    # Snapshots
    # ------------------------------------------------------------------
    def snapshot(self) -> dict:
        with self._lock:
            tunnels = {}
            for tunnel_id, record in self._tunnels.items():
                tunnels[tunnel_id] = {
                    "tunnel_id": tunnel_id,
                    "peer_tunnel_id": record["peer_tunnel_id"],
                    "peer_host": record["peer_host"],
                    "state": record["state"],
                    "expected_ns": record["expected_ns"],
                    "peer_nr": record["peer_nr"],
                    "sessions": sorted(record["sessions"]),
                    "created_at": record["created_at"],
                    "result_code": record["result_code"],
                }
            sessions = {
                session_id: dict(record)
                for session_id, record in self._sessions.items()
            }
            reserved = {
                "tunnels": sorted(self._reserved_tunnels),
                "sessions": [
                    {"session_id": session_id, "tunnel_id": tunnel_id}
                    for session_id, tunnel_id
                    in sorted(self._reserved_sessions.items())
                ],
            }
            return copy.deepcopy({
                "version": SNAPSHOT_VERSION,
                "tunnels": tunnels,
                "sessions": sessions,
                "reserved": reserved,
                "counters": dict(self._counters),
            })

    def _validate_snapshot(self, state: object) -> str | None:
        if not isinstance(state, dict):
            return "snapshot must be a mapping"
        if state.get("version") != SNAPSHOT_VERSION:
            return "unsupported snapshot version"
        tunnels = state.get("tunnels")
        sessions = state.get("sessions")
        reserved = state.get("reserved")
        counters = state.get("counters")
        if not isinstance(tunnels, dict):
            return "tunnels must be a mapping"
        if not isinstance(sessions, dict):
            return "sessions must be a mapping"
        if not isinstance(reserved, dict):
            return "reserved must be a mapping"
        if not isinstance(counters, dict):
            return "counters must be a mapping"

        for name in STAT_KEYS:
            value = counters.get(name)
            if (isinstance(value, bool) or not isinstance(value, int)
                    or value < 0):
                return "counter %s must be a non-negative int" % name

        for tunnel_id, entry in tunnels.items():
            if not self._valid_id(tunnel_id):
                return "tunnel id must be a positive int"
            if not isinstance(entry, dict):
                return "tunnel entry must be a mapping"
            if entry.get("tunnel_id") != tunnel_id:
                return "tunnel entry id does not match its key"
            if not isinstance(entry.get("peer_tunnel_id"), int):
                return "tunnel peer_tunnel_id must be an int"
            if not isinstance(entry.get("peer_host"), str):
                return "tunnel peer_host must be a string"
            if entry.get("state") not in _TUNNEL_STATES:
                return "tunnel entry has unknown state"
            expected = entry.get("expected_ns")
            if (isinstance(expected, bool) or not isinstance(expected, int)
                    or not 0 <= expected < _NS_MODULUS):
                return "tunnel expected_ns must be a 16-bit int"
            peer_nr = entry.get("peer_nr")
            if (isinstance(peer_nr, bool) or not isinstance(peer_nr, int)
                    or not 0 <= peer_nr < _NS_MODULUS):
                return "tunnel peer_nr must be a 16-bit int"
            linked = entry.get("sessions")
            if not isinstance(linked, list):
                return "tunnel sessions must be a list"
            if len(set(linked)) != len(linked):
                return "tunnel session list contains duplicates"
            for session_id in linked:
                if not self._valid_id(session_id):
                    return "tunnel session id must be a positive int"
                session = sessions.get(session_id)
                if (not isinstance(session, dict)
                        or session.get("tunnel_id") != tunnel_id):
                    return "tunnel session link is inconsistent"
                if entry["state"] == TUNNEL_CLOSED:
                    return "closed tunnel may not own sessions"

        for session_id, entry in sessions.items():
            if not self._valid_id(session_id):
                return "session id must be a positive int"
            if not isinstance(entry, dict):
                return "session entry must be a mapping"
            if entry.get("session_id") != session_id:
                return "session entry id does not match its key"
            tunnel_id = entry.get("tunnel_id")
            if not self._valid_id(tunnel_id) or tunnel_id not in tunnels:
                return "session entry refers to an unknown tunnel"
            tunnel = tunnels[tunnel_id]
            if tunnel["state"] == TUNNEL_CLOSED:
                return "session entry refers to a closed tunnel"
            if session_id not in tunnel["sessions"]:
                return "session entry missing from tunnel session list"
            call_serial = entry.get("call_serial")
            if isinstance(call_serial, bool) or not isinstance(call_serial, int):
                return "session call_serial must be an int"

        for tunnel_id in tunnels:
            linked = set(tunnels[tunnel_id]["sessions"])
            actual = {session_id for session_id, entry in sessions.items()
                      if entry["tunnel_id"] == tunnel_id}
            if linked != actual:
                return "tunnel session list is inconsistent"

        reserved_tunnels = reserved.get("tunnels")
        reserved_sessions = reserved.get("sessions")
        if not isinstance(reserved_tunnels, list):
            return "reserved tunnels must be a list"
        if len(set(reserved_tunnels)) != len(reserved_tunnels):
            return "reserved tunnels contain duplicates"
        for tunnel_id in reserved_tunnels:
            if not self._valid_id(tunnel_id):
                return "reserved tunnel id must be a positive int"
            if tunnel_id in tunnels:
                return "reserved tunnel id is already in use"
        if not isinstance(reserved_sessions, list):
            return "reserved sessions must be a list"
        seen_sessions = set()
        for entry in reserved_sessions:
            if not isinstance(entry, dict):
                return "reserved session entry must be a mapping"
            session_id = entry.get("session_id")
            tunnel_id = entry.get("tunnel_id")
            if not self._valid_id(session_id):
                return "reserved session id must be a positive int"
            if not self._valid_id(tunnel_id) or tunnel_id not in tunnels:
                return "reserved session refers to an unknown tunnel"
            if tunnels[tunnel_id]["state"] == TUNNEL_CLOSED:
                return "reserved session refers to a closed tunnel"
            if session_id in sessions:
                return "reserved session id is already active"
            if session_id in seen_sessions:
                return "reserved session ids contain duplicates"
            seen_sessions.add(session_id)
        return None

    def _normalise_snapshot_keys(self, state: object) -> object:
        if not isinstance(state, dict):
            return state
        normalised = dict(state)
        for field in ("tunnels", "sessions"):
            mapping = state.get(field)
            if not isinstance(mapping, dict):
                continue
            rebuilt = {}
            for key, value in mapping.items():
                numeric_key = key
                if isinstance(key, str) and key.isdecimal():
                    numeric_key = int(key)
                if numeric_key in rebuilt:
                    raise ValueError("duplicate %s id %r" % (field, key))
                rebuilt[numeric_key] = value
            normalised[field] = rebuilt
        return normalised

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                state = self._normalise_snapshot_keys(state)
                problem = self._validate_snapshot(state)
            except (AttributeError, KeyError, TypeError, ValueError) as exc:
                raise L2tpError("L2TP_SNAPSHOT_INVALID", {
                    "missing": str(exc),
                }) from exc
            if problem is not None:
                raise L2tpError("L2TP_SNAPSHOT_INVALID", {
                    "missing": problem,
                })
            try:
                tunnels = {}
                for tunnel_id, entry in state["tunnels"].items():
                    tunnels[tunnel_id] = {
                        "tunnel_id": tunnel_id,
                        "peer_tunnel_id": entry["peer_tunnel_id"],
                        "peer_host": entry["peer_host"],
                        "state": entry["state"],
                        "expected_ns": entry["expected_ns"],
                        "peer_nr": entry["peer_nr"],
                        "sessions": set(entry["sessions"]),
                        "created_at": copy.deepcopy(entry.get("created_at")),
                        "result_code": copy.deepcopy(entry.get("result_code")),
                    }
                sessions = {
                    session_id: {
                        "session_id": session_id,
                        "tunnel_id": entry["tunnel_id"],
                        "call_serial": entry["call_serial"],
                    }
                    for session_id, entry in state["sessions"].items()
                }
                reserved_tunnels = set(state["reserved"]["tunnels"])
                reserved_sessions = {
                    entry["session_id"]: entry["tunnel_id"]
                    for entry in state["reserved"]["sessions"]
                }
                counters = {
                    name: int(state["counters"][name])
                    for name in STAT_KEYS
                }
            except (KeyError, TypeError, ValueError) as exc:
                raise L2tpError("L2TP_SNAPSHOT_INVALID", {
                    "missing": str(exc),
                }) from exc
            self._tunnels = tunnels
            self._sessions = sessions
            self._reserved_tunnels = reserved_tunnels
            self._reserved_sessions = reserved_sessions
            self._counters = counters

    def stats(self) -> dict:
        with self._lock:
            return {name: self._counters[name] for name in STAT_KEYS}
