"""Local snapshot storage and offline HTTP media server for edge nodes."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, BinaryIO, cast
from urllib.parse import parse_qs, quote, unquote, urlsplit
from uuid import uuid4

from myVision.scale.media import (
    MediaAccessDeniedError,
    MediaAccessPolicy,
    MediaLocation,
    MediaNotFoundError,
    MediaUnavailableError,
)
from myVision.scale.media_access import (
    InvalidMediaAccessError,
    _secret_bytes,
    verify_signed_media_query,
)
from myVision.scale.recording import LocalSegmentIndex, RecordingSegment

logger = logging.getLogger(__name__)

_CHUNK_SIZE = 64 * 1024
_RESET_DELETE_CHUNK_SIZE = 500
_RANGE_PATTERN = re.compile(r"^bytes=(\d*)-(\d*)$")


class LocalMediaError(RuntimeError):
    """Base error for local media storage and serving."""


class InvalidLocalMediaError(LocalMediaError, ValueError):
    """Raised when local media metadata or input is invalid."""


class LocalMediaClosedError(LocalMediaError):
    """Raised when operating on a closed local snapshot store."""


class DuplicateSnapshotError(LocalMediaError):
    """Raised when a snapshot identifier or path already exists."""


@dataclass(slots=True)
class SnapshotResetResult:
    """Counters for a batch snapshot reset."""

    files_deleted: int = 0
    records_deleted: int = 0
    skipped: int = 0
    bytes_reclaimed: int = 0
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "files_deleted": self.files_deleted,
            "records_deleted": self.records_deleted,
            "skipped": self.skipped,
            "bytes_reclaimed": self.bytes_reclaimed,
            "error": self.error,
        }


@dataclass(frozen=True, slots=True)
class LocalSnapshot:
    """Local snapshot metadata stored alongside its image file."""

    snapshot_id: str
    camera_id: str
    event_id: str | None
    path: str
    content_type: str
    size_bytes: int
    created_at: float
    width: int | None = None
    height: int | None = None
    expires_at: float | None = None

    def __post_init__(self) -> None:
        if not self.snapshot_id or not self.camera_id:
            raise InvalidLocalMediaError("snapshot identifiers must not be empty")
        if not self.path or not self.content_type:
            raise InvalidLocalMediaError(
                "snapshot path and content type must not be empty"
            )
        if self.event_id is not None and not self.event_id:
            raise InvalidLocalMediaError("snapshot event_id must not be empty")
        if not math.isfinite(self.created_at):
            raise InvalidLocalMediaError("snapshot created_at must be finite")
        if self.expires_at is not None and not math.isfinite(self.expires_at):
            raise InvalidLocalMediaError("snapshot expires_at must be finite")
        if self.size_bytes < 0:
            raise InvalidLocalMediaError("snapshot size must not be negative")
        if self.width is not None and self.width < 1:
            raise InvalidLocalMediaError("snapshot width must be positive")
        if self.height is not None and self.height < 1:
            raise InvalidLocalMediaError("snapshot height must be positive")


_SNAPSHOT_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_id TEXT PRIMARY KEY,
    camera_id TEXT NOT NULL,
    event_id TEXT,
    path TEXT NOT NULL UNIQUE,
    content_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    created_at REAL NOT NULL,
    width INTEGER,
    height INTEGER,
    expires_at REAL
);
CREATE INDEX IF NOT EXISTS snapshots_camera_time
    ON snapshots(camera_id, created_at);
CREATE INDEX IF NOT EXISTS snapshots_event
    ON snapshots(event_id);
"""


