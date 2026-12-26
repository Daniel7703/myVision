"""Decoupled recording writer and persistent local recording segment index."""

from __future__ import annotations

import logging
import math
import os
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Any, BinaryIO, Protocol, cast
from urllib.parse import quote

logger = logging.getLogger(__name__)

_EPSILON = 1e-9


class RecordingError(RuntimeError):
    """Base error for recording writer and segment index operations."""


class RecordingClosedError(RecordingError):
    """Raised when operating on a closed recording writer or sink."""


class InvalidRecordingError(RecordingError, ValueError):
    """Raised when recording input or metadata is invalid."""


class RecordingIndexError(RecordingError):
    """Raised when the local recording segment index cannot be updated."""


class DuplicateSegmentError(RecordingIndexError):
    """Raised when a segment conflicts with an existing index record."""


class RecordingSegmentState(str, Enum):
    ACTIVE = "active"
    SEALED = "sealed"


@dataclass(frozen=True, slots=True)
class RecordingResetResult:
    """Outcome of removing all locally managed recording segments."""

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
class RecordingSegment:
    """Persistent metadata for one camera recording segment."""

    segment_id: str
    camera_id: str
    stream_type: str
    owner_node_id: str
    epoch: int
    sequence: int
    path: str
    state: RecordingSegmentState
    start_time: float
    end_time: float
    duration: float
    size_bytes: int
    frame_count: int
    first_frame_id: int | None
    last_frame_id: int | None
    created_at: float
    updated_at: float

    def __post_init__(self) -> None:
        if not self.segment_id or not self.camera_id or not self.stream_type:
            raise InvalidRecordingError("segment identifiers must not be empty")
        if not self.owner_node_id or not self.path:
            raise InvalidRecordingError("segment owner and path must not be empty")
        if self.epoch < 0:
            raise InvalidRecordingError("segment epoch must not be negative")
        if self.sequence < 1:
            raise InvalidRecordingError("segment sequence must be positive")
        values = (
            self.start_time,
            self.end_time,
            self.duration,
            self.created_at,
            self.updated_at,
        )
        if any(not math.isfinite(value) for value in values):
            raise InvalidRecordingError("segment timestamps must be finite")
        if self.end_time + _EPSILON < self.start_time:
            raise InvalidRecordingError("segment end_time precedes start_time")
        if self.duration < 0:
            raise InvalidRecordingError("segment duration must not be negative")
        if self.size_bytes < 0 or self.frame_count < 0:
            raise InvalidRecordingError("segment counters must not be negative")
        if self.first_frame_id is not None and self.first_frame_id < 0:
            raise InvalidRecordingError("segment frame ids must not be negative")
        if self.last_frame_id is not None and self.last_frame_id < 0:
            raise InvalidRecordingError("segment frame ids must not be negative")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS recording_segments (
    segment_id TEXT PRIMARY KEY,
    camera_id TEXT NOT NULL,
    stream_type TEXT NOT NULL,
    owner_node_id TEXT NOT NULL,
    epoch INTEGER NOT NULL,
    sequence INTEGER NOT NULL,
    path TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('active', 'sealed')),
    start_time REAL NOT NULL,
    end_time REAL NOT NULL,
    duration REAL NOT NULL,
    size_bytes INTEGER NOT NULL,
    frame_count INTEGER NOT NULL,
    first_frame_id INTEGER,
    last_frame_id INTEGER,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS recording_segments_path
    ON recording_segments(path);
CREATE UNIQUE INDEX IF NOT EXISTS recording_segments_owner_sequence
    ON recording_segments(owner_node_id, camera_id, stream_type, epoch, sequence);
CREATE UNIQUE INDEX IF NOT EXISTS recording_segments_active_camera_stream
    ON recording_segments(camera_id, stream_type)
    WHERE state = 'active';
CREATE INDEX IF NOT EXISTS recording_segments_camera_time
    ON recording_segments(camera_id, start_time, end_time);
CREATE INDEX IF NOT EXISTS recording_segments_owner_epoch
    ON recording_segments(owner_node_id, epoch);
