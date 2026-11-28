"""Phishing kit clustering from page fingerprints.

Pages are reduced to form fields, resource path templates, icon hashes and
certificate subject alternative names. Weighted similarity groups pages of the
same kit, and kits keep stable numbering plus merge history.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass


class KitError(ValueError):
    """Raised when a clustering operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class KitFingerprint:
    form_fields: tuple[str, ...]
    resources: tuple[str, ...]
    icon_hash: str
    cert_sans: tuple[str, ...]


@dataclass(frozen=True)
class Assignment:
    kit_id: str
    digest: str
    created: bool
    cached: bool
    similarity: float


@dataclass(frozen=True)
class KitRecord:
    kit_id: str
    members: tuple[str, ...]
    member_count: int
    merged_from: tuple[str, ...]


class PhishingKitClusterer:
    """Extract page fingerprints and cluster them into phishing kits."""

    def __init__(self, *, similarity_threshold: float = 0.75,
                 max_kits: int = 128, weights: dict | None = None) -> None:
        self.similarity_threshold = similarity_threshold
        self.max_kits = max_kits
        if weights is None:
            weights = {"form_fields": 0.40, "resources": 0.30,
                       "icon_hash": 0.20, "cert_sans": 0.10}
        self.weights = dict(weights)
        self._lock = threading.RLock()

    def extract(self, page) -> KitFingerprint:
        raise NotImplementedError

    def similarity(self, a, b) -> float:
        raise NotImplementedError

    def fingerprint_digest(self, fingerprint) -> str:
        raise NotImplementedError

    def assign(self, fingerprint) -> Assignment:
        raise NotImplementedError

    def merge(self, kit_a: str, kit_b: str) -> KitRecord:
        raise NotImplementedError

    def kits(self) -> list[KitRecord]:
        raise NotImplementedError

    def kit(self, kit_id: str) -> KitRecord:
        raise NotImplementedError

    def members(self, kit_id: str) -> list[str]:
        raise NotImplementedError

    def resolve(self, kit_id: str) -> str:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