class LocalSnapshotStore:
    """SQLite-indexed snapshot file store on local disk."""

    def __init__(
        self,
        root_dir: str | Path,
        *,
        index_path: str | Path | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not callable(clock):
            raise InvalidLocalMediaError("clock must be callable")
        self._root_dir = Path(root_dir).expanduser().resolve()
        self._root_dir.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        self._index_path = (
            self._root_dir / "snapshot-index.sqlite3"
            if index_path is None
            else Path(index_path).expanduser().resolve()
        )
        self._index_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self._connection = sqlite3.connect(
            str(self._index_path),
            timeout=10.0,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        try:
            self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute("PRAGMA synchronous=NORMAL")
            self._connection.executescript(_SNAPSHOT_SCHEMA)
        except Exception:
            self._connection.close()
            self._closed = True
            raise

    @property
    def root_dir(self) -> Path:
        return self._root_dir

    @property
    def index_path(self) -> Path:
        return self._index_path

    @property
    def closed(self) -> bool:
        return self._closed

    def save_snapshot(
        self,
        camera_id: str,
        data: bytes,
        *,
        snapshot_id: str | None = None,
        event_id: str | None = None,
        content_type: str = "image/jpeg",
        created_at: float | None = None,
        width: int | None = None,
        height: int | None = None,
        expires_at: float | None = None,
    ) -> LocalSnapshot:
        """Atomically write a snapshot data file and index its metadata."""
        if not isinstance(camera_id, str) or not camera_id.strip():
            raise InvalidLocalMediaError("camera_id must not be empty")
        if not data:
            raise InvalidLocalMediaError("snapshot data must not be empty")
        resolved_id = uuid4().hex if snapshot_id is None else snapshot_id
        if not isinstance(resolved_id, str) or not resolved_id.strip():
            raise InvalidLocalMediaError("snapshot_id must not be empty")
        if event_id is not None and (
            not isinstance(event_id, str) or not event_id.strip()
        ):
            raise InvalidLocalMediaError("event_id must not be empty")
        if not isinstance(content_type, str) or not content_type.strip():
            raise InvalidLocalMediaError("content_type must not be empty")
        resolved_created = self._clock() if created_at is None else created_at
        if not math.isfinite(resolved_created) or resolved_created < 0:
            raise InvalidLocalMediaError("created_at must be non-negative and finite")
        if expires_at is not None and not math.isfinite(expires_at):
            raise InvalidLocalMediaError("expires_at must be finite")
        if width is not None and (
            isinstance(width, bool) or not isinstance(width, int) or width < 1
        ):
            raise InvalidLocalMediaError("width must be a positive integer")
        if height is not None and (
            isinstance(height, bool) or not isinstance(height, int) or height < 1
        ):
            raise InvalidLocalMediaError("height must be a positive integer")

        extension = _snapshot_extension(content_type)
        safe_camera = quote(camera_id, safe="")
        safe_id = quote(resolved_id, safe="")
        created_ms = round(float(resolved_created) * 1000)
        relative_path = f"{safe_camera}/{created_ms:013d}-{safe_id}{extension}"
        snapshot = LocalSnapshot(
            snapshot_id=resolved_id,
            camera_id=camera_id,
            event_id=event_id,
            path=relative_path,
            content_type=content_type,
            size_bytes=len(data),
            created_at=float(resolved_created),
            width=width,
            height=height,
            expires_at=expires_at,
        )

        with self._lock:
            self._ensure_open_locked()
            existing = self._get_locked(resolved_id)
            if existing is not None:
                raise DuplicateSnapshotError(f"snapshot {resolved_id!r} already exists")
            final_path = self.resolve_path(snapshot)
            if final_path.exists():
                raise DuplicateSnapshotError(
                    f"snapshot file already exists for {resolved_id!r}"
                )
            final_path.parent.mkdir(parents=True, exist_ok=True)
            part_path = final_path.with_name(final_path.name + ".part")
            try:
                with part_path.open("wb") as handle:
                    written = handle.write(data)
                    if written != len(data):
                        raise LocalMediaError(
                            f"short write for snapshot {resolved_id!r}"
                        )
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(part_path, final_path)
            except Exception:
                part_path.unlink(missing_ok=True)
                raise
            try:
                with self._connection:
                    self._connection.execute(
                        """
                        INSERT INTO snapshots (
                            snapshot_id, camera_id, event_id, path,
                            content_type, size_bytes, created_at, width,
                            height, expires_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            snapshot.snapshot_id,
                            snapshot.camera_id,
                            snapshot.event_id,
                            snapshot.path,
                            snapshot.content_type,
                            snapshot.size_bytes,
                            snapshot.created_at,
                            snapshot.width,
                            snapshot.height,
                            snapshot.expires_at,
                        ),
                    )
            except sqlite3.IntegrityError as exc:
                final_path.unlink(missing_ok=True)
                raise DuplicateSnapshotError(
                    f"snapshot {resolved_id!r} conflicts with existing metadata"
                ) from exc
            except sqlite3.Error as exc:
                final_path.unlink(missing_ok=True)
                raise LocalMediaError("failed to index snapshot") from exc
        return snapshot

    def get(self, snapshot_id: str) -> LocalSnapshot | None:
        if not isinstance(snapshot_id, str) or not snapshot_id.strip():
            raise InvalidLocalMediaError("snapshot_id must not be empty")
        with self._lock:
            self._ensure_open_locked()
            return self._get_locked(snapshot_id)

    def list_snapshots(
        self,
        *,
        camera_id: str | None = None,
        event_id: str | None = None,
        start_time: float | None = None,
        end_time: float | None = None,
        limit: int | None = None,
    ) -> tuple[LocalSnapshot, ...]:
        if camera_id is not None and (
            not isinstance(camera_id, str) or not camera_id.strip()
        ):
            raise InvalidLocalMediaError("camera_id must not be empty")
        if event_id is not None and (
            not isinstance(event_id, str) or not event_id.strip()
        ):
            raise InvalidLocalMediaError("event_id must not be empty")
        if start_time is not None and not math.isfinite(start_time):
            raise InvalidLocalMediaError("start_time must be finite")
        if end_time is not None and not math.isfinite(end_time):
            raise InvalidLocalMediaError("end_time must be finite")
        if start_time is not None and end_time is not None and end_time < start_time:
            raise InvalidLocalMediaError("end_time must not precede start_time")
        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or limit < 1
        ):
            raise InvalidLocalMediaError("limit must be at least 1")

        clauses: list[str] = []
        parameters: list[object] = []
        if camera_id is not None:
            clauses.append("camera_id = ?")
            parameters.append(camera_id)
        if event_id is not None:
            clauses.append("event_id = ?")
            parameters.append(event_id)
        if start_time is not None:
            clauses.append("created_at >= ?")
            parameters.append(start_time)
        if end_time is not None:
            clauses.append("created_at < ?")
            parameters.append(end_time)
        query = "SELECT * FROM snapshots"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY created_at ASC, snapshot_id ASC"
        if limit is not None:
            query += " LIMIT ?"
            parameters.append(limit)
        with self._lock:
            self._ensure_open_locked()
            try:
                rows = cast(
                    list[sqlite3.Row],
                    self._connection.execute(query, parameters).fetchall(),
                )
            except sqlite3.Error as exc:
                raise LocalMediaError("failed to query snapshots") from exc
        return tuple(self._row_to_snapshot(row) for row in rows)

    def delete_snapshot(self, snapshot_id: str) -> bool:
        if not isinstance(snapshot_id, str) or not snapshot_id.strip():
            raise InvalidLocalMediaError("snapshot_id must not be empty")
        with self._lock:
            self._ensure_open_locked()
            snapshot = self._get_locked(snapshot_id)
            if snapshot is None:
                return False
            try:
                with self._connection:
                    self._connection.execute(
                        "DELETE FROM snapshots WHERE snapshot_id = ?",
                        (snapshot_id,),
                    )
            except sqlite3.Error as exc:
                raise LocalMediaError("failed to delete snapshot") from exc
            final_path = self.resolve_path(snapshot)
            part_path = final_path.with_name(final_path.name + ".part")
            part_path.unlink(missing_ok=True)
            try:
                final_path.unlink(missing_ok=True)
            except OSError:
                logger.warning(
                    "Failed to remove snapshot file for %s",
                    snapshot_id,
                )
            return True

    def reset_all_snapshots(self) -> SnapshotResetResult:
        """Delete all indexed snapshot files, leftovers, and index rows."""
        result = SnapshotResetResult()
        errors: list[str] = []
        failed_paths: set[Path] = set()
        with self._lock:
            self._ensure_open_locked()
            try:
                rows = cast(
                    list[sqlite3.Row],
                    self._connection.execute("SELECT * FROM snapshots").fetchall(),
                )
            except sqlite3.Error as exc:
                raise LocalMediaError("failed to list snapshots") from exc
            failed_ids: list[str] = []
            for row in rows:
                snapshot = self._row_to_snapshot(row)
                try:
                    final_path = self.resolve_path(snapshot)
                except InvalidLocalMediaError:
                    result.skipped += 1
                    failed_ids.append(snapshot.snapshot_id)
                    continue
                candidates = (
                    final_path,
                    final_path.with_name(final_path.name + ".part"),
                )
                failed = False
                for candidate in candidates:
                    if not candidate.exists():
                        continue
                    try:
                        size = candidate.stat().st_size
                        candidate.unlink()
                    except OSError:
                        failed = True
                        failed_paths.add(candidate)
                        continue
                    result.files_deleted += 1
                    result.bytes_reclaimed += size
                if failed:
                    result.skipped += 1
                    failed_ids.append(snapshot.snapshot_id)
                    errors.append(
                        f"Failed to delete snapshot file for {snapshot.snapshot_id}"
                    )
            protected = {
                self._index_path.resolve(),
                Path(f"{self._index_path}-wal").resolve(),
                Path(f"{self._index_path}-shm").resolve(),
                Path(f"{self._index_path}-journal").resolve(),
            }
            for current, _dirs, files in os.walk(self._root_dir):
                for filename in files:
                    candidate = (Path(current) / filename).resolve()
                    if candidate in protected or candidate in failed_paths:
                        continue
                    if not candidate.is_relative_to(self._root_dir):
                        continue
                    try:
                        size = candidate.stat().st_size
                        candidate.unlink()
                    except OSError:
                        result.skipped += 1
                        errors.append(f"Failed to delete snapshot file {filename}")
                        continue
                    result.files_deleted += 1
                    result.bytes_reclaimed += size
            try:
                with self._connection:
                    if failed_ids:
                        placeholders = ",".join("?" for _ in failed_ids)
                        cursor = self._connection.execute(
                            f"DELETE FROM snapshots WHERE snapshot_id NOT IN ({placeholders})",
                            failed_ids,
                        )
                    else:
                        cursor = self._connection.execute("DELETE FROM snapshots")
            except sqlite3.Error as exc:
                raise LocalMediaError("failed to reset snapshots") from exc
            result.records_deleted = max(0, cursor.rowcount)
        if errors:
            result.error = "; ".join(errors)[:512]
        return result

    def reset_snapshots_for_events(
        self, event_ids: Iterable[str]
    ) -> SnapshotResetResult:
        """Delete snapshots belonging to the given event ids and their rows."""
        if isinstance(event_ids, (str, bytes)):
            raise InvalidLocalMediaError("event_ids must be an iterable of strings")
        normalized: set[str] = set()
        for event_id in event_ids:
            if not isinstance(event_id, str) or not event_id.strip():
                raise InvalidLocalMediaError("event_id must not be empty")
            normalized.add(event_id)
        result = SnapshotResetResult()
        if not normalized:
            return result
        errors: list[str] = []
        delete_ids: list[str] = []
        with self._lock:
            self._ensure_open_locked()
            try:
                rows = cast(
                    list[sqlite3.Row],
                    self._connection.execute("SELECT * FROM snapshots").fetchall(),
                )
            except sqlite3.Error as exc:
                raise LocalMediaError("failed to list snapshots") from exc
            for row in rows:
                snapshot = self._row_to_snapshot(row)
                if snapshot.event_id not in normalized:
                    continue
                try:
                    final_path = self.resolve_path(snapshot)
                except InvalidLocalMediaError:
                    result.skipped += 1
                    continue
                failed = False
                for candidate in (
                    final_path,
                    final_path.with_name(final_path.name + ".part"),
                ):
                    if not candidate.exists():
                        continue
                    try:
                        size = candidate.stat().st_size
                        candidate.unlink()
                    except OSError:
                        failed = True
                        continue
                    result.files_deleted += 1
                    result.bytes_reclaimed += size
                if failed:
                    result.skipped += 1
                    errors.append(
                        f"Failed to delete snapshot file for {snapshot.snapshot_id}"
                    )
                    continue
                delete_ids.append(snapshot.snapshot_id)
            try:
                with self._connection:
                    for start in range(0, len(delete_ids), _RESET_DELETE_CHUNK_SIZE):
                        chunk = delete_ids[start : start + _RESET_DELETE_CHUNK_SIZE]
                        placeholders = ",".join("?" for _ in chunk)
                        cursor = self._connection.execute(
                            f"DELETE FROM snapshots WHERE snapshot_id IN ({placeholders})",
                            chunk,
                        )
                        result.records_deleted += max(0, cursor.rowcount)
            except sqlite3.Error as exc:
                raise LocalMediaError("failed to reset event snapshots") from exc
        if errors:
            result.error = "; ".join(errors)[:512]
        return result

    def resolve_path(self, snapshot: LocalSnapshot) -> Path:
        candidate = (self._root_dir / snapshot.path).resolve()
        if not candidate.is_relative_to(self._root_dir):
            raise InvalidLocalMediaError(
                f"snapshot path escapes snapshots directory: {snapshot.path!r}"
            )
        return candidate

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._connection.close()

    def __enter__(self) -> LocalSnapshotStore:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _get_locked(self, snapshot_id: str) -> LocalSnapshot | None:
        try:
            row = self._connection.execute(
                "SELECT * FROM snapshots WHERE snapshot_id = ?",
                (snapshot_id,),
            ).fetchone()
        except sqlite3.Error as exc:
            raise LocalMediaError("failed to read snapshot") from exc
        if row is None:
            return None
        return self._row_to_snapshot(row)

    def _ensure_open_locked(self) -> None:
        if self._closed:
            raise LocalMediaClosedError("local snapshot store is closed")

    @staticmethod
    def _row_to_snapshot(row: sqlite3.Row) -> LocalSnapshot:
        event_id_raw = row["event_id"]
        width_raw = row["width"]
        height_raw = row["height"]
        expires_raw = row["expires_at"]
        return LocalSnapshot(
            snapshot_id=str(row["snapshot_id"]),
            camera_id=str(row["camera_id"]),
            event_id=None if event_id_raw is None else str(event_id_raw),
            path=str(row["path"]),
            content_type=str(row["content_type"]),
            size_bytes=int(row["size_bytes"]),
            created_at=float(row["created_at"]),
            width=None if width_raw is None else int(width_raw),
            height=None if height_raw is None else int(height_raw),
            expires_at=None if expires_raw is None else float(expires_raw),
        )


def _snapshot_extension(content_type: str) -> str:
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type in ("image/jpeg", "image/jpg"):
        return ".jpg"
    if media_type == "image/png":
        return ".png"
    if media_type == "image/webp":
        return ".webp"
    return ".bin"


@dataclass(frozen=True, slots=True)
class _ResolvedMedia:
    path: Path
    content_type: str
    location: MediaLocation


class LocalMediaServer:
    """Offline-capable local HTTP server for recordings and snapshots.

    The server can start without the control plane and serves files indexed in
    a local segment index or snapshot store. It supports HTTP HEAD and single
    byte-range requests for local clients and optional media access policy
    checks using a local subject header or query parameter.
    """

    def __init__(
        self,
        node_id: str,
        *,
        segments: LocalSegmentIndex,
        recordings_root: str | Path,
        snapshots: LocalSnapshotStore | None = None,
        host: str = "127.0.0.1",
        port: int = 0,
        access_policy: MediaAccessPolicy | None = None,
        clock: Callable[[], float] = time.time,
        signing_key: str | bytes | None = None,
        public_base_url: str | None = None,
    ) -> None:
        if not isinstance(node_id, str) or not node_id.strip():
            raise InvalidLocalMediaError("node_id must not be empty")
        if not isinstance(host, str) or not host.strip():
            raise InvalidLocalMediaError("host must not be empty")
        if (
            isinstance(port, bool)
            or not isinstance(port, int)
            or port < 0
            or port > 65535
        ):
            raise InvalidLocalMediaError("port must be between 0 and 65535")
        if not callable(clock):
            raise InvalidLocalMediaError("clock must be callable")
        normalized_public_base_url: str | None = None
        if public_base_url is not None:
            if not isinstance(public_base_url, str) or not public_base_url.strip():
                raise InvalidLocalMediaError(
                    "public_base_url must be a non-empty URL string"
                )
            candidate = public_base_url.strip().rstrip("/")
            parsed = urlsplit(candidate)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise InvalidLocalMediaError(
                    "public_base_url must be an http or https URL with a host"
                )
            if parsed.query or parsed.fragment:
                raise InvalidLocalMediaError(
                    "public_base_url must not contain a query string or fragment"
                )
            normalized_public_base_url = candidate
        if access_policy is not None and not hasattr(access_policy, "can_access"):
            raise InvalidLocalMediaError("access_policy must provide can_access")
        self._node_id = node_id
        self._segments = segments
        self._recordings_root = Path(recordings_root).expanduser().resolve()
        self._recordings_root.mkdir(parents=True, exist_ok=True)
        self._snapshots = snapshots
        self._host = host
        self._requested_port = port
        self._public_base_url = normalized_public_base_url
        if signing_key is not None:
            try:
                self._signing_key: bytes | None = _secret_bytes(signing_key)
            except InvalidMediaAccessError as exc:
                raise InvalidLocalMediaError(str(exc)) from exc
        else:
            self._signing_key = None
        self._access_policy = access_policy
        self._clock = clock
        self._lock = threading.RLock()
        self._httpd: _MediaHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def node_id(self) -> str:
        return self._node_id

    @property
    def recordings_root(self) -> Path:
        return self._recordings_root

    @property
    def snapshots(self) -> LocalSnapshotStore | None:
        return self._snapshots

    @property
    def signing_key(self) -> bytes | None:
        return self._signing_key

    @property
    def started(self) -> bool:
        return self._httpd is not None

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        httpd = self._httpd
        if httpd is None:
            return self._requested_port
        return int(httpd.server_address[1])

    @property
    def public_base_url(self) -> str | None:
        return self._public_base_url

    @property
    def base_url(self) -> str:
        if not self.started:
            raise LocalMediaError("local media server is not started")
        if self._public_base_url is not None:
            return self._public_base_url
        host = self._host
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"http://{host}:{self.port}"

    def start(self) -> str:
        """Start serving and return the bound base URL."""
        with self._lock:
            if self._httpd is not None:
                return self.base_url
            httpd = _MediaHTTPServer(
                (self._host, self._requested_port),
                _MediaRequestHandler,
                self,
            )
            thread = threading.Thread(
                target=httpd.serve_forever,
                kwargs={"poll_interval": 0.05},
                name=f"local-media-{self._node_id}",
                daemon=True,
            )
            self._httpd = httpd
            self._thread = thread
            thread.start()
        return self.base_url

    def stop(self) -> None:
        """Stop the HTTP server without closing caller-owned indexes."""
        with self._lock:
            httpd = self._httpd
            thread = self._thread
            self._httpd = None
            self._thread = None
        if httpd is None:
            return
        httpd.shutdown()
        httpd.server_close()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)

    def close(self) -> None:
        self.stop()

    def __enter__(self) -> LocalMediaServer:
        self.start()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.stop()

    def media_location(self, kind: str, media_id: str) -> MediaLocation:
        """Build the media location contract for an indexed recording or snapshot."""
        normalized_kind = _normalize_kind(kind)
        if normalized_kind == "recording":
            segment = self._segments.get(media_id)
            if segment is None:
                raise MediaNotFoundError(
                    f"recording segment {media_id!r} was not found"
                )
            return self._recording_location(segment)
        if self._snapshots is None:
            raise MediaNotFoundError(f"snapshot {media_id!r} was not found")
        snapshot = self._snapshots.get(media_id)
        if snapshot is None:
            raise MediaNotFoundError(f"snapshot {media_id!r} was not found")
        return self._snapshot_location(snapshot)

    def query_location(
        self,
        kind: str,
        media_id: str,
        *,
        subject: str | None = None,
    ) -> MediaLocation:
        """Return authorized media location metadata without reading media bytes."""
        location = self.media_location(kind, media_id)
        self._authorize(location, subject)
        return location

    def resolve_media(
        self,
        kind: str,
        media_id: str,
        *,
        subject: str | None = None,
    ) -> tuple[Path, str]:
        """Resolve and authorize local media, returning its path and content type."""
        resolved = self._resolve_media(kind, media_id, subject=subject)
        return resolved.path, resolved.content_type

    def _resolve_media(
        self,
        kind: str,
        media_id: str,
        *,
        subject: str | None,
    ) -> _ResolvedMedia:
        normalized_kind = _normalize_kind(kind)
        if normalized_kind == "recording":
            segment = self._segments.get(media_id)
            if segment is None:
                raise MediaNotFoundError(
                    f"recording segment {media_id!r} was not found"
                )
            path = self._resolve_recording_path(segment)
            exists = path.is_file()
            location = self._recording_location(segment, path_exists=exists)
            content_type = "video/mp4"
        else:
            if self._snapshots is None:
                raise MediaNotFoundError(f"snapshot {media_id!r} was not found")
            snapshot = self._snapshots.get(media_id)
            if snapshot is None:
                raise MediaNotFoundError(f"snapshot {media_id!r} was not found")
            path = self._snapshots.resolve_path(snapshot)
            expired = (
                snapshot.expires_at is not None and snapshot.expires_at <= self._clock()
            )
            exists = path.is_file()
            location = self._snapshot_location(
                snapshot,
                path_exists=exists,
                expired=expired,
            )
            content_type = snapshot.content_type

        self._authorize(location, subject)
        if not location.available:
            raise MediaUnavailableError(location.unavailable_reason or "unavailable")
        return _ResolvedMedia(path=path, content_type=content_type, location=location)

    def _authorize(self, location: MediaLocation, subject: str | None) -> None:
        if self._access_policy is None:
            return
        if subject is None or not subject.strip():
            raise MediaAccessDeniedError("media access requires a subject")
        if not self._access_policy.can_access(subject, location):
            raise MediaAccessDeniedError(
                f"subject {subject!r} cannot access {location.media_id!r}"
            )

    def _recording_location(
        self,
        segment: RecordingSegment,
        *,
        path_exists: bool | None = None,
    ) -> MediaLocation:
        exists = (
            path_exists
            if path_exists is not None
            else self._resolve_recording_path(segment).is_file()
        )
        base_url = self.base_url if self.started else ""
        encoded_id = quote(segment.segment_id, safe="")
        return MediaLocation(
            media_id=f"recording:{segment.segment_id}",
            event_id="",
            camera_id=segment.camera_id,
            kind="recording",
            node_id=self._node_id,
            uri=f"{base_url}/media/recordings/{encoded_id}",
            available=exists,
            unavailable_reason=None if exists else "file_missing",
        )

    def _snapshot_location(
        self,
        snapshot: LocalSnapshot,
        *,
        path_exists: bool | None = None,
        expired: bool | None = None,
    ) -> MediaLocation:
        exists = (
            path_exists
            if path_exists is not None
            else self._resolve_snapshot_path(snapshot).is_file()
        )
        is_expired = (
            expired
            if expired is not None
            else snapshot.expires_at is not None
            and snapshot.expires_at <= self._clock()
        )
        available = exists and not is_expired
        if is_expired:
            reason: str | None = "expired"
        elif not exists:
            reason = "file_missing"
        else:
            reason = None
        base_url = self.base_url if self.started else ""
        encoded_id = quote(snapshot.snapshot_id, safe="")
        return MediaLocation(
            media_id=f"snapshot:{snapshot.snapshot_id}",
            event_id=snapshot.event_id or "",
            camera_id=snapshot.camera_id,
            kind="snapshot",
            node_id=self._node_id,
            uri=f"{base_url}/media/snapshots/{encoded_id}",
            available=available,
            unavailable_reason=reason,
            expires_at=snapshot.expires_at,
        )

    def _resolve_recording_path(self, segment: RecordingSegment) -> Path:
        candidate = (self._recordings_root / segment.path).resolve()
        if not candidate.is_relative_to(self._recordings_root):
            raise InvalidLocalMediaError(
                f"recording path escapes recordings directory: {segment.path!r}"
            )
        return candidate

    def _resolve_snapshot_path(self, snapshot: LocalSnapshot) -> Path:
        if self._snapshots is None:
            raise InvalidLocalMediaError("snapshot store is not configured")
        return self._snapshots.resolve_path(snapshot)


def _normalize_kind(kind: str) -> str:
    if kind in ("recording", "recordings"):
        return "recording"
    if kind in ("snapshot", "snapshots"):
        return "snapshot"
    raise InvalidLocalMediaError(f"unsupported media kind {kind!r}")


class _MediaHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler: type[BaseHTTPRequestHandler],
        media_server: LocalMediaServer,
    ) -> None:
        self.media_server = media_server
        super().__init__(server_address, handler)


class _MediaRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "LocalMediaServer/1.0"

    def do_GET(self) -> None:
        self._handle_request(send_body=True)

    def do_HEAD(self) -> None:
        self._handle_request(send_body=False)

    def log_message(self, format: str, *args: object) -> None:
        logger.debug(
            "Local media request from %s: %s",
            self.client_address[0],
            format % args,
        )

    def _handle_request(self, *, send_body: bool) -> None:
        media_server = cast(_MediaHTTPServer, self.server).media_server
        parsed = urlsplit(self.path)
        route = [unquote(part) for part in parsed.path.split("/") if part]
        if route == ["healthz"]:
            self._send_json(
                200,
                {"status": "ok", "node_id": media_server.node_id},
                send_body=send_body,
            )
            return
        if (
            len(route) == 4
            and route[0] == "media"
            and route[1] == "locations"
            and route[2] in ("recordings", "snapshots")
        ):
            kind = "recording" if route[2] == "recordings" else "snapshot"
            media_id = route[3]
            query = parse_qs(parsed.query)
            subject = self.headers.get("X-Media-Subject")
            if subject is None or not subject.strip():
                subject_values = query.get("subject")
                subject = subject_values[0] if subject_values else None
            try:
                if media_server.signing_key is not None:
                    verified = verify_signed_media_query(
                        media_server.signing_key,
                        parsed.path,
                        query,
                        now=media_server._clock(),
                    )
                    subject = verified.subject
                location = media_server.query_location(
                    kind,
                    media_id,
                    subject=subject,
                )
            except MediaNotFoundError as exc:
                self._send_json(
                    404,
                    {"error": "not_found", "message": str(exc)},
                    send_body=send_body,
                )
            except MediaAccessDeniedError as exc:
                self._send_json(
                    403,
                    {"error": "forbidden", "message": str(exc)},
                    send_body=send_body,
                )
            except InvalidLocalMediaError as exc:
                self._send_json(
                    400,
                    {"error": "invalid_request", "message": str(exc)},
                    send_body=send_body,
                )
            except Exception:
                logger.exception("Failed to resolve local media location request")
                self._send_json(
                    500,
                    {"error": "internal_error"},
                    send_body=send_body,
                )
            else:
                self._send_json(
                    200,
                    {"location": location.to_dict()},
                    send_body=send_body,
                )
            return
        if (
            len(route) == 3
            and route[0] == "media"
            and route[1] in ("recordings", "snapshots")
        ):
            kind = "recording" if route[1] == "recordings" else "snapshot"
            media_id = route[2]
            query = parse_qs(parsed.query)
            subject = self.headers.get("X-Media-Subject")
            if subject is None or not subject.strip():
                subject_values = query.get("subject")
                subject = subject_values[0] if subject_values else None
            try:
                if media_server.signing_key is not None:
                    verified = verify_signed_media_query(
                        media_server.signing_key,
                        parsed.path,
                        query,
                        now=media_server._clock(),
                    )
                    subject = verified.subject
                resolved = media_server._resolve_media(
                    kind,
                    media_id,
                    subject=subject,
                )
            except MediaNotFoundError as exc:
                self._send_json(
                    404,
                    {"error": "not_found", "message": str(exc)},
                    send_body=send_body,
                )
            except MediaAccessDeniedError as exc:
                self._send_json(
                    403,
                    {"error": "forbidden", "message": str(exc)},
                    send_body=send_body,
                )
            except MediaUnavailableError as exc:
                self._send_json(
                    410,
                    {"error": "unavailable", "message": exc.reason},
                    send_body=send_body,
                )
            except InvalidLocalMediaError as exc:
                self._send_json(
                    400,
                    {"error": "invalid_request", "message": str(exc)},
                    send_body=send_body,
                )
            except Exception:
                logger.exception("Failed to resolve local media request")
                self._send_json(
                    500,
                    {"error": "internal_error"},
                    send_body=send_body,
                )
            else:
                self._serve_file(
                    resolved.path,
                    resolved.content_type,
                    send_body=send_body,
                )
            return
        self._send_json(
            404,
            {"error": "not_found", "message": "unknown local media route"},
            send_body=send_body,
        )

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        send_body: bool,
    ) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if send_body and body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _serve_file(
        self,
        path: Path,
        content_type: str,
        *,
        send_body: bool,
    ) -> None:
        try:
            handle: BinaryIO = path.open("rb")
        except OSError:
            self._send_json(
                410,
                {"error": "unavailable", "message": "file_missing"},
                send_body=send_body,
            )
            return
        with handle:
            size = os.fstat(handle.fileno()).st_size
            range_header = self.headers.get("Range")
            start = 0
            end = size - 1
            status = 200
            if range_header is not None:
                parsed_range = _parse_range_header(range_header, size)
                if parsed_range is None:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    return
                start, end = parsed_range
                status = 206
            length = 0 if size == 0 else end - start + 1
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if status == 206:
                self.send_header(
                    "Content-Range",
                    f"bytes {start}-{end}/{size}",
                )
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if not send_body or length == 0:
                return
            handle.seek(start)
            remaining = length
            while remaining > 0:
                chunk = handle.read(min(_CHUNK_SIZE, remaining))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    break
                remaining -= len(chunk)


def _parse_range_header(header: str, size: int) -> tuple[int, int] | None:
    match = _RANGE_PATTERN.match(header.strip())
    if match is None or size <= 0:
        return None
    start_text, end_text = match.groups()
    if not start_text and not end_text:
        return None
    try:
        if not start_text:
            suffix = int(end_text)
            if suffix <= 0:
                return None
            start = max(0, size - suffix)
            end = size - 1
        else:
            start = int(start_text)
            if start < 0 or start >= size:
                return None
            if not end_text:
                end = size - 1
            else:
                end = int(end_text)
                if end < start:
                    return None
                end = min(end, size - 1)
    except ValueError:
        return None
    return start, end
