"""OPC UA secure channel and session guard.

Certificate and policy admission at handshake time, per-client session
budgets, channel request sequence tracking and layered expiry.
"""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass, replace

SEQ_MASK = 0xFFFFFFFF
SEQ_HALF = 0x80000000
_NONE_POLICIES = {None, "", "None", "none", "NONE"}


class OpcUaError(ValueError):
    """Raised when a handshake or session operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Channel:
    channel_id: str
    client_id: str
    security_policy: str
    opened_at: int
    last_request_seq: int
    closed: bool


@dataclass(frozen=True)
class Session:
    session_id: str
    channel_id: str
    client_id: str
    token_expires_at: int
    opened_at: int
    closed: bool


class OpcUaSessionGuard:
    """Server-side secure channel and session bookkeeping."""

    def __init__(self, *, policies=("Basic256Sha256", "Aes256Sha256RsaPss"),
                 trusted_certs=(), revoked_certs=(),
                 max_sessions_per_client: int = 2, session_timeout: int = 60,
                 channel_timeout: int = 300) -> None:
        self.policies = tuple(policies)
        self.trusted_certs = set(trusted_certs)
        self.revoked_certs = set(revoked_certs)
        self.max_sessions_per_client = max_sessions_per_client
        self.session_timeout = session_timeout
        self.channel_timeout = channel_timeout
        self._lock = threading.RLock()
        self._channels: dict[str, Channel] = {}
        self._sessions: dict[str, Session] = {}
        self._nonces: dict[str, set[str]] = {}
        self._next_channel_id = 1
        self._stats = {
            "channels_opened": 0,
            "channels_closed": 0,
            "sessions_opened": 0,
            "sessions_closed": 0,
            "sessions_expired": 0,
            "seq_rejected": 0,
        }

    @staticmethod
    def expected_signature(client_cert: str, nonce: str) -> str:
        payload = "{}|{}".format(client_cert, nonce).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def cert_status(self, client_cert: str) -> str:
        if client_cert in self.revoked_certs:
            return "revoked"
        if client_cert in self.trusted_certs:
            return "trusted"
        return "untrusted"

    def verify_nonce(self, client_id: str, nonce: str) -> None:
        with self._lock:
            seen = self._nonces.setdefault(client_id, set())
            if nonce in seen:
                raise OpcUaError("OPCUA_NONCE_REPLAY",
                                 {"client_id": client_id, "nonce": nonce})
            seen.add(nonce)

    def open_secure_channel(self, *, client_id: str, security_policy: str,
                            client_cert: str, nonce: str, signature: str,
                            now: int = 0) -> Channel:
        with self._lock:
            status = self.cert_status(client_cert)
            if status == "revoked":
                raise OpcUaError("OPCUA_CERT_REVOKED",
                                 {"client_id": client_id,
                                  "client_cert": client_cert})
            if status != "trusted":
                raise OpcUaError("OPCUA_CERT_UNTRUSTED",
                                 {"client_id": client_id,
                                  "client_cert": client_cert})
            if (security_policy in _NONE_POLICIES
                    or security_policy not in self.policies):
                raise OpcUaError("OPCUA_POLICY_UNSUPPORTED",
                                 {"client_id": client_id,
                                  "security_policy": security_policy})
            self.verify_nonce(client_id, nonce)
            if signature != self.expected_signature(client_cert, nonce):
                raise OpcUaError("OPCUA_SIGNATURE_INVALID",
                                 {"client_id": client_id})
            channel_id = "ch-{}".format(self._next_channel_id)
            self._next_channel_id += 1
            channel = Channel(channel_id=channel_id, client_id=client_id,
                              security_policy=security_policy, opened_at=now,
                              last_request_seq=0, closed=False)
            self._channels[channel_id] = channel
            self._stats["channels_opened"] += 1
            return channel

    def close_secure_channel(self, channel_id: str) -> bool:
        with self._lock:
            channel = self._channels.get(channel_id)
            if channel is None or channel.closed:
                return False
            self._channels[channel_id] = replace(channel, closed=True)
            self._stats["channels_closed"] += 1
            return True

    def channel_status(self, channel_id: str) -> dict:
        with self._lock:
            channel = self._channels.get(channel_id)
            if channel is None:
                raise OpcUaError("OPCUA_CHANNEL_UNKNOWN",
                                 {"channel_id": channel_id})
            return {
                "client_id": channel.client_id,
                "security_policy": channel.security_policy,
                "open": not channel.closed,
                "last_request_seq": channel.last_request_seq,
            }

    def request_seq(self, channel_id: str, seq: int) -> bool:
        with self._lock:
            channel = self._channels.get(channel_id)
            if channel is None or channel.closed:
                return False
            seq &= SEQ_MASK
            diff = (seq - channel.last_request_seq) & SEQ_MASK
            if diff == 0 or diff >= SEQ_HALF:
                self._stats["seq_rejected"] += 1
                return False
            self._channels[channel_id] = replace(channel, last_request_seq=seq)
            return True

    def open_session(self, *, channel_id: str, client_id: str,
                     session_id: str, token_expires_at: int,
                     now: int = 0) -> Session:
        with self._lock:
            channel = self._channels.get(channel_id)
            if channel is None or channel.closed:
                raise OpcUaError("OPCUA_CHANNEL_UNKNOWN",
                                 {"channel_id": channel_id})
            if session_id in self._sessions:
                raise OpcUaError("OPCUA_SESSION_DUPLICATE",
                                 {"session_id": session_id})
            active = sum(
                1 for session in self._sessions.values()
                if session.client_id == client_id
                and not session.closed
                and now - session.opened_at < self.session_timeout
            )
            if active >= self.max_sessions_per_client:
                raise OpcUaError("OPCUA_SESSION_LIMIT",
                                 {"client_id": client_id,
                                  "max_sessions_per_client":
                                      self.max_sessions_per_client})
            session = Session(session_id=session_id, channel_id=channel_id,
                              client_id=client_id,
                              token_expires_at=token_expires_at,
                              opened_at=now, closed=False)
            self._sessions[session_id] = session
            self._stats["sessions_opened"] += 1
            return session

    def close_session(self, session_id: str) -> bool:
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None or session.closed:
                return False
            self._sessions[session_id] = replace(session, closed=True)
            self._stats["sessions_closed"] += 1
            return True

    def session_state(self, session_id: str, now: int = 0) -> str:
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                raise OpcUaError("OPCUA_SESSION_UNKNOWN",
                                 {"session_id": session_id})
            if session.closed:
                return "closed"
            if now < session.token_expires_at:
                return "active"
            return "inactive"

    def session_expire(self, now: int) -> int:
        with self._lock:
            expired = 0
            for session_id, session in list(self._sessions.items()):
                if session.closed:
                    continue
                if now - session.opened_at >= self.session_timeout:
                    self._sessions[session_id] = replace(session, closed=True)
                    expired += 1
            self._stats["sessions_expired"] += expired
            return expired

    def channel_expire(self, now: int) -> int:
        with self._lock:
            expired = 0
            for channel_id, channel in list(self._channels.items()):
                if channel.closed:
                    continue
                if now - channel.opened_at >= self.channel_timeout:
                    self._channels[channel_id] = replace(channel, closed=True)
                    expired += 1
            self._stats["channels_closed"] += expired
            return expired

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "channels": [dict(channel.__dict__)
                             for channel in self._channels.values()],
                "sessions": [dict(session.__dict__)
                             for session in self._sessions.values()],
                "nonces": {client_id: sorted(nonces)
                           for client_id, nonces in self._nonces.items()},
                "counters": {"next_channel_id": self._next_channel_id},
                "stats": dict(self._stats),
            }

    def restore(self, state: dict) -> None:
        channels, sessions, nonces, counters, stats = self._validate(state)
        with self._lock:
            self._channels = {
                entry["channel_id"]: Channel(**entry) for entry in channels
            }
            self._sessions = {
                entry["session_id"]: Session(**entry) for entry in sessions
            }
            self._nonces = {client_id: set(values)
                            for client_id, values in nonces.items()}
            self._next_channel_id = counters["next_channel_id"]
            self._stats = dict(stats)

    def _validate(self, state: dict):
        def invalid(detail):
            return OpcUaError("OPCUA_SNAPSHOT_INVALID", detail)

        if not isinstance(state, dict):
            raise invalid({"reason": "state must be a dict"})
        try:
            channels = state["channels"]
            sessions = state["sessions"]
            nonces = state["nonces"]
            counters = state["counters"]
            stats = state["stats"]
        except (KeyError, TypeError):
            raise invalid({"reason": "missing snapshot sections"})
        if not isinstance(channels, list) or not isinstance(sessions, list):
            raise invalid({"reason": "channels and sessions must be lists"})
        channel_fields = {"channel_id", "client_id", "security_policy",
                          "opened_at", "last_request_seq", "closed"}
        session_fields = {"session_id", "channel_id", "client_id",
                          "token_expires_at", "opened_at", "closed"}
        parsed_channels = []
        for entry in channels:
            if not isinstance(entry, dict) or set(entry) != channel_fields:
                raise invalid({"reason": "bad channel entry"})
            parsed_channels.append(dict(entry))
        parsed_sessions = []
        for entry in sessions:
            if not isinstance(entry, dict) or set(entry) != session_fields:
                raise invalid({"reason": "bad session entry"})
            parsed_sessions.append(dict(entry))
        if not isinstance(nonces, dict):
            raise invalid({"reason": "nonces must be a dict"})
        parsed_nonces = {}
        for client_id, values in nonces.items():
            if not isinstance(client_id, str) or not isinstance(values, (list, tuple, set)):
                raise invalid({"reason": "bad nonce entry"})
            parsed_nonces[client_id] = list(values)
        if (not isinstance(counters, dict)
                or not isinstance(counters.get("next_channel_id"), int)
                or counters["next_channel_id"] < 1):
            raise invalid({"reason": "bad counters"})
        if not isinstance(stats, dict):
            raise invalid({"reason": "stats must be a dict"})
        parsed_stats = {}
        for key in ("channels_opened", "channels_closed", "sessions_opened",
                    "sessions_closed", "sessions_expired", "seq_rejected"):
            value = stats.get(key)
            if not isinstance(value, int) or value < 0:
                raise invalid({"reason": "bad stats"})
            parsed_stats[key] = value
        return (parsed_channels, parsed_sessions, parsed_nonces,
                {"next_channel_id": counters["next_channel_id"]},
                parsed_stats)
