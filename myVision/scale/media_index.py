"""Persistent center media index, availability state, and playback authorization."""

from __future__ import annotations

import math
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, cast

from myVision.scale.media import (
    MediaAccessDeniedError,
    MediaAccessGrant,
    MediaAccessPolicy,
    MediaLocation,
    MediaLocatorError,
    MediaNotFoundError,
    MediaUnavailableError,
    build_media_access_url,
)


class MediaIndexError(MediaLocatorError):
    """Base error for persistent center media index operations."""


class MediaIndexClosedError(MediaIndexError):
    """Raised when using a closed media index."""


class InvalidMediaIndexError(MediaIndexError, ValueError):
    """Raised when media index input is invalid."""


def _validate_clock(clock: Callable[[], float]) -> None:
    if not callable(clock):
        raise InvalidMediaIndexError("clock must be callable")


def _timestamp(value: object, name: str, *, allow_none: bool = False) -> float | None:
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidMediaIndexError(f"{name} must be a number")
    result = float(value)
    if not math.isfinite(result) or result < 0.0:
        raise InvalidMediaIndexError(f"{name} must be finite and non-negative")
    return result


def _token(value: object, name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise InvalidMediaIndexError(f"{name} must be a string")
    if not allow_empty and not value:
        raise InvalidMediaIndexError(f"{name} must not be empty")
    if value != value.strip() or any(ord(character) < 32 for character in value):
        raise InvalidMediaIndexError(f"{name} contains invalid characters")
    return value


@dataclass(frozen=True, slots=True)
class MediaPlaybackDecision:
    """Authorization result for one playback lookup.

    Unavailable and denied results never contain a playback grant or URL.
    """

    media_id: str
    subject: str | None
    authorized: bool
    status: str
    location: MediaLocation | None
    grant: MediaAccessGrant | None
    reason: str | None
    checked_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "media_id": self.media_id,
            "subject": self.subject,
            "authorized": self.authorized,
            "status": self.status,
            "reason": self.reason,
            "location": (None if self.location is None else self.location.to_dict()),
            "grant": None if self.grant is None else self.grant.to_dict(),
            "url": None if self.grant is None else self.grant.url,
            "checked_at": self.checked_at,
        }


class CameraAccessPolicy:
    """Media access policy based on a subject's allowed camera set."""

    def __init__(self, allowed_cameras: Iterable[str]) -> None:
        self._allowed_cameras = frozenset(str(camera) for camera in allowed_cameras)

    @property
    def allowed_cameras(self) -> frozenset[str]:
        return self._allowed_cameras

    def can_access(self, subject: str, location: MediaLocation) -> bool:
        return bool(subject) and location.camera_id in self._allowed_cameras


_SCHEMA = """
CREATE TABLE IF NOT EXISTS media (
    media_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    camera_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    node_id TEXT,
    uri TEXT NOT NULL,
    available INTEGER NOT NULL,
    unavailable_reason TEXT,
    expires_at REAL
);
CREATE TABLE IF NOT EXISTS node_availability (
    node_id TEXT PRIMARY KEY,
    available INTEGER NOT NULL,
    reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_media_event ON media(event_id);
CREATE INDEX IF NOT EXISTS idx_media_node ON media(node_id);
CREATE INDEX IF NOT EXISTS idx_media_camera ON media(camera_id);
"""


