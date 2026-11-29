"""iSCSI login guard: CSG/NSG stages, CHAP challenge-response, mutual CHAP, initiator ACLs."""

from __future__ import annotations

import copy
import hashlib
import hmac
import secrets
import threading
import time


class IscsiLoginError(ValueError):
    """Raised when an iSCSI login step is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


_SECURITY_NEGOTIATION = "SecurityNegotiation"
_LOGIN_OPERATIONAL_NEGOTIATION = "LoginOperationalNegotiation"
_FULL_FEATURE_PHASE = "FullFeaturePhase"
_CLOSED = "closed"

_NEGOTIATING = "negotiating"
_AUTHENTICATED = "authenticated"
_FULL = "full"

_STAGE_ORDER = {
    _SECURITY_NEGOTIATION: 0,
    _LOGIN_OPERATIONAL_NEGOTIATION: 1,
    _FULL_FEATURE_PHASE: 2,
    _CLOSED: 3,
}

_STATE_ORDER = {
    _NEGOTIATING: 0,
    _AUTHENTICATED: 1,
    _FULL: 2,
    _CLOSED: 3,
}

_ALLOWED_PAIRS = {
    (_SECURITY_NEGOTIATION, _NEGOTIATING),
    # Successful CHAP verification moves the session state to authenticated,
    # while iSCSI still remains in the security negotiation stage until the
    # caller advances the login state machine.
    (_SECURITY_NEGOTIATION, _AUTHENTICATED),
    (_LOGIN_OPERATIONAL_NEGOTIATION, _AUTHENTICATED),
    (_FULL_FEATURE_PHASE, _FULL),
    (_CLOSED, _CLOSED),
}

_STATS_KEYS = ("logins", "authenticated", "failed_challenges", "closed")


def _normalize_name(name: object) -> str:
    """Normalize an IQN for ACL lookups, ban tracking, and session accounting."""
    if name is None:
        return ""
    if isinstance(name, bytes):
        name = name.decode("utf-8", "replace")
    return "".join(str(name).split()).lower()


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _secret_bytes(secret: object) -> bytes:
    if isinstance(secret, bytes):
        return secret
    return str(secret).encode("utf-8")


def _chap_digest(secret: object, challenge: object) -> str:
    digest = hashlib.md5()
    digest.update(b"\x01")
    digest.update(_secret_bytes(secret))
    digest.update(_text(challenge).encode("utf-8"))
    return digest.hexdigest()


def _normalize_digest(value: object) -> str:
    if value is None:
        return "none"
    return _text(value).strip().lower()


def _canonical_digest(value: object) -> object:
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_normalize_digest(item) for item in value]
    return _normalize_digest(value)


def _digest_matches(offered: object, selected: object) -> bool:
    chosen = _normalize_digest(selected)
    if isinstance(offered, (list, tuple, set, frozenset)):
        return chosen in {_normalize_digest(item) for item in offered}
    return chosen == _normalize_digest(offered)


def _offers_chap(offered_auth: object) -> bool:
    if offered_auth is None:
        return False
    if isinstance(offered_auth, bytes):
        offered_auth = offered_auth.decode("utf-8", "replace")
    if isinstance(offered_auth, str):
        tokens = offered_auth.replace(",", " ").replace(";", " ").split()
    else:
        try:
            tokens = list(offered_auth)
        except TypeError:
            tokens = [offered_auth]
    return any("CHAP" in _text(token).strip().upper() for token in tokens)


def _offers_mutual(offered_auth: object) -> bool:
    if offered_auth is None:
        return False
    if isinstance(offered_auth, bytes):
        offered_auth = offered_auth.decode("utf-8", "replace")
    if isinstance(offered_auth, str):
        tokens = offered_auth.replace(",", " ").replace(";", " ").split()
    else:
        try:
            tokens = list(offered_auth)
        except TypeError:
            tokens = [offered_auth]
    return any("MUTUAL" in _text(token).strip().upper() for token in tokens)


class IscsiChapGuard:
    """Keep per-connection login state for one iSCSI target portal."""

    def __init__(self, *, target_name: str | None = None,
                 target_secret: str, initiator_acls: dict,
                 max_failures: int = 3, ban_seconds: int = 300,
                 max_sessions: int = 4) -> None:
        self.target_name = target_name
        self.target_secret = target_secret
        self.initiator_acls = {
            _normalize_name(name): secret
            for name, secret in dict(initiator_acls).items()
        }
        self.max_failures = int(max_failures)
        self.ban_seconds = ban_seconds
        self.max_sessions = int(max_sessions)

        self._lock = threading.RLock()
        self._sessions: dict[object, dict] = {}
        self._failures: dict[str, int] = {}
        self._bans: dict[str, float] = {}
        self._stats = {key: 0 for key in _STATS_KEYS}
        self._clock: float | None = None

    # ------------------------------------------------------------------
    # Internal helpers.  Every caller of these helpers holds _lock.
    # ------------------------------------------------------------------
    def _now_locked(self, now: object = None) -> float:
        if now is not None:
            if self._clock is None or now > self._clock:
                self._clock = now
            return now
        if self._clock is not None:
            return self._clock
        return time.time()

    def _session_locked(self, cid: object) -> dict:
        try:
            session = self._sessions.get(cid)
        except TypeError:
            session = None
        if session is None:
            raise IscsiLoginError("ISCSI_UNKNOWN", cid)
        return session

    def _live_session_locked(self, cid: object) -> dict:
        session = self._session_locked(cid)
        if session["state"] == _CLOSED:
            raise IscsiLoginError("ISCSI_UNKNOWN", cid)
        return session

    def _refresh_ban_locked(self, initiator: str, now: float) -> None:
        expires_at = self._bans.get(initiator)
        if expires_at is not None and now >= expires_at:
            self._bans.pop(initiator, None)
            self._failures.pop(initiator, None)

    def _check_ban_locked(self, initiator: str, now: float) -> None:
        self._refresh_ban_locked(initiator, now)
        if initiator in self._bans:
            raise IscsiLoginError("ISCSI_BANNED", initiator)

    def _check_acl_locked(self, initiator: str) -> None:
        if initiator not in self.initiator_acls:
            raise IscsiLoginError("ISCSI_ACL", initiator)

    def _active_for_locked(self, initiator: str,
                           excluding: object = None) -> int:
        count = 0
        for cid, session in self._sessions.items():
            if excluding is not None and cid == excluding:
                continue
            if session["state"] != _CLOSED and session["initiator"] == initiator:
                count += 1
        return count

    @staticmethod
    def _record_failure_locked(session: dict, failures: dict,
                               bans: dict, stats: dict, max_failures: int,
                               ban_seconds: object, now: float) -> None:
        initiator = session["initiator"]
        count = failures.get(initiator, 0) + 1
        failures[initiator] = count
        stats["failed_challenges"] += 1
        if count >= max_failures:
            bans[initiator] = now + ban_seconds

    # ------------------------------------------------------------------
    # Login negotiation
    # ------------------------------------------------------------------
    def begin_login(self, cid: object = None, initiator_name: object = None,
                    now: object = None, *, offered_auth: object = ("CHAP", "None"),
                    header_digest: object = "CRC32C",
                    data_digest: object = "None") -> dict:
        initiator = _normalize_name(initiator_name)

        with self._lock:
            current = self._now_locked(now)
            # A banned initiator may not even start negotiation: this prevents
            # unauthenticated capability probing and password guessing.
            self._check_ban_locked(initiator, current)

            if initiator not in self.initiator_acls:
                raise IscsiLoginError("ISCSI_ACL", initiator)

            if not _offers_chap(offered_auth):
                raise IscsiLoginError("ISCSI_AUTH", offered_auth)

            existing = None
            try:
                existing = self._sessions.get(cid)
            except TypeError:
                raise IscsiLoginError("ISCSI_UNKNOWN", cid)

            if (existing is not None and existing["state"] != _CLOSED
                    and existing["initiator"] != initiator):
                # Do not let another host take over a live connection id.
                raise IscsiLoginError("ISCSI_STAGE_INVALID", cid)

            if self._active_for_locked(initiator, excluding=cid) >= self.max_sessions:
                raise IscsiLoginError("ISCSI_SESSION_LIMIT", initiator)

            self._sessions[cid] = {
                "cid": cid,
                "initiator": initiator,
                "stage": _SECURITY_NEGOTIATION,
                "state": _NEGOTIATING,
                "authenticated": False,
                "challenge": None,
                "last_challenge": None,
                "mutual_challenge": None,
                "mutual_verified": False,
                "mutual_required": _offers_mutual(offered_auth),
                "header_digest": _canonical_digest(header_digest),
                "data_digest": _canonical_digest(data_digest),
                "header_digest_enabled": False,
                "data_digest_enabled": False,
                "digest_enabled": False,
                "digest_negotiated": False,
            }
            self._stats["logins"] += 1

        return {
            "cid": cid,
            "stage": _SECURITY_NEGOTIATION,
            "auth_method": "CHAP",
        }

    def negotiate(self, cid: object = None, header_digest: object = None,
                  data_digest: object = None) -> dict:
        with self._lock:
            session = self._live_session_locked(cid)
            initiator = session["initiator"]
            self._check_acl_locked(initiator)
            self._check_ban_locked(initiator, self._now_locked())

            if session["stage"] not in (
                    _SECURITY_NEGOTIATION, _LOGIN_OPERATIONAL_NEGOTIATION):
                raise IscsiLoginError("ISCSI_STAGE_INVALID", session["stage"])

            if (not _digest_matches(session["header_digest"], header_digest)
                    or not _digest_matches(session["data_digest"], data_digest)):
                raise IscsiLoginError(
                    "ISCSI_DIGEST",
                    {
                        "offered_header": session["header_digest"],
                        "offered_data": session["data_digest"],
                        "selected_header": header_digest,
                        "selected_data": data_digest,
                    },
                )

            selected_header = _normalize_digest(header_digest)
            selected_data = _normalize_digest(data_digest)
            header_enabled = selected_header != "none"
            data_enabled = selected_data != "none"

            session["header_digest"] = selected_header
            session["data_digest"] = selected_data
            session["header_digest_enabled"] = header_enabled
            session["data_digest_enabled"] = data_enabled
            session["digest_enabled"] = header_enabled and data_enabled
            session["digest_negotiated"] = True

            return {
                "header_digest": selected_header,
                "data_digest": selected_data,
                "header_digest_enabled": header_enabled,
                "data_digest_enabled": data_enabled,
                "digest_enabled": header_enabled and data_enabled,
            }

    # ------------------------------------------------------------------
    # CHAP and mutual CHAP
    # ------------------------------------------------------------------
    def chap_challenge(self, cid: object = None, now: object = None) -> str:
        with self._lock:
            current = self._now_locked(now)
            session = self._live_session_locked(cid)
            self._check_acl_locked(session["initiator"])
            self._check_ban_locked(session["initiator"], current)

            if session["stage"] != _SECURITY_NEGOTIATION:
                raise IscsiLoginError("ISCSI_STAGE_INVALID", session["stage"])
            if session["authenticated"]:
                raise IscsiLoginError("ISCSI_STAGE_INVALID", session["state"])

            # A fresh, cryptographically random challenge invalidates any
            # challenge that was issued previously for this session.
            challenge = secrets.token_hex(16)
            session["challenge"] = challenge
            session["last_challenge"] = challenge
            session["mutual_challenge"] = None
            session["mutual_verified"] = False
            return challenge

    def chap_verify(self, cid: object = None, response: object = None,
                    now: object = None) -> bool:
        with self._lock:
            current = self._now_locked(now)
            session = self._live_session_locked(cid)
            initiator = session["initiator"]
            self._check_acl_locked(initiator)
            self._check_ban_locked(initiator, current)

            # Once authenticated, or after leaving security negotiation, a
            # response can no longer succeed.  Replayed values take this path.
            if session["stage"] != _SECURITY_NEGOTIATION:
                return False
            if session["authenticated"]:
                return False

            challenge = session["challenge"]
            if not challenge:
                return False

            secret = self.initiator_acls.get(initiator)
            expected = _chap_digest(secret, challenge)
            provided = _text(response).strip().lower()
            matched = hmac.compare_digest(expected, provided)

            if matched:
                # A successful response cannot be replayed on this session.
                session["challenge"] = None
                session["authenticated"] = True
                session["state"] = _AUTHENTICATED
                session["last_challenge"] = challenge
                self._failures.pop(initiator, None)
                self._bans.pop(initiator, None)
                self._stats["authenticated"] += 1
                return True

            self._record_failure_locked(
                session, self._failures, self._bans, self._stats,
                self.max_failures, self.ban_seconds, current,
            )
            return False

    def mutual_response(self, cid: object = None,
                        challenge: object = None) -> str:
        with self._lock:
            session = self._live_session_locked(cid)
            self._check_ban_locked(
                session["initiator"], self._now_locked())

            if challenge is None:
                challenge = session["mutual_challenge"]
            if challenge is None:
                challenge = session["challenge"] or session["last_challenge"]
            if challenge is None:
                challenge = secrets.token_hex(16)

            challenge = _text(challenge)
            session["mutual_challenge"] = challenge
            response = _chap_digest(self.target_secret, challenge)
            session["mutual_verified"] = True
            return response

    # ------------------------------------------------------------------
    # Login stage machine
    # ------------------------------------------------------------------
    def advance(self, cid: object = None) -> str:
        with self._lock:
            session = self._live_session_locked(cid)
            self._check_acl_locked(session["initiator"])
            self._check_ban_locked(
                session["initiator"], self._now_locked())

            if not session["authenticated"]:
                raise IscsiLoginError("ISCSI_STAGE_INVALID", session["stage"])
            if session["mutual_required"] and not session["mutual_verified"]:
                raise IscsiLoginError("ISCSI_AUTH", "mutual CHAP incomplete")

            stage = session["stage"]
            if stage == _SECURITY_NEGOTIATION:
                session["stage"] = _LOGIN_OPERATIONAL_NEGOTIATION
                session["state"] = _AUTHENTICATED
                return _LOGIN_OPERATIONAL_NEGOTIATION
            if stage == _LOGIN_OPERATIONAL_NEGOTIATION:
                session["stage"] = _FULL_FEATURE_PHASE
                session["state"] = _FULL
                return _FULL_FEATURE_PHASE

            # FullFeaturePhase (or any unknown residual stage) cannot advance.
            raise IscsiLoginError("ISCSI_STAGE_INVALID", stage)

    def stage(self, cid: object = None) -> str:
        with self._lock:
            return self._session_locked(cid)["stage"]

    def session_state(self, cid: object = None) -> str:
        with self._lock:
            return self._session_locked(cid)["state"]

    def close_session(self, cid: object = None, now: object = None) -> bool:
        with self._lock:
            session = self._session_locked(cid)
            if session["state"] == _CLOSED:
                return False

            session["stage"] = _CLOSED
            session["state"] = _CLOSED
            session["authenticated"] = False
            session["challenge"] = None
            session["last_challenge"] = None
            session["mutual_challenge"] = None
            self._stats["closed"] += 1
            return True

    # ------------------------------------------------------------------
    # Session/audit views
    # ------------------------------------------------------------------
    def active_sessions(self, initiator_name: object = None) -> int:
        initiator = (None if initiator_name is None
                     else _normalize_name(initiator_name))
        with self._lock:
            return sum(
                1 for session in self._sessions.values()
                if session["state"] != _CLOSED
                and (initiator is None or session["initiator"] == initiator)
            )

    def failures(self, initiator_name: object) -> int:
        initiator = _normalize_name(initiator_name)
        with self._lock:
            return self._failures.get(initiator, 0)

    def is_banned(self, *, initiator_name: object,
                  now: object = None) -> bool:
        initiator = _normalize_name(initiator_name)
        with self._lock:
            self._refresh_ban_locked(initiator, self._now_locked(now))
            return initiator in self._bans

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    # ------------------------------------------------------------------
    # Snapshot / restore
    # ------------------------------------------------------------------
    def snapshot(self) -> dict:
        with self._lock:
            return copy.deepcopy({
                "version": 1,
                "sessions": self._sessions,
                "failures": self._failures,
                "bans": self._bans,
                "stats": self._stats,
            })

    @staticmethod
    def _snapshot_error(detail: object = None) -> IscsiLoginError:
        return IscsiLoginError("ISCSI_SNAPSHOT_INVALID", detail)

    def _validated_snapshot(self, state: object) -> dict:
        try:
            candidate = copy.deepcopy(state)
        except Exception as exc:  # pragma: no cover - defensive
            raise self._snapshot_error(exc)

        if not isinstance(candidate, dict):
            raise self._snapshot_error("snapshot must be an object")
        if candidate.get("version") != 1:
            raise self._snapshot_error("unsupported version")

        for key in ("sessions", "failures", "bans", "stats"):
            if key not in candidate:
                raise self._snapshot_error(f"missing {key}")

        sessions = candidate["sessions"]
        failures = candidate["failures"]
        bans = candidate["bans"]
        stats = candidate["stats"]
        if not isinstance(sessions, dict):
            raise self._snapshot_error("sessions must be an object")
        if not isinstance(failures, dict):
            raise self._snapshot_error("failures must be an object")
        if not isinstance(bans, dict):
            raise self._snapshot_error("bans must be an object")
        if not isinstance(stats, dict):
            raise self._snapshot_error("stats must be an object")
        if not set(_STATS_KEYS).issubset(stats):
            raise self._snapshot_error("stats incomplete")

        clean_failures: dict[str, int] = {}
        for name, count in failures.items():
            if (not isinstance(count, int) or isinstance(count, bool)
                    or count < 0):
                raise self._snapshot_error("invalid failure count")
            clean_failures[_normalize_name(name)] = count

        clean_bans: dict[str, float] = {}
        for name, expires_at in bans.items():
            if (isinstance(expires_at, bool)
                    or not isinstance(expires_at, (int, float))):
                raise self._snapshot_error("invalid ban expiry")
            clean_bans[_normalize_name(name)] = expires_at

        clean_stats: dict[str, int] = {}
        for key in _STATS_KEYS:
            value = stats[key]
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise self._snapshot_error(f"invalid stat {key}")
            clean_stats[key] = value

        clean_sessions: dict[object, dict] = {}
        for cid, raw in sessions.items():
            if not isinstance(raw, dict):
                raise self._snapshot_error("session must be an object")
            session = copy.deepcopy(raw)

            initiator = session.get(
                "initiator",
                session.get("initiator_name", session.get("name")),
            )
            if initiator is None:
                raise self._snapshot_error("session missing initiator")
            session["initiator"] = _normalize_name(initiator)
            session["cid"] = session.get("cid", cid)

            stage = session.get("stage")
            session_state = session.get("state")
            if stage is None and session_state is not None:
                stage = (
                    _SECURITY_NEGOTIATION
                    if session_state == _AUTHENTICATED
                    else next(
                        (known_stage for known_stage, known_state
                         in _ALLOWED_PAIRS if known_state == session_state),
                        None,
                    )
                )
            if session_state is None and stage is not None:
                if stage == _SECURITY_NEGOTIATION:
                    session_state = (
                        _AUTHENTICATED if session.get("authenticated")
                        else _NEGOTIATING
                    )
                elif stage == _LOGIN_OPERATIONAL_NEGOTIATION:
                    session_state = _AUTHENTICATED
                elif stage == _FULL_FEATURE_PHASE:
                    session_state = _FULL
                elif stage == _CLOSED:
                    session_state = _CLOSED
            if (stage, session_state) not in _ALLOWED_PAIRS:
                raise self._snapshot_error("invalid session stage/state")
            session["stage"] = stage
            session["state"] = session_state

            session["authenticated"] = session_state in (
                _AUTHENTICATED, _FULL)
            session.setdefault("challenge", None)
            session.setdefault("last_challenge", None)
            session.setdefault("mutual_challenge", None)
            session.setdefault("mutual_verified", False)
            session.setdefault("mutual_required", False)
            session.setdefault("header_digest", "none")
            session.setdefault("data_digest", "none")
            session.setdefault("header_digest_enabled", False)
            session.setdefault("data_digest_enabled", False)
            session.setdefault("digest_enabled", False)
            session.setdefault("digest_negotiated", False)
            clean_sessions[cid] = session

        return {
            "sessions": clean_sessions,
            "failures": clean_failures,
            "bans": clean_bans,
            "stats": clean_stats,
        }

    def restore(self, state: object) -> None:
        # Validate and detach from the caller's structures before taking the
        # lock, so a malformed snapshot can never partially modify the guard.
        candidate = self._validated_snapshot(state)

        with self._lock:
            for cid, snapshot_session in candidate["sessions"].items():
                current = self._sessions.get(cid)
                if current is None or current["state"] == _CLOSED:
                    continue
                current_rank = (
                    _STAGE_ORDER[current["stage"]],
                    _STATE_ORDER[current["state"]],
                )
                snapshot_rank = (
                    _STAGE_ORDER[snapshot_session["stage"]],
                    _STATE_ORDER[snapshot_session["state"]],
                )
                if snapshot_rank < current_rank:
                    raise IscsiLoginError("ISCSI_STAGE_INVALID", cid)

            restored_sessions = copy.deepcopy(candidate["sessions"])

            # A session that is already closed on this process may not be
            # resurrected by an older snapshot.
            for cid, current in self._sessions.items():
                if current["state"] == _CLOSED:
                    restored_sessions[cid] = copy.deepcopy(current)

            # Security counters and bans are monotonic across a restore:
            # restoring an older snapshot must never erase failures, extend an
            # attacker's freedom by dropping a ban, or roll back audit counts.
            failures = dict(candidate["failures"])
            for name, count in self._failures.items():
                failures[name] = max(count, failures.get(name, 0))

            bans = dict(candidate["bans"])
            for name, expires_at in self._bans.items():
                bans[name] = max(expires_at, bans.get(name, expires_at))

            stats = dict(candidate["stats"])
            for key in _STATS_KEYS:
                stats[key] = max(stats[key], self._stats[key])

            self._sessions = restored_sessions
            self._failures = failures
            self._bans = bans
            self._stats = stats
