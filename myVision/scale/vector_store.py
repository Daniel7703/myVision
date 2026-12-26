"""Production SQLite and cluster vector store adapters."""

from __future__ import annotations

import json
import math
import os
import sqlite3
import struct
import threading
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, Protocol, TypeVar
from urllib.parse import urlsplit

from myVision.scale.vector import (
    ModelVersion,
    VectorFilter,
    VectorMatch,
    VectorQuery,
    VectorRecord,
    VectorSearchResult,
    VectorStoreError,
    cosine_distance,
    decode_vector_cursor,
    encode_vector_cursor,
    validate_vector_query,
    validate_vector_record,
)

_T = TypeVar("_T")
HttpRequestSender = Callable[[urllib.request.Request, float], bytes]


class VectorStoreClosedError(VectorStoreError):
    """Raised when using a closed vector store adapter."""


class VectorStoreUnavailableError(VectorStoreError):
    """Raised when a vector store backend cannot complete an operation."""


class InvalidVectorStoreError(VectorStoreError, ValueError):
    """Raised when vector store input or configuration is invalid."""


_SCHEMA = """
CREATE TABLE IF NOT EXISTS "eventvector" (
    "event_id" VARCHAR(64) NOT NULL,
    "site_id" VARCHAR(64) NOT NULL,
    "camera_id" VARCHAR(64) NOT NULL,
    "modality" VARCHAR(32) NOT NULL,
    "model_id" VARCHAR(128) NOT NULL,
    "model_version" VARCHAR(128) NOT NULL,
    "dimensions" INTEGER NOT NULL,
    "preprocessing_version" VARCHAR(64) NOT NULL,
    "embedding" BLOB NOT NULL,
    "event_time" REAL NOT NULL,
    "label" VARCHAR(128) NOT NULL DEFAULT '',
    "attributes" TEXT NOT NULL,
    "time_partition" VARCHAR(32) NOT NULL,
    PRIMARY KEY (
        "event_id", "modality", "model_id", "model_version",
        "dimensions", "preprocessing_version"
    )
);
CREATE INDEX IF NOT EXISTS "eventvector_time_partition"
    ON "eventvector" ("time_partition");
CREATE INDEX IF NOT EXISTS "eventvector_scope_time"
    ON "eventvector" ("site_id", "camera_id", "event_time");
CREATE INDEX IF NOT EXISTS "eventvector_model_identity"
    ON "eventvector" (
        "model_id", "model_version", "dimensions", "preprocessing_version"
    );
"""