"""


class LocalSegmentIndex:
    """SQLite-backed persistent index of active and sealed recording segments."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path).expanduser().resolve()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self._connection = sqlite3.connect(
            str(self._path),
            timeout=10.0,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        try:
            self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute("PRAGMA synchronous=NORMAL")
            self._connection.executescript(_SCHEMA)
        except Exception:
            self._connection.close()
            self._closed = True
            raise

    @property
    def path(self) -> Path:
        return self._path

    @property
    def closed(self) -> bool:
        return self._closed

    def insert_active(self, segment: RecordingSegment) -> None:
        """Persist a newly opened active segment."""
        if segment.state is not RecordingSegmentState.ACTIVE:
            raise InvalidRecordingError("only active segments can be inserted")
        with self._lock:
            self._ensure_open_locked()
            try:
                with self._connection:
                    self._connection.execute(
                        """
                        INSERT INTO recording_segments (
                            segment_id, camera_id, stream_type, owner_node_id,
                            epoch, sequence, path, state, start_time, end_time,
                            duration, size_bytes, frame_count, first_frame_id,
                            last_frame_id, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            segment.segment_id,
                            segment.camera_id,
                            segment.stream_type,
                            segment.owner_node_id,
                            segment.epoch,
                            segment.sequence,
                            segment.path,
                            segment.state.value,
                            segment.start_time,
                            segment.end_time,
                            segment.duration,
                            segment.size_bytes,
                            segment.frame_count,
                            segment.first_frame_id,
                            segment.last_frame_id,
                            segment.created_at,
                            segment.updated_at,
                        ),
                    )
            except sqlite3.IntegrityError as exc:
                raise DuplicateSegmentError(
                    f"recording segment {segment.segment_id!r} conflicts with existing state"
                ) from exc
            except sqlite3.Error as exc:
                raise RecordingIndexError("failed to insert recording segment") from exc

    def insert_sealed(self, segment: RecordingSegment) -> None:
        """Persist a segment that was completed and sealed externally."""
        if segment.state is not RecordingSegmentState.SEALED:
            raise InvalidRecordingError("only sealed segments can be inserted")
        with self._lock:
            self._ensure_open_locked()
            try:
                with self._connection:
                    self._connection.execute(
                        """
                        INSERT INTO recording_segments (
                            segment_id, camera_id, stream_type, owner_node_id,
                            epoch, sequence, path, state, start_time, end_time,
                            duration, size_bytes, frame_count, first_frame_id,
                            last_frame_id, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            segment.segment_id,
                            segment.camera_id,
                            segment.stream_type,
                            segment.owner_node_id,
                            segment.epoch,
                            segment.sequence,
                            segment.path,
                            segment.state.value,
                            segment.start_time,
                            segment.end_time,
                            segment.duration,
                            segment.size_bytes,
                            segment.frame_count,
                            segment.first_frame_id,
                            segment.last_frame_id,
                            segment.created_at,
                            segment.updated_at,
                        ),
                    )
            except sqlite3.IntegrityError as exc:
                raise DuplicateSegmentError(
                    f"recording segment {segment.segment_id!r} conflicts with existing state"
                ) from exc
            except sqlite3.Error as exc:
                raise RecordingIndexError(
                    "failed to insert sealed recording segment"
                ) from exc

    def update_active(self, segment: RecordingSegment) -> None:
        """Update mutable progress of an active segment."""
        if segment.state is not RecordingSegmentState.ACTIVE:
            raise InvalidRecordingError("only active segments can be updated")
        with self._lock:
            self._ensure_open_locked()
            try:
                with self._connection:
                    cursor = self._connection.execute(
                        """
                        UPDATE recording_segments
                        SET end_time = ?, duration = ?, size_bytes = ?,
                            frame_count = ?, first_frame_id = ?,
                            last_frame_id = ?, updated_at = ?
                        WHERE segment_id = ? AND state = 'active'
                        """,
                        (
                            segment.end_time,
                            segment.duration,
                            segment.size_bytes,
                            segment.frame_count,
                            segment.first_frame_id,
                            segment.last_frame_id,
                            segment.updated_at,
                            segment.segment_id,
                        ),
                    )
            except sqlite3.Error as exc:
                raise RecordingIndexError("failed to update recording segment") from exc
            if cursor.rowcount != 1:
                raise RecordingIndexError(
                    f"active recording segment {segment.segment_id!r} was not found"
                )

    def seal_segment(self, segment: RecordingSegment) -> None:
        """Persist the final state of a sealed segment."""
        if segment.state is not RecordingSegmentState.SEALED:
            raise InvalidRecordingError("only sealed segments can be finalized")
        with self._lock:
            self._ensure_open_locked()
            try:
                with self._connection:
                    cursor = self._connection.execute(
                        """
                        UPDATE recording_segments
                        SET state = 'sealed', end_time = ?, duration = ?,
                            size_bytes = ?, frame_count = ?,
                            first_frame_id = ?, last_frame_id = ?, updated_at = ?
                        WHERE segment_id = ? AND state = 'active'
                        """,
                        (
                            segment.end_time,
                            segment.duration,
                            segment.size_bytes,
                            segment.frame_count,
                            segment.first_frame_id,
                            segment.last_frame_id,
                            segment.updated_at,
                            segment.segment_id,
                        ),
                    )
            except sqlite3.Error as exc:
                raise RecordingIndexError("failed to seal recording segment") from exc
            if cursor.rowcount != 1:
                raise RecordingIndexError(
                    f"active recording segment {segment.segment_id!r} was not found"
                )

    def delete_all(self) -> int:
        """Delete all segment records and return the number removed."""
        with self._lock:
            self._ensure_open_locked()
            try:
                with self._connection:
                    cursor = self._connection.execute("DELETE FROM recording_segments")
            except sqlite3.Error as exc:
                raise RecordingIndexError(
                    "failed to delete recording segments"
                ) from exc
            return max(0, cursor.rowcount)

    def delete_segment(self, segment_id: str) -> bool:
        """Delete a segment record, used to discard empty crash orphans."""
        with self._lock:
            self._ensure_open_locked()
            try:
                with self._connection:
                    cursor = self._connection.execute(
                        "DELETE FROM recording_segments WHERE segment_id = ?",
                        (segment_id,),
                    )
            except sqlite3.Error as exc:
                raise RecordingIndexError("failed to delete recording segment") from exc
            return cursor.rowcount > 0

    def get(self, segment_id: str) -> RecordingSegment | None:
        """Return one segment by identifier."""
        with self._lock:
            self._ensure_open_locked()
            try:
                row = self._connection.execute(
                    "SELECT * FROM recording_segments WHERE segment_id = ?",
                    (segment_id,),
                ).fetchone()
            except sqlite3.Error as exc:
                raise RecordingIndexError("failed to read recording segment") from exc
        if row is None:
            return None
        return self._row_to_segment(row)

    def active_segments(self) -> tuple[RecordingSegment, ...]:
        return self.list_segments(state=RecordingSegmentState.ACTIVE)

    def active_segment(
        self, camera_id: str, stream_type: str = "main"
    ) -> RecordingSegment | None:
        with self._lock:
            self._ensure_open_locked()
            try:
                row = self._connection.execute(
                    """
                    SELECT * FROM recording_segments
                    WHERE camera_id = ? AND stream_type = ? AND state = 'active'
                    LIMIT 1
                    """,
                    (camera_id, stream_type),
                ).fetchone()
            except sqlite3.Error as exc:
                raise RecordingIndexError(
                    "failed to read active recording segment"
                ) from exc
        return None if row is None else self._row_to_segment(row)

    def next_sequence(self, camera_id: str, stream_type: str = "main") -> int:
        """Return the next segment sequence for a camera stream."""
        with self._lock:
            self._ensure_open_locked()
            try:
                row = self._connection.execute(
                    """
                    SELECT COALESCE(MAX(sequence), 0)
                    FROM recording_segments
                    WHERE camera_id = ? AND stream_type = ?
                    """,
                    (camera_id, stream_type),
                ).fetchone()
            except sqlite3.Error as exc:
                raise RecordingIndexError("failed to read segment sequence") from exc
        return int(row[0]) + 1 if row is not None else 1

    def list_segments(
        self,
        *,
        camera_id: str | None = None,
        stream_type: str | None = None,
        owner_node_id: str | None = None,
        epoch: int | None = None,
        state: RecordingSegmentState | None = None,
        start_time: float | None = None,
        end_time: float | None = None,
        limit: int | None = None,
    ) -> tuple[RecordingSegment, ...]:
        """Query segments ordered by start time and sequence.

        Time bounds use overlap semantics against ``[start_time, end_time)``.
        """
        if limit is not None and limit < 1:
            raise InvalidRecordingError("limit must be at least 1")
        if start_time is not None and not math.isfinite(start_time):
            raise InvalidRecordingError("start_time must be finite")
        if end_time is not None and not math.isfinite(end_time):
            raise InvalidRecordingError("end_time must be finite")
        if start_time is not None and end_time is not None and end_time < start_time:
            raise InvalidRecordingError("end_time must not precede start_time")

        clauses: list[str] = []
        parameters: list[object] = []
        if camera_id is not None:
            clauses.append("camera_id = ?")
            parameters.append(camera_id)
        if stream_type is not None:
            clauses.append("stream_type = ?")
            parameters.append(stream_type)
        if owner_node_id is not None:
            clauses.append("owner_node_id = ?")
            parameters.append(owner_node_id)
        if epoch is not None:
            clauses.append("epoch = ?")
            parameters.append(epoch)
        if state is not None:
            clauses.append("state = ?")
            parameters.append(state.value)
        if start_time is not None:
            clauses.append("end_time > ?")
            parameters.append(start_time)
        if end_time is not None:
            clauses.append("start_time < ?")
            parameters.append(end_time)

        query = "SELECT * FROM recording_segments"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY start_time ASC, sequence ASC, segment_id ASC"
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
                raise RecordingIndexError("failed to query recording segments") from exc
        return tuple(self._row_to_segment(row) for row in rows)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._connection.close()

    def __enter__(self) -> LocalSegmentIndex:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _ensure_open_locked(self) -> None:
        if self._closed:
            raise RecordingIndexError("recording segment index is closed")

    @staticmethod
    def _row_to_segment(row: sqlite3.Row) -> RecordingSegment:
        first_frame_id = row["first_frame_id"]
        last_frame_id = row["last_frame_id"]
        return RecordingSegment(
            segment_id=str(row["segment_id"]),
            camera_id=str(row["camera_id"]),
            stream_type=str(row["stream_type"]),
            owner_node_id=str(row["owner_node_id"]),
            epoch=int(row["epoch"]),
            sequence=int(row["sequence"]),
            path=str(row["path"]),
            state=RecordingSegmentState(str(row["state"])),
            start_time=float(row["start_time"]),
            end_time=float(row["end_time"]),
            duration=float(row["duration"]),
            size_bytes=int(row["size_bytes"]),
            frame_count=int(row["frame_count"]),
            first_frame_id=None if first_frame_id is None else int(first_frame_id),
            last_frame_id=None if last_frame_id is None else int(last_frame_id),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )


