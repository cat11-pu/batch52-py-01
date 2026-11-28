"""CGNAT port block allocation and five-tuple mapping ledger."""

from __future__ import annotations

import threading
from dataclasses import dataclass

PORT_START = 1024
PORT_END = 65535


class CgnatError(ValueError):
    """Raised when an allocation or mapping request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class PortBlock:
    user: str
    public_ip: str
    start: int
    end: int
    created_at: int
    reserved_until: int


@dataclass(frozen=True)
class FlowMapping:
    user: str
    private_ip: str
    private_port: int
    remote_ip: str
    remote_port: int
    protocol: str
    public_ip: str
    public_port: int
    created_at: int
    expires_at: int


class CgnatPortBlockAllocator:
    """Per-subscriber port block allocator with a reverse lookup ledger."""

    def __init__(self, *, public_ips=("203.0.113.1",), block_size: int = 512,
                 max_blocks_per_user: int = 4, mapping_ttl: int = 300,
                 quota_ttl: int = 600, time_wait: int = 120) -> None:
        if not self._valid_int(block_size) or block_size <= 0:
            raise CgnatError("CGNAT_INVALID_BLOCK_SIZE", block_size)
        if not public_ips:
            raise CgnatError("CGNAT_INVALID_PUBLIC_IPS", public_ips)

        self.public_ips = tuple(public_ips)
        self.block_size = block_size
        self.max_blocks_per_user = max_blocks_per_user
        self.mapping_ttl = mapping_ttl
        self.quota_ttl = quota_ttl
        self.time_wait = time_wait
        self._lock = threading.RLock()

        self._blocks: dict[str, list[PortBlock]] = {}
        self._flows: dict[tuple, FlowMapping] = {}
        self._port_active: dict[tuple[str, int], tuple] = {}
        self._last_used: dict[tuple, int] = {}
        self._time_wait: dict[tuple, int] = {}
        self._quota: dict[tuple[str, str, int], int] = {}
        self._stats = {
            "flows_mapped": 0,
            "expired": 0,
            "released": 0,
            "recycled": 0,
        }

    @staticmethod
    def _valid_int(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    @classmethod
    def _validate_port(cls, value: object, field: str) -> int:
        if not cls._valid_int(value) or not (1 <= value <= 65535):
            raise CgnatError(
                "CGNAT_PORT_OUT_OF_RANGE",
                {"field": field, "value": value},
            )
        return value

    @classmethod
    def _flow_key(cls, user: str, private_ip: str, private_port: int,
                  remote_ip: str, remote_port: int, protocol: str) -> tuple:
        return (
            user,
            private_ip,
            private_port,
            remote_ip,
            remote_port,
            protocol,
        )

    def _occupied_ports_by_ip_locked(self) -> dict[str, int]:
        occupied = {public_ip: 0 for public_ip in self.public_ips}
        for blocks in self._blocks.values():
            for block in blocks:
                occupied[block.public_ip] = (
                    occupied.get(block.public_ip, 0)
                    + block.end - block.start + 1
                )
        return occupied

    def _find_free_run_locked(self, public_ip: str, size: int) -> int | None:
        intervals = sorted(
            (block.start, block.end)
            for blocks in self._blocks.values()
            for block in blocks
            if block.public_ip == public_ip
        )
        cursor = PORT_START
        for start, end in intervals:
            if end < cursor:
                continue
            if start > cursor:
                if start - cursor >= size:
                    return cursor
                cursor = start
            if end >= cursor:
                cursor = end + 1
        if PORT_END - cursor + 1 >= size:
            return cursor
        return None

    def _allocate_block_locked(self, user: str, now: int,
                               preferred_ip: str | None = None) -> PortBlock:
        occupied = self._occupied_ports_by_ip_locked()
        order = list(self.public_ips)
        if preferred_ip in order:
            order.remove(preferred_ip)
            order.sort(key=lambda item: occupied.get(item, 0))
            order.insert(0, preferred_ip)
        else:
            order.sort(key=lambda item: occupied.get(item, 0))

        for public_ip in order:
            start = self._find_free_run_locked(public_ip, self.block_size)
            if start is not None:
                block = PortBlock(
                    user=user,
                    public_ip=public_ip,
                    start=start,
                    end=start + self.block_size - 1,
                    created_at=now,
                    reserved_until=0,
                )
                self._blocks.setdefault(user, []).append(block)
                return block

        raise CgnatError(
            "CGNAT_PORT_EXHAUSTED",
            {"block_size": self.block_size, "public_ips": self.public_ips},
        )

    def allocate(self, user: str, *, private_ip: str, now: int = 0) -> PortBlock:
        with self._lock:
            blocks = self._blocks.get(user)
            if blocks:
                self._clear_quota_locked(user, blocks)
                updated = [
                    block
                    if block.reserved_until == 0
                    else PortBlock(
                        user=block.user,
                        public_ip=block.public_ip,
                        start=block.start,
                        end=block.end,
                        created_at=block.created_at,
                        reserved_until=0,
                    )
                    for block in blocks
                ]
                self._blocks[user] = updated
                return updated[0]

            if self.max_blocks_per_user <= 0:
                raise CgnatError(
                    "CGNAT_BLOCK_LIMIT",
                    {"user": user, "limit": self.max_blocks_per_user},
                )
            return self._allocate_block_locked(user, now)

    def extend(self, user: str, *, private_ip: str, now: int = 0) -> PortBlock:
        with self._lock:
            blocks = self._blocks.get(user)
            if not blocks:
                raise CgnatError("CGNAT_NO_BLOCK", {"user": user})
            if len(blocks) >= self.max_blocks_per_user:
                raise CgnatError(
                    "CGNAT_BLOCK_LIMIT",
                    {
                        "user": user,
                        "limit": self.max_blocks_per_user,
                    },
                )
            block = self._allocate_block_locked(
                user,
                now,
                preferred_ip=blocks[-1].public_ip,
            )
            self._clear_quota_locked(user, self._blocks[user])
            if any(
                existing.reserved_until != 0
                for existing in self._blocks[user]
            ):
                self._blocks[user] = [
                    PortBlock(
                        user=existing.user,
                        public_ip=existing.public_ip,
                        start=existing.start,
                        end=existing.end,
                        created_at=existing.created_at,
                        reserved_until=0,
                    )
                    for existing in self._blocks[user]
                ]
                block = self._blocks[user][-1]
            return block

    def blocks_of(self, user: str) -> list[PortBlock]:
        with self._lock:
            return sorted(
                self._blocks.get(user, ()),
                key=lambda block: (block.start, block.public_ip),
            )

    def _mapping_is_live(self, mapping: FlowMapping, now: int) -> bool:
        return mapping.created_at <= now < mapping.expires_at

    def _live_mapping_locked(self, public_ip: str, public_port: int,
                             now: int) -> FlowMapping | None:
        key = self._port_active.get((public_ip, public_port))
        if key is not None:
            mapping = self._flows.get(key)
            if mapping is not None and self._mapping_is_live(mapping, now):
                return mapping
        for mapping in self._flows.values():
            if (
                mapping.public_ip == public_ip
                and mapping.public_port == public_port
                and self._mapping_is_live(mapping, now)
            ):
                return mapping
        return None

    def _in_time_wait_locked(self, flow_key: tuple, public_ip: str,
                             public_port: int, now: int) -> bool:
        wait_key = (flow_key, public_ip, public_port)
        until = self._time_wait.get(wait_key)
        if until is None:
            return False
        if until <= now:
            del self._time_wait[wait_key]
            return False
        return True

    def _remember_time_wait_locked(self, flow_key: tuple, public_ip: str,
                                   public_port: int, now: int) -> None:
        wait_key = (flow_key, public_ip, public_port)
        until = now + max(0, self.time_wait)
        previous = self._time_wait.get(wait_key)
        if previous is None or until > previous:
            self._time_wait[wait_key] = until

    def _remove_mapping_locked(self, key: tuple, now: int) -> FlowMapping | None:
        mapping = self._flows.pop(key, None)
        if mapping is None:
            return None
        port_key = (mapping.public_ip, mapping.public_port)
        if self._port_active.get(port_key) == key:
            del self._port_active[port_key]
        self._last_used.pop(key, None)
        self._remember_time_wait_locked(
            key,
            mapping.public_ip,
            mapping.public_port,
            now,
        )
        return mapping

    def _user_blocks_locked(self, user: str) -> list[PortBlock]:
        return sorted(
            self._blocks.get(user, ()),
            key=lambda block: (block.start, block.public_ip),
        )

    def _clear_quota_locked(self, user: str,
                            blocks: list[PortBlock]) -> None:
        for block in blocks:
            self._quota.pop((user, block.public_ip, block.start), None)

    def _select_public_port_locked(self, user: str, flow_key: tuple,
                                   now: int) -> tuple[str, int]:
        for block in self._user_blocks_locked(user):
            for public_port in range(block.start, block.end + 1):
                if self._live_mapping_locked(
                    block.public_ip, public_port, now
                ) is not None:
                    continue
                if self._in_time_wait_locked(
                    flow_key, block.public_ip, public_port, now
                ):
                    continue
                return block.public_ip, public_port

        live_mappings = [
            (key, mapping)
            for key, mapping in self._flows.items()
            if mapping.user == user and self._mapping_is_live(mapping, now)
        ]
        live_mappings.sort(
            key=lambda item: (
                self._last_used.get(item[0], item[1].created_at),
                item[1].created_at,
                item[1].public_ip,
                item[1].public_port,
            )
        )
        for key, mapping in live_mappings:
            if self._in_time_wait_locked(
                flow_key,
                mapping.public_ip,
                mapping.public_port,
                now,
            ):
                continue
            self._remove_mapping_locked(key, now)
            self._stats["recycled"] += 1
            return mapping.public_ip, mapping.public_port

        raise CgnatError(
            "CGNAT_PORT_EXHAUSTED",
            {"user": user, "time_wait": self.time_wait},
        )

    def map_flow(self, user: str, *, private_ip: str, private_port: int,
                 remote_ip: str, remote_port: int, protocol: str = "tcp",
                 now: int = 0) -> FlowMapping:
        private_port = self._validate_port(private_port, "private_port")
        remote_port = self._validate_port(remote_port, "remote_port")
        key = self._flow_key(
            user,
            private_ip,
            private_port,
            remote_ip,
            remote_port,
            protocol,
        )

        with self._lock:
            existing = self._flows.get(key)
            if existing is not None:
                if self._mapping_is_live(existing, now):
                    self._last_used[key] = now
                    return existing
                self._remove_mapping_locked(key, now)
                self._stats["expired"] += 1

            if not self._blocks.get(user):
                raise CgnatError("CGNAT_NO_BLOCK", {"user": user})

            public_ip, public_port = self._select_public_port_locked(
                user,
                key,
                now,
            )
            self._clear_quota_locked(user, self._blocks[user])
            if any(
                block.reserved_until != 0
                for block in self._blocks[user]
            ):
                self._blocks[user] = [
                    PortBlock(
                        user=block.user,
                        public_ip=block.public_ip,
                        start=block.start,
                        end=block.end,
                        created_at=block.created_at,
                        reserved_until=0,
                    )
                    for block in self._blocks[user]
                ]
            mapping = FlowMapping(
                user=user,
                private_ip=private_ip,
                private_port=private_port,
                remote_ip=remote_ip,
                remote_port=remote_port,
                protocol=protocol,
                public_ip=public_ip,
                public_port=public_port,
                created_at=now,
                expires_at=now + self.mapping_ttl,
            )
            self._flows[key] = mapping
            self._port_active[(public_ip, public_port)] = key
            self._last_used[key] = now
            self._stats["flows_mapped"] += 1
            return mapping

    def release_flow(self, user: str, *, private_ip: str, private_port: int,
                     remote_ip: str, remote_port: int, protocol: str = "tcp",
                     now: int = 0) -> bool:
        private_port = self._validate_port(private_port, "private_port")
        remote_port = self._validate_port(remote_port, "remote_port")
        key = self._flow_key(
            user,
            private_ip,
            private_port,
            remote_ip,
            remote_port,
            protocol,
        )
        with self._lock:
            mapping = self._flows.get(key)
            if mapping is None or not self._mapping_is_live(mapping, now):
                return False
            self._remove_mapping_locked(key, now)
            self._stats["released"] += 1
            return True

    def reverse_lookup(self, public_ip: str, public_port: int, at: int) -> str | None:
        with self._lock:
            matches = [
                mapping
                for mapping in self._flows.values()
                if (
                    mapping.public_ip == public_ip
                    and mapping.public_port == public_port
                    and mapping.created_at <= at < mapping.expires_at
                )
            ]
            if not matches:
                return None
            matches.sort(key=lambda mapping: (mapping.created_at, mapping.user))
            return matches[-1].user

    def expire(self, now: int) -> int:
        with self._lock:
            expired = [
                key
                for key, mapping in self._flows.items()
                if mapping.expires_at <= now
            ]
            for key in expired:
                if self._remove_mapping_locked(key, now) is not None:
                    self._stats["expired"] += 1
            for wait_key, until in list(self._time_wait.items()):
                if until <= now:
                    del self._time_wait[wait_key]
            return len(expired)

    def release_user(self, user: str, *, now: int = 0) -> int:
        with self._lock:
            keys = [
                key
                for key, mapping in self._flows.items()
                if mapping.user == user
            ]
            for key in keys:
                mapping = self._remove_mapping_locked(key, now)
                if mapping is None:
                    continue
                if mapping.expires_at <= now:
                    self._stats["expired"] += 1
                else:
                    self._stats["released"] += 1

            blocks = self._blocks.get(user)
            if blocks:
                reserved_until = now + max(0, self.quota_ttl)
                for block in blocks:
                    self._quota[
                        (user, block.public_ip, block.start)
                    ] = reserved_until
                self._blocks[user] = [
                    block
                    if block.reserved_until == reserved_until
                    else PortBlock(
                        user=block.user,
                        public_ip=block.public_ip,
                        start=block.start,
                        end=block.end,
                        created_at=block.created_at,
                        reserved_until=reserved_until,
                    )
                    for block in blocks
                ]
            return len(keys)

    def purge_quota(self, now: int) -> int:
        with self._lock:
            purged = 0
            purged_ports: set[tuple[str, int]] = set()
            for user in list(self._blocks):
                kept = []
                for block in self._blocks[user]:
                    quota_key = (user, block.public_ip, block.start)
                    deadline = self._quota.get(quota_key)
                    if deadline is None and block.reserved_until:
                        deadline = block.reserved_until
                    if deadline is not None and deadline <= now:
                        purged += 1
                        self._quota.pop(quota_key, None)
                        purged_ports.update(
                            (block.public_ip, port)
                            for port in range(block.start, block.end + 1)
                        )
                    else:
                        kept.append(block)
                if kept:
                    self._blocks[user] = kept
                else:
                    del self._blocks[user]
            if purged_ports:
                for key, mapping in list(self._flows.items()):
                    if (
                        (mapping.public_ip, mapping.public_port)
                        in purged_ports
                    ):
                        self._remove_mapping_locked(key, now)
                        if mapping.expires_at <= now:
                            self._stats["expired"] += 1
                        else:
                            self._stats["released"] += 1
            return purged

    def users(self) -> list[str]:
        with self._lock:
            return sorted(self._blocks)

    def stats(self) -> dict:
        with self._lock:
            return {
                "blocks_allocated": sum(
                    len(blocks) for blocks in self._blocks.values()
                ),
                "flows_mapped": self._stats["flows_mapped"],
                "expired": self._stats["expired"],
                "released": self._stats["released"],
                "recycled": self._stats["recycled"],
            }

    def snapshot(self) -> dict:
        with self._lock:
            blocks = {
                user: [
                    {
                        "user": block.user,
                        "public_ip": block.public_ip,
                        "start": block.start,
                        "end": block.end,
                        "created_at": block.created_at,
                        "reserved_until": block.reserved_until,
                    }
                    for block in self._blocks[user]
                ]
                for user in sorted(self._blocks)
            }
            mappings = [
                {
                    "user": mapping.user,
                    "private_ip": mapping.private_ip,
                    "private_port": mapping.private_port,
                    "remote_ip": mapping.remote_ip,
                    "remote_port": mapping.remote_port,
                    "protocol": mapping.protocol,
                    "public_ip": mapping.public_ip,
                    "public_port": mapping.public_port,
                    "created_at": mapping.created_at,
                    "expires_at": mapping.expires_at,
                }
                for _, mapping in sorted(
                    self._flows.items(),
                    key=lambda item: item[0],
                )
            ]
            time_wait = [
                {
                    "key": list(key),
                    "public_ip": public_ip,
                    "public_port": public_port,
                    "until": until,
                }
                for (key, public_ip, public_port), until in sorted(
                    self._time_wait.items()
                )
            ]
            active_ports = [
                {
                    "public_ip": public_ip,
                    "public_port": public_port,
                    "key": list(key),
                }
                for (public_ip, public_port), key in sorted(
                    self._port_active.items()
                )
            ]
            last_used = [
                {"key": list(key), "at": at}
                for key, at in sorted(self._last_used.items())
            ]
            quota = [
                {
                    "user": user,
                    "public_ip": public_ip,
                    "start": start,
                    "until": until,
                }
                for (user, public_ip, start), until in sorted(
                    self._quota.items()
                )
            ]
            stats = dict(self._stats)
            stats["blocks_allocated"] = sum(
                len(user_blocks) for user_blocks in self._blocks.values()
            )
            return {
                "version": 1,
                "config": {
                    "public_ips": list(self.public_ips),
                    "block_size": self.block_size,
                    "max_blocks_per_user": self.max_blocks_per_user,
                    "mapping_ttl": self.mapping_ttl,
                    "quota_ttl": self.quota_ttl,
                    "time_wait": self.time_wait,
                },
                "blocks": blocks,
                "mappings": mappings,
                "stats": stats,
                "time_wait": time_wait,
                "active_ports": active_ports,
                "last_used": last_used,
                "quota": quota,
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                config, public_ips, block_size, max_blocks, mapping_ttl, \
                    quota_ttl, time_wait = self._validated_config(state)
                blocks = self._validated_blocks(
                    state,
                    public_ips,
                    block_size,
                    max_blocks,
                )
                flows = self._validated_mappings(
                    state,
                    blocks,
                    mapping_ttl,
                )
                stats = self._validated_stats(state)
                time_wait_state = self._validated_time_wait(state)
                quota = self._validated_quota(state, blocks)
                last_used = self._validated_last_used(state, flows)
                active_ports = self._validated_active_ports(
                    state,
                    flows,
                    blocks,
                )
            except CgnatError:
                raise
            except Exception as exc:
                raise CgnatError(
                    "CGNAT_SNAPSHOT_INVALID",
                    str(exc),
                ) from exc

            self.public_ips = public_ips
            self.block_size = block_size
            self.max_blocks_per_user = max_blocks
            self.mapping_ttl = mapping_ttl
            self.quota_ttl = quota_ttl
            self.time_wait = time_wait
            self._blocks = blocks
            self._flows = flows
            self._stats = stats
            self._time_wait = time_wait_state
            self._quota = quota
            self._last_used = last_used
            self._port_active = active_ports

    @staticmethod
    def _invalid_snapshot(detail: object = None) -> CgnatError:
        return CgnatError("CGNAT_SNAPSHOT_INVALID", detail)

    @classmethod
    def _snapshot_int(cls, value: object, field: str,
                      minimum: int | None = None,
                      maximum: int | None = None) -> int:
        if not cls._valid_int(value):
            raise cls._invalid_snapshot({"field": field, "value": value})
        if minimum is not None and value < minimum:
            raise cls._invalid_snapshot({"field": field, "value": value})
        if maximum is not None and value > maximum:
            raise cls._invalid_snapshot({"field": field, "value": value})
        return value

    @classmethod
    def _snapshot_key(cls, value: object) -> tuple:
        if not isinstance(value, (list, tuple)) or len(value) != 6:
            raise cls._invalid_snapshot({"field": "flow key", "value": value})
        user, private_ip, private_port, remote_ip, remote_port, protocol = value
        if not isinstance(user, str):
            raise cls._invalid_snapshot({"field": "flow user", "value": user})
        if not isinstance(private_ip, str):
            raise cls._invalid_snapshot(
                {"field": "private_ip", "value": private_ip}
            )
        if not isinstance(remote_ip, str):
            raise cls._invalid_snapshot(
                {"field": "remote_ip", "value": remote_ip}
            )
        if not cls._valid_int(private_port) or not (
            1 <= private_port <= 65535
        ):
            raise cls._invalid_snapshot(
                {"field": "private_port", "value": private_port}
            )
        if not cls._valid_int(remote_port) or not (
            1 <= remote_port <= 65535
        ):
            raise cls._invalid_snapshot(
                {"field": "remote_port", "value": remote_port}
            )
        if not isinstance(protocol, str):
            raise cls._invalid_snapshot(
                {"field": "protocol", "value": protocol}
            )
        return (
            user,
            private_ip,
            private_port,
            remote_ip,
            remote_port,
            protocol,
        )

    def _validated_config(self, state: dict) -> tuple:
        if not isinstance(state, dict):
            raise self._invalid_snapshot("state must be a mapping")
        raw = state.get("config")
        if raw is None:
            return (
                {
                    "public_ips": list(self.public_ips),
                    "block_size": self.block_size,
                    "max_blocks_per_user": self.max_blocks_per_user,
                    "mapping_ttl": self.mapping_ttl,
                    "quota_ttl": self.quota_ttl,
                    "time_wait": self.time_wait,
                },
                self.public_ips,
                self.block_size,
                self.max_blocks_per_user,
                self.mapping_ttl,
                self.quota_ttl,
                self.time_wait,
            )
        if not isinstance(raw, dict):
            raise self._invalid_snapshot("config must be a mapping")

        public_ips = raw.get("public_ips")
        if (
            not isinstance(public_ips, (list, tuple))
            or not public_ips
            or any(not isinstance(item, str) for item in public_ips)
        ):
            raise self._invalid_snapshot("invalid public_ips")
        block_size = self._snapshot_int(
            raw.get("block_size"), "block_size", minimum=1
        )
        max_blocks = self._snapshot_int(
            raw.get("max_blocks_per_user"),
            "max_blocks_per_user",
            minimum=0,
        )
        mapping_ttl = self._snapshot_int(
            raw.get("mapping_ttl"), "mapping_ttl", minimum=0
        )
        quota_ttl = self._snapshot_int(
            raw.get("quota_ttl"), "quota_ttl", minimum=0
        )
        time_wait = self._snapshot_int(
            raw.get("time_wait"), "time_wait", minimum=0
        )
        public_ips = tuple(public_ips)
        config = {
            "public_ips": list(public_ips),
            "block_size": block_size,
            "max_blocks_per_user": max_blocks,
            "mapping_ttl": mapping_ttl,
            "quota_ttl": quota_ttl,
            "time_wait": time_wait,
        }
        return (
            config,
            public_ips,
            block_size,
            max_blocks,
            mapping_ttl,
            quota_ttl,
            time_wait,
        )

    def _validated_blocks(self, state: dict, public_ips: tuple,
                          block_size: int,
                          max_blocks: int) -> dict[str, list[PortBlock]]:
        raw = state.get("blocks")
        if not isinstance(raw, dict):
            raise self._invalid_snapshot("blocks must be a mapping")

        blocks: dict[str, list[PortBlock]] = {}
        intervals: dict[str, list[tuple[int, int]]] = {}
        for user, entries in raw.items():
            if not isinstance(user, str) or not isinstance(entries, list):
                raise self._invalid_snapshot({"user": user})
            if not entries:
                raise self._invalid_snapshot({"user": user, "blocks": 0})
            if len(entries) > max_blocks:
                raise self._invalid_snapshot(
                    {"user": user, "blocks": len(entries)}
                )
            user_blocks = []
            for entry in entries:
                if isinstance(entry, PortBlock):
                    block_user = entry.user
                    public_ip = entry.public_ip
                    start = entry.start
                    end = entry.end
                    created_at = entry.created_at
                    reserved_until = entry.reserved_until
                elif isinstance(entry, dict):
                    block_user = entry.get("user")
                    public_ip = entry.get("public_ip")
                    start = entry.get("start")
                    end = entry.get("end")
                    created_at = entry.get("created_at")
                    reserved_until = entry.get("reserved_until")
                else:
                    raise self._invalid_snapshot(
                        {"user": user, "block": entry}
                    )

                if block_user != user or not isinstance(public_ip, str):
                    raise self._invalid_snapshot(
                        {"user": user, "block_user": block_user}
                    )
                if public_ip not in public_ips:
                    raise self._invalid_snapshot(
                        {"public_ip": public_ip}
                    )
                start = self._snapshot_int(
                    start, "start", minimum=PORT_START, maximum=PORT_END
                )
                end = self._snapshot_int(
                    end, "end", minimum=PORT_START, maximum=PORT_END
                )
                if end - start + 1 != block_size:
                    raise self._invalid_snapshot(
                        {"start": start, "end": end}
                    )
                created_at = self._snapshot_int(created_at, "created_at")
                reserved_until = self._snapshot_int(
                    reserved_until, "reserved_until"
                )
                block = PortBlock(
                    user=user,
                    public_ip=public_ip,
                    start=start,
                    end=end,
                    created_at=created_at,
                    reserved_until=reserved_until,
                )
                user_blocks.append(block)
                intervals.setdefault(public_ip, []).append((start, end))

            blocks[user] = user_blocks

        for public_ip, spans in intervals.items():
            spans.sort()
            previous_end = PORT_START - 1
            for start, end in spans:
                if start <= previous_end:
                    raise self._invalid_snapshot(
                        {"public_ip": public_ip, "start": start}
                    )
                previous_end = end
        return blocks

    def _validated_mappings(self, state: dict,
                            blocks: dict[str, list[PortBlock]],
                            mapping_ttl: int) -> dict[tuple, FlowMapping]:
        raw = state.get("mappings")
        if not isinstance(raw, list):
            raise self._invalid_snapshot("mappings must be a list")

        flows: dict[tuple, FlowMapping] = {}
        port_windows: dict[tuple[str, int], list[tuple[int, int]]] = {}
        user_ports = {
            user: {
                (block.public_ip, port)
                for block in user_blocks
                for port in range(block.start, block.end + 1)
            }
            for user, user_blocks in blocks.items()
        }
        for entry in raw:
            if isinstance(entry, FlowMapping):
                values = {
                    "user": entry.user,
                    "private_ip": entry.private_ip,
                    "private_port": entry.private_port,
                    "remote_ip": entry.remote_ip,
                    "remote_port": entry.remote_port,
                    "protocol": entry.protocol,
                    "public_ip": entry.public_ip,
                    "public_port": entry.public_port,
                    "created_at": entry.created_at,
                    "expires_at": entry.expires_at,
                }
            elif isinstance(entry, dict):
                values = entry
            else:
                raise self._invalid_snapshot({"mapping": entry})

            user = values.get("user")
            private_ip = values.get("private_ip")
            remote_ip = values.get("remote_ip")
            protocol = values.get("protocol")
            public_ip = values.get("public_ip")
            if not isinstance(user, str) or user not in blocks:
                raise self._invalid_snapshot({"user": user})
            if not isinstance(private_ip, str):
                raise self._invalid_snapshot({"private_ip": private_ip})
            if not isinstance(remote_ip, str):
                raise self._invalid_snapshot({"remote_ip": remote_ip})
            if not isinstance(protocol, str):
                raise self._invalid_snapshot({"protocol": protocol})
            if not isinstance(public_ip, str):
                raise self._invalid_snapshot({"public_ip": public_ip})
            private_port = self._snapshot_int(
                values.get("private_port"),
                "private_port",
                minimum=1,
                maximum=65535,
            )
            remote_port = self._snapshot_int(
                values.get("remote_port"),
                "remote_port",
                minimum=1,
                maximum=65535,
            )
            public_port = self._snapshot_int(
                values.get("public_port"),
                "public_port",
                minimum=1,
                maximum=65535,
            )
            created_at = self._snapshot_int(
                values.get("created_at"), "created_at"
            )
            expires_at = self._snapshot_int(
                values.get("expires_at"), "expires_at"
            )
            if expires_at - created_at != mapping_ttl:
                raise self._invalid_snapshot(
                    {
                        "created_at": created_at,
                        "expires_at": expires_at,
                    }
                )
            if (public_ip, public_port) not in user_ports.get(user, set()):
                raise self._invalid_snapshot(
                    {
                        "user": user,
                        "public_ip": public_ip,
                        "public_port": public_port,
                    }
                )
            key = self._flow_key(
                user,
                private_ip,
                private_port,
                remote_ip,
                remote_port,
                protocol,
            )
            if key in flows:
                raise self._invalid_snapshot({"duplicate": key})
            mapping = FlowMapping(
                user=user,
                private_ip=private_ip,
                private_port=private_port,
                remote_ip=remote_ip,
                remote_port=remote_port,
                protocol=protocol,
                public_ip=public_ip,
                public_port=public_port,
                created_at=created_at,
                expires_at=expires_at,
            )
            flows[key] = mapping
            port_windows.setdefault((public_ip, public_port), []).append(
                (created_at, expires_at)
            )

        for public_key, windows in port_windows.items():
            windows.sort()
            previous_end = None
            for start, end in windows:
                if previous_end is not None and start < previous_end:
                    raise self._invalid_snapshot(
                        {"public_port": public_key, "created_at": start}
                    )
                previous_end = end
        return flows

    def _validated_stats(self, state: dict) -> dict[str, int]:
        raw = state.get("stats", {})
        if not isinstance(raw, dict):
            raise self._invalid_snapshot("stats must be a mapping")
        stats = {}
        for field in ("flows_mapped", "expired", "released", "recycled"):
            stats[field] = self._snapshot_int(
                raw.get(field, 0), field, minimum=0
            )
        return stats

    def _validated_time_wait(self, state: dict) -> dict[tuple, int]:
        raw = state.get("time_wait", [])
        if not isinstance(raw, list):
            raise self._invalid_snapshot("time_wait must be a list")
        result = {}
        for entry in raw:
            if not isinstance(entry, dict):
                raise self._invalid_snapshot({"time_wait": entry})
            key = self._snapshot_key(entry.get("key"))
            public_ip = entry.get("public_ip")
            if not isinstance(public_ip, str):
                raise self._invalid_snapshot({"public_ip": public_ip})
            public_port = self._snapshot_int(
                entry.get("public_port"),
                "public_port",
                minimum=1,
                maximum=65535,
            )
            until = self._snapshot_int(entry.get("until"), "until")
            wait_key = (key, public_ip, public_port)
            if wait_key in result:
                raise self._invalid_snapshot({"duplicate": wait_key})
            result[wait_key] = until
        return result

    def _validated_quota(
        self,
        state: dict,
        blocks: dict[str, list[PortBlock]],
    ) -> dict[tuple[str, str, int], int]:
        block_keys = {
            (user, block.public_ip, block.start)
            for user, user_blocks in blocks.items()
            for block in user_blocks
        }
        raw = state.get("quota")
        if raw is None:
            return {
                (user, block.public_ip, block.start): block.reserved_until
                for user, user_blocks in blocks.items()
                for block in user_blocks
                if block.reserved_until != 0
            }
        if not isinstance(raw, list):
            raise self._invalid_snapshot("quota must be a list")
        result = {}
        for entry in raw:
            if not isinstance(entry, dict):
                raise self._invalid_snapshot({"quota": entry})
            user = entry.get("user")
            public_ip = entry.get("public_ip")
            start = entry.get("start")
            if not isinstance(user, str) or not isinstance(public_ip, str):
                raise self._invalid_snapshot({"quota": entry})
            start = self._snapshot_int(
                start, "start", minimum=PORT_START, maximum=PORT_END
            )
            key = (user, public_ip, start)
            if key not in block_keys:
                raise self._invalid_snapshot({"quota block": key})
            until = self._snapshot_int(entry.get("until"), "until")
            if key in result:
                raise self._invalid_snapshot({"duplicate quota": key})
            result[key] = until
        return result

    def _validated_last_used(self, state: dict,
                             flows: dict[tuple, FlowMapping]) -> dict[tuple, int]:
        raw = state.get("last_used")
        if raw is None:
            return {
                key: mapping.created_at
                for key, mapping in flows.items()
            }
        if not isinstance(raw, list):
            raise self._invalid_snapshot("last_used must be a list")
        result = {}
        for entry in raw:
            if not isinstance(entry, dict):
                raise self._invalid_snapshot({"last_used": entry})
            key = self._snapshot_key(entry.get("key"))
            if key not in flows:
                raise self._invalid_snapshot({"last_used key": key})
            if key in result:
                raise self._invalid_snapshot({"duplicate last_used": key})
            result[key] = self._snapshot_int(
                entry.get("at"), "last_used.at"
            )
        for key, mapping in flows.items():
            result.setdefault(key, mapping.created_at)
        return result

    def _validated_active_ports(
        self,
        state: dict,
        flows: dict[tuple, FlowMapping],
        blocks: dict[str, list[PortBlock]],
    ) -> dict[tuple[str, int], tuple]:
        raw = state.get("active_ports")
        if raw is None:
            result = {}
            for key, mapping in sorted(
                flows.items(),
                key=lambda item: (item[1].created_at, item[0]),
            ):
                result[(mapping.public_ip, mapping.public_port)] = key
            return result
        if not isinstance(raw, list):
            raise self._invalid_snapshot("active_ports must be a list")
        result = {}
        for entry in raw:
            if not isinstance(entry, dict):
                raise self._invalid_snapshot({"active_ports": entry})
            key = self._snapshot_key(entry.get("key"))
            mapping = flows.get(key)
            if mapping is None:
                raise self._invalid_snapshot({"active_ports key": key})
            public_ip = entry.get("public_ip")
            public_port = self._snapshot_int(
                entry.get("public_port"),
                "public_port",
                minimum=1,
                maximum=65535,
            )
            if (
                public_ip != mapping.public_ip
                or public_port != mapping.public_port
            ):
                raise self._invalid_snapshot(
                    {"active_ports": entry}
                )
            port_key = (public_ip, public_port)
            if port_key in result:
                raise self._invalid_snapshot(
                    {"duplicate active_port": port_key}
                )
            result[port_key] = key
        return result
