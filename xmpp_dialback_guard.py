"""XMPP 服务端互联的拨号回拨校验：流隔离、拨号键与节投递授权。"""

from __future__ import annotations

import copy
import hashlib
import hmac
import threading
from dataclasses import dataclass
from datetime import datetime, timezone

STANZA_KINDS = ("message", "iq", "presence")
STREAM_OPENING = "opening"
STREAM_VERIFIED = "verified"
STREAM_CLOSED = "closed"

SNAPSHOT_VERSION = 1
STAT_KEYS = ("streams_opened", "streams_closed", "verified",
             "bad_keys", "stanzas_accepted", "bytes_in")
_STREAM_STATES = (STREAM_OPENING, STREAM_VERIFIED, STREAM_CLOSED)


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
        self._keys = {}
        self._streams = {}
        self._stats = {name: 0 for name in STAT_KEYS}

    def _now(self, now):
        if now is not None:
            return now
        if self._clock is not None:
            return self._clock()
        return datetime.now(timezone.utc).isoformat()

    def _peer_table(self, remote_domain):
        return self._streams.setdefault(remote_domain, {})

    def _live_stream(self, remote_domain, stream_id):
        record = self._streams.get(remote_domain, {}).get(stream_id)
        if record is None or record["state"] == STREAM_CLOSED:
            return None
        return record

    def _require_stream(self, remote_domain, stream_id):
        record = self._live_stream(remote_domain, stream_id)
        if record is None:
            raise DialbackError("XM_STREAM_UNKNOWN", {
                "stream_id": stream_id, "remote_domain": remote_domain,
                "missing": "live stream",
            })
        return record

    @staticmethod
    def _info(remote_domain, record):
        return StreamInfo(
            local_domain=record["local_domain"],
            remote_domain=remote_domain,
            stream_id=record["stream_id"],
            state=record["state"],
            opened_at=record["opened_at"],
            bytes_in=record["bytes_in"],
            authorized=record["authorized"],
        )

    def register_domain_key(self, domain: str, key: str) -> None:
        with self._lock:
            self._keys[domain] = key

    def expected_key(self, from_domain: str, to_domain: str,
                     stream_id: str) -> str:
        with self._lock:
            secret = self._keys.get(from_domain)
        if secret is None:
            raise DialbackError("XM_UNKNOWN_DOMAIN", {
                "from_domain": from_domain, "missing": "registered domain key",
            })
        payload = "\n".join((to_domain, from_domain, stream_id)).encode("utf-8")
        return hmac.new(str(secret).encode("utf-8"), payload,
                        hashlib.sha256).hexdigest()

    def open_stream(self, *, stream_id: str, from_domain: str,
                    to_domain: str, now=None) -> StreamInfo:
        if not isinstance(stream_id, str) or not stream_id.strip():
            raise DialbackError("XM_REQUEST_INVALID", {
                "stream_id": stream_id, "missing": "non-blank stream id",
            })
        if to_domain != self.local_domain:
            raise DialbackError("XM_DOMAIN_MISMATCH", {
                "to_domain": to_domain, "local_domain": self.local_domain,
                "missing": "stream addressed to local domain",
            })
        with self._lock:
            table = self._peer_table(from_domain)
            existing = table.get(stream_id)
            if existing is not None and existing["state"] != STREAM_CLOSED:
                raise DialbackError("XM_STREAM_DUPLICATE", {
                    "stream_id": stream_id, "remote_domain": from_domain,
                    "missing": "unused stream id for peer",
                })
            live = sum(1 for rec in table.values()
                       if rec["state"] != STREAM_CLOSED)
            if live >= self.max_streams_per_peer:
                raise DialbackError("XM_STREAM_LIMIT", {
                    "remote_domain": from_domain, "live": live,
                    "max_streams_per_peer": self.max_streams_per_peer,
                    "missing": "free stream slot for peer",
                })
            record = {
                "local_domain": self.local_domain,
                "stream_id": stream_id,
                "to_domain": to_domain,
                "state": STREAM_OPENING,
                "opened_at": self._now(now),
                "bytes_in": 0,
                "authorized": False,
                "stanzas": 0,
            }
            table[stream_id] = record
            self._stats["streams_opened"] += 1
            return self._info(from_domain, record)

    def verify_dialback(self, *, stream_id: str, from_domain: str,
                        to_domain: str, key: str, now=None) -> DialbackResult:
        with self._lock:
            record = self._live_stream(from_domain, stream_id)
            if record is None:
                raise DialbackError("XM_STREAM_UNKNOWN", {
                    "stream_id": stream_id, "remote_domain": from_domain,
                    "missing": "live stream",
                })
            if to_domain != self.local_domain or to_domain != record["to_domain"]:
                record["state"] = STREAM_CLOSED
                self._stats["streams_closed"] += 1
                raise DialbackError("XM_DOMAIN_MISMATCH", {
                    "to_domain": to_domain, "local_domain": self.local_domain,
                    "missing": "dialback result addressed to stream recipient",
                })
            expected = self.expected_key(from_domain, to_domain, stream_id)
            if not hmac.compare_digest(str(key), expected):
                self._stats["bad_keys"] += 1
                return DialbackResult(
                    accepted=False, code="XM_DIALBACK_BAD_KEY",
                    state=record["state"],
                    reason="dialback key does not match expected key for "
                           "(to_domain, from_domain, stream_id)",
                )
            if record["state"] != STREAM_VERIFIED:
                record["state"] = STREAM_VERIFIED
                record["authorized"] = True
                self._stats["verified"] += 1
            return DialbackResult(accepted=True, code="XM_DIALBACK_OK",
                                  state=record["state"], reason="")

    def accept_stanza(self, *, stream_id: str, remote_domain: str,
                      stanza: dict, now=None) -> int:
        kind = stanza.get("kind") if isinstance(stanza, dict) else None
        if kind not in STANZA_KINDS:
            raise DialbackError("XM_STANZA_INVALID", {
                "kind": kind, "allowed": list(STANZA_KINDS),
                "missing": "recognized stanza kind",
            })
        with self._lock:
            record = self._require_stream(remote_domain, stream_id)
            if not record["authorized"]:
                raise DialbackError("XM_STREAM_UNAUTHORIZED", {
                    "stream_id": stream_id, "remote_domain": remote_domain,
                    "state": record["state"],
                    "missing": "completed dialback verification",
                })
            record["stanzas"] += 1
            self._stats["stanzas_accepted"] += 1
            return record["stanzas"]

    def record_bytes(self, *, stream_id: str, remote_domain: str,
                     count: int) -> int:
        with self._lock:
            record = self._require_stream(remote_domain, stream_id)
            if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
                raise DialbackError("XM_BYTE_COUNT_INVALID", {
                    "count": count, "missing": "positive integer byte count",
                })
            record["bytes_in"] += count
            self._stats["bytes_in"] += count
            return record["bytes_in"]

    def close_stream(self, stream_id: str, remote_domain: str) -> bool:
        with self._lock:
            record = self._live_stream(remote_domain, stream_id)
            if record is None:
                return False
            record["state"] = STREAM_CLOSED
            record["authorized"] = False
            self._stats["streams_closed"] += 1
            return True

    def stream_state(self, stream_id: str, remote_domain: str) -> str:
        with self._lock:
            record = self._streams.get(remote_domain, {}).get(stream_id)
            if record is None:
                raise DialbackError("XM_STREAM_UNKNOWN", {
                    "stream_id": stream_id, "remote_domain": remote_domain,
                    "missing": "stream record",
                })
            return record["state"]

    def streams_for(self, remote_domain: str) -> list[StreamInfo]:
        with self._lock:
            table = self._streams.get(remote_domain, {})
            return [self._info(remote_domain, rec) for rec in table.values()
                    if rec["state"] != STREAM_CLOSED]

    def snapshot(self) -> dict:
        with self._lock:
            streams = []
            for remote_domain, table in self._streams.items():
                for rec in table.values():
                    streams.append({
                        "remote_domain": remote_domain,
                        "stream_id": rec["stream_id"],
                        "state": rec["state"],
                        "opened_at": rec["opened_at"],
                        "bytes_in": rec["bytes_in"],
                        "authorized": rec["authorized"],
                        "stanzas": rec["stanzas"],
                    })
            return copy.deepcopy({
                "version": SNAPSHOT_VERSION,
                "streams": streams,
                "keys": dict(self._keys),
                "counters": dict(self._stats),
            })

    @staticmethod
    def _validate_snapshot(state):
        if not isinstance(state, dict):
            return "snapshot must be a mapping"
        if state.get("version") != SNAPSHOT_VERSION:
            return "unsupported snapshot version"
        streams = state.get("streams")
        keys = state.get("keys")
        counters = state.get("counters")
        if not isinstance(streams, list):
            return "streams must be a list"
        if not isinstance(keys, dict):
            return "keys must be a mapping"
        if not isinstance(counters, dict):
            return "counters must be a mapping"
        for name in STAT_KEYS:
            value = counters.get(name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                return "counter %s must be a non-negative int" % name
        for entry in streams:
            if not isinstance(entry, dict):
                return "stream entry must be a mapping"
            if not isinstance(entry.get("remote_domain"), str):
                return "stream entry missing remote_domain"
            if not isinstance(entry.get("stream_id"), str):
                return "stream entry missing stream_id"
            if entry.get("state") not in _STREAM_STATES:
                return "stream entry has unknown state"
            bytes_in = entry.get("bytes_in")
            if (isinstance(bytes_in, bool) or not isinstance(bytes_in, int)
                    or bytes_in < 0):
                return "stream entry bytes_in must be a non-negative int"
            stanzas = entry.get("stanzas")
            if (isinstance(stanzas, bool) or not isinstance(stanzas, int)
                    or stanzas < 0):
                return "stream entry stanzas must be a non-negative int"
            if not isinstance(entry.get("authorized"), bool):
                return "stream entry authorized must be a bool"
        return None

    def restore(self, state: dict) -> None:
        problem = self._validate_snapshot(state)
        if problem is not None:
            raise DialbackError("XM_SNAPSHOT_INVALID", {
                "missing": problem,
            })
        with self._lock:
            streams = {}
            for entry in state["streams"]:
                table = streams.setdefault(entry["remote_domain"], {})
                table[entry["stream_id"]] = {
                    "local_domain": self.local_domain,
                    "stream_id": entry["stream_id"],
                    "to_domain": self.local_domain,
                    "state": entry["state"],
                    "opened_at": entry.get("opened_at"),
                    "bytes_in": entry["bytes_in"],
                    "authorized": entry["authorized"],
                    "stanzas": entry["stanzas"],
                }
            self._streams = streams
            self._keys = dict(state["keys"])
            self._stats = {name: int(state["counters"][name])
                           for name in STAT_KEYS}

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
