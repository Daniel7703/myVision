"""Persistent bounded event outbox with sequence numbers and checkpoints."""

from __future__ import annotations

import json
import math
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any, cast


class OutboxError(RuntimeError):
    """Base error for persistent outbox operations."""


class OutboxClosedError(OutboxError):
    """Raised when using a closed outbox."""


class InvalidOutboxError(OutboxError, ValueError):
    """Raised when outbox input, identifiers, or payloads are invalid."""


class OutboxCapacityError(OutboxError):
    """Base error for bounded outbox capacity failures."""


class OutboxBackpressureError(OutboxCapacityError):
    """Raised when the outbox is full and backpressure is configured."""


class OutboxNotFoundError(OutboxError, LookupError):
    """Raised when an outbox record does not exist."""


class OutboxOverflowPolicy(str, Enum):
    """Behavior when enqueueing would exceed configured outbox capacity."""

    BACKPRESSURE = "backpressure"
    DROP_LOWEST_PRIORITY = "drop_lowest_priority"


_COUNTER_NAMES = (
    "enqueued_total",
    "acknowledged_total",
    "dropped_total",
    "backpressure_total",
    "failure_total",
)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS scale_outbox_items (
    sequence INTEGER PRIMARY KEY,
    item_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    payload_json TEXT NOT NULL,
    priority INTEGER NOT NULL,
    size_bytes INTEGER NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT
);
CREATE INDEX IF NOT EXISTS idx_scale_outbox_priority
    ON scale_outbox_items(priority ASC, sequence ASC);
CREATE INDEX IF NOT EXISTS idx_scale_outbox_kind
    ON scale_outbox_items(kind, sequence);

CREATE TABLE IF NOT EXISTS scale_outbox_checkpoints (
    name TEXT PRIMARY KEY,
    sequence INTEGER NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS scale_outbox_counters (
    name TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS scale_outbox_failures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sequence INTEGER,
    error TEXT NOT NULL,
    occurred_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS scale_outbox_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _validate_identifier(value: object, name: str, max_length: int = 128) -> str:
    if not isinstance(value, str):
        raise InvalidOutboxError(f"{name} must be a string")
    if not value or value != value.strip():
        raise InvalidOutboxError(
            f"{name} must be non-empty without surrounding whitespace"
        )
    if len(value) > max_length:
        raise InvalidOutboxError(f"{name} is too long")
    if any(ord(character) < 32 for character in value):
        raise InvalidOutboxError(f"{name} contains invalid characters")
    return value


def _validate_priority(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidOutboxError("priority must be an integer")
    return value


def _validate_sequence(value: object, name: str = "sequence") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InvalidOutboxError(f"{name} must be a non-negative integer")
    return value


def _validate_positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise InvalidOutboxError(f"{name} must be a positive integer")
    return value


def _validate_clock(clock: object) -> None:
    if not callable(clock):
        raise InvalidOutboxError("clock must be callable")


def _validate_overflow_policy(value: object) -> OutboxOverflowPolicy:
    if isinstance(value, OutboxOverflowPolicy):
        return value
    if isinstance(value, str):
        try:
            return OutboxOverflowPolicy(value)
        except ValueError as err:
            raise InvalidOutboxError(f"unsupported overflow policy: {value}") from err
    raise InvalidOutboxError("overflow_policy must be an OutboxOverflowPolicy")


def _serialize_payload(
    payload: object,
) -> tuple[dict[str, Any], str, int]:
    if not isinstance(payload, Mapping):
        raise InvalidOutboxError("payload must be a mapping")
    try:
        plain = dict(payload)
        encoded = json.dumps(
            plain,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
            ensure_ascii=False,
        )
        normalized = json.loads(encoded)
    except (TypeError, ValueError) as err:
        raise InvalidOutboxError("payload must be JSON serializable") from err
    if not isinstance(normalized, dict):
        raise InvalidOutboxError("payload must serialize to a JSON object")
    return cast(dict[str, Any], normalized), encoded, len(encoded.encode("utf-8"))


@dataclass(frozen=True, slots=True)
class OutboxRecord:
    """One durable pending outbox record."""

    sequence: int
    item_id: str
    kind: str
    idempotency_key: str
    payload: dict[str, Any]
    priority: int
    size_bytes: int
    created_at: float
    updated_at: float
    attempts: int = 0
    last_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequence": self.sequence,
            "item_id": self.item_id,
            "kind": self.kind,
            "idempotency_key": self.idempotency_key,
            "payload": dict(self.payload),
            "priority": self.priority,
            "size_bytes": self.size_bytes,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "attempts": self.attempts,
            "last_error": self.last_error,
        }


@dataclass(frozen=True, slots=True)
class OutboxCheckpoint:
    """Durable acknowledgment checkpoint for a named consumer stream."""

    name: str
    sequence: int
    updated_at: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "sequence": self.sequence,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True, slots=True)
class OutboxFailure:
    """Recorded outbox delivery or persistence failure."""

    id: int
    sequence: int | None
    error: str
    occurred_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "sequence": self.sequence,
            "error": self.error,
            "occurred_at": self.occurred_at,
        }


