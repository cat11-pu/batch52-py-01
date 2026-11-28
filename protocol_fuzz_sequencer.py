"""Protocol state-machine fuzz sequence orchestration.

The sequencer keeps a state transition model for the protocol under test,
draws messages for the current state, advances or resets a session based on
the response code, and accounts message, reconnect and duration budgets.
"""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass


class SequencerError(ValueError):
    """Raised when a sequencer operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ModelInfo:
    version: int
    states: tuple[str, ...]
    start_state: str
    edge_count: int


@dataclass(frozen=True)
class SessionInfo:
    session_id: str
    state: str
    messages_sent: int
    reconnects: int
    connected: bool
    exhausted: bool


@dataclass(frozen=True)
class ResponseResult:
    session_id: str
    action: str
    from_state: str
    to_state: str
    message: str
    code: int | None
    outcome: str


@dataclass(frozen=True)
class Violation:
    session_id: str
    index: int
    kind: str
    state: str
    code: int | None
    message: str


class ProtocolFuzzSequencer:
    """Generate protocol probe sequences and account them per session."""

    def __init__(self, *, max_messages_per_session: int = 48,
                 max_reconnects: int = 2, max_sessions: int = 16,
                 clock=None) -> None:
        self.max_messages_per_session = max_messages_per_session
        self.max_reconnects = max_reconnects
        self.max_sessions = max_sessions
        self._clock = clock
        self._lock = threading.RLock()

    def load_model(self, states, transitions, *, version: int = 1) -> ModelInfo:
        raise NotImplementedError

    def model(self) -> ModelInfo | None:
        raise NotImplementedError

    def open_session(self, session_id: str, *, now=None) -> SessionInfo:
        raise NotImplementedError

    def close_session(self, session_id: str) -> bool:
        raise NotImplementedError

    def reconnect(self, session_id: str) -> SessionInfo:
        raise NotImplementedError

    def next_message(self, session_id: str, state: str | None = None) -> str:
        raise NotImplementedError

    def apply_response(self, session_id: str, state: str, code: int,
                       *, outcome: str = "response") -> ResponseResult:
        raise NotImplementedError

    def violation(self, session_id: str | None = None) -> list[Violation]:
        raise NotImplementedError

    def session_budget(self, session_id: str) -> dict:
        raise NotImplementedError

    def coverage(self) -> dict:
        raise NotImplementedError

    def fingerprint(self, sequence) -> str:
        raise NotImplementedError

    def record_sequence(self, sequence, *, verdict: str) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