class RecordingSink(Protocol):
    """Storage backend used by the recording writer."""

    def open_segment(self, segment: RecordingSegment) -> None: ...

    def write_chunk(self, segment: RecordingSegment, data: bytes) -> None: ...

    def seal_segment(self, segment: RecordingSegment) -> int: ...

    def recover_segment(self, segment: RecordingSegment) -> int: ...

    def remove_segment(self, segment: RecordingSegment) -> None: ...

    def close(self) -> None: ...


class LocalFileRecordingSink:
    """Writes segment chunks to partial files and atomically seals them."""

    def __init__(self, root_dir: str | Path) -> None:
        self._root = Path(root_dir).expanduser().resolve()
        self._root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._handles: dict[str, BinaryIO] = {}
        self._closed = False

    @property
    def root_dir(self) -> Path:
        return self._root

    @property
    def closed(self) -> bool:
        return self._closed

    def open_segment(self, segment: RecordingSegment) -> None:
        final_path = self._resolve_path(segment)
        part_path = self._part_path(final_path)
        with self._lock:
            if self._closed:
                raise RecordingClosedError("recording sink is closed")
            if segment.segment_id in self._handles:
                raise InvalidRecordingError(
                    f"segment {segment.segment_id!r} is already open"
                )
            if final_path.exists() or part_path.exists():
                raise InvalidRecordingError(
                    f"segment file already exists for {segment.segment_id!r}"
                )
            final_path.parent.mkdir(parents=True, exist_ok=True)
            self._handles[segment.segment_id] = part_path.open("wb")

    def write_chunk(self, segment: RecordingSegment, data: bytes) -> None:
        with self._lock:
            if self._closed:
                raise RecordingClosedError("recording sink is closed")
            handle = self._handles.get(segment.segment_id)
            if handle is None:
                raise RecordingError(
                    f"segment {segment.segment_id!r} is not open for writing"
                )
            written = handle.write(data)
            if written != len(data):
                raise RecordingError(f"short write for segment {segment.segment_id!r}")
            handle.flush()

    def seal_segment(self, segment: RecordingSegment) -> int:
        final_path = self._resolve_path(segment)
        part_path = self._part_path(final_path)
        with self._lock:
            if self._closed:
                raise RecordingClosedError("recording sink is closed")
            handle = self._handles.pop(segment.segment_id, None)
            if handle is not None:
                try:
                    handle.flush()
                    os.fsync(handle.fileno())
                finally:
                    handle.close()
            elif not part_path.exists():
                if final_path.exists():
                    return final_path.stat().st_size
                raise RecordingError(
                    f"segment file is missing for {segment.segment_id!r}"
                )
            if final_path.exists():
                raise RecordingError(
                    f"final segment file already exists: {final_path.name}"
                )
            os.replace(part_path, final_path)
            return final_path.stat().st_size

    def recover_segment(self, segment: RecordingSegment) -> int:
        final_path = self._resolve_path(segment)
        part_path = self._part_path(final_path)
        with self._lock:
            if self._closed:
                raise RecordingClosedError("recording sink is closed")
            handle = self._handles.pop(segment.segment_id, None)
            if handle is not None:
                handle.close()
            if final_path.exists():
                part_path.unlink(missing_ok=True)
                return final_path.stat().st_size
            if not part_path.exists():
                return 0
            with part_path.open("ab") as raw:
                raw.flush()
                os.fsync(raw.fileno())
            os.replace(part_path, final_path)
            return final_path.stat().st_size

    def remove_segment(self, segment: RecordingSegment) -> None:
        final_path = self._resolve_path(segment)
        part_path = self._part_path(final_path)
        with self._lock:
            if self._closed:
                raise RecordingClosedError("recording sink is closed")
            handle = self._handles.pop(segment.segment_id, None)
            if handle is not None:
                handle.close()
            part_path.unlink(missing_ok=True)
            final_path.unlink(missing_ok=True)

    def adopt_segment(self, segment: RecordingSegment, source_path: str | Path) -> int:
        """Accept an externally completed file into the canonical segment path."""
        source = Path(source_path).expanduser().resolve()
        final_path = self._resolve_path(segment)
        part_path = self._part_path(final_path)
        with self._lock:
            if self._closed:
                raise RecordingClosedError("recording sink is closed")
            if not source.is_file():
                raise InvalidRecordingError(
                    f"source segment file does not exist: {source}"
                )
            if final_path.exists() or part_path.exists():
                raise InvalidRecordingError(
                    f"segment file already exists for {segment.segment_id!r}"
                )
            final_path.parent.mkdir(parents=True, exist_ok=True)
            if source == final_path:
                return final_path.stat().st_size
            try:
                os.replace(source, final_path)
            except OSError:
                import shutil

                shutil.copy2(source, part_path)
                os.replace(part_path, final_path)
                source.unlink(missing_ok=True)
            return final_path.stat().st_size

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for handle in self._handles.values():
                handle.close()
            self._handles.clear()

    def _resolve_path(self, segment: RecordingSegment) -> Path:
        candidate = (self._root / segment.path).resolve()
        if not candidate.is_relative_to(self._root):
            raise InvalidRecordingError(
                f"segment path escapes recordings directory: {segment.path!r}"
            )
        return candidate

    @staticmethod
    def _part_path(final_path: Path) -> Path:
        return final_path.with_name(final_path.name + ".part")