@dataclass(frozen=True, slots=True)
class OutboxMetrics:
    """Observable counters and capacity status for an outbox."""

    enqueued_total: int
    acknowledged_total: int
    dropped_total: int
    failure_total: int
    backpressure_total: int
    pending_count: int
    pending_bytes: int
    latest_sequence: int
    checkpoint_name: str
    checkpoint_sequence: int
    max_records: int
    max_bytes: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "enqueued_total": self.enqueued_total,
            "acknowledged_total": self.acknowledged_total,
            "dropped_total": self.dropped_total,
            "failure_total": self.failure_total,
            "backpressure_total": self.backpressure_total,
            "pending_count": self.pending_count,
            "pending_bytes": self.pending_bytes,
            "latest_sequence": self.latest_sequence,
            "checkpoint_name": self.checkpoint_name,
            "checkpoint_sequence": self.checkpoint_sequence,
            "max_records": self.max_records,
            "max_bytes": self.max_bytes,
        }


class EventOutbox:
    """SQLite-backed persistent outbox for edge events and metadata.

    Pending records are written before delivery, survive process restarts, and
    are deleted only after a cumulative acknowledgment checkpoint is recorded.
    When capacity is reached the configured overflow policy either applies
    backpressure (raising or waiting) or evicts the lowest-priority record.
    """

    def __init__(
        self,
        path: str | os.PathLike[str] = ":memory:",
        *,
        clock: Any = time.time,
        max_records: int = 10000,
        max_bytes: int | None = None,
        overflow_policy: OutboxOverflowPolicy | str = (
            OutboxOverflowPolicy.BACKPRESSURE
        ),
    ) -> None:
        _validate_clock(clock)
        max_records = _validate_positive_int(max_records, "max_records")
        if max_bytes is not None:
            max_bytes = _validate_positive_int(max_bytes, "max_bytes")
        policy = _validate_overflow_policy(overflow_policy)

        self._path = os.fspath(path)
        if self._path != ":memory:" and not self._path.startswith("file:"):
            parent = os.path.dirname(os.path.abspath(self._path))
            os.makedirs(parent, exist_ok=True)
        self._clock = clock
        self._max_records = max_records
        self._max_bytes = max_bytes
        self._overflow_policy = policy
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._closed = False
        self._connection = sqlite3.connect(
            self._path,
            check_same_thread=False,
            timeout=5.0,
        )
        self._connection.row_factory = sqlite3.Row
        try:
            with self._condition:
                self._connection.execute("PRAGMA busy_timeout = 5000")
                if self._path != ":memory:" and not self._path.startswith("file:"):
                    self._connection.execute("PRAGMA journal_mode = WAL")
                self._connection.execute("PRAGMA synchronous = NORMAL")
                self._connection.executescript(_SCHEMA)
                self._connection.execute(
                    """
                    INSERT OR IGNORE INTO scale_outbox_meta (key, value)
                    VALUES ('latest_sequence', '0')
                    """
                )
                for counter in _COUNTER_NAMES:
                    self._connection.execute(
                        """
                        INSERT OR IGNORE INTO scale_outbox_counters (name, value)
                        VALUES (?, 0)
                        """,
                        (counter,),
                    )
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

    @property
    def max_records(self) -> int:
        return self._max_records

    @property
    def max_bytes(self) -> int | None:
        return self._max_bytes

    @property
    def overflow_policy(self) -> OutboxOverflowPolicy:
        return self._overflow_policy

    def enqueue(
        self,
        kind: str,
        payload: Mapping[str, Any],
        *,
        item_id: str | None = None,
        idempotency_key: str | None = None,
        priority: int = 0,
        now: float | None = None,
        wait_timeout: float | None = None,
    ) -> OutboxRecord | None:
        """Persist one pending item and return its record.

        Returns the existing record when a pending record already has the same
        idempotency key. Returns ``None`` only when the drop-lowest-priority
        policy discards the incoming item because it has insufficient priority.
        """
        kind = _validate_identifier(kind, "kind", max_length=64)
        resolved_item_id = (
            str(uuid.uuid4())
            if item_id is None
            else _validate_identifier(item_id, "item_id", max_length=256)
        )
        resolved_idempotency_key = (
            resolved_item_id
            if idempotency_key is None
            else _validate_identifier(
                idempotency_key, "idempotency_key", max_length=256
            )
        )
        priority = _validate_priority(priority)
        normalized_payload, encoded, size_bytes = _serialize_payload(payload)
        if wait_timeout is not None:
            if (
                isinstance(wait_timeout, bool)
                or not isinstance(wait_timeout, (int, float))
                or not math.isfinite(float(wait_timeout))
                or float(wait_timeout) < 0.0
            ):
                raise InvalidOutboxError("wait_timeout must be finite and non-negative")
            wait_timeout = float(wait_timeout)
        initial_timestamp = self._timestamp(now)

        with self._condition:
            self._ensure_open_locked()
            existing = self._select_by_idempotency_locked(resolved_idempotency_key)
            if existing is not None:
                return existing

            item_too_large = (
                self._max_bytes is not None and size_bytes > self._max_bytes
            )
            if self._overflow_policy is OutboxOverflowPolicy.DROP_LOWEST_PRIORITY:
                if item_too_large:
                    self._increment_counter_locked("dropped_total")
                    self._connection.commit()
                    return None
            else:
                if item_too_large:
                    self._increment_counter_locked("backpressure_total")
                    self._connection.commit()
                    raise OutboxBackpressureError(
                        "outbox item exceeds configured max_bytes capacity"
                    )
                deadline = (
                    None if wait_timeout is None else time.monotonic() + wait_timeout
                )
                while not self._has_space_locked(size_bytes):
                    if deadline is None:
                        self._increment_counter_locked("backpressure_total")
                        self._connection.commit()
                        raise OutboxBackpressureError("outbox capacity is full")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0.0:
                        self._increment_counter_locked("backpressure_total")
                        self._connection.commit()
                        raise OutboxBackpressureError("outbox capacity is full")
                    self._condition.wait(remaining)
                    self._ensure_open_locked()
                timestamp = self._timestamp(now)
                record = self._insert_record_locked(
                    item_id=resolved_item_id,
                    kind=kind,
                    idempotency_key=resolved_idempotency_key,
                    payload_json=encoded,
                    payload=normalized_payload,
                    priority=priority,
                    size_bytes=size_bytes,
                    timestamp=timestamp,
                )
                self._connection.commit()
                self._condition.notify_all()
                return record

            timestamp = initial_timestamp if now is not None else self._timestamp(now)
            inserted = self._insert_record_locked(
                item_id=resolved_item_id,
                kind=kind,
                idempotency_key=resolved_idempotency_key,
                payload_json=encoded,
                payload=normalized_payload,
                priority=priority,
                size_bytes=size_bytes,
                timestamp=timestamp,
            )
            dropped_new = False
            while not self._within_limits_locked():
                victim = self._connection.execute(
                    """
                    SELECT sequence FROM scale_outbox_items
                    ORDER BY priority ASC, sequence ASC LIMIT 1
                    """
                ).fetchone()
                if victim is None:
                    break
                victim_sequence = int(victim["sequence"])
                self._connection.execute(
                    "DELETE FROM scale_outbox_items WHERE sequence = ?",
                    (victim_sequence,),
                )
                self._increment_counter_locked("dropped_total")
                if victim_sequence == inserted.sequence:
                    dropped_new = True
            self._connection.commit()
            self._condition.notify_all()
            return None if dropped_new else inserted

    def peek(
        self,
        limit: int = 100,
        *,
        after_sequence: int = 0,
        kinds: Iterable[str] | None = None,
    ) -> tuple[OutboxRecord, ...]:
        """Return pending records in sequence order."""
        limit = _validate_positive_int(limit, "limit")
        after_sequence = _validate_sequence(after_sequence, "after_sequence")
        resolved_kinds: tuple[str, ...] | None = None
        if kinds is not None:
            if isinstance(kinds, (str, bytes)):
                raise InvalidOutboxError("kinds must be an iterable of strings")
            resolved_kinds = tuple(
                sorted(
                    {
                        _validate_identifier(kind, "kind", max_length=64)
                        for kind in kinds
                    }
                )
            )
            if not resolved_kinds:
                return ()
        with self._lock:
            self._ensure_open_locked()
            query = "SELECT * FROM scale_outbox_items WHERE sequence > ?"
            params: list[Any] = [after_sequence]
            if resolved_kinds:
                placeholders = ",".join("?" for _ in resolved_kinds)
                query += f" AND kind IN ({placeholders})"
                params.extend(resolved_kinds)
            query += " ORDER BY sequence ASC LIMIT ?"
            params.append(limit)
            rows = cast(
                list[sqlite3.Row],
                self._connection.execute(query, params).fetchall(),
            )
            return tuple(self._record_from_row(row) for row in rows)

    def next_batch(
        self,
        limit: int = 100,
        *,
        checkpoint: str = "default",
        kinds: Iterable[str] | None = None,
    ) -> tuple[OutboxRecord, ...]:
        """Return pending records after a named checkpoint."""
        checkpoint = _validate_identifier(checkpoint, "checkpoint", max_length=128)
        limit = _validate_positive_int(limit, "limit")
        with self._lock:
            self._ensure_open_locked()
            current = self._load_checkpoint_locked(checkpoint)
            return self.peek(
                limit,
                after_sequence=current.sequence,
                kinds=kinds,
            )

    def get(self, sequence: int) -> OutboxRecord | None:
        sequence = _validate_positive_int(sequence, "sequence")
        with self._lock:
            self._ensure_open_locked()
            row = self._connection.execute(
                "SELECT * FROM scale_outbox_items WHERE sequence = ?",
                (sequence,),
            ).fetchone()
            return None if row is None else self._record_from_row(row)

    def load_checkpoint(self, name: str = "default") -> OutboxCheckpoint:
        name = _validate_identifier(name, "checkpoint", max_length=128)
        with self._lock:
            self._ensure_open_locked()
            return self._load_checkpoint_locked(name)

    checkpoint = load_checkpoint

    def acknowledge(
        self,
        sequence: int,
        *,
        checkpoint: str = "default",
        now: float | None = None,
    ) -> int:
        """Cumulatively clear records through sequence and advance checkpoint."""
        sequence = _validate_sequence(sequence)
        checkpoint = _validate_identifier(checkpoint, "checkpoint", max_length=128)
        timestamp = self._timestamp(now)
        with self._condition:
            self._ensure_open_locked()
            latest = self._latest_sequence_locked()
            if sequence > latest:
                raise InvalidOutboxError(
                    "acknowledged sequence cannot exceed latest sequence"
                )
            cursor = self._connection.execute(
                "DELETE FROM scale_outbox_items WHERE sequence <= ?",
                (sequence,),
            )
            deleted = max(0, int(cursor.rowcount))
            if deleted:
                self._increment_counter_locked("acknowledged_total", delta=deleted)
            if sequence > 0:
                existing = self._connection.execute(
                    "SELECT * FROM scale_outbox_checkpoints WHERE name = ?",
                    (checkpoint,),
                ).fetchone()
                if existing is None or sequence > int(existing["sequence"]):
                    self._connection.execute(
                        """
                        INSERT INTO scale_outbox_checkpoints (
                            name, sequence, updated_at
                        ) VALUES (?, ?, ?)
                        ON CONFLICT(name) DO UPDATE SET
                            sequence = excluded.sequence,
                            updated_at = excluded.updated_at
                        """,
                        (checkpoint, sequence, timestamp),
                    )
            self._connection.commit()
            if deleted:
                self._condition.notify_all()
            return deleted

    def mark_attempt(
        self,
        sequence: int,
        *,
        now: float | None = None,
    ) -> OutboxRecord:
        """Increment the delivery attempt counter for a pending record."""
        sequence = _validate_positive_int(sequence, "sequence")
        timestamp = self._timestamp(now)
        with self._lock:
            self._ensure_open_locked()
            record = self._require_record_locked(sequence)
            self._connection.execute(
                """
                UPDATE scale_outbox_items
                SET attempts = attempts + 1, updated_at = ?
                WHERE sequence = ?
                """,
                (timestamp, sequence),
            )
            self._connection.commit()
            return self._require_record_locked(record.sequence)

    def record_failure(
        self,
        error: str,
        *,
        sequence: int | None = None,
        now: float | None = None,
    ) -> OutboxFailure:
        """Persist a failure event and increment the failure metric."""
        if (
            not isinstance(error, str)
            or not error.strip()
            or len(error) > 1024
            or any(ord(character) < 32 for character in error)
        ):
            raise InvalidOutboxError("error must be a non-empty printable string")
        if sequence is not None:
            sequence = _validate_positive_int(sequence, "sequence")
        timestamp = self._timestamp(now)
        with self._lock:
            self._ensure_open_locked()
            if sequence is not None:
                self._require_record_locked(sequence)
                self._connection.execute(
                    """
                    UPDATE scale_outbox_items
                    SET attempts = attempts + 1, last_error = ?, updated_at = ?
                    WHERE sequence = ?
                    """,
                    (error, timestamp, sequence),
                )
            cursor = self._connection.execute(
                """
                INSERT INTO scale_outbox_failures (sequence, error, occurred_at)
                VALUES (?, ?, ?)
                """,
                (sequence, error, timestamp),
            )
            failure_id = cursor.lastrowid
            if failure_id is None:
                raise OutboxError("failed to persist outbox failure")
            self._increment_counter_locked("failure_total")
            self._connection.commit()
            return OutboxFailure(
                id=int(failure_id),
                sequence=sequence,
                error=error,
                occurred_at=timestamp,
            )

    def list_failures(self, limit: int | None = None) -> list[OutboxFailure]:
        if limit is not None:
            limit = _validate_positive_int(limit, "limit")
        with self._lock:
            self._ensure_open_locked()
            query = "SELECT * FROM scale_outbox_failures ORDER BY id DESC"
            params: list[Any] = []
            if limit is not None:
                query += " LIMIT ?"
                params.append(limit)
            rows = cast(
                list[sqlite3.Row],
                self._connection.execute(query, params).fetchall(),
            )
            return [
                OutboxFailure(
                    id=int(row["id"]),
                    sequence=(
                        None if row["sequence"] is None else int(row["sequence"])
                    ),
                    error=str(row["error"]),
                    occurred_at=float(row["occurred_at"]),
                )
                for row in rows
            ]

    def delete_by_kinds(self, kinds: Iterable[str]) -> int:
        """Delete pending records matching any kind and return the count."""
        return self._delete_matching("kind", kinds, max_length=64)

    def delete_by_item_ids(self, item_ids: Iterable[str]) -> int:
        """Delete pending records matching any item id and return the count."""
        return self._delete_matching("item_id", item_ids, max_length=256)

    def delete_by_idempotency_keys(self, keys: Iterable[str]) -> int:
        """Delete pending records matching any idempotency key."""
        return self._delete_matching("idempotency_key", keys, max_length=256)

    def metrics(self, checkpoint: str = "default") -> OutboxMetrics:
        checkpoint = _validate_identifier(checkpoint, "checkpoint", max_length=128)
        with self._lock:
            self._ensure_open_locked()
            counters = {
                str(row["name"]): int(row["value"])
                for row in cast(
                    list[sqlite3.Row],
                    self._connection.execute(
                        "SELECT name, value FROM scale_outbox_counters"
                    ).fetchall(),
                )
            }
            pending_count, pending_bytes = self._pending_count_bytes_locked()
            current = self._load_checkpoint_locked(checkpoint)
            return OutboxMetrics(
                enqueued_total=counters.get("enqueued_total", 0),
                acknowledged_total=counters.get("acknowledged_total", 0),
                dropped_total=counters.get("dropped_total", 0),
                failure_total=counters.get("failure_total", 0),
                backpressure_total=counters.get("backpressure_total", 0),
                pending_count=pending_count,
                pending_bytes=pending_bytes,
                latest_sequence=self._latest_sequence_locked(),
                checkpoint_name=checkpoint,
                checkpoint_sequence=current.sequence,
                max_records=self._max_records,
                max_bytes=self._max_bytes,
            )

    stats = metrics

    def close(self) -> None:
        with self._condition:
            if self._closed:
                return
            self._closed = True
            self._connection.close()
            self._condition.notify_all()

    def __enter__(self) -> EventOutbox:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _delete_matching(
        self, column: str, values: Iterable[str], *, max_length: int
    ) -> int:
        if isinstance(values, (str, bytes)):
            raise InvalidOutboxError(f"{column} values must be an iterable of strings")
        validated = tuple(
            sorted(
                {
                    _validate_identifier(value, column, max_length=max_length)
                    for value in values
                }
            )
        )
        if not validated:
            return 0
        placeholders = ",".join("?" for _ in validated)
        with self._condition:
            self._ensure_open_locked()
            cursor = self._connection.execute(
                f"DELETE FROM scale_outbox_items WHERE {column} IN ({placeholders})",
                validated,
            )
            deleted = max(0, int(cursor.rowcount))
            self._connection.commit()
            if deleted:
                self._condition.notify_all()
            return deleted

    def _ensure_open_locked(self) -> None:
        if self._closed:
            raise OutboxClosedError("outbox is closed")

    def _timestamp(self, now: float | None) -> float:
        value = self._clock() if now is None else now
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise InvalidOutboxError("timestamp must be a number")
        timestamp = float(value)
        if not math.isfinite(timestamp) or timestamp < 0.0:
            raise InvalidOutboxError("timestamp must be finite and non-negative")
        return timestamp

    def _latest_sequence_locked(self) -> int:
        row = self._connection.execute(
            "SELECT value FROM scale_outbox_meta WHERE key = 'latest_sequence'"
        ).fetchone()
        if row is None:
            return 0
        try:
            return int(str(row["value"]))
        except ValueError as err:
            raise OutboxError("corrupt latest sequence metadata") from err

    def _set_latest_sequence_locked(self, sequence: int) -> None:
        self._connection.execute(
            """
            INSERT INTO scale_outbox_meta (key, value)
            VALUES ('latest_sequence', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (str(sequence),),
        )

    def _increment_counter_locked(self, name: str, delta: int = 1) -> None:
        self._connection.execute(
            "UPDATE scale_outbox_counters SET value = value + ? WHERE name = ?",
            (delta, name),
        )

    def _pending_count_bytes_locked(self) -> tuple[int, int]:
        row = self._connection.execute(
            """
            SELECT COUNT(*) AS count, COALESCE(SUM(size_bytes), 0) AS bytes
            FROM scale_outbox_items
            """
        ).fetchone()
        if row is None:
            return 0, 0
        return int(row["count"]), int(row["bytes"])

    def _has_space_locked(self, size_bytes: int) -> bool:
        count, total_bytes = self._pending_count_bytes_locked()
        if count + 1 > self._max_records:
            return False
        return not (
            self._max_bytes is not None and total_bytes + size_bytes > self._max_bytes
        )

    def _within_limits_locked(self) -> bool:
        count, total_bytes = self._pending_count_bytes_locked()
        if count > self._max_records:
            return False
        return not (self._max_bytes is not None and total_bytes > self._max_bytes)

    def _insert_record_locked(
        self,
        *,
        item_id: str,
        kind: str,
        idempotency_key: str,
        payload_json: str,
        payload: dict[str, Any],
        priority: int,
        size_bytes: int,
        timestamp: float,
    ) -> OutboxRecord:
        sequence = self._latest_sequence_locked() + 1
        self._set_latest_sequence_locked(sequence)
        self._connection.execute(
            """
            INSERT INTO scale_outbox_items (
                sequence, item_id, kind, idempotency_key, payload_json,
                priority, size_bytes, created_at, updated_at, attempts
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                sequence,
                item_id,
                kind,
                idempotency_key,
                payload_json,
                priority,
                size_bytes,
                timestamp,
                timestamp,
            ),
        )
        self._increment_counter_locked("enqueued_total")
        return OutboxRecord(
            sequence=sequence,
            item_id=item_id,
            kind=kind,
            idempotency_key=idempotency_key,
            payload=payload,
            priority=priority,
            size_bytes=size_bytes,
            created_at=timestamp,
            updated_at=timestamp,
            attempts=0,
            last_error=None,
        )

    def _select_by_idempotency_locked(
        self, idempotency_key: str
    ) -> OutboxRecord | None:
        row = self._connection.execute(
            "SELECT * FROM scale_outbox_items WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        return None if row is None else self._record_from_row(row)

    def _require_record_locked(self, sequence: int) -> OutboxRecord:
        row = self._connection.execute(
            "SELECT * FROM scale_outbox_items WHERE sequence = ?",
            (sequence,),
        ).fetchone()
        if row is None:
            raise OutboxNotFoundError(f"outbox record not found: {sequence}")
        return self._record_from_row(row)

    def _load_checkpoint_locked(self, name: str) -> OutboxCheckpoint:
        row = self._connection.execute(
            "SELECT * FROM scale_outbox_checkpoints WHERE name = ?",
            (name,),
        ).fetchone()
        if row is None:
            return OutboxCheckpoint(name=name, sequence=0, updated_at=None)
        return OutboxCheckpoint(
            name=str(row["name"]),
            sequence=int(row["sequence"]),
            updated_at=float(row["updated_at"]),
        )

    @staticmethod
    def _record_from_row(row: sqlite3.Row) -> OutboxRecord:
        try:
            payload = json.loads(str(row["payload_json"]))
        except (TypeError, ValueError) as err:
            raise OutboxError("corrupt outbox payload") from err
        if not isinstance(payload, dict):
            raise OutboxError("corrupt outbox payload")
        return OutboxRecord(
            sequence=int(row["sequence"]),
            item_id=str(row["item_id"]),
            kind=str(row["kind"]),
            idempotency_key=str(row["idempotency_key"]),
            payload=cast(dict[str, Any], payload),
            priority=int(row["priority"]),
            size_bytes=int(row["size_bytes"]),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            attempts=int(row["attempts"]),
            last_error=(None if row["last_error"] is None else str(row["last_error"])),
        )


Outbox = EventOutbox
