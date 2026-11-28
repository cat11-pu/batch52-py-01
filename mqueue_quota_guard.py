"""POSIX message queue quota guard.

Owns the queues of each namespace: a hard cap on the number of queues, on the
number of messages a queue may hold and on the size of a single message.
Opening, sending, receiving and closing all pass through the guard, and a
notification registration is dropped together with its queue.
"""

from __future__ import annotations

import threading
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


class MqueueQuotaGuard:
    """Quota and lifetime bookkeeping for POSIX style message queues."""

    def __init__(self, *,
                 max_queues_per_namespace: int = DEFAULT_MAX_QUEUES_PER_NAMESPACE,
                 max_messages_per_queue: int = DEFAULT_MAX_MESSAGES_PER_QUEUE,
                 max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
                 clock=None) -> None:
        self.max_queues_per_namespace = max_queues_per_namespace
        self.max_messages_per_queue = max_messages_per_queue
        self.max_message_bytes = max_message_bytes
        self._clock = clock
        self._lock = threading.RLock()

    def open_queue(self, namespace: str, name: str, *, create: bool = False,
                   now: float | None = None) -> QueueHandle:
        raise NotImplementedError

    def send(self, handle: QueueHandle, payload: bytes, *, priority: int = 0,
             now: float | None = None) -> int:
        raise NotImplementedError

    def receive(self, handle: QueueHandle, *,
                now: float | None = None) -> bytes:
        raise NotImplementedError

    def close_queue(self, handle: QueueHandle, *,
                    now: float | None = None) -> int:
        raise NotImplementedError

    def register_notification(self, handle: QueueHandle, callback, *,
                              now: float | None = None) -> str:
        raise NotImplementedError

    def destroy_queue(self, namespace: str, name: str, *,
                      now: float | None = None) -> dict:
        raise NotImplementedError

    def destroy_namespace(self, namespace: str, *,
                          now: float | None = None) -> dict:
        raise NotImplementedError

    def queue_info(self, namespace: str, name: str) -> QueueInfo:
        raise NotImplementedError

    def list_queues(self, namespace: str) -> tuple:
        raise NotImplementedError

    def quota_status(self, namespace: str) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