class RecordingWriter:
    """Node-level per-camera recording writer independent of analysis paths.

    Cameras write chunks independently. Segments rotate on configured time or
    byte boundaries, are atomically sealed into final files, and are indexed in
    a persistent SQLite index that includes owner node, lease epoch, and time
    boundaries. On startup, any active segments left by a crash are recovered
    and sealed before new recording starts.
    """

    def __init__(
        self,
        node_id: str,
        epoch: int,
        root_dir: str | Path,
        *,
        segment_seconds: float = 10.0,
        segment_bytes: int | None = None,
        index_path: str | Path | None = None,
        sink: RecordingSink | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not node_id or not node_id.strip():
            raise InvalidRecordingError("node_id must not be empty")
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 0:
            raise InvalidRecordingError("epoch must be a non-negative integer")
        if not math.isfinite(segment_seconds) or segment_seconds <= 0:
            raise InvalidRecordingError("segment_seconds must be positive and finite")
        if segment_bytes is not None and (
            isinstance(segment_bytes, bool)
            or not isinstance(segment_bytes, int)
            or segment_bytes < 1
        ):
            raise InvalidRecordingError("segment_bytes must be at least 1")
        if not callable(clock):
            raise InvalidRecordingError("clock must be callable")

        self._node_id = node_id
        self._epoch = epoch
        self._root_dir = Path(root_dir).expanduser().resolve()
        self._root_dir.mkdir(parents=True, exist_ok=True)
        self._segment_seconds = float(segment_seconds)
        self._segment_bytes = segment_bytes
        self._clock = clock
        self._lock = threading.RLock()
        self._active: dict[tuple[str, str], RecordingSegment] = {}
        self._camera_epochs: dict[str, int] = {}
        self._closed = False

        resolved_index_path = (
            self._root_dir / "segment-index.sqlite3"
            if index_path is None
            else Path(index_path).expanduser().resolve()
        )
        self._sink: RecordingSink = (
            LocalFileRecordingSink(self._root_dir) if sink is None else sink
        )
        try:
            self._index = LocalSegmentIndex(resolved_index_path)
        except Exception:
            self._sink.close()
            raise
        self._recovered_segments = self._recover_orphans()

    @property
    def node_id(self) -> str:
        return self._node_id

    @property
    def epoch(self) -> int:
        return self._epoch

    @property
    def root_dir(self) -> Path:
        return self._root_dir

    @property
    def index(self) -> LocalSegmentIndex:
        return self._index

    @property
    def recovered_segments(self) -> tuple[RecordingSegment, ...]:
        return self._recovered_segments

    @property
    def closed(self) -> bool:
        return self._closed

    def append_chunk(
        self,
        camera_id: str,
        data: bytes,
        *,
        timestamp: float | None = None,
        duration: float = 0.0,
        frame_id: int | None = None,
        stream_type: str = "main",
    ) -> RecordingSegment:
        """Append a chunk to a camera stream and rotate at segment boundaries."""
        self._validate_camera_stream(camera_id, stream_type)
        if len(data) == 0:
            raise InvalidRecordingError("recording chunk must not be empty")
        if not math.isfinite(duration) or duration < 0:
            raise InvalidRecordingError(
                "chunk duration must be non-negative and finite"
            )
        if duration > self._segment_seconds + _EPSILON:
            raise InvalidRecordingError("chunk duration exceeds segment_seconds")
        if self._segment_bytes is not None and len(data) > self._segment_bytes:
            raise InvalidRecordingError("chunk size exceeds segment_bytes")
        if frame_id is not None and frame_id < 0:
            raise InvalidRecordingError("frame_id must be non-negative")
        resolved_timestamp = self._resolve_timestamp(timestamp)

        with self._lock:
            self._ensure_open_locked()
            key = (camera_id, stream_type)
            active = self._active.get(key)
            if active is not None:
                if resolved_timestamp + _EPSILON < active.end_time:
                    raise InvalidRecordingError(
                        "chunk timestamp precedes active segment boundary"
                    )
                if self._should_rotate_locked(
                    active, resolved_timestamp, duration, len(data)
                ):
                    self._seal_active_locked(key, end_time=active.end_time)
                    active = None
            if active is None:
                active = self._open_active_locked(
                    camera_id,
                    stream_type,
                    resolved_timestamp,
                )

            self._sink.write_chunk(active, data)
            end_time = resolved_timestamp + duration
            first_frame_id = (
                frame_id if active.frame_count == 0 else active.first_frame_id
            )
            last_frame_id = frame_id if frame_id is not None else active.last_frame_id
            updated = replace(
                active,
                end_time=end_time,
                duration=end_time - active.start_time,
                size_bytes=active.size_bytes + len(data),
                frame_count=active.frame_count + 1,
                first_frame_id=first_frame_id,
                last_frame_id=last_frame_id,
                updated_at=self._clock(),
            )
            self._index.update_active(updated)
            self._active[key] = updated
            return updated

    def seal_segment(
        self,
        camera_id: str,
        stream_type: str = "main",
        *,
        end_time: float | None = None,
    ) -> RecordingSegment | None:
        """Seal one camera's active segment, or return None if none is active."""
        self._validate_camera_stream(camera_id, stream_type)
        if end_time is not None and not math.isfinite(end_time):
            raise InvalidRecordingError("end_time must be finite")
        with self._lock:
            self._ensure_open_locked()
            key = (camera_id, stream_type)
            active = self._active.get(key)
            if active is None:
                return None
            if end_time is not None:
                self._validate_end_time_locked(active, end_time)
            return self._seal_active_locked(key, end_time=end_time)

    def adopt_segment_file(
        self,
        camera_id: str,
        source_path: str | Path,
        *,
        start_time: float,
        end_time: float,
        stream_type: str = "main",
        frame_count: int = 0,
        first_frame_id: int | None = None,
        last_frame_id: int | None = None,
    ) -> RecordingSegment:
        """Adopt a completed segment file into the persistent local index."""
        self._validate_camera_stream(camera_id, stream_type)
        if (
            isinstance(start_time, bool)
            or not isinstance(start_time, (int, float))
            or not math.isfinite(start_time)
            or start_time < 0
        ):
            raise InvalidRecordingError(
                "start_time must be a non-negative finite number"
            )
        if (
            isinstance(end_time, bool)
            or not isinstance(end_time, (int, float))
            or not math.isfinite(end_time)
        ):
            raise InvalidRecordingError("end_time must be a finite number")
        if end_time + _EPSILON < start_time:
            raise InvalidRecordingError("end_time cannot precede start_time")
        if (
            isinstance(frame_count, bool)
            or not isinstance(frame_count, int)
            or frame_count < 0
        ):
            raise InvalidRecordingError("frame_count must be a non-negative integer")
        for value, name in (
            (first_frame_id, "first_frame_id"),
            (last_frame_id, "last_frame_id"),
        ):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise InvalidRecordingError(f"{name} must be a non-negative integer")
        source = Path(source_path).expanduser().resolve()
        if not source.is_file():
            raise InvalidRecordingError(f"segment file does not exist: {source}")
        if source.stat().st_size <= 0:
            raise InvalidRecordingError("segment file must not be empty")

        with self._lock:
            self._ensure_open_locked()
            if self._active.get((camera_id, stream_type)) is not None:
                raise InvalidRecordingError(
                    f"an active segment exists for {camera_id!r}/{stream_type!r}"
                )
            sequence = self._index.next_sequence(camera_id, stream_type)
            epoch = self._camera_epochs.get(camera_id, self._epoch)
            segment_id = (
                f"{self._node_id}:{camera_id}:{stream_type}:{epoch}:{sequence:06d}"
            )
            start_ms = round(float(start_time) * 1000)
            path = (
                f"{quote(self._node_id, safe='')}/{quote(camera_id, safe='')}/"
                f"{quote(stream_type, safe='')}/"
                f"{start_ms:013d}-{epoch}-{sequence:06d}.mp4"
            )
            now = self._clock()
            proposed = RecordingSegment(
                segment_id=segment_id,
                camera_id=camera_id,
                stream_type=stream_type,
                owner_node_id=self._node_id,
                epoch=epoch,
                sequence=sequence,
                path=path,
                state=RecordingSegmentState.SEALED,
                start_time=float(start_time),
                end_time=float(end_time),
                duration=max(0.0, float(end_time) - float(start_time)),
                size_bytes=source.stat().st_size,
                frame_count=frame_count,
                first_frame_id=first_frame_id,
                last_frame_id=last_frame_id,
                created_at=now,
                updated_at=now,
            )
            adopt = getattr(self._sink, "adopt_segment", None)
            if callable(adopt):
                size_bytes = int(adopt(proposed, source))
            else:
                adopted_data = source.read_bytes()
                self._sink.open_segment(proposed)
                try:
                    self._sink.write_chunk(proposed, adopted_data)
                    size_bytes = self._sink.seal_segment(proposed)
                except Exception:
                    self._sink.remove_segment(proposed)
                    raise
                source.unlink(missing_ok=True)
            segment = replace(proposed, size_bytes=size_bytes)
            try:
                self._index.insert_sealed(segment)
            except Exception:
                self._sink.remove_segment(segment)
                raise
            return segment

    def seal_all(
        self, *, end_time: float | None = None
    ) -> tuple[RecordingSegment, ...]:
        """Seal all active camera segments."""
        if end_time is not None and not math.isfinite(end_time):
            raise InvalidRecordingError("end_time must be finite")
        with self._lock:
            self._ensure_open_locked()
            return self._seal_all_locked(end_time=end_time)

    def reset_all_segments(self) -> RecordingResetResult:
        """Delete all managed recording files and index entries safely.

        Active segment handles are closed before deletion. The recording root
        and segment index database are preserved so new segments can be opened
        immediately after the reset.
        """
        with self._lock:
            self._ensure_open_locked()
            errors: list[str] = []
            files_deleted = 0
            bytes_reclaimed = 0
            skipped = 0

            indexed_segments = list(self._index.list_segments())
            segments_by_id = {
                segment.segment_id: segment for segment in indexed_segments
            }
            for active in self._active.values():
                segments_by_id.setdefault(active.segment_id, active)
            segments = list(segments_by_id.values())

            self._active.clear()
            for segment in segments:
                existing = self._existing_segment_files(segment)
                try:
                    self._sink.remove_segment(segment)
                except Exception:
                    errors.append("failed to remove recording segment files")
                    continue
                for path, size in existing:
                    if not path.exists():
                        files_deleted += 1
                        bytes_reclaimed += size

            protected = self._protected_paths()
            if self._root_dir.exists():
                for current, _dirs, names in os.walk(self._root_dir):
                    for name in names:
                        path = Path(current) / name
                        try:
                            resolved = path.resolve()
                        except OSError:
                            skipped += 1
                            errors.append("failed to resolve recording file")
                            continue
                        if resolved in protected:
                            continue
                        try:
                            size = path.stat().st_size
                        except FileNotFoundError:
                            continue
                        except OSError:
                            skipped += 1
                            errors.append("failed to inspect recording file")
                            continue
                        try:
                            path.unlink()
                        except FileNotFoundError:
                            continue
                        except OSError:
                            skipped += 1
                            errors.append("failed to delete recording file")
                            continue
                        files_deleted += 1
                        bytes_reclaimed += size

            removable_ids: list[str] = []
            for segment in segments:
                if self._segment_files_exist(segment):
                    skipped += 1
                else:
                    removable_ids.append(segment.segment_id)

            records_deleted = 0
            try:
                if len(removable_ids) == len(segments):
                    records_deleted = self._index.delete_all()
                else:
                    for segment_id in removable_ids:
                        if self._index.delete_segment(segment_id):
                            records_deleted += 1
            except Exception:
                errors.append("failed to clear recording segment index")

            error: str | None = None
            if errors:
                unique_errors = list(dict.fromkeys(errors))
                error = "; ".join(unique_errors)[:512]
            return RecordingResetResult(
                files_deleted=files_deleted,
                records_deleted=records_deleted,
                skipped=skipped,
                bytes_reclaimed=bytes_reclaimed,
                error=error,
            )

    def _existing_segment_files(
        self, segment: RecordingSegment
    ) -> list[tuple[Path, int]]:
        existing: list[tuple[Path, int]] = []
        for path in self._managed_segment_paths(segment):
            try:
                existing.append((path, path.stat().st_size))
            except FileNotFoundError:
                continue
            except OSError:
                continue
        return existing

    def _segment_files_exist(self, segment: RecordingSegment) -> bool:
        for path in self._managed_segment_paths(segment):
            if path.exists():
                return True
        return False

    def _managed_segment_paths(self, segment: RecordingSegment) -> tuple[Path, ...]:
        candidate = (self._root_dir / segment.path).resolve()
        if not candidate.is_relative_to(self._root_dir):
            return ()
        part = candidate.with_name(candidate.name + ".part")
        return (candidate, part)

    def _protected_paths(self) -> set[Path]:
        index_path = self._index.path
        protected = {index_path.resolve()}
        for suffix in ("-wal", "-shm", "-journal"):
            protected.add(Path(f"{index_path}{suffix}").resolve())
        return protected

    def change_epoch(
        self,
        epoch: int,
        *,
        owner_node_id: str | None = None,
    ) -> tuple[RecordingSegment, ...]:
        """Seal old-epoch segments before writing under a newer owner epoch."""
        if isinstance(epoch, bool) or not isinstance(epoch, int):
            raise InvalidRecordingError("epoch must be an integer")
        if owner_node_id is not None and (
            not owner_node_id or not owner_node_id.strip()
        ):
            raise InvalidRecordingError("owner_node_id must not be empty")
        with self._lock:
            self._ensure_open_locked()
            if epoch <= self._epoch:
                raise InvalidRecordingError(
                    "new epoch must be greater than the current epoch"
                )
            sealed = self._seal_all_locked()
            self._epoch = epoch
            if owner_node_id is not None:
                self._node_id = owner_node_id
            return sealed

    def set_camera_epoch(
        self,
        camera_id: str,
        epoch: int,
        *,
        owner_node_id: str | None = None,
    ) -> tuple[RecordingSegment, ...]:
        """Assign a per-camera fencing epoch, sealing prior active segments.

        Node-wide epoch remains the default for cameras without an override.
        The override is used when the next segment for ``camera_id`` opens, so
        migration can seal the old owner's segment and start the new owner's
        segment with the transferred lease epoch even on a shared writer.
        """
        self._validate_camera_stream(camera_id, "main")
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 0:
            raise InvalidRecordingError("epoch must be a non-negative integer")
        if owner_node_id is not None and (
            not owner_node_id or not owner_node_id.strip()
        ):
            raise InvalidRecordingError("owner_node_id must not be empty")
        with self._lock:
            self._ensure_open_locked()
            sealed: list[RecordingSegment] = []
            for key in sorted(self._active):
                if key[0] != camera_id:
                    continue
                sealed.append(self._seal_active_locked(key, end_time=None))
            self._camera_epochs[camera_id] = epoch
            if owner_node_id is not None:
                self._node_id = owner_node_id
            return tuple(sealed)

    def camera_epoch(self, camera_id: str) -> int:
        """Return the effective epoch for a camera's next segment."""
        self._validate_camera_stream(camera_id, "main")
        with self._lock:
            self._ensure_open_locked()
            return self._camera_epochs.get(camera_id, self._epoch)

    def active_segment(
        self,
        camera_id: str,
        stream_type: str = "main",
    ) -> RecordingSegment | None:
        self._validate_camera_stream(camera_id, stream_type)
        with self._lock:
            self._ensure_open_locked()
            return self._active.get((camera_id, stream_type))

    def active_segments(self) -> tuple[RecordingSegment, ...]:
        with self._lock:
            self._ensure_open_locked()
            return tuple(self._active[key] for key in sorted(self._active))

    def close(self) -> None:
        """Seal active segments and close the sink and segment index."""
        with self._lock:
            if self._closed:
                return
            try:
                self._seal_all_locked()
            finally:
                self._sink.close()
                self._index.close()
                self._closed = True

    def __enter__(self) -> RecordingWriter:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _recover_orphans(self) -> tuple[RecordingSegment, ...]:
        recovered: list[RecordingSegment] = []
        for segment in self._index.active_segments():
            actual_size = self._sink.recover_segment(segment)
            if actual_size == 0 and segment.frame_count == 0:
                self._sink.remove_segment(segment)
                self._index.delete_segment(segment.segment_id)
                continue
            end_time = segment.end_time
            if not math.isfinite(end_time) or end_time < segment.start_time:
                end_time = segment.start_time
            sealed = replace(
                segment,
                state=RecordingSegmentState.SEALED,
                end_time=end_time,
                duration=max(0.0, end_time - segment.start_time),
                size_bytes=actual_size,
                updated_at=self._clock(),
            )
            self._index.seal_segment(sealed)
            recovered.append(sealed)
        if recovered:
            logger.warning(
                "Recovered %s unsealed recording segments after restart",
                len(recovered),
            )
        return tuple(recovered)

    def _open_active_locked(
        self,
        camera_id: str,
        stream_type: str,
        start_time: float,
    ) -> RecordingSegment:
        sequence = self._index.next_sequence(camera_id, stream_type)
        epoch = self._camera_epochs.get(camera_id, self._epoch)
        segment_id = f"{self._node_id}:{camera_id}:{stream_type}:{epoch}:{sequence:06d}"
        safe_owner = quote(self._node_id, safe="")
        safe_camera = quote(camera_id, safe="")
        safe_stream = quote(stream_type, safe="")
        start_ms = round(start_time * 1000)
        path = (
            f"{safe_owner}/{safe_camera}/{safe_stream}/"
            f"{start_ms:013d}-{epoch}-{sequence:06d}.mp4"
        )
        now = self._clock()
        segment = RecordingSegment(
            segment_id=segment_id,
            camera_id=camera_id,
            stream_type=stream_type,
            owner_node_id=self._node_id,
            epoch=epoch,
            sequence=sequence,
            path=path,
            state=RecordingSegmentState.ACTIVE,
            start_time=start_time,
            end_time=start_time,
            duration=0.0,
            size_bytes=0,
            frame_count=0,
            first_frame_id=None,
            last_frame_id=None,
            created_at=now,
            updated_at=now,
        )
        self._sink.open_segment(segment)
        try:
            self._index.insert_active(segment)
        except Exception:
            self._sink.remove_segment(segment)
            raise
        return segment

    def _seal_active_locked(
        self,
        key: tuple[str, str],
        *,
        end_time: float | None,
    ) -> RecordingSegment:
        active = self._active[key]
        resolved_end = active.end_time if end_time is None else end_time
        self._validate_end_time_locked(active, resolved_end)
        size_bytes = self._sink.seal_segment(active)
        sealed = replace(
            active,
            state=RecordingSegmentState.SEALED,
            end_time=resolved_end,
            duration=max(0.0, resolved_end - active.start_time),
            size_bytes=size_bytes,
            updated_at=self._clock(),
        )
        self._index.seal_segment(sealed)
        del self._active[key]
        return sealed

    def _seal_all_locked(
        self,
        *,
        end_time: float | None = None,
    ) -> tuple[RecordingSegment, ...]:
        keys = sorted(self._active)
        if end_time is not None:
            for key in keys:
                self._validate_end_time_locked(self._active[key], end_time)
        return tuple(self._seal_active_locked(key, end_time=end_time) for key in keys)

    def _should_rotate_locked(
        self,
        active: RecordingSegment,
        timestamp: float,
        duration: float,
        incoming_bytes: int,
    ) -> bool:
        elapsed = timestamp - active.start_time
        if elapsed >= self._segment_seconds - _EPSILON:
            return True
        if timestamp + duration - active.start_time > self._segment_seconds + _EPSILON:
            return True
        if self._segment_bytes is not None:
            if active.size_bytes + incoming_bytes > self._segment_bytes:
                return True
        return False

    def _resolve_timestamp(self, timestamp: float | None) -> float:
        resolved = self._clock() if timestamp is None else timestamp
        if not math.isfinite(resolved) or resolved < 0:
            raise InvalidRecordingError(
                "chunk timestamp must be non-negative and finite"
            )
        return float(resolved)

    @staticmethod
    def _validate_end_time_locked(active: RecordingSegment, end_time: float) -> None:
        if not math.isfinite(end_time):
            raise InvalidRecordingError("end_time must be finite")
        if end_time + _EPSILON < active.end_time:
            raise InvalidRecordingError(
                "end_time cannot precede recorded segment boundary"
            )

    @staticmethod
    def _validate_camera_stream(camera_id: str, stream_type: str) -> None:
        if not camera_id or not camera_id.strip():
            raise InvalidRecordingError("camera_id must not be empty")
        if not stream_type or not stream_type.strip():
            raise InvalidRecordingError("stream_type must not be empty")

    def _ensure_open_locked(self) -> None:
        if self._closed:
            raise RecordingClosedError("recording writer is closed")
