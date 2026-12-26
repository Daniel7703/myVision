"""Persistent idempotent batch ingest for center-side outbox delivery."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, cast


class IngestError(RuntimeError):
    """Base error for batch ingest operations."""


class IngestClosedError(IngestError):
    """Raised when using a closed batch ingestor."""


class InvalidIngestError(IngestError, ValueError):
    """Raised when a batch or item is malformed."""


class IngestItemKind(str, Enum):
    EVENT = "event"
    RECORDING_INDEX = "recording_index"
    SNAPSHOT_INDEX = "snapshot_index"
    VECTOR = "vector"


class IngestItemStatus(str, Enum):
    APPLIED = "applied"
    DUPLICATE = "duplicate"
    FAILED = "failed"


class BatchIngestStatus(str, Enum):
    APPLIED = "applied"
    DUPLICATE = "duplicate"
    PARTIAL_FAILURE = "partial_failure"
    FAILED = "failed"


_KIND_ALIASES = {
    "event": IngestItemKind.EVENT,
    "events": IngestItemKind.EVENT,
    "recording_index": IngestItemKind.RECORDING_INDEX,
    "recording_segment": IngestItemKind.RECORDING_INDEX,
    "recording_segments": IngestItemKind.RECORDING_INDEX,
    "recording": IngestItemKind.RECORDING_INDEX,
    "segment": IngestItemKind.RECORDING_INDEX,
    "snapshot_index": IngestItemKind.SNAPSHOT_INDEX,
    "snapshot": IngestItemKind.SNAPSHOT_INDEX,
    "snapshots": IngestItemKind.SNAPSHOT_INDEX,
    "vector": IngestItemKind.VECTOR,
    "vectors": IngestItemKind.VECTOR,
    "vector_record": IngestItemKind.VECTOR,
    "vector_records": IngestItemKind.VECTOR,
    "event_vector": IngestItemKind.VECTOR,
    "event_vectors": IngestItemKind.VECTOR,
}

_CANONICAL_KINDS = tuple(kind.value for kind in IngestItemKind)


def _validate_clock(clock: Callable[[], float]) -> None:
    if not callable(clock):
        raise InvalidIngestError("clock must be callable")


def _timestamp(value: object, name: str = "timestamp") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidIngestError(f"{name} must be a number")
    timestamp = float(value)
    if not math.isfinite(timestamp) or timestamp < 0.0:
        raise InvalidIngestError(f"{name} must be finite and non-negative")
    return timestamp


def _validate_token(value: object, name: str, *, max_length: int = 128) -> str:
    if not isinstance(value, str):
        raise InvalidIngestError(f"{name} must be a string")
    if not value or value != value.strip():
        raise InvalidIngestError(
            f"{name} must be non-empty without surrounding whitespace"
        )
    if len(value) > max_length:
        raise InvalidIngestError(f"{name} is too long")
    if any(character.isspace() or ord(character) < 32 for character in value):
        raise InvalidIngestError(f"{name} contains invalid characters")
    return value


def _normalize_kind(value: object) -> IngestItemKind:
    if isinstance(value, IngestItemKind):
        return value
    if not isinstance(value, str):
        raise InvalidIngestError("item kind must be a string")
    normalized = value.strip().lower()
    kind = _KIND_ALIASES.get(normalized)
    if kind is None:
        raise InvalidIngestError(f"unsupported item kind: {value!r}")
    return kind


def _parse_sequence(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InvalidIngestError("sequence must be a non-negative integer")
    return value


def _canonical_payload(payload: object) -> tuple[dict[str, Any], str, str]:
    if not isinstance(payload, Mapping):
        raise InvalidIngestError("item payload must be a mapping")
    try:
        normalized = json.loads(
            json.dumps(
                dict(payload),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
        )
    except (TypeError, ValueError) as err:
        raise InvalidIngestError("item payload must be JSON serializable") from err
    if not isinstance(normalized, dict):
        raise InvalidIngestError("item payload must be a JSON object")
    encoded = json.dumps(
        normalized,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    payload_hash = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return normalized, encoded, payload_hash


@dataclass(frozen=True, slots=True)
class StoredIngestItem:
    """One deduplicated item persisted by the center ingestor."""

    received_sequence: int
    item_id: str
    idempotency_key: str
    kind: IngestItemKind
    node_id: str
    payload: dict[str, Any]
    payload_hash: str
    sequence: int | None
    batch_id: str | None
    received_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "received_sequence": self.received_sequence,
            "item_id": self.item_id,
            "idempotency_key": self.idempotency_key,
            "kind": self.kind.value,
            "node_id": self.node_id,
            "payload": copy.deepcopy(self.payload),
            "payload_hash": self.payload_hash,
            "sequence": self.sequence,
            "batch_id": self.batch_id,
            "received_at": self.received_at,
        }


@dataclass(frozen=True, slots=True)
class IngestItemResult:
    """Per-item ingest outcome included in batch acknowledgements."""

    item_id: str | None
    idempotency_key: str | None
    kind: str | None
    status: IngestItemStatus
    sequence: int | None = None
    error: str | None = None
    received_sequence: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "idempotency_key": self.idempotency_key,
            "kind": self.kind,
            "status": self.status.value,
            "sequence": self.sequence,
            "error": self.error,
            "received_sequence": self.received_sequence,
        }


@dataclass(frozen=True, slots=True)
class BatchIngestResult:
    """Result and acknowledgement surface for one ingest batch."""

    batch_id: str
    node_id: str
    status: BatchIngestStatus
    results: tuple[IngestItemResult, ...]
    applied: int
    duplicates: int
    failed: int
    acknowledged_item_ids: tuple[str, ...]
    acknowledged_idempotency_keys: tuple[str, ...]
    counts_by_kind: dict[str, int]
    received_at: float

    @property
    def acknowledged(self) -> bool:
        """Whether all items were either applied or exact duplicates."""
        return self.failed == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "node_id": self.node_id,
            "status": self.status.value,
            "acknowledged": self.acknowledged,
            "applied": self.applied,
            "duplicates": self.duplicates,
            "failed": self.failed,
            "acknowledged_item_ids": list(self.acknowledged_item_ids),
            "acknowledged_idempotency_keys": list(self.acknowledged_idempotency_keys),
            "counts_by_kind": dict(self.counts_by_kind),
            "results": [result.to_dict() for result in self.results],
            "received_at": self.received_at,
        }


@dataclass(frozen=True, slots=True)
class IngestStats:
    """Persistent center ingest counts."""

    total_items: int
    by_kind: dict[str, int]
    by_node: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_items": self.total_items,
            "by_kind": dict(self.by_kind),
            "by_node": dict(self.by_node),
        }


@dataclass(frozen=True, slots=True)
class _ParsedItem:
    item_id: str
    idempotency_key: str
    kind: IngestItemKind
    node_id: str
    payload: dict[str, Any]
    payload_json: str
    payload_hash: str
    sequence: int | None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS scale_ingest_items (
    received_sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id TEXT NOT NULL UNIQUE,
    idempotency_key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    node_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    sequence INTEGER,
    batch_id TEXT,
    received_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scale_ingest_node
    ON scale_ingest_items(node_id, received_sequence);
CREATE INDEX IF NOT EXISTS idx_scale_ingest_kind
    ON scale_ingest_items(kind, received_sequence);
CREATE INDEX IF NOT EXISTS idx_scale_ingest_sequence
    ON scale_ingest_items(node_id, sequence);
"""