class SqliteVectorStore:
    """SQLite WAL adapter for the persistent eventvector table."""

    def __init__(self, path: str | os.PathLike[str] = ":memory:") -> None:
        self._path = os.fspath(path)
        if not isinstance(self._path, str):
            raise InvalidVectorStoreError("path must be a string path")
        if not self._path:
            raise InvalidVectorStoreError("path must not be empty")
        if self._path != ":memory:" and not self._path.startswith("file:"):
            parent = os.path.dirname(os.path.abspath(self._path))
            try:
                os.makedirs(parent, exist_ok=True)
            except OSError as exc:
                raise VectorStoreUnavailableError(
                    "Unable to create vector store directory"
                ) from exc
        self._lock = threading.RLock()
        self._closed = False
        try:
            connection = sqlite3.connect(
                self._path, check_same_thread=False, timeout=5.0
            )
        except sqlite3.Error as exc:
            self._closed = True
            raise VectorStoreUnavailableError("Unable to open vector database") from exc
        connection.row_factory = sqlite3.Row
        self._connection = connection
        try:
            with self._lock:
                connection.execute("PRAGMA busy_timeout = 5000")
                if self._path != ":memory:":
                    connection.execute("PRAGMA journal_mode = WAL")
                connection.executescript(_SCHEMA)
                connection.commit()
        except sqlite3.Error as exc:
            connection.close()
            self._closed = True
            raise VectorStoreUnavailableError(
                "Unable to initialize vector database"
            ) from exc
        except BaseException:
            connection.close()
            self._closed = True
            raise

    @property
    def path(self) -> str:
        return self._path

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def upsert(self, records: Sequence[VectorRecord]) -> None:
        with self._lock:
            self._ensure_open()
            rows: list[tuple[Any, ...]] = []
            for record in records:
                validate_vector_record(record)
                try:
                    embedding = struct.pack(
                        f"<{record.model.dimensions}d", *record.embedding
                    )
                    attributes = json.dumps(
                        dict(record.attributes),
                        sort_keys=True,
                        separators=(",", ":"),
                        allow_nan=False,
                    )
                except (OverflowError, TypeError, ValueError) as exc:
                    raise InvalidVectorStoreError(
                        "Vector attributes must be JSON serializable"
                    ) from exc
                rows.append(
                    (
                        record.event_id,
                        record.site_id,
                        record.camera_id,
                        record.modality,
                        record.model.model_id,
                        record.model.model_version,
                        record.model.dimensions,
                        record.model.preprocessing_version,
                        sqlite3.Binary(embedding),
                        float(record.event_time),
                        record.label,
                        attributes,
                        record.time_partition,
                    )
                )
            if not rows:
                return
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                self._connection.executemany(
                    """
                    INSERT OR REPLACE INTO "eventvector" (
                        event_id, site_id, camera_id, modality, model_id,
                        model_version, dimensions, preprocessing_version,
                        embedding, event_time, label, attributes, time_partition
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
                self._connection.commit()
            except sqlite3.Error as exc:
                self._rollback_quietly()
                raise VectorStoreUnavailableError(
                    "Unable to write vector records"
                ) from exc

    def delete(
        self,
        event_ids: Iterable[str],
        *,
        modality: str | None = None,
        model: ModelVersion | None = None,
    ) -> int:
        with self._lock:
            self._ensure_open()
            ids = tuple(sorted(set(event_ids)))
            if not ids:
                return 0
            clauses = [f"event_id IN ({','.join('?' for _ in ids)})"]
            parameters: list[Any] = list(ids)
            if modality is not None:
                clauses.append("modality = ?")
                parameters.append(modality)
            if model is not None:
                clauses.extend(
                    [
                        "model_id = ?",
                        "model_version = ?",
                        "dimensions = ?",
                        "preprocessing_version = ?",
                    ]
                )
                parameters.extend(
                    [
                        model.model_id,
                        model.model_version,
                        model.dimensions,
                        model.preprocessing_version,
                    ]
                )
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                cursor = self._connection.execute(
                    f'DELETE FROM "eventvector" WHERE {" AND ".join(clauses)}',
                    parameters,
                )
                deleted = int(cursor.rowcount)
                self._connection.commit()
                return deleted
            except sqlite3.Error as exc:
                self._rollback_quietly()
                raise VectorStoreUnavailableError(
                    "Unable to delete vector records"
                ) from exc

    def list_time_partitions(
        self, *, model: ModelVersion | None = None
    ) -> tuple[str, ...]:
        """Return stored time partitions in ascending order."""
        with self._lock:
            self._ensure_open()
            clauses: list[str] = []
            parameters: list[Any] = []
            if model is not None:
                clauses.extend(
                    [
                        "model_id = ?",
                        "model_version = ?",
                        "dimensions = ?",
                        "preprocessing_version = ?",
                    ]
                )
                parameters.extend(
                    [
                        model.model_id,
                        model.model_version,
                        model.dimensions,
                        model.preprocessing_version,
                    ]
                )
            where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
            try:
                rows = self._connection.execute(
                    "SELECT DISTINCT time_partition FROM "
                    f'"eventvector"{where} ORDER BY time_partition ASC',
                    parameters,
                ).fetchall()
            except sqlite3.Error as exc:
                raise VectorStoreUnavailableError(
                    "Unable to list vector time partitions"
                ) from exc
            return tuple(str(row["time_partition"]) for row in rows)

    def delete_time_partitions(
        self,
        partitions: Iterable[str],
        *,
        model: ModelVersion | None = None,
    ) -> int:
        """Delete all vectors in the requested time partitions."""
        normalized: set[str] = set()
        for partition in partitions:
            if not isinstance(partition, str) or not partition.strip():
                raise InvalidVectorStoreError(
                    "Partition names must be non-empty strings"
                )
            normalized.add(partition.strip())
        with self._lock:
            self._ensure_open()
            if not normalized:
                return 0
            names = tuple(sorted(normalized))
            clauses = [f"time_partition IN ({','.join('?' for _ in names)})"]
            parameters: list[Any] = list(names)
            if model is not None:
                clauses.extend(
                    [
                        "model_id = ?",
                        "model_version = ?",
                        "dimensions = ?",
                        "preprocessing_version = ?",
                    ]
                )
                parameters.extend(
                    [
                        model.model_id,
                        model.model_version,
                        model.dimensions,
                        model.preprocessing_version,
                    ]
                )
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                cursor = self._connection.execute(
                    f'DELETE FROM "eventvector" WHERE {" AND ".join(clauses)}',
                    parameters,
                )
                deleted = int(cursor.rowcount)
                self._connection.commit()
                return deleted
            except sqlite3.Error as exc:
                self._rollback_quietly()
                raise VectorStoreUnavailableError(
                    "Unable to delete vector time partitions"
                ) from exc

    def delete_vectors(
        self,
        *,
        partitions: Iterable[str] | None = None,
        event_ids: Iterable[str] | None = None,
        model: ModelVersion | None = None,
        camera_id: str | None = None,
        site_id: str | None = None,
        modality: str | None = None,
        before: float | None = None,
    ) -> int:
        """Delete vectors matching explicit partition, scope, or time filters."""
        clauses: list[str] = []
        parameters: list[Any] = []
        if partitions is not None:
            names: set[str] = set()
            for partition in partitions:
                if not isinstance(partition, str) or not partition.strip():
                    raise InvalidVectorStoreError(
                        "Partition names must be non-empty strings"
                    )
                names.add(partition.strip())
            if not names:
                return 0
            ordered_names = tuple(sorted(names))
            clauses.append(
                f"time_partition IN ({','.join('?' for _ in ordered_names)})"
            )
            parameters.extend(ordered_names)
        if event_ids is not None:
            ids = tuple(sorted(set(event_ids)))
            if not ids:
                return 0
            clauses.append(f"event_id IN ({','.join('?' for _ in ids)})")
            parameters.extend(ids)
        if model is not None:
            clauses.extend(
                [
                    "model_id = ?",
                    "model_version = ?",
                    "dimensions = ?",
                    "preprocessing_version = ?",
                ]
            )
            parameters.extend(
                [
                    model.model_id,
                    model.model_version,
                    model.dimensions,
                    model.preprocessing_version,
                ]
            )
        for name, value, column in (
            ("camera_id", camera_id, "camera_id"),
            ("site_id", site_id, "site_id"),
            ("modality", modality, "modality"),
        ):
            if value is not None:
                if not isinstance(value, str) or not value.strip():
                    raise InvalidVectorStoreError(f"{name} must be a non-empty string")
                clauses.append(f"{column} = ?")
                parameters.append(value)
        if before is not None:
            if (
                isinstance(before, bool)
                or not isinstance(before, (int, float))
                or not math.isfinite(float(before))
            ):
                raise InvalidVectorStoreError("before must be a finite number")
            clauses.append("event_time < ?")
            parameters.append(float(before))
        if not clauses:
            raise InvalidVectorStoreError(
                "At least one vector deletion filter is required"
            )
        with self._lock:
            self._ensure_open()
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                cursor = self._connection.execute(
                    f'DELETE FROM "eventvector" WHERE {" AND ".join(clauses)}',
                    parameters,
                )
                deleted = int(cursor.rowcount)
                self._connection.commit()
                return deleted
            except sqlite3.Error as exc:
                self._rollback_quietly()
                raise VectorStoreUnavailableError(
                    "Unable to delete vector records"
                ) from exc

    def delete_expired_before(
        self,
        cutoff: float,
        *,
        partition: str | None = None,
        camera_id: str | None = None,
        model: ModelVersion | None = None,
    ) -> int:
        """Delete vectors with event_time older than the cutoff."""
        if (
            isinstance(cutoff, bool)
            or not isinstance(cutoff, (int, float))
            or not math.isfinite(float(cutoff))
        ):
            raise InvalidVectorStoreError("cutoff must be a finite number")
        selected_partitions: tuple[str, ...] | None = None
        if partition is not None:
            if not isinstance(partition, str) or not partition.strip():
                raise InvalidVectorStoreError(
                    "Partition names must be non-empty strings"
                )
            selected_partitions = (partition.strip(),)
        return self.delete_vectors(
            partitions=selected_partitions,
            camera_id=camera_id,
            model=model,
            before=float(cutoff),
        )

    def search(self, query: VectorQuery) -> VectorSearchResult:
        with self._lock:
            self._ensure_open()
            validate_vector_query(query)
            cursor_key = (
                decode_vector_cursor(query.cursor) if query.cursor is not None else None
            )
            filters = query.filters
            if (
                filters.site_ids is not None
                and not filters.site_ids
                or filters.camera_ids is not None
                and not filters.camera_ids
                or filters.labels is not None
                and not filters.labels
            ):
                return VectorSearchResult(matches=(), next_cursor=None)

            modalities = tuple(sorted(query.modalities))
            parameters: list[Any] = [
                query.model.model_id,
                query.model.model_version,
                query.model.dimensions,
                query.model.preprocessing_version,
                *modalities,
            ]
            placeholders = ",".join("?" for _ in modalities)
            clauses = [
                "model_id = ?",
                "model_version = ?",
                "dimensions = ?",
                "preprocessing_version = ?",
                f"modality IN ({placeholders})",
            ]
            self._append_filter_clauses(clauses, parameters, filters)
            sql = (
                "SELECT event_id, modality, site_id, camera_id, embedding, "
                'event_time, label, attributes, dimensions FROM "eventvector" '
                f"WHERE {' AND '.join(clauses)}"
            )
            try:
                rows = self._connection.execute(sql, parameters).fetchall()
            except sqlite3.Error as exc:
                raise VectorStoreUnavailableError(
                    "Unable to search vector records"
                ) from exc

            try:
                scored: list[tuple[float, str, str, VectorMatch]] = []
                for row in rows:
                    if not self._row_matches(row, filters):
                        continue
                    dimensions = int(row["dimensions"])
                    blob = row["embedding"]
                    if dimensions != query.model.dimensions or not isinstance(
                        blob, (bytes, bytearray, memoryview)
                    ):
                        raise ValueError("vector row does not match query dimensions")
                    embedding = struct.unpack(f"<{dimensions}d", bytes(blob))
                    distance = cosine_distance(query.embedding, embedding)
                    event_id = str(row["event_id"])
                    modality = str(row["modality"])
                    match = VectorMatch(
                        event_id=event_id,
                        modality=modality,
                        distance=distance,
                        model=query.model,
                        site_id=str(row["site_id"]),
                        camera_id=str(row["camera_id"]),
                        event_time=float(row["event_time"]),
                        label=str(row["label"]),
                    )
                    scored.append((distance, event_id, modality, match))
            except (
                json.JSONDecodeError,
                OverflowError,
                struct.error,
                TypeError,
                UnicodeDecodeError,
                ValueError,
            ) as exc:
                raise VectorStoreUnavailableError(
                    "Unable to read vector records"
                ) from exc

            scored.sort(key=lambda item: (item[0], item[1], item[2]))
            if cursor_key is not None:
                scored = [
                    item for item in scored if (item[0], item[1], item[2]) > cursor_key
                ]
            page = scored[: query.limit]
            next_cursor = None
            if len(scored) > query.limit and page:
                last_distance, last_event_id, last_modality, _ = page[-1]
                next_cursor = encode_vector_cursor(
                    last_distance, last_event_id, last_modality
                )
            return VectorSearchResult(
                matches=tuple(item[3] for item in page),
                next_cursor=next_cursor,
            )

    def count(
        self,
        *,
        model: ModelVersion | None = None,
        modality: str | None = None,
    ) -> int:
        with self._lock:
            self._ensure_open()
            clauses: list[str] = []
            parameters: list[Any] = []
            if model is not None:
                clauses.extend(
                    [
                        "model_id = ?",
                        "model_version = ?",
                        "dimensions = ?",
                        "preprocessing_version = ?",
                    ]
                )
                parameters.extend(
                    [
                        model.model_id,
                        model.model_version,
                        model.dimensions,
                        model.preprocessing_version,
                    ]
                )
            if modality is not None:
                clauses.append("modality = ?")
                parameters.append(modality)
            where_clause = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            try:
                row = self._connection.execute(
                    f'SELECT COUNT(*) AS total FROM "eventvector" {where_clause}',
                    parameters,
                ).fetchone()
            except sqlite3.Error as exc:
                raise VectorStoreUnavailableError(
                    "Unable to count vector records"
                ) from exc
            if row is None:
                raise VectorStoreUnavailableError("Vector count query returned no row")
            return int(row["total"])

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._connection.close()
            except sqlite3.Error as exc:
                raise VectorStoreUnavailableError(
                    "Unable to close vector store"
                ) from exc

    def __enter__(self) -> SqliteVectorStore:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _ensure_open(self) -> None:
        if self._closed:
            raise VectorStoreClosedError("vector store is closed")

    def _rollback_quietly(self) -> None:
        try:
            self._connection.rollback()
        except sqlite3.Error:
            pass

    @staticmethod
    def _append_filter_clauses(
        clauses: list[str],
        parameters: list[Any],
        filters: VectorFilter,
    ) -> None:
        for column, values in (
            ("site_id", filters.site_ids),
            ("camera_id", filters.camera_ids),
            ("label", filters.labels),
        ):
            if values is None:
                continue
            normalized = sorted(values)
            if not normalized:
                clauses.append("1 = 0")
                continue
            clauses.append(f"{column} IN ({','.join('?' for _ in normalized)})")
            parameters.extend(normalized)
        if filters.start_time is not None:
            clauses.append("event_time >= ?")
            parameters.append(float(filters.start_time))
        if filters.end_time is not None:
            clauses.append("event_time <= ?")
            parameters.append(float(filters.end_time))
        for key, value in sorted(filters.attributes.items()):
            if not isinstance(key, str) or not key:
                raise InvalidVectorStoreError(
                    "Vector attribute filter keys must be non-empty strings"
                )
            escaped = key.replace("\\", "\\\\").replace('"', '\\"')
            path = f'$."{escaped}"'
            if value is None:
                clauses.append("json_type(attributes, ?) = ?")
                parameters.extend((path, "null"))
                continue
            if isinstance(value, bool):
                json_type = "true" if value else "false"
                extracted: Any = 1 if value else 0
            elif isinstance(value, int):
                json_type = "integer"
                extracted = value
            elif isinstance(value, float):
                if not math.isfinite(value):
                    raise InvalidVectorStoreError(
                        "Vector attribute filter values must be finite"
                    )
                json_type = "real"
                extracted = value
            elif isinstance(value, str):
                json_type = "text"
                extracted = value
            elif isinstance(value, Mapping):
                json_type = "object"
                try:
                    extracted = json.dumps(
                        dict(value),
                        sort_keys=True,
                        separators=(",", ":"),
                        allow_nan=False,
                    )
                except (TypeError, ValueError) as exc:
                    raise InvalidVectorStoreError(
                        "Vector attribute filter values must be JSON serializable"
                    ) from exc
            elif isinstance(value, Sequence) and not isinstance(
                value, (bytes, bytearray)
            ):
                json_type = "array"
                try:
                    extracted = json.dumps(
                        list(value),
                        sort_keys=True,
                        separators=(",", ":"),
                        allow_nan=False,
                    )
                except (TypeError, ValueError) as exc:
                    raise InvalidVectorStoreError(
                        "Vector attribute filter values must be JSON serializable"
                    ) from exc
            else:
                raise InvalidVectorStoreError(
                    "Vector attribute filter values must be JSON serializable"
                )
            clauses.append("json_type(attributes, ?) = ?")
            parameters.extend((path, json_type))
            clauses.append("json_extract(attributes, ?) = ?")
            parameters.extend((path, extracted))

    @staticmethod
    def _row_matches(row: sqlite3.Row, filters: VectorFilter) -> bool:
        if filters.site_ids is not None and str(row["site_id"]) not in filters.site_ids:
            return False
        if (
            filters.camera_ids is not None
            and str(row["camera_id"]) not in filters.camera_ids
        ):
            return False
        if filters.labels is not None and str(row["label"]) not in filters.labels:
            return False
        raw_attributes = row["attributes"]
        if not isinstance(raw_attributes, str):
            raise ValueError("vector attributes are not text")
        attributes = json.loads(raw_attributes)
        if not isinstance(attributes, dict):
            raise ValueError("vector attributes are not an object")
        for key, value in filters.attributes.items():
            if key not in attributes or attributes[key] != value:
                return False
        event_time = float(row["event_time"])
        if filters.start_time is not None and event_time < filters.start_time:
            return False
        if filters.end_time is not None and event_time > filters.end_time:
            return False
        return True


class VectorStoreTransport(Protocol):
    """Remote or shared transport used by the cluster vector store adapter."""

    def upsert(self, records: Sequence[VectorRecord]) -> None: ...

    def delete(
        self,
        event_ids: Sequence[str],
        *,
        modality: str | None = None,
        model: ModelVersion | None = None,
    ) -> int: ...

    def search(self, query: VectorQuery) -> VectorSearchResult: ...

    def count(
        self,
        *,
        model: ModelVersion | None = None,
        modality: str | None = None,
    ) -> int: ...

    def close(self) -> None: ...


class ClusterVectorStore:
    """Cluster vector store adapter over a remote/shared service transport."""

    def __init__(self, transport: VectorStoreTransport) -> None:
        for method_name in ("upsert", "delete", "search", "count", "close"):
            if not callable(getattr(transport, method_name, None)):
                raise InvalidVectorStoreError(f"transport must provide {method_name}()")
        self._transport = transport
        self._lock = threading.RLock()
        self._closed = False

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def upsert(self, records: Sequence[VectorRecord]) -> None:
        with self._lock:
            self._ensure_open()
            snapshot = tuple(records)
            for record in snapshot:
                validate_vector_record(record)
            self._invoke("upsert", lambda: self._transport.upsert(snapshot))

    def delete(
        self,
        event_ids: Iterable[str],
        *,
        modality: str | None = None,
        model: ModelVersion | None = None,
    ) -> int:
        with self._lock:
            self._ensure_open()
            snapshot = tuple(event_ids)
            if not snapshot:
                return 0
            deleted = self._invoke(
                "delete",
                lambda: self._transport.delete(
                    snapshot, modality=modality, model=model
                ),
            )
            if isinstance(deleted, bool) or not isinstance(deleted, int) or deleted < 0:
                raise VectorStoreUnavailableError(
                    "Cluster vector store returned an invalid delete count"
                )
            return deleted

    def search(self, query: VectorQuery) -> VectorSearchResult:
        with self._lock:
            self._ensure_open()
            validate_vector_query(query)
            if query.cursor is not None:
                decode_vector_cursor(query.cursor)
            result = self._invoke("search", lambda: self._transport.search(query))
            if not isinstance(result, VectorSearchResult) or not isinstance(
                result.matches, tuple
            ):
                raise VectorStoreUnavailableError(
                    "Cluster vector store returned an invalid search result"
                )
            if result.next_cursor is not None and not isinstance(
                result.next_cursor, str
            ):
                raise VectorStoreUnavailableError(
                    "Cluster vector store returned an invalid cursor"
                )
            for match in result.matches:
                if not isinstance(match, VectorMatch):
                    raise VectorStoreUnavailableError(
                        "Cluster vector store returned an invalid match"
                    )
                if match.model != query.model:
                    raise VectorStoreUnavailableError(
                        "Cluster vector store returned a match for a different model"
                    )
            return result

    def count(
        self,
        *,
        model: ModelVersion | None = None,
        modality: str | None = None,
    ) -> int:
        with self._lock:
            self._ensure_open()
            total = self._invoke(
                "count",
                lambda: self._transport.count(model=model, modality=modality),
            )
            if isinstance(total, bool) or not isinstance(total, int) or total < 0:
                raise VectorStoreUnavailableError(
                    "Cluster vector store returned an invalid count"
                )
            return total

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._invoke("close", self._transport.close)

    def __enter__(self) -> ClusterVectorStore:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _ensure_open(self) -> None:
        if self._closed:
            raise VectorStoreClosedError("cluster vector store is closed")

    def _invoke(self, operation: str, action: Callable[[], _T]) -> _T:
        try:
            return action()
        except VectorStoreError:
            raise
        except Exception as exc:
            raise VectorStoreUnavailableError(
                f"cluster vector store {operation} failed"
            ) from exc


def _model_to_payload(model: ModelVersion) -> dict[str, Any]:
    return {
        "model_id": model.model_id,
        "model_version": model.model_version,
        "dimensions": model.dimensions,
        "preprocessing_version": model.preprocessing_version,
    }


def _record_to_payload(record: VectorRecord) -> dict[str, Any]:
    return {
        "event_id": record.event_id,
        "site_id": record.site_id,
        "camera_id": record.camera_id,
        "modality": record.modality,
        "model": _model_to_payload(record.model),
        "embedding": list(record.embedding),
        "event_time": float(record.event_time),
        "label": record.label,
        "attributes": dict(record.attributes),
        "time_partition": record.time_partition,
    }


def _filter_to_payload(filters: VectorFilter) -> dict[str, Any]:
    return {
        "site_ids": (None if filters.site_ids is None else sorted(filters.site_ids)),
        "camera_ids": (
            None if filters.camera_ids is None else sorted(filters.camera_ids)
        ),
        "labels": None if filters.labels is None else sorted(filters.labels),
        "attributes": dict(filters.attributes),
        "start_time": filters.start_time,
        "end_time": filters.end_time,
    }


def _query_to_payload(query: VectorQuery) -> dict[str, Any]:
    return {
        "embedding": list(query.embedding),
        "model": _model_to_payload(query.model),
        "modalities": sorted(query.modalities),
        "filters": _filter_to_payload(query.filters),
        "limit": query.limit,
        "cursor": query.cursor,
    }


def _require_key(payload: Mapping[str, Any], key: str, context: str) -> Any:
    if key not in payload:
        raise VectorStoreUnavailableError(f"{context} is missing {key}")
    return payload[key]


def _as_object(value: object, context: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise VectorStoreUnavailableError(f"{context} must be a JSON object")
    result: dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise VectorStoreUnavailableError(f"{context} contains a non-string key")
        result[key] = item
    return result


def _string_field(
    payload: Mapping[str, Any],
    key: str,
    context: str,
    *,
    allow_empty: bool = False,
) -> str:
    value = _require_key(payload, key, context)
    if not isinstance(value, str) or (not allow_empty and not value):
        raise VectorStoreUnavailableError(f"{context} has an invalid {key}")
    return value


def _int_field(
    payload: Mapping[str, Any],
    key: str,
    context: str,
    *,
    minimum: int = 0,
) -> int:
    value = _require_key(payload, key, context)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise VectorStoreUnavailableError(f"{context} has an invalid {key}")
    return value


def _float_field(payload: Mapping[str, Any], key: str, context: str) -> float:
    value = _require_key(payload, key, context)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise VectorStoreUnavailableError(f"{context} has an invalid {key}")
    result = float(value)
    if not math.isfinite(result):
        raise VectorStoreUnavailableError(f"{context} has an invalid {key}")
    return result


def _model_from_payload(value: object, context: str) -> ModelVersion:
    payload = _as_object(value, context)
    dimensions = _int_field(payload, "dimensions", context, minimum=1)
    return ModelVersion(
        model_id=_string_field(payload, "model_id", context),
        model_version=_string_field(payload, "model_version", context),
        dimensions=dimensions,
        preprocessing_version=_string_field(payload, "preprocessing_version", context),
    )


def _match_from_payload(value: object, context: str) -> VectorMatch:
    payload = _as_object(value, context)
    return VectorMatch(
        event_id=_string_field(payload, "event_id", context),
        modality=_string_field(payload, "modality", context),
        distance=_float_field(payload, "distance", context),
        model=_model_from_payload(
            _require_key(payload, "model", context), f"{context}.model"
        ),
        site_id=_string_field(payload, "site_id", context),
        camera_id=_string_field(payload, "camera_id", context),
        event_time=_float_field(payload, "event_time", context),
        label=_string_field(payload, "label", context, allow_empty=True),
    )


def _default_sender(request: urllib.request.Request, timeout: float) -> bytes:
    response = urllib.request.urlopen(request, timeout=timeout)
    try:
        payload = response.read()
    finally:
        response.close()
    if not isinstance(payload, bytes):
        raise VectorStoreUnavailableError("Vector service returned binary data")
    return payload


class HttpVectorTransport:
    """JSON over HTTP transport for a shared cluster vector service."""

    def __init__(
        self,
        base_url: str,
        *,
        token: str | None = None,
        timeout: float = 10.0,
        sender: HttpRequestSender | None = None,
    ) -> None:
        if not isinstance(base_url, str) or not base_url.strip():
            raise InvalidVectorStoreError("base_url must be a non-empty string")
        parsed = urlsplit(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise InvalidVectorStoreError(
                "base_url must be an http or https URL with a host"
            )
        if parsed.query or parsed.fragment:
            raise InvalidVectorStoreError(
                "base_url must not include query or fragment components"
            )
        if token is not None:
            if not isinstance(token, str) or not token:
                raise InvalidVectorStoreError("token must be a non-empty string")
            if token != token.strip() or any(
                ord(character) < 32 for character in token
            ):
                raise InvalidVectorStoreError("token contains invalid characters")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(float(timeout))
            or float(timeout) <= 0.0
        ):
            raise InvalidVectorStoreError("timeout must be a positive finite number")
        if sender is not None and not callable(sender):
            raise InvalidVectorStoreError("sender must be callable")
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._timeout = float(timeout)
        self._sender: HttpRequestSender = _default_sender if sender is None else sender

    def upsert(self, records: Sequence[VectorRecord]) -> None:
        snapshot = tuple(records)
        for record in snapshot:
            validate_vector_record(record)
        self._send(
            "/vectors/upsert",
            {"records": [_record_to_payload(record) for record in snapshot]},
        )

    def delete(
        self,
        event_ids: Sequence[str],
        *,
        modality: str | None = None,
        model: ModelVersion | None = None,
    ) -> int:
        response = self._request_object(
            "/vectors/delete",
            {
                "event_ids": list(event_ids),
                "modality": modality,
                "model": None if model is None else _model_to_payload(model),
            },
        )
        return _int_field(response, "deleted", "delete response")

    def search(self, query: VectorQuery) -> VectorSearchResult:
        validate_vector_query(query)
        if query.cursor is not None:
            decode_vector_cursor(query.cursor)
        response = self._request_object("/vectors/search", _query_to_payload(query))
        raw_matches = _require_key(response, "matches", "search response")
        if not isinstance(raw_matches, list):
            raise VectorStoreUnavailableError("search response matches must be a list")
        matches = tuple(
            _match_from_payload(item, f"search response match {index}")
            for index, item in enumerate(raw_matches)
        )
        if any(match.model != query.model for match in matches):
            raise VectorStoreUnavailableError(
                "Vector service returned a match for a different model"
            )
        raw_cursor = response.get("next_cursor")
        if raw_cursor is not None and (
            not isinstance(raw_cursor, str) or not raw_cursor
        ):
            raise VectorStoreUnavailableError(
                "search response has an invalid next_cursor"
            )
        return VectorSearchResult(
            matches=matches,
            next_cursor=raw_cursor,
        )

    def count(
        self,
        *,
        model: ModelVersion | None = None,
        modality: str | None = None,
    ) -> int:
        response = self._request_object(
            "/vectors/count",
            {
                "model": None if model is None else _model_to_payload(model),
                "modality": modality,
            },
        )
        return _int_field(response, "count", "count response")

    def close(self) -> None:
        pass

    def _request_object(
        self, endpoint: str, payload: Mapping[str, Any]
    ) -> dict[str, Any]:
        raw = self._send(endpoint, payload)
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise VectorStoreUnavailableError(
                "Vector service returned malformed JSON"
            ) from exc
        return _as_object(decoded, "vector service response")

    def _send(self, endpoint: str, payload: Mapping[str, Any]) -> bytes:
        try:
            body = json.dumps(
                payload,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise InvalidVectorStoreError(
                "Vector request payload is not JSON serializable"
            ) from exc
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self._token is not None:
            headers["Authorization"] = f"Bearer {self._token}"
        request = urllib.request.Request(
            f"{self._base_url}{endpoint}",
            data=body,
            headers=headers,
            method="POST",
        )
        try:
            raw = self._sender(request, self._timeout)
        except Exception as exc:
            raise VectorStoreUnavailableError(
                f"Vector service request {endpoint} failed"
            ) from exc
        if not isinstance(raw, (bytes, bytearray)):
            raise VectorStoreUnavailableError(
                "Vector service returned an invalid response"
            )
        return bytes(raw)
