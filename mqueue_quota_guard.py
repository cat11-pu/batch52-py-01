"""POSIX message queue quota guard.

Owns the queues of each namespace: a hard cap on the number of queues, on the
number of messages a queue may hold and on the size of a single message.
Opening, sending, receiving and closing all pass through the guard, and a
notification registration is dropped together with its queue.
"""

from __future__ import annotations

import copy
import threading
import time
from dataclasses import dataclass

STATE_VERSION = 1

DEFAULT_MAX_QUEUES_PER_NAMESPACE = 8
DEFAULT_MAX_MESSAGES_PER_QUEUE = 10
DEFAULT_MAX_MESSAGE_BYTES = 4096

CODE_OK = "MQ_OK"
CODE_INVALID_NAME = "MQ_INVALID_NAME"
CODE_INVALID_REQUEST = "MQ_INVALID_REQUEST"
CODE_QUEUE_LIMIT = "MQ_QUEUE_LIMIT"
CODE_NOT_FOUND = "MQ_NOT_FOUND"
CODE_QUEUE_FULL = "MQ_QUEUE_FULL"
CODE_EMPTY = "MQ_EMPTY"
CODE_MESSAGE_TOO_BIG = "MQ_MESSAGE_TOO_BIG"
CODE_BAD_HANDLE = "MQ_BAD_HANDLE"
CODE_BUSY = "MQ_BUSY"
CODE_SNAPSHOT_INVALID = "MQ_SNAPSHOT_INVALID"