class SqliteMediaLocator:
    """SQLite WAL center media index implementing the MediaLocator contract."""

    def __init__(
        self,
        path: str | os.PathLike[str] = ":memory:",
        *,
        clock: Callable[[], float] = time.time,
        url_builder: Callable[[MediaLocation, str, float], str] | None = None,
    ) -> None:
        _validate_clock(clock)
        if url_builder is not None and not callable(url_builder):
            raise InvalidMediaIndexError("url_builder must be callable")
        self._url_builder = url_builder
        self._path = os.fspath(path)
        if self._path != ":memory:" and not self._path.startswith("file:"):
            parent = os.path.dirname(os.path.abspath(self._path))
            os.makedirs(parent, exist_ok=True)
        self._clock = clock
        self._lock = threading.RLock()
        self._closed = False
        self._connection = sqlite3.connect(
            self._path, check_same_thread=False, timeout=5.0
        )
        self._connection.row_factory = sqlite3.Row
        try:
            with self._lock:
                self._connection.execute("PRAGMA busy_timeout = 5000")
                if self._path != ":memory:":
                    self._connection.execute("PRAGMA journal_mode = WAL")
                self._connection.executescript(_SCHEMA)
                self._connection.commit()
        except BaseException:
            self._connection.close()
            self._closed = True
            raise

    @property
    def path(self) -> str:
        return self._path

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def put(self, location: MediaLocation) -> None:
        if not isinstance(location, MediaLocation):
            raise InvalidMediaIndexError("location must be a MediaLocation")
        media_id = _token(location.media_id, "media_id")
        event_id = _token(location.event_id, "event_id", allow_empty=True)
        camera_id = _token(location.camera_id, "camera_id")
        kind = _token(location.kind, "kind")
        node_id = (
            None if location.node_id is None else _token(location.node_id, "node_id")
        )
        uri = _token(location.uri, "uri", allow_empty=True)
        if not isinstance(location.available, bool):
            raise InvalidMediaIndexError("available must be a boolean")
        reason = location.unavailable_reason
        if reason is not None and not isinstance(reason, str):
            raise InvalidMediaIndexError("unavailable_reason must be a string or null")
        expires_at = _timestamp(location.expires_at, "expires_at", allow_none=True)
        with self._lock:
            self._ensure_open()
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                self._connection.execute(
                    """
                    INSERT OR REPLACE INTO media (
                        media_id, event_id, camera_id, kind, node_id, uri,
                        available, unavailable_reason, expires_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        media_id,
                        event_id,
                        camera_id,
                        kind,
                        node_id,
                        uri,
                        int(location.available),
                        reason,
                        expires_at,
                    ),
                )
                self._connection.commit()
            except sqlite3.Error as err:
                self._connection.rollback()
                raise MediaIndexError("failed to persist media location") from err

    def get(self, media_id: str) -> MediaLocation | None:
        resolved = _token(media_id, "media_id")
        with self._lock:
            self._ensure_open()
            return self._get_locked(resolved)

    def update_availability(
        self, media_id: str, *, available: bool, reason: str | None = None
    ) -> None:
        resolved = _token(media_id, "media_id")
        if not isinstance(available, bool):
            raise InvalidMediaIndexError("available must be a boolean")
        if reason is not None and not isinstance(reason, str):
            raise InvalidMediaIndexError("reason must be a string or null")
        with self._lock:
            self._ensure_open()
            if self._get_locked(resolved) is None:
                raise MediaNotFoundError(f"media not found: {resolved}")
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                self._connection.execute(
                    "UPDATE media SET available = ?, unavailable_reason = ? "
                    "WHERE media_id = ?",
                    (int(available), None if available else reason, resolved),
                )
                self._connection.commit()
            except sqlite3.Error as err:
                self._connection.rollback()
                raise MediaIndexError("failed to update media availability") from err

    def set_node_availability(
        self, node_id: str, *, available: bool, reason: str | None = None
    ) -> None:
        resolved = _token(node_id, "node_id")
        if not isinstance(available, bool):
            raise InvalidMediaIndexError("available must be a boolean")
        if reason is not None and not isinstance(reason, str):
            raise InvalidMediaIndexError("reason must be a string or null")
        with self._lock:
            self._ensure_open()
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                self._connection.execute(
                    """
                    INSERT INTO node_availability (node_id, available, reason)
                    VALUES (?, ?, ?)
                    ON CONFLICT(node_id) DO UPDATE SET
                        available = excluded.available,
                        reason = excluded.reason
                    """,
                    (resolved, int(available), None if available else reason),
                )
                self._connection.commit()
            except sqlite3.Error as err:
                self._connection.rollback()
                raise MediaIndexError("failed to update node availability") from err

    def node_availability(self, node_id: str) -> tuple[bool, str | None]:
        resolved = _token(node_id, "node_id")
        with self._lock:
            self._ensure_open()
            return self._node_availability_locked(resolved)

    def issue_access(
        self,
        media_id: str,
        subject: str,
        policy: MediaAccessPolicy,
        *,
        ttl_seconds: float = 300,
        now: float | None = None,
    ) -> MediaAccessGrant:
        decision = self.query_playback(
            media_id, subject, policy, ttl_seconds=ttl_seconds, now=now
        )
        if decision.grant is not None:
            return decision.grant
        if decision.status == "not_found":
            raise MediaNotFoundError(f"media not found: {decision.media_id}")
        if decision.status == "forbidden":
            raise MediaAccessDeniedError(
                f"subject {subject!r} cannot access {decision.media_id!r}"
            )
        raise MediaUnavailableError(decision.reason or "unavailable")

    def query_playback(
        self,
        media_id: str,
        subject: str | None,
        policy: MediaAccessPolicy | None,
        *,
        ttl_seconds: float = 300,
        now: float | None = None,
    ) -> MediaPlaybackDecision:
        resolved = _token(media_id, "media_id")
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, (int, float)):
            raise MediaLocatorError("ttl_seconds must be a positive number")
        ttl = float(ttl_seconds)
        if not math.isfinite(ttl) or ttl <= 0.0:
            raise MediaLocatorError("ttl_seconds must be a positive number")
        checked_at = self._now(now)
        with self._lock:
            self._ensure_open()
            location = self._get_locked(resolved)
            node_state = (
                None
                if location is None or location.node_id is None
                else self._node_availability_locked(location.node_id)
            )
        if location is None:
            return MediaPlaybackDecision(
                media_id=resolved,
                subject=subject,
                authorized=False,
                status="not_found",
                location=None,
                grant=None,
                reason="not_found",
                checked_at=checked_at,
            )
        if (
            not isinstance(subject, str)
            or not subject.strip()
            or policy is None
            or not callable(getattr(policy, "can_access", None))
            or not policy.can_access(subject, location)
        ):
            return MediaPlaybackDecision(
                media_id=resolved,
                subject=subject,
                authorized=False,
                status="forbidden",
                location=location,
                grant=None,
                reason="forbidden",
                checked_at=checked_at,
            )
        unavailable = self._unavailable_reason(location, node_state, checked_at)
        if unavailable is not None:
            return MediaPlaybackDecision(
                media_id=resolved,
                subject=subject,
                authorized=False,
                status="unavailable",
                location=location,
                grant=None,
                reason=unavailable,
                checked_at=checked_at,
            )
        expires_at = checked_at + ttl
        grant = MediaAccessGrant(
            media_id=location.media_id,
            subject=subject,
            url=(
                self._url_builder(location, subject, expires_at)
                if self._url_builder is not None
                else build_media_access_url(location, subject, expires_at)
            ),
            expires_at=expires_at,
            node_id=location.node_id,
            kind=location.kind,
        )
        return MediaPlaybackDecision(
            media_id=resolved,
            subject=subject,
            authorized=True,
            status="authorized",
            location=location,
            grant=grant,
            reason=None,
            checked_at=checked_at,
        )

    def list_locations(
        self,
        *,
        event_id: str | None = None,
        node_id: str | None = None,
        camera_id: str | None = None,
        kind: str | None = None,
        available: bool | None = None,
    ) -> list[MediaLocation]:
        clauses: list[str] = []
        params: list[Any] = []
        if event_id is not None:
            clauses.append("event_id = ?")
            params.append(_token(event_id, "event_id", allow_empty=True))
        if node_id is not None:
            clauses.append("node_id = ?")
            params.append(_token(node_id, "node_id"))
        if camera_id is not None:
            clauses.append("camera_id = ?")
            params.append(_token(camera_id, "camera_id"))
        if kind is not None:
            clauses.append("kind = ?")
            params.append(_token(kind, "kind"))
        if available is not None:
            if not isinstance(available, bool):
                raise InvalidMediaIndexError("available must be a boolean")
            clauses.append("available = ?")
            params.append(int(available))
        query = "SELECT * FROM media"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY media_id ASC"
        with self._lock:
            self._ensure_open()
            rows = cast(
                list[sqlite3.Row], self._connection.execute(query, params).fetchall()
            )
            return [self._row_to_location(row) for row in rows]

    def describe_location(
        self,
        location: MediaLocation,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Return query-time expiry and availability metadata for one item."""
        if not isinstance(location, MediaLocation):
            raise InvalidMediaIndexError("location must be a MediaLocation")
        checked_at = self._now(now)
        with self._lock:
            self._ensure_open()
            node_state = (
                None
                if location.node_id is None
                else self._node_availability_locked(location.node_id)
            )
        expired = bool(
            location.expires_at is not None and location.expires_at <= checked_at
        )
        unavailable = self._unavailable_reason(location, node_state, checked_at)
        if expired:
            query_status = "expired"
        elif unavailable is None:
            query_status = "available"
        else:
            query_status = "unavailable"
        hint = (
            "Media has expired under the active retention period; event metadata "
            "remains queryable and the expired media is marked as expired."
            if expired
            else None
        )
        return {
            "expired": expired,
            "query_status": query_status,
            "expired_at": location.expires_at if expired else None,
            "query_hint": hint,
        }

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._connection.close()

    def set_url_builder(
        self,
        url_builder: Callable[[MediaLocation, str, float], str] | None,
    ) -> None:
        """Replace the playback URL builder for subsequent grants."""
        if url_builder is not None and not callable(url_builder):
            raise InvalidMediaIndexError("url_builder must be callable")
        with self._lock:
            self._ensure_open()
            self._url_builder = url_builder

    def __enter__(self) -> SqliteMediaLocator:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _now(self, now: float | None) -> float:
        raw = self._clock() if now is None else now
        resolved = _timestamp(raw, "now")
        assert resolved is not None
        return resolved

    @staticmethod
    def _unavailable_reason(
        location: MediaLocation,
        node_state: tuple[bool, str | None] | None,
        checked_at: float,
    ) -> str | None:
        if location.expires_at is not None and location.expires_at <= checked_at:
            return "expired"
        if not location.available:
            return location.unavailable_reason or "unavailable"
        if node_state is not None and not node_state[0]:
            return node_state[1] or "node_unavailable"
        return None

    def _ensure_open(self) -> None:
        if self._closed:
            raise MediaIndexClosedError("media index is closed")

    def _get_locked(self, media_id: str) -> MediaLocation | None:
        row = self._connection.execute(
            "SELECT * FROM media WHERE media_id = ?", (media_id,)
        ).fetchone()
        return None if row is None else self._row_to_location(cast(sqlite3.Row, row))

    def _node_availability_locked(self, node_id: str) -> tuple[bool, str | None]:
        row = self._connection.execute(
            "SELECT available, reason FROM node_availability WHERE node_id = ?",
            (node_id,),
        ).fetchone()
        if row is None:
            return True, None
        reason = row["reason"]
        return bool(row["available"]), None if reason is None else str(reason)

    @staticmethod
    def _row_to_location(row: sqlite3.Row) -> MediaLocation:
        return MediaLocation(
            media_id=str(row["media_id"]),
            event_id=str(row["event_id"]),
            camera_id=str(row["camera_id"]),
            kind=str(row["kind"]),
            node_id=None if row["node_id"] is None else str(row["node_id"]),
            uri=str(row["uri"]),
            available=bool(row["available"]),
            unavailable_reason=(
                None
                if row["unavailable_reason"] is None
                else str(row["unavailable_reason"])
            ),
            expires_at=None if row["expires_at"] is None else float(row["expires_at"]),
        )
