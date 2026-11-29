"""Server-Sent Events stream guard: sequence numbers, replay by Last-Event-ID, buffering."""

from __future__ import annotations

import copy
import threading


class SseStreamError(ValueError):
    """Raised when a stream operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class SseStreamGuard:
    """Keep per-channel event buffers and per-connection delivery cursors."""

    _STATS_KEYS = ("published", "delivered", "resumed", "closed")

    def __init__(self, *, buffer_limit: int = 1024,
                 max_streams_per_account: int = 4) -> None:
        self.buffer_limit = buffer_limit
        self.max_streams_per_account = max_streams_per_account
        self._lock = threading.RLock()
        self._channels = {}
        self._streams = {}
        self._stats = {key: 0 for key in self._STATS_KEYS}

    def _channel(self, channel):
        return self._channels.setdefault(channel, {"latest": 0, "events": []})

    def _stream(self, sid):
        try:
            return self._streams[sid]
        except KeyError:
            raise SseStreamError("SSE_UNKNOWN", {"sid": sid}) from None

    @staticmethod
    def _expired(stream, now):
        return now is not None and now >= stream["token_expires_at"]

    def publish(self, *, channel, data, now=None):
        with self._lock:
            state = self._channel(channel)
            state["latest"] += 1
            seq = state["latest"]
            state["events"].append({"seq": seq, "data": data})
            while len(state["events"]) > self.buffer_limit:
                state["events"].pop(0)
            self._stats["published"] += 1
            return seq

    def subscribe(self, *, sid, account, channel, token_expires_at, now=None):
        with self._lock:
            if sid in self._streams:
                raise SseStreamError("SSE_EXISTS", {"sid": sid})
            active = sum(1 for s in self._streams.values()
                         if s["account"] == account and not s["closed"])
            if active >= self.max_streams_per_account:
                raise SseStreamError("SSE_LIMIT", {"account": account})
            state = self._channel(channel)
            next_seq = state["latest"] + 1
            self._streams[sid] = {
                "sid": sid,
                "account": account,
                "channel": channel,
                "cursor": next_seq,
                "token_expires_at": token_expires_at,
                "closed": False,
                "reason": None,
            }
            return {"sid": sid, "account": account, "channel": channel,
                    "next_seq": next_seq}

    def poll(self, *, sid, now=None):
        with self._lock:
            stream = self._stream(sid)
            if stream["closed"]:
                raise SseStreamError("SSE_CLOSED",
                                     {"sid": sid, "reason": stream["reason"]})
            state = self._channel(stream["channel"])
            cursor = stream["cursor"]
            events = [dict(event) for event in state["events"]
                      if event["seq"] >= cursor]
            if events:
                stream["cursor"] = events[-1]["seq"] + 1
                self._stats["delivered"] += len(events)
            if self._expired(stream, now):
                stream["closed"] = True
                stream["reason"] = "auth_expired"
                self._stats["closed"] += 1
            return events

    def resume(self, *, sid, last_id, now=None):
        with self._lock:
            stream = self._stream(sid)
            if stream["closed"]:
                raise SseStreamError("SSE_CLOSED",
                                     {"sid": sid, "reason": stream["reason"]})
            if not isinstance(last_id, str) or not last_id.isdigit():
                raise SseStreamError("SSE_LAST_ID", {"last_id": last_id})
            seq = int(last_id)
            state = self._channel(stream["channel"])
            latest = state["latest"]
            if seq > latest:
                raise SseStreamError("SSE_LAST_ID", {"last_id": last_id})
            oldest = state["events"][0]["seq"] if state["events"] else 1
            if seq < oldest - 1:
                events = [{"type": "gap", "seq": oldest}]
                events.extend(dict(event) for event in state["events"])
                stream["cursor"] = latest + 1
                self._stats["resumed"] += 1
                return {"events": events, "gap": True}
            events = [dict(event) for event in state["events"]
                      if event["seq"] > seq]
            stream["cursor"] = latest + 1
            self._stats["resumed"] += 1
            return {"events": events, "gap": False}

    def close(self, *, sid, reason="client"):
        with self._lock:
            stream = self._stream(sid)
            if stream["closed"]:
                return False
            stream["closed"] = True
            stream["reason"] = reason
            self._stats["closed"] += 1
            return True

    def active(self, sid):
        with self._lock:
            return not self._stream(sid)["closed"]

    def refresh_token(self, *, sid, token_expires_at, now=None):
        with self._lock:
            stream = self._stream(sid)
            if stream["closed"]:
                raise SseStreamError("SSE_CLOSED",
                                     {"sid": sid, "reason": stream["reason"]})
            stream["token_expires_at"] = token_expires_at
            return {"sid": sid, "token_expires_at": token_expires_at}

    def token_state(self, sid, now=None):
        with self._lock:
            stream = self._stream(sid)
            if stream["closed"]:
                return "closed"
            if self._expired(stream, now):
                return "expired"
            return "active"

    def buffered(self, channel):
        with self._lock:
            return len(self._channels.get(channel, {"events": []})["events"])

    def oldest_seq(self, channel):
        with self._lock:
            state = self._channels.get(channel)
            if not state or not state["events"]:
                return 0
            return state["events"][0]["seq"]

    def latest_seq(self, channel):
        with self._lock:
            state = self._channels.get(channel)
            return state["latest"] if state else 0

    def snapshot(self):
        with self._lock:
            return {
                "version": 1,
                "channels": copy.deepcopy(self._channels),
                "streams": copy.deepcopy(self._streams),
                "stats": dict(self._stats),
            }

    @staticmethod
    def _validate_snapshot(state):
        if not isinstance(state, dict):
            return False
        if set(state) != {"version", "channels", "streams", "stats"}:
            return False
        if state["version"] != 1:
            return False
        channels, streams, stats = (state["channels"], state["streams"],
                                    state["stats"])
        if not isinstance(channels, dict) or not isinstance(streams, dict):
            return False
        if not isinstance(stats, dict):
            return False
        if any(not isinstance(stats.get(key), int)
               for key in SseStreamGuard._STATS_KEYS):
            return False
        for entry in channels.values():
            if not isinstance(entry, dict):
                return False
            if not isinstance(entry.get("latest"), int):
                return False
            if not isinstance(entry.get("events"), list):
                return False
        for entry in streams.values():
            if not isinstance(entry, dict):
                return False
            required = {"sid", "account", "channel", "cursor",
                        "token_expires_at", "closed", "reason"}
            if not required.issubset(entry):
                return False
        return True

    def restore(self, state):
        with self._lock:
            if not self._validate_snapshot(state):
                raise SseStreamError("SSE_SNAPSHOT", None)
            self._channels = copy.deepcopy(state["channels"])
            self._streams = copy.deepcopy(state["streams"])
            self._stats = {key: int(state["stats"][key])
                           for key in self._STATS_KEYS}

    def stats(self):
        with self._lock:
            return dict(self._stats)
