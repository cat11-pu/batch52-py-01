"""Copy-on-write clone admission: same-filesystem checks, shared extents, quota ledger."""

from __future__ import annotations

import posixpath
import re
import threading
from dataclasses import dataclass
from typing import Any

SNAPSHOT_VERSION = 1


class ReflinkError(ValueError):
    """Raised when a clone or a bookkeeping operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Extent:
    start: int
    length: int
    shared: bool


@dataclass(frozen=True)
class FileState:
    path: str
    tenant: str
    filesystem: str
    extents: tuple[Extent, ...]
    shared_bytes: int
    exclusive_bytes: int


@dataclass(frozen=True)
class CloneRecord:
    source: str
    target: str
    tenant: str
    bytes: int
    extents: int


@dataclass(frozen=True)
class SplitRecord:
    path: str
    start: int
    length: int
    shared_delta: int
    exclusive_delta: int


class ReflinkCloneGuard:
    """Admit clone and dedup work per tenant and keep the shared/extent ledger."""

    def __init__(self, *, quota_default: int = 1000, max_files: int = 64) -> None:
        self.quota_default = quota_default
        self.max_files = max_files
        self._lock = threading.RLock()
        self._filesystems: dict[str, str] = {}
        self._tenants: dict[str, dict[str, int]] = {}
        self._files: dict[str, dict[str, Any]] = {}
        self._clones = 0
        self._splits = 0
        self._unlinks = 0
        self._refused = 0

    def register_filesystem(self, fsid: str, mount_point: str) -> str:
        with self._lock:
            if not isinstance(fsid, str) or not fsid:
                self._refuse("REFLINK_INVALID_PATH", {"fsid": fsid})
            mount = self._validate_mount_point(mount_point)
            if fsid in self._filesystems:
                self._refuse("REFLINK_FILESYSTEM_EXISTS", {"fsid": fsid})
            for other_fsid, other_mount in self._filesystems.items():
                if self._registration_overlaps(mount, other_mount):
                    self._refuse(
                        "REFLINK_FILESYSTEM_OVERLAP",
                        {
                            "fsid": fsid,
                            "mount_point": mount,
                            "other_fsid": other_fsid,
                            "other_mount_point": other_mount,
                        },
                    )
            self._filesystems[fsid] = mount
            return fsid

    def filesystem_of(self, path: str) -> str:
        with self._lock:
            normalized = self._validate_path(path)
            return self._filesystem_of_locked(normalized)

    def register_tenant(self, tenant: str, *, quota: int | None = None) -> str:
        with self._lock:
            if not self._valid_tenant(tenant):
                self._refuse("REFLINK_INVALID_TENANT", {"tenant": tenant})
            if tenant in self._tenants:
                self._refuse("REFLINK_TENANT_EXISTS", {"tenant": tenant})
            effective_quota = self.quota_default if quota is None else quota
            if not self._valid_positive_int(effective_quota):
                self._refuse("REFLINK_INVALID_QUOTA", {"quota": effective_quota})
            self._tenants[tenant] = {
                "quota": effective_quota,
                "shared": 0,
                "exclusive": 0,
            }
            return tenant

    def create_file(self, path: str, *, tenant: str, extents) -> FileState:
        with self._lock:
            normalized = self._validate_path(path)
            if tenant not in self._tenants:
                self._refuse("REFLINK_UNKNOWN_TENANT", {"tenant": tenant})
            if normalized in self._files:
                self._refuse("REFLINK_FILE_EXISTS", {"path": normalized})

            parsed = self._parse_extents(extents, force_exclusive=True)
            filesystem = self._filesystem_of_locked(normalized)
            if len(self._files) >= self.max_files:
                self._refuse("REFLINK_FILE_LIMIT", {"max_files": self.max_files})

            size = self._extent_bytes(parsed)
            remaining = self._remaining_locked(tenant)
            if size > remaining:
                self._refuse(
                    "REFLINK_QUOTA_EXCEEDED",
                    {"tenant": tenant, "required": size, "remaining": remaining},
                )

            self._files[normalized] = {
                "tenant": tenant,
                "filesystem": filesystem,
                "extents": parsed,
            }
            self._tenants[tenant]["exclusive"] += size
            return self._file_state_locked(normalized)

    def clone_file(self, source: str, target: str, *, tenant: str) -> CloneRecord:
        with self._lock:
            source_path = self._validate_path(source)
            target_path = self._validate_path(target)

            if target_path in self._files:
                self._refuse("REFLINK_TARGET_EXISTS", {"target": target_path})
            if source_path not in self._files:
                self._refuse("REFLINK_UNKNOWN_FILE", {"path": source_path})
            if tenant not in self._tenants:
                self._refuse("REFLINK_UNKNOWN_TENANT", {"tenant": tenant})

            source_file = self._files[source_path]
            if source_file["tenant"] != tenant:
                self._refuse(
                    "REFLINK_CROSS_TENANT",
                    {
                        "source_tenant": source_file["tenant"],
                        "tenant": tenant,
                    },
                )

            target_fs = self._filesystem_of_locked(target_path)
            source_fs = source_file["filesystem"]
            if source_fs != target_fs:
                self._refuse(
                    "REFLINK_CROSS_FS",
                    {
                        "source_filesystem": source_fs,
                        "target_filesystem": target_fs,
                    },
                )

            if len(self._files) >= self.max_files:
                self._refuse("REFLINK_FILE_LIMIT", {"max_files": self.max_files})

            clone_extents = tuple(
                Extent(extent.start, extent.length, True)
                for extent in source_file["extents"]
            )
            size = self._extent_bytes(clone_extents)
            remaining = self._remaining_locked(tenant)
            if size > remaining:
                self._refuse(
                    "REFLINK_QUOTA_EXCEEDED",
                    {"tenant": tenant, "required": size, "remaining": remaining},
                )

            self._files[target_path] = {
                "tenant": tenant,
                "filesystem": target_fs,
                "extents": clone_extents,
            }
            self._tenants[tenant]["shared"] += size
            self._clones += 1
            return CloneRecord(
                source=source_path,
                target=target_path,
                tenant=tenant,
                bytes=size,
                extents=len(clone_extents),
            )

    def write_extent(self, path: str, start: int, length: int) -> SplitRecord:
        with self._lock:
            normalized = self._validate_path(path)
            if normalized not in self._files:
                self._refuse("REFLINK_UNKNOWN_FILE", {"path": normalized})
            if (
                not self._valid_nonnegative_int(start)
                or not self._valid_positive_int(length)
            ):
                self._refuse(
                    "REFLINK_INVALID_EXTENT",
                    {"start": start, "length": length},
                )

            file_record = self._files[normalized]
            end = start + length
            if not self._range_is_covered(file_record["extents"], start, end):
                self._refuse(
                    "REFLINK_EXTENT_OUT_OF_RANGE",
                    {"path": normalized, "start": start, "length": length},
                )

            updated: list[Extent] = []
            shared_split = 0
            for extent in file_record["extents"]:
                if not extent.shared:
                    updated.append(extent)
                    continue

                extent_end = extent.start + extent.length
                overlap_start = max(extent.start, start)
                overlap_end = min(extent_end, end)
                if overlap_start >= overlap_end:
                    updated.append(extent)
                    continue

                if extent.start < overlap_start:
                    updated.append(
                        Extent(
                            extent.start,
                            overlap_start - extent.start,
                            True,
                        )
                    )
                shared_split += overlap_end - overlap_start
                updated.append(
                    Extent(overlap_start, overlap_end - overlap_start, False)
                )
                if overlap_end < extent_end:
                    updated.append(
                        Extent(overlap_end, extent_end - overlap_end, True)
                    )

            file_record["extents"] = tuple(updated)
            if shared_split:
                tenant_record = self._tenants[file_record["tenant"]]
                tenant_record["shared"] -= shared_split
                tenant_record["exclusive"] += shared_split
                self._splits += 1
            return SplitRecord(
                path=normalized,
                start=start,
                length=length,
                shared_delta=-shared_split,
                exclusive_delta=shared_split,
            )

    def unlink(self, path: str, *, tenant: str) -> int:
        with self._lock:
            normalized = self._validate_path(path)
            if normalized not in self._files:
                self._refuse("REFLINK_UNKNOWN_FILE", {"path": normalized})

            file_record = self._files[normalized]
            if file_record["tenant"] != tenant:
                self._refuse(
                    "REFLINK_TENANT_MISMATCH",
                    {
                        "path": normalized,
                        "tenant": tenant,
                        "owner": file_record["tenant"],
                    },
                )

            shared, exclusive = self._file_bytes(file_record["extents"])
            tenant_record = self._tenants[tenant]
            tenant_record["shared"] -= shared
            tenant_record["exclusive"] -= exclusive
            del self._files[normalized]
            self._unlinks += 1
            return shared + exclusive

    def file_state(self, path: str) -> FileState:
        with self._lock:
            normalized = self._validate_path(path)
            if normalized not in self._files:
                self._refuse("REFLINK_UNKNOWN_FILE", {"path": normalized})
            return self._file_state_locked(normalized)

    def shared_bytes(self, path: str) -> int:
        with self._lock:
            return self.file_state(path).shared_bytes

    def exclusive_bytes(self, path: str) -> int:
        with self._lock:
            return self.file_state(path).exclusive_bytes

    def tenant_usage(self, tenant: str) -> dict:
        with self._lock:
            if tenant not in self._tenants:
                self._refuse("REFLINK_UNKNOWN_TENANT", {"tenant": tenant})
            return self._tenant_usage_locked(tenant)

    def quota_remaining(self, tenant: str) -> int:
        with self._lock:
            if tenant not in self._tenants:
                self._refuse("REFLINK_UNKNOWN_TENANT", {"tenant": tenant})
            return self._remaining_locked(tenant)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": SNAPSHOT_VERSION,
                "filesystems": dict(self._filesystems),
                "tenants": {
                    tenant: dict(record)
                    for tenant, record in self._tenants.items()
                },
                "files": {
                    path: {
                        "tenant": record["tenant"],
                        "filesystem": record["filesystem"],
                        "extents": [
                            [extent.start, extent.length, extent.shared]
                            for extent in record["extents"]
                        ],
                    }
                    for path, record in self._files.items()
                },
                "stats": self._stats_locked(),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                filesystems, tenants, files, stats = self._parse_snapshot(state)
            except ReflinkError as exc:
                if exc.code == "REFLINK_SNAPSHOT_INVALID":
                    raise
                raise ReflinkError(
                    "REFLINK_SNAPSHOT_INVALID", {"reason": str(exc)}
                ) from exc
            except (TypeError, ValueError, KeyError, IndexError, OverflowError) as exc:
                raise ReflinkError(
                    "REFLINK_SNAPSHOT_INVALID", {"reason": str(exc)}
                ) from exc

            self._filesystems = filesystems
            self._tenants = tenants
            self._files = files
            self._clones = stats["clones"]
            self._splits = stats["splits"]
            self._unlinks = stats["unlinks"]
            self._refused = stats["refused"]

    def stats(self) -> dict:
        with self._lock:
            return self._stats_locked()

    def _refuse(self, code: str, detail: object = None) -> None:
        self._refused += 1
        raise ReflinkError(code, detail)

    def _validate_path(self, path: object) -> str:
        if (
            not isinstance(path, str)
            or not path
            or "\x00" in path
            or not path.startswith("/")
        ):
            self._refuse("REFLINK_INVALID_PATH", {"path": path})
        normalized = posixpath.normpath(path)
        if not normalized.startswith("/"):
            self._refuse("REFLINK_INVALID_PATH", {"path": path})
        return normalized

    def _validate_mount_point(self, mount_point: object) -> str:
        if (
            not isinstance(mount_point, str)
            or not mount_point
            or "\x00" in mount_point
            or not mount_point.startswith("/")
        ):
            self._refuse("REFLINK_INVALID_PATH", {"mount_point": mount_point})
        if mount_point != "/" and mount_point.endswith("/"):
            self._refuse("REFLINK_INVALID_PATH", {"mount_point": mount_point})
        normalized = posixpath.normpath(mount_point)
        if normalized != mount_point:
            self._refuse("REFLINK_INVALID_PATH", {"mount_point": mount_point})
        return normalized

    @staticmethod
    def _valid_mount_point(mount_point: object) -> bool:
        if (
            not isinstance(mount_point, str)
            or not mount_point
            or "\x00" in mount_point
            or not mount_point.startswith("/")
        ):
            return False
        if mount_point != "/" and mount_point.endswith("/"):
            return False
        return posixpath.normpath(mount_point) == mount_point

    @staticmethod
    def _path_is_under(path: str, mount: str) -> bool:
        if mount == "/":
            return path.startswith("/")
        return path == mount or path.startswith(mount + "/")

    @classmethod
    def _mounts_overlap(cls, left: str, right: str) -> bool:
        return cls._path_is_under(left, right) or cls._path_is_under(right, left)

    @classmethod
    def _mounts_form_chain(cls, mounts: list[str]) -> bool:
        children: dict[str, int] = {mount: 0 for mount in mounts}
        for mount in mounts:
            ancestors = [
                candidate
                for candidate in mounts
                if candidate != mount and cls._path_is_under(mount, candidate)
            ]
            if ancestors:
                parent = max(ancestors, key=len)
                children[parent] += 1
        return all(count <= 1 for count in children.values())

    def _registration_overlaps(self, mount: str, other_mount: str) -> bool:
        if mount == other_mount:
            return True
        if self._path_is_under(other_mount, mount):
            return True
        if not self._mounts_overlap(mount, other_mount):
            return False
        return not self._mounts_form_chain(
            list(self._filesystems.values()) + [mount]
        )

    @staticmethod
    def _valid_tenant(tenant: object) -> bool:
        return (
            isinstance(tenant, str)
            and 1 <= len(tenant) <= 32
            and re.fullmatch(r"[a-z0-9-]+", tenant) is not None
        )

    @staticmethod
    def _valid_positive_int(value: object) -> bool:
        return (
            isinstance(value, int)
            and not isinstance(value, bool)
            and value > 0
        )

    @staticmethod
    def _valid_nonnegative_int(value: object) -> bool:
        return (
            isinstance(value, int)
            and not isinstance(value, bool)
            and value >= 0
        )

    def _parse_extents(self, extents, *, force_exclusive: bool) -> tuple[Extent, ...]:
        if isinstance(extents, (str, bytes)):
            self._refuse("REFLINK_INVALID_EXTENT", {"extents": extents})
        try:
            raw_extents = list(extents)
        except TypeError:
            self._refuse("REFLINK_INVALID_EXTENT", {"extents": extents})
        if not raw_extents:
            self._refuse("REFLINK_INVALID_EXTENT", {"extents": extents})

        parsed: list[Extent] = []
        previous_start: int | None = None
        previous_end: int | None = None
        for raw in raw_extents:
            if isinstance(raw, Extent):
                start, length, shared = raw.start, raw.length, raw.shared
            elif isinstance(raw, (tuple, list)) and len(raw) in (2, 3):
                start, length = raw[0], raw[1]
                shared = raw[2] if len(raw) == 3 else False
            else:
                self._refuse("REFLINK_INVALID_EXTENT", {"extent": raw})

            if (
                not self._valid_nonnegative_int(start)
                or not self._valid_positive_int(length)
                or not isinstance(shared, bool)
            ):
                self._refuse(
                    "REFLINK_INVALID_EXTENT",
                    {"start": start, "length": length, "shared": shared},
                )
            if previous_start is not None and start <= previous_start:
                self._refuse(
                    "REFLINK_INVALID_EXTENT",
                    {"start": start, "previous_start": previous_start},
                )
            if previous_end is not None and start < previous_end:
                self._refuse(
                    "REFLINK_INVALID_EXTENT",
                    {"start": start, "previous_end": previous_end},
                )

            parsed.append(Extent(start, length, False if force_exclusive else shared))
            previous_start = start
            previous_end = start + length
        return tuple(parsed)

    @staticmethod
    def _extent_bytes(extents: tuple[Extent, ...]) -> int:
        return sum(extent.length for extent in extents)

    @classmethod
    def _file_bytes(cls, extents: tuple[Extent, ...]) -> tuple[int, int]:
        shared = sum(extent.length for extent in extents if extent.shared)
        exclusive = sum(extent.length for extent in extents if not extent.shared)
        return shared, exclusive

    def _filesystem_of_locked(self, path: str) -> str:
        matches = [
            (mount, fsid)
            for fsid, mount in self._filesystems.items()
            if self._path_is_under(path, mount)
        ]
        if not matches:
            self._refuse("REFLINK_NO_FILESYSTEM", {"path": path})
        _, fsid = max(matches, key=lambda item: len(item[0]))
        return fsid

    def _tenant_usage_locked(self, tenant: str) -> dict:
        record = self._tenants[tenant]
        return {
            "quota": record["quota"],
            "shared": record["shared"],
            "exclusive": record["exclusive"],
            "remaining": record["quota"] - record["shared"] - record["exclusive"],
        }

    def _remaining_locked(self, tenant: str) -> int:
        record = self._tenants[tenant]
        return record["quota"] - record["shared"] - record["exclusive"]

    def _file_state_locked(self, path: str) -> FileState:
        record = self._files[path]
        shared, exclusive = self._file_bytes(record["extents"])
        return FileState(
            path=path,
            tenant=record["tenant"],
            filesystem=record["filesystem"],
            extents=tuple(record["extents"]),
            shared_bytes=shared,
            exclusive_bytes=exclusive,
        )

    @staticmethod
    def _range_is_covered(
        extents: tuple[Extent, ...], start: int, end: int
    ) -> bool:
        cursor = start
        for extent in extents:
            extent_end = extent.start + extent.length
            if extent_end <= cursor:
                continue
            if extent.start > cursor:
                return False
            cursor = min(end, extent_end)
            if cursor >= end:
                return True
        return False

    def _stats_locked(self) -> dict:
        shared, exclusive = self._total_file_bytes()
        return {
            "filesystems": len(self._filesystems),
            "tenants": len(self._tenants),
            "files": len(self._files),
            "clones": self._clones,
            "splits": self._splits,
            "unlinks": self._unlinks,
            "refused": self._refused,
            "shared_bytes": shared,
            "exclusive_bytes": exclusive,
        }

    def _total_file_bytes(self) -> tuple[int, int]:
        shared = 0
        exclusive = 0
        for record in self._files.values():
            file_shared, file_exclusive = self._file_bytes(record["extents"])
            shared += file_shared
            exclusive += file_exclusive
        return shared, exclusive

    def _parse_snapshot(
        self, state: object
    ) -> tuple[
        dict[str, str],
        dict[str, dict[str, int]],
        dict[str, dict[str, Any]],
        dict[str, int],
    ]:
        def invalid(reason: str) -> None:
            raise ReflinkError("REFLINK_SNAPSHOT_INVALID", {"reason": reason})

        if not isinstance(state, dict):
            invalid("state is not an object")
        if not all(
            key in state
            for key in ("version", "filesystems", "tenants", "files", "stats")
        ):
            invalid("missing snapshot field")

        version = state["version"]
        if (
            not isinstance(version, int)
            or isinstance(version, bool)
            or version != SNAPSHOT_VERSION
        ):
            invalid("unsupported snapshot version")

        raw_filesystems = state["filesystems"]
        raw_tenants = state["tenants"]
        raw_files = state["files"]
        raw_stats = state["stats"]
        if not all(
            isinstance(item, dict)
            for item in (raw_filesystems, raw_tenants, raw_files, raw_stats)
        ):
            invalid("snapshot collections must be objects")

        filesystems: dict[str, str] = {}
        mounts: list[str] = []
        for fsid, mount_point in raw_filesystems.items():
            if not isinstance(fsid, str) or not fsid:
                invalid("invalid filesystem id")
            if not self._valid_mount_point(mount_point):
                invalid("invalid mount point")
            filesystems[fsid] = mount_point
            mounts.append(mount_point)
        if len(set(mounts)) != len(mounts) or not self._mounts_form_chain(mounts):
            invalid("overlapping mount points")

        tenants: dict[str, dict[str, int]] = {}
        for tenant, raw_record in raw_tenants.items():
            if not self._valid_tenant(tenant) or not isinstance(raw_record, dict):
                invalid("invalid tenant")
            if set(raw_record) != {"quota", "shared", "exclusive"}:
                invalid("invalid tenant ledger")
            quota = raw_record["quota"]
            shared = raw_record["shared"]
            exclusive = raw_record["exclusive"]
            if not self._valid_positive_int(quota):
                invalid("invalid tenant quota")
            if (
                not self._valid_nonnegative_int(shared)
                or not self._valid_nonnegative_int(exclusive)
                or shared + exclusive > quota
            ):
                invalid("invalid tenant usage")
            tenants[tenant] = {
                "quota": quota,
                "shared": shared,
                "exclusive": exclusive,
            }

        files: dict[str, dict[str, Any]] = {}
        derived_usage = {
            tenant: {"shared": 0, "exclusive": 0}
            for tenant in tenants
        }
        for path, raw_record in raw_files.items():
            if (
                not isinstance(path, str)
                or not path
                or "\x00" in path
                or not path.startswith("/")
            ):
                invalid("invalid file path")
            normalized = posixpath.normpath(path)
            if normalized != path or normalized in files:
                invalid("non-canonical or duplicate file path")
            if not isinstance(raw_record, dict):
                invalid("invalid file record")
            if set(raw_record) != {"tenant", "filesystem", "extents"}:
                invalid("invalid file fields")

            tenant = raw_record["tenant"]
            filesystem = raw_record["filesystem"]
            if tenant not in tenants:
                invalid("file references unknown tenant")
            if filesystem not in filesystems:
                invalid("file references unknown filesystem")

            matches = [
                (mount, fsid)
                for fsid, mount in filesystems.items()
                if self._path_is_under(normalized, mount)
            ]
            if not matches:
                invalid("file has no filesystem")
            _, resolved_fs = max(matches, key=lambda item: len(item[0]))
            if resolved_fs != filesystem:
                invalid("file filesystem does not match mount")

            parsed = self._parse_snapshot_extents(raw_record["extents"])
            files[normalized] = {
                "tenant": tenant,
                "filesystem": filesystem,
                "extents": parsed,
            }
            shared, exclusive = self._file_bytes(parsed)
            derived_usage[tenant]["shared"] += shared
            derived_usage[tenant]["exclusive"] += exclusive

        if len(files) > self.max_files:
            invalid("file limit exceeded")
        for tenant, derived in derived_usage.items():
            if (
                tenants[tenant]["shared"] != derived["shared"]
                or tenants[tenant]["exclusive"] != derived["exclusive"]
            ):
                invalid("tenant ledger does not match files")

        expected_stats_keys = {
            "filesystems",
            "tenants",
            "files",
            "clones",
            "splits",
            "unlinks",
            "refused",
            "shared_bytes",
            "exclusive_bytes",
        }
        if set(raw_stats) != expected_stats_keys:
            invalid("invalid stats fields")
        for key, value in raw_stats.items():
            if not self._valid_nonnegative_int(value):
                invalid(f"invalid stats value: {key}")

        total_shared = sum(item["shared"] for item in tenants.values())
        total_exclusive = sum(item["exclusive"] for item in tenants.values())
        expected_stats = {
            "filesystems": len(filesystems),
            "tenants": len(tenants),
            "files": len(files),
            "clones": raw_stats["clones"],
            "splits": raw_stats["splits"],
            "unlinks": raw_stats["unlinks"],
            "refused": raw_stats["refused"],
            "shared_bytes": total_shared,
            "exclusive_bytes": total_exclusive,
        }
        if raw_stats != expected_stats:
            invalid("stats do not match snapshot contents")

        return filesystems, tenants, files, dict(raw_stats)

    @staticmethod
    def _parse_snapshot_extents(raw_extents: object) -> tuple[Extent, ...]:
        if not isinstance(raw_extents, (list, tuple)) or not raw_extents:
            raise ReflinkError(
                "REFLINK_SNAPSHOT_INVALID",
                {"reason": "invalid file extents"},
            )

        parsed: list[Extent] = []
        previous_start: int | None = None
        previous_end: int | None = None
        for raw in raw_extents:
            if not isinstance(raw, (list, tuple)) or len(raw) != 3:
                raise ReflinkError(
                    "REFLINK_SNAPSHOT_INVALID",
                    {"reason": "invalid file extent"},
                )
            start, length, shared = raw
            if (
                not ReflinkCloneGuard._valid_nonnegative_int(start)
                or not ReflinkCloneGuard._valid_positive_int(length)
                or not isinstance(shared, bool)
            ):
                raise ReflinkError(
                    "REFLINK_SNAPSHOT_INVALID",
                    {"reason": "invalid file extent values"},
                )
            if previous_start is not None and start <= previous_start:
                raise ReflinkError(
                    "REFLINK_SNAPSHOT_INVALID",
                    {"reason": "file extents are not sorted"},
                )
            if previous_end is not None and start < previous_end:
                raise ReflinkError(
                    "REFLINK_SNAPSHOT_INVALID",
                    {"reason": "file extents overlap"},
                )
            parsed.append(Extent(start, length, shared))
            previous_start = start
            previous_end = start + length
        return tuple(parsed)