class MqueueError(ValueError):
    """Refused message queue operation."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class QueueHandle:
    handle_id: str
    namespace: str
    name: str


@dataclass(frozen=True)
class QueueInfo:
    namespace: str
    name: str
    depth: int
    max_messages: int
    open_handles: int
    notification_id: str | None
    created_at: float


@dataclass
class _Message:
    payload: bytes
    priority: int


@dataclass
class _Queue:
    namespace: str
    name: str
    created_at: float
    messages: list[_Message]
    notification_id: str | None = None
    notification_callback: object = None


_STAT_KEYS = (
    "opened",
    "sent",
    "received",
    "closed",
    "destroyed",
    "namespaces_destroyed",
    "notifications",
    "refused",
)


class MqueueQuotaGuard:
    """Quota and lifetime bookkeeping for POSIX style message queues."""

    def __init__(self, *,
                 max_queues_per_namespace: int = DEFAULT_MAX_QUEUES_PER_NAMESPACE,
                 max_messages_per_queue: int = DEFAULT_MAX_MESSAGES_PER_QUEUE,
                 max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
                 clock=None) -> None:
        self.max_queues_per_namespace = self._limit(
            max_queues_per_namespace, "max_queues_per_namespace"
        )
        self.max_messages_per_queue = self._limit(
            max_messages_per_queue, "max_messages_per_queue"
        )
        self.max_message_bytes = self._limit(
            max_message_bytes, "max_message_bytes"
        )
        self._clock = clock
        self._lock = threading.RLock()
        self._queues: dict[tuple[str, str], _Queue] = {}
        self._handles: dict[str, QueueHandle] = {}
        self._next_handle = 1
        self._next_notification = 1
        self._stats = {name: 0 for name in _STAT_KEYS}

    def open_queue(self, namespace: str, name: str, *, create: bool = False,
                   now: float | None = None) -> QueueHandle:
        with self._lock:
            self._validate_queue_name(name)
            self._validate_namespace(namespace)
            if not isinstance(create, bool):
                self._refuse(CODE_INVALID_REQUEST)

            key = (namespace, name)
            queue = self._queues.get(key)
            if queue is None:
                if not create:
                    self._refuse(CODE_NOT_FOUND)
                if self._queue_count(namespace) >= self.max_queues_per_namespace:
                    self._refuse(CODE_QUEUE_LIMIT)
                queue = _Queue(
                    namespace=namespace,
                    name=name,
                    created_at=self._resolve_now(now),
                    messages=[],
                )
                self._queues[key] = queue

            handle_id = self._allocate_handle_id()
            handle = QueueHandle(handle_id, namespace, name)
            self._handles[handle_id] = handle
            self._stats["opened"] += 1
            return handle

    def send(self, handle: QueueHandle, payload: bytes, *, priority: int = 0,
             now: float | None = None) -> int:
        with self._lock:
            queue = self._queue_for_handle(handle)
            if not isinstance(payload, bytes):
                self._refuse(CODE_INVALID_REQUEST)
            if not isinstance(priority, int) or isinstance(priority, bool):
                self._refuse(CODE_INVALID_REQUEST)
            if len(payload) > self.max_message_bytes:
                self._refuse(CODE_MESSAGE_TOO_BIG)
            if len(queue.messages) >= self.max_messages_per_queue:
                self._refuse(CODE_QUEUE_FULL)

            queue.messages.append(_Message(bytes(payload), priority))
            self._stats["sent"] += 1
            return len(queue.messages)

    def receive(self, handle: QueueHandle, *,
                now: float | None = None) -> bytes:
        with self._lock:
            queue = self._queue_for_handle(handle)
            if not queue.messages:
                self._refuse(CODE_EMPTY)

            index = 0
            for candidate in range(1, len(queue.messages)):
                if (queue.messages[candidate].priority >
                        queue.messages[index].priority):
                    index = candidate
            message = queue.messages.pop(index)
            self._stats["received"] += 1
            return message.payload

    def close_queue(self, handle: QueueHandle, *,
                    now: float | None = None) -> int:
        with self._lock:
            self._queue_for_handle(handle)
            del self._handles[handle.handle_id]
            self._stats["closed"] += 1
            return self._open_handle_count(handle.namespace, handle.name)

    def register_notification(self, handle: QueueHandle, callback, *,
                              now: float | None = None) -> str:
        with self._lock:
            queue = self._queue_for_handle(handle)
            if not callable(callback):
                self._refuse(CODE_INVALID_REQUEST)

            notification_id = self._allocate_notification_id()
            queue.notification_id = notification_id
            queue.notification_callback = callback
            self._stats["notifications"] += 1
            return notification_id

    def destroy_queue(self, namespace: str, name: str, *,
                      now: float | None = None) -> dict:
        with self._lock:
            self._validate_queue_name(name)
            self._validate_namespace(namespace)
            key = (namespace, name)
            queue = self._queues.get(key)
            if queue is None:
                self._refuse(CODE_NOT_FOUND)
            if self._open_handle_count(namespace, name):
                self._refuse(CODE_BUSY)

            messages_dropped = len(queue.messages)
            notification_cleared = queue.notification_id is not None
            queue.messages.clear()
            queue.notification_id = None
            queue.notification_callback = None
            del self._queues[key]
            self._stats["destroyed"] += 1
            return {
                "name": name,
                "messages_dropped": messages_dropped,
                "notification_cleared": notification_cleared,
            }

    def destroy_namespace(self, namespace: str, *,
                          now: float | None = None) -> dict:
        with self._lock:
            self._validate_namespace(namespace)
            queue_keys = [
                key for key in self._queues if key[0] == namespace
            ]
            handle_ids = [
                handle_id for handle_id, handle in self._handles.items()
                if handle.namespace == namespace
            ]

            messages = 0
            notifications = 0
            for key in queue_keys:
                queue = self._queues[key]
                messages += len(queue.messages)
                if queue.notification_id is not None:
                    notifications += 1
                queue.messages.clear()
                queue.notification_id = None
                queue.notification_callback = None
                del self._queues[key]
            for handle_id in handle_ids:
                del self._handles[handle_id]

            self._stats["namespaces_destroyed"] += 1
            return {
                "queues": len(queue_keys),
                "messages": messages,
                "notifications": notifications,
                "handles": len(handle_ids),
            }

    def queue_info(self, namespace: str, name: str) -> QueueInfo:
        with self._lock:
            self._validate_queue_name(name)
            self._validate_namespace(namespace)
            queue = self._queues.get((namespace, name))
            if queue is None:
                self._refuse(CODE_NOT_FOUND)
            return QueueInfo(
                namespace=namespace,
                name=name,
                depth=len(queue.messages),
                max_messages=self.max_messages_per_queue,
                open_handles=self._open_handle_count(namespace, name),
                notification_id=queue.notification_id,
                created_at=queue.created_at,
            )

    def list_queues(self, namespace: str) -> tuple:
        with self._lock:
            self._validate_namespace(namespace)
            return tuple(sorted(
                name for (queue_namespace, name) in self._queues
                if queue_namespace == namespace
            ))

    def quota_status(self, namespace: str) -> dict:
        with self._lock:
            self._validate_namespace(namespace)
            queues = [
                queue for (queue_namespace, _), queue in self._queues.items()
                if queue_namespace == namespace
            ]
            return {
                "namespace": namespace,
                "queues_used": len(queues),
                "queues_max": self.max_queues_per_namespace,
                "messages_used": sum(len(queue.messages) for queue in queues),
                "message_max_per_queue": self.max_messages_per_queue,
            }

    def snapshot(self) -> dict:
        with self._lock:
            queues = {}
            for (namespace, name), queue in self._queues.items():
                queues[(namespace, name)] = {
                    "namespace": namespace,
                    "name": name,
                    "created_at": queue.created_at,
                    "messages": [
                        {
                            "payload": bytes(message.payload),
                            "priority": message.priority,
                        }
                        for message in queue.messages
                    ],
                    "notification_id": queue.notification_id,
                    "notification_callback": self._copy_callback(
                        queue.notification_callback
                    ),
                }
            handles = {
                handle_id: {
                    "namespace": handle.namespace,
                    "name": handle.name,
                }
                for handle_id, handle in self._handles.items()
            }
            return {
                "version": STATE_VERSION,
                "queues": queues,
                "handles": handles,
                "counters": {
                    "handle": self._next_handle,
                    "notification": self._next_notification,
                },
                "stats": dict(self._stats),
            }

    def restore(self, state: dict) -> None:
        parsed = self._parse_snapshot(state)
        with self._lock:
            self._queues = parsed["queues"]
            self._handles = parsed["handles"]
            self._next_handle = parsed["next_handle"]
            self._next_notification = parsed["next_notification"]
            self._stats = parsed["stats"]

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    @staticmethod
    def _limit(value, label: str) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise MqueueError(
                CODE_INVALID_REQUEST, "invalid %s" % label
            )
        return value

    @staticmethod
    def _valid_namespace(namespace) -> bool:
        return (
            isinstance(namespace, str)
            and bool(namespace.strip())
        )

    @staticmethod
    def _valid_queue_name(name) -> bool:
        return (
            isinstance(name, str)
            and len(name) > 1
            and name.startswith("/")
            and name != "/"
            and "/" not in name[1:]
            and not any(character.isspace() for character in name)
        )

    def _validate_namespace(self, namespace) -> None:
        if not self._valid_namespace(namespace):
            self._refuse(CODE_INVALID_REQUEST)

    def _validate_queue_name(self, name) -> None:
        if not self._valid_queue_name(name):
            self._refuse(CODE_INVALID_NAME)

    def _refuse(self, code: str, detail: object = None):
        self._stats["refused"] += 1
        raise MqueueError(code, detail)

    def _queue_count(self, namespace: str) -> int:
        return sum(
            1 for queue_namespace, _ in self._queues
            if queue_namespace == namespace
        )

    def _open_handle_count(self, namespace: str, name: str) -> int:
        return sum(
            1 for handle in self._handles.values()
            if handle.namespace == namespace and handle.name == name
        )

    def _allocate_handle_id(self) -> str:
        while True:
            handle_id = "h-%d" % self._next_handle
            self._next_handle += 1
            if handle_id not in self._handles:
                return handle_id

    def _allocate_notification_id(self) -> str:
        while True:
            notification_id = "n-%d" % self._next_notification
            self._next_notification += 1
            if not any(
                queue.notification_id == notification_id
                for queue in self._queues.values()
            ):
                return notification_id

    def _queue_for_handle(self, handle) -> _Queue:
        if not isinstance(handle, QueueHandle):
            self._refuse(CODE_BAD_HANDLE)
        registered = self._handles.get(handle.handle_id)
        if registered is None or registered != handle:
            self._refuse(CODE_BAD_HANDLE)
        queue = self._queues.get((registered.namespace, registered.name))
        if queue is None:
            self._refuse(CODE_BAD_HANDLE)
        return queue

    def _resolve_now(self, now):
        if now is not None:
            return float(now)
        if self._clock is not None:
            return float(self._clock())
        return time.monotonic()

    @staticmethod
    def _copy_callback(callback):
        if callback is None:
            return None
        try:
            return copy.deepcopy(callback)
        except Exception:
            return callback

    def _parse_snapshot(self, state) -> dict:
        try:
            return self._parse_snapshot_checked(state)
        except MqueueError:
            raise
        except Exception as exc:
            raise MqueueError(CODE_SNAPSHOT_INVALID, str(exc)) from exc

    def _parse_snapshot_checked(self, state) -> dict:
        def invalid() -> None:
            raise MqueueError(CODE_SNAPSHOT_INVALID)

        if not isinstance(state, dict):
            invalid()
        if set(state) != {
            "version", "queues", "handles", "counters", "stats",
        }:
            invalid()
        version = state.get("version")
        if (isinstance(version, bool) or
                not isinstance(version, int) or
                version != STATE_VERSION):
            invalid()
        raw_queues = state.get("queues")
        raw_handles = state.get("handles")
        raw_counters = state.get("counters")
        raw_stats = state.get("stats")
        if not isinstance(raw_queues, dict):
            invalid()
        if not isinstance(raw_handles, dict):
            invalid()
        if not isinstance(raw_counters, dict):
            invalid()
        if not isinstance(raw_stats, dict):
            invalid()
        if set(raw_counters) != {"handle", "notification"}:
            invalid()
        if set(raw_stats) != set(_STAT_KEYS):
            invalid()

        next_handle = raw_counters.get("handle")
        next_notification = raw_counters.get("notification")
        for value in (next_handle, next_notification):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                invalid()

        stats = {}
        for stat_name in _STAT_KEYS:
            value = raw_stats.get(stat_name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                invalid()
            stats[stat_name] = value

        queues: dict[tuple[str, str], _Queue] = {}
        queue_counts: dict[str, int] = {}
        notification_ids: set[str] = set()
        highest_notification = 0
        for key, raw_queue in raw_queues.items():
            if (not isinstance(key, tuple) or len(key) != 2):
                invalid()
            namespace, name = key
            if not self._valid_namespace(namespace):
                invalid()
            if not self._valid_queue_name(name):
                invalid()
            if not isinstance(raw_queue, dict):
                invalid()
            if set(raw_queue) != {
                "namespace", "name", "created_at", "messages",
                "notification_id", "notification_callback",
            }:
                invalid()
            if raw_queue.get("namespace") != namespace:
                invalid()
            if raw_queue.get("name") != name:
                invalid()
            queue_counts[namespace] = queue_counts.get(namespace, 0) + 1
            if queue_counts[namespace] > self.max_queues_per_namespace:
                invalid()

            created_at = raw_queue.get("created_at")
            if (isinstance(created_at, bool) or
                    not isinstance(created_at, (int, float))):
                invalid()

            raw_messages = raw_queue.get("messages")
            if not isinstance(raw_messages, list):
                invalid()
            if len(raw_messages) > self.max_messages_per_queue:
                invalid()
            messages = []
            for raw_message in raw_messages:
                if not isinstance(raw_message, dict):
                    invalid()
                if set(raw_message) != {"payload", "priority"}:
                    invalid()
                payload = raw_message.get("payload")
                priority = raw_message.get("priority")
                if not isinstance(payload, bytes):
                    invalid()
                if len(payload) > self.max_message_bytes:
                    invalid()
                if (isinstance(priority, bool) or
                        not isinstance(priority, int)):
                    invalid()
                messages.append(_Message(bytes(payload), priority))

            notification_id = raw_queue.get("notification_id")
            callback = raw_queue.get("notification_callback")
            if notification_id is None:
                if callback is not None:
                    invalid()
            else:
                if not isinstance(notification_id, str) or not notification_id:
                    invalid()
                notification_number = self._id_number(notification_id, "n-")
                if notification_number is None:
                    invalid()
                if notification_id in notification_ids:
                    invalid()
                if not callable(callback):
                    invalid()
                notification_ids.add(notification_id)
                highest_notification = max(
                    highest_notification, notification_number
                )

            queues[(namespace, name)] = _Queue(
                namespace=namespace,
                name=name,
                created_at=created_at,
                messages=messages,
                notification_id=notification_id,
                notification_callback=callback,
            )

        handles: dict[str, QueueHandle] = {}
        highest_handle = 0
        for handle_id, raw_handle in raw_handles.items():
            if not isinstance(handle_id, str) or not handle_id:
                invalid()
            handle_number = self._id_number(handle_id, "h-")
            if handle_number is None:
                invalid()
            if not isinstance(raw_handle, dict):
                invalid()
            if set(raw_handle) != {"namespace", "name"}:
                invalid()
            namespace = raw_handle.get("namespace")
            name = raw_handle.get("name")
            if not self._valid_namespace(namespace):
                invalid()
            if not self._valid_queue_name(name):
                invalid()
            if (namespace, name) not in queues:
                invalid()
            handles[handle_id] = QueueHandle(handle_id, namespace, name)
            highest_handle = max(highest_handle, handle_number)

        if next_handle <= highest_handle:
            invalid()
        if next_notification <= highest_notification:
            invalid()

        return {
            "queues": queues,
            "handles": handles,
            "next_handle": next_handle,
            "next_notification": next_notification,
            "stats": stats,
        }

    @staticmethod
    def _id_number(value: str, prefix: str):
        if not value.startswith(prefix):
            return None
        suffix = value[len(prefix):]
        if not suffix.isdigit():
            return None
        number = int(suffix)
        if number < 1:
            return None
        return number