class IdempotentBatchIngestor:
    """Center-side idempotent batch receiver with persistent dedupe state.

    Each item carries a global ``item_id`` and ``idempotency_key``. Retries
    with identical content are acknowledged as duplicates without inserting
    another record. Conflicts on either identifier or content are rejected
    per item while valid items in the same batch still commit.
    """

    def __init__(
        self,
        path: str | os.PathLike[str] = ":memory:",
        *,
        clock: Callable[[], float] = time.time,
        appliers: Mapping[IngestItemKind | str, Callable[[dict[str, Any]], Any]]
        | None = None,
    ) -> None:
        _validate_clock(clock)
        normalized_appliers: dict[IngestItemKind, Callable[[dict[str, Any]], Any]] = {}
        if appliers is not None:
            if not isinstance(appliers, Mapping):
                raise InvalidIngestError("appliers must be a mapping")
            for raw_kind, callback in appliers.items():
                kind = _normalize_kind(raw_kind)
                if not callable(callback):
                    raise InvalidIngestError("applier must be callable")
                if kind in normalized_appliers:
                    raise InvalidIngestError(
                        f"duplicate applier for kind: {kind.value}"
                    )
                normalized_appliers[kind] = callback
        self._path = os.fspath(path)
        if self._path != ":memory:" and not self._path.startswith("file:"):
            parent = os.path.dirname(os.path.abspath(self._path))
            os.makedirs(parent, exist_ok=True)
        self._clock = clock
        self._appliers = normalized_appliers
        self._lock = threading.RLock()
        self._closed = False
        self._connection = sqlite3.connect(
            self._path,
            check_same_thread=False,
            timeout=5.0,
        )
        self._connection.row_factory = sqlite3.Row
        try:
            with self._lock:
                self._connection.execute("PRAGMA busy_timeout = 5000")
                if self._path != ":memory:":
                    self._connection.execute("PRAGMA journal_mode = WAL")
                self._connection.execute("PRAGMA synchronous = NORMAL")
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

    def ingest_batch(
        self,
        node_id: str,
        items: Sequence[Any] | str | bytes,
        *,
        batch_id: str | None = None,
        now: float | None = None,
    ) -> BatchIngestResult:
        """Validate, deduplicate, and persist a batch of edge items."""
        resolved_node_id = _validate_token(node_id, "node_id")
        resolved_batch_id = (
            str(uuid.uuid4())
            if batch_id is None
            else _validate_token(batch_id, "batch_id")
        )
        if isinstance(items, (str, bytes)) or not isinstance(items, Sequence):
            raise InvalidIngestError("items must be a sequence of mappings")
        if not items:
            raise InvalidIngestError("items must not be empty")
        timestamp = _timestamp(
            self._clock() if now is None else now,
            "received_at",
        )
        with self._lock:
            self._ensure_open_locked()
            results: list[IngestItemResult] = []
            acknowledged_ids: list[str] = []
            acknowledged_keys: list[str] = []
            counts_by_kind = {kind: 0 for kind in _CANONICAL_KINDS}
            applied = 0
            duplicates = 0
            failed = 0
            try:
                for raw_item in items:
                    parsed, parse_error = self._parse_item(raw_item, resolved_node_id)
                    if parse_error is not None:
                        failed += 1
                        results.append(parse_error)
                        continue
                    assert parsed is not None
                    by_id = self._select_by_item_id_locked(parsed.item_id)
                    by_key = self._select_by_idempotency_key_locked(
                        parsed.idempotency_key
                    )
                    existing = by_id if by_id is not None else by_key
                    if existing is not None:
                        if self._matches_duplicate_locked(
                            existing, parsed, by_id=by_id, by_key=by_key
                        ):
                            duplicates += 1
                            acknowledged_ids.append(parsed.item_id)
                            acknowledged_keys.append(parsed.idempotency_key)
                            results.append(
                                IngestItemResult(
                                    item_id=parsed.item_id,
                                    idempotency_key=parsed.idempotency_key,
                                    kind=parsed.kind.value,
                                    status=IngestItemStatus.DUPLICATE,
                                    sequence=parsed.sequence,
                                    received_sequence=existing.received_sequence,
                                )
                            )
                        else:
                            failed += 1
                            results.append(
                                IngestItemResult(
                                    item_id=parsed.item_id,
                                    idempotency_key=parsed.idempotency_key,
                                    kind=parsed.kind.value,
                                    status=IngestItemStatus.FAILED,
                                    sequence=parsed.sequence,
                                    error=(
                                        "conflicting item: item_id or "
                                        "idempotency_key already exists with "
                                        "different content"
                                    ),
                                )
                            )
                        continue
                    applier = self._appliers.get(parsed.kind)
                    if applier is not None:
                        try:
                            applier(copy.deepcopy(parsed.payload))
                        except Exception as err:
                            failed += 1
                            message = " ".join(str(err).split())[:512]
                            results.append(
                                IngestItemResult(
                                    item_id=parsed.item_id,
                                    idempotency_key=parsed.idempotency_key,
                                    kind=parsed.kind.value,
                                    status=IngestItemStatus.FAILED,
                                    sequence=parsed.sequence,
                                    error=f"applier failed: {message}",
                                )
                            )
                            continue
                    cursor = self._connection.execute(
                        """
                        INSERT INTO scale_ingest_items (
                            item_id, idempotency_key, kind, node_id,
                            payload_json, payload_hash, sequence, batch_id,
                            received_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            parsed.item_id,
                            parsed.idempotency_key,
                            parsed.kind.value,
                            parsed.node_id,
                            parsed.payload_json,
                            parsed.payload_hash,
                            parsed.sequence,
                            resolved_batch_id,
                            timestamp,
                        ),
                    )
                    received_sequence = cursor.lastrowid
                    self._connection.commit()
                    applied += 1
                    counts_by_kind[parsed.kind.value] += 1
                    acknowledged_ids.append(parsed.item_id)
                    acknowledged_keys.append(parsed.idempotency_key)
                    results.append(
                        IngestItemResult(
                            item_id=parsed.item_id,
                            idempotency_key=parsed.idempotency_key,
                            kind=parsed.kind.value,
                            status=IngestItemStatus.APPLIED,
                            sequence=parsed.sequence,
                            received_sequence=(
                                None
                                if received_sequence is None
                                else int(received_sequence)
                            ),
                        )
                    )
            except sqlite3.Error as err:
                if self._connection.in_transaction:
                    self._connection.rollback()
                raise IngestError("failed to persist ingest batch") from err
            except BaseException:
                if self._connection.in_transaction:
                    self._connection.rollback()
                raise
            if failed > 0 and (applied > 0 or duplicates > 0):
                status = BatchIngestStatus.PARTIAL_FAILURE
            elif failed > 0:
                status = BatchIngestStatus.FAILED
            elif applied == 0 and duplicates > 0:
                status = BatchIngestStatus.DUPLICATE
            else:
                status = BatchIngestStatus.APPLIED
            return BatchIngestResult(
                batch_id=resolved_batch_id,
                node_id=resolved_node_id,
                status=status,
                results=tuple(results),
                applied=applied,
                duplicates=duplicates,
                failed=failed,
                acknowledged_item_ids=tuple(acknowledged_ids),
                acknowledged_idempotency_keys=tuple(acknowledged_keys),
                counts_by_kind=counts_by_kind,
                received_at=timestamp,
            )

    def get_item(self, item_id: str) -> StoredIngestItem | None:
        resolved = _validate_token(item_id, "item_id")
        with self._lock:
            self._ensure_open_locked()
            return self._select_by_item_id_locked(resolved)

    def get_by_idempotency_key(self, idempotency_key: str) -> StoredIngestItem | None:
        resolved = _validate_token(idempotency_key, "idempotency_key")
        with self._lock:
            self._ensure_open_locked()
            return self._select_by_idempotency_key_locked(resolved)

    def list_items(
        self,
        *,
        node_id: str | None = None,
        kind: IngestItemKind | str | None = None,
        limit: int | None = None,
    ) -> list[StoredIngestItem]:
        clauses: list[str] = []
        params: list[Any] = []
        if node_id is not None:
            clauses.append("node_id = ?")
            params.append(_validate_token(node_id, "node_id"))
        if kind is not None:
            clauses.append("kind = ?")
            params.append(_normalize_kind(kind).value)
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
                raise InvalidIngestError("limit must be a positive integer")
        query = "SELECT * FROM scale_ingest_items"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY received_sequence ASC"
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)
        with self._lock:
            self._ensure_open_locked()
            rows = cast(
                list[sqlite3.Row],
                self._connection.execute(query, params).fetchall(),
            )
            return [self._row_to_item(row) for row in rows]

    def stats(self) -> IngestStats:
        with self._lock:
            self._ensure_open_locked()
            total_row = self._connection.execute(
                "SELECT COUNT(*) AS count FROM scale_ingest_items"
            ).fetchone()
            total = 0 if total_row is None else int(total_row["count"])
            by_kind = {kind: 0 for kind in _CANONICAL_KINDS}
            for row in self._connection.execute(
                "SELECT kind, COUNT(*) AS count FROM scale_ingest_items GROUP BY kind"
            ).fetchall():
                by_kind[str(row["kind"])] = int(row["count"])
            by_node: dict[str, int] = {}
            for row in self._connection.execute(
                "SELECT node_id, COUNT(*) AS count "
                "FROM scale_ingest_items GROUP BY node_id"
            ).fetchall():
                by_node[str(row["node_id"])] = int(row["count"])
            return IngestStats(total_items=total, by_kind=by_kind, by_node=by_node)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._connection.close()

    def __enter__(self) -> IdempotentBatchIngestor:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _ensure_open_locked(self) -> None:
        if self._closed:
            raise IngestClosedError("batch ingestor is closed")

    def _parse_item(
        self,
        raw_item: object,
        batch_node_id: str,
    ) -> tuple[_ParsedItem | None, IngestItemResult | None]:
        if not isinstance(raw_item, Mapping):
            return None, IngestItemResult(
                item_id=None,
                idempotency_key=None,
                kind=None,
                status=IngestItemStatus.FAILED,
                error="item must be a mapping",
            )
        raw_payload = raw_item.get("payload", {})
        payload_mapping: Mapping[str, Any] = (
            raw_payload if isinstance(raw_payload, Mapping) else {}
        )
        raw_item_id = (
            raw_item.get("item_id")
            or raw_item.get("event_id")
            or raw_item.get("id")
            or payload_mapping.get("item_id")
            or payload_mapping.get("event_id")
            or payload_mapping.get("id")
        )
        raw_key = raw_item.get("idempotency_key") or payload_mapping.get(
            "idempotency_key"
        )
        raw_kind = raw_item.get("kind") or payload_mapping.get("kind")
        safe_item_id = raw_item_id if isinstance(raw_item_id, str) else None
        safe_key = raw_key if isinstance(raw_key, str) else None
        safe_kind = raw_kind if isinstance(raw_kind, str) else None
        try:
            if raw_item_id is None:
                raise InvalidIngestError("item_id is required")
            item_id = _validate_token(raw_item_id, "item_id")
            if raw_key is None:
                raise InvalidIngestError("idempotency_key is required")
            idempotency_key = _validate_token(
                raw_key, "idempotency_key", max_length=256
            )
            if raw_kind is None:
                raise InvalidIngestError("kind is required")
            kind = _normalize_kind(raw_kind)
            item_node = raw_item.get("node_id")
            if item_node is not None:
                if _validate_token(item_node, "node_id") != batch_node_id:
                    raise InvalidIngestError(
                        "item node_id does not match batch node_id"
                    )
            payload, payload_json, payload_hash = _canonical_payload(raw_payload)
            raw_sequence = raw_item.get("sequence")
            if raw_sequence is None:
                raw_sequence = payload_mapping.get("sequence")
            sequence = _parse_sequence(raw_sequence)
        except InvalidIngestError as err:
            return None, IngestItemResult(
                item_id=safe_item_id,
                idempotency_key=safe_key,
                kind=safe_kind,
                status=IngestItemStatus.FAILED,
                sequence=None,
                error=str(err),
            )
        return (
            _ParsedItem(
                item_id=item_id,
                idempotency_key=idempotency_key,
                kind=kind,
                node_id=batch_node_id,
                payload=payload,
                payload_json=payload_json,
                payload_hash=payload_hash,
                sequence=sequence,
            ),
            None,
        )

    def _select_by_item_id_locked(self, item_id: str) -> StoredIngestItem | None:
        row = self._connection.execute(
            "SELECT * FROM scale_ingest_items WHERE item_id = ?",
            (item_id,),
        ).fetchone()
        return None if row is None else self._row_to_item(cast(sqlite3.Row, row))

    def _select_by_idempotency_key_locked(
        self, idempotency_key: str
    ) -> StoredIngestItem | None:
        row = self._connection.execute(
            "SELECT * FROM scale_ingest_items WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        return None if row is None else self._row_to_item(cast(sqlite3.Row, row))

    @staticmethod
    def _matches_duplicate_locked(
        existing: StoredIngestItem,
        parsed: _ParsedItem,
        *,
        by_id: StoredIngestItem | None,
        by_key: StoredIngestItem | None,
    ) -> bool:
        if by_id is None or by_key is None:
            return False
        if by_id.received_sequence != by_key.received_sequence:
            return False
        return (
            existing.item_id == parsed.item_id
            and existing.idempotency_key == parsed.idempotency_key
            and existing.kind is parsed.kind
            and existing.node_id == parsed.node_id
            and existing.payload_hash == parsed.payload_hash
            and existing.sequence == parsed.sequence
        )

    @staticmethod
    def _row_to_item(row: sqlite3.Row) -> StoredIngestItem:
        return StoredIngestItem(
            received_sequence=int(row["received_sequence"]),
            item_id=str(row["item_id"]),
            idempotency_key=str(row["idempotency_key"]),
            kind=IngestItemKind(str(row["kind"])),
            node_id=str(row["node_id"]),
            payload=cast(dict[str, Any], json.loads(str(row["payload_json"]))),
            payload_hash=str(row["payload_hash"]),
            sequence=None if row["sequence"] is None else int(row["sequence"]),
            batch_id=None if row["batch_id"] is None else str(row["batch_id"]),
            received_at=float(row["received_at"]),
        )


BatchIngestor = IdempotentBatchIngestor
