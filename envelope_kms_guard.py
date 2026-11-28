"""Envelope encryption guard: per-tenant data keys, unwrap authorization and audit."""

from __future__ import annotations

import copy
import threading
from dataclasses import dataclass


class EnvelopeKmsError(ValueError):
    """Raised when a key operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class KeyView:
    key_id: str
    tenant: str
    version: int
    status: str
    created_at: str


class EnvelopeKmsGuard:
    """Manage tenant data keys, envelope wrap/unwrap, rotation and access audit."""

    def __init__(self, *, max_plaintext: int = 65536,
                 max_audit_entries: int = 500) -> None:
        if max_plaintext < 1:
            raise ValueError("max_plaintext must be positive")
        if max_audit_entries < 1:
            raise ValueError("max_audit_entries must be positive")
        self.max_plaintext = max_plaintext
        self.max_audit_entries = max_audit_entries
        self._lock = threading.RLock()

    def register_tenant(self, tenant: str) -> None:
        raise NotImplementedError

    def register_service(self, service_id: str, *, tenant: str,
                         can_unwrap: bool = True) -> None:
        raise NotImplementedError

    def create_data_key(self, tenant: str, *, key_id: str,
                        now: str | None = None) -> KeyView:
        raise NotImplementedError

    def describe_key(self, tenant: str, key_id: str) -> KeyView:
        raise NotImplementedError

    def wrap(self, *, tenant: str, key_id: str, plaintext: bytes,
             service_id: str, now: str | None = None) -> dict:
        raise NotImplementedError

    def unwrap(self, envelope: dict, *, tenant: str, service_id: str,
               now: str | None = None) -> bytes:
        raise NotImplementedError

    def rotate(self, *, tenant: str, key_id: str,
               now: str | None = None) -> int:
        raise NotImplementedError

    def revoke_key(self, *, tenant: str, key_id: str,
                   now: str | None = None) -> None:
        raise NotImplementedError

    def verify_envelope(self, envelope: dict) -> bool:
        raise NotImplementedError

    def audit_entries(self) -> list[dict]:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
