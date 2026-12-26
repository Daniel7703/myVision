"""Contract tests running against in-memory and SQLite/queue test adapters."""

from __future__ import annotations

import copy
import fnmatch
import json
import logging
import queue
import sqlite3
import struct
import threading
import time
import unittest
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from myVision.scale.bus import (
    BusMessage,
    EventBusClosedError,
    EventBusSubscription,
)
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
from myVision.scale.memory import (
    InMemoryEventBus,
    InMemoryMediaLocator,
    InMemoryMetadataRepository,
    InMemoryVectorStore,
)
from myVision.scale.policy import (
    PolicyError,
    PolicySource,
    ResolvedPolicy,
)
from myVision.scale.repository import (
    CameraRecord,
    EdgeNodeRecord,
    EventPage,
    EventQuery,
    EventRecord,
    SiteRecord,
    encode_event_cursor,
    validate_event_query,
)
from myVision.scale.scheduler import (
    CameraDemand,
    FirstFitNodeScheduler,
    NodeCandidate,
    NodeScheduler,
    PlacementDecision,
    PlacementReason,
    node_has_capacity,
    node_is_eligible,
)
from myVision.scale.vector import (
    ModelVersion,
    VectorFilter,
    VectorMatch,
    VectorQuery,
    VectorRecord,
    VectorSearchResult,
    cosine_distance,
    decode_vector_cursor,
    encode_vector_cursor,
    validate_vector_query,
    validate_vector_record,
)
from myVision.test.scale_contract_suite import (
    EventBusContractMixin,
    MediaLocatorContractMixin,
    MetadataRepositoryContractMixin,
    NodeSchedulerContractMixin,
    PolicyResolverContractMixin,
    VectorStoreContractMixin,
)

logger = logging.getLogger(__name__)


class SqliteMetadataRepository:
    """SQLite test adapter implementing the metadata repository contract."""

    def __init__(self) -> None:
        self._connection = sqlite3.connect(":memory:")
        self._connection.row_factory = sqlite3.Row
        self._closed = False
        self._connection.executescript(
            """
            CREATE TABLE sites (
                site_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                semantic_search_enabled INTEGER,
                retention_days INTEGER,
                capacity_budget TEXT NOT NULL
            );
            CREATE TABLE cameras (
                camera_id TEXT PRIMARY KEY,
                site_id TEXT NOT NULL,
                display_name TEXT,
                camera_groups TEXT NOT NULL
            );
            CREATE TABLE nodes (
                node_id TEXT PRIMARY KEY,
                site_id TEXT,
                version TEXT NOT NULL,
                capabilities TEXT NOT NULL,
                capacity TEXT NOT NULL,
                healthy INTEGER NOT NULL,
                registered_at REAL NOT NULL
            );
            CREATE TABLE events (
                event_id TEXT PRIMARY KEY,
                site_id TEXT NOT NULL,
                camera_id TEXT NOT NULL,
                label TEXT NOT NULL,
                start_time REAL NOT NULL,
                end_time REAL,
                attributes TEXT NOT NULL,
                has_clip INTEGER NOT NULL,
                has_snapshot INTEGER NOT NULL
            );
            """
        )

    def upsert_site(self, site: SiteRecord) -> None:
        self._connection.execute(
            """
            INSERT INTO sites (
                site_id, name, semantic_search_enabled, retention_days,
                capacity_budget
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(site_id) DO UPDATE SET
                name = excluded.name,
                semantic_search_enabled = excluded.semantic_search_enabled,
                retention_days = excluded.retention_days,
                capacity_budget = excluded.capacity_budget
            """,
            (
                site.site_id,
                site.name,
                None
                if site.semantic_search_enabled is None
                else int(site.semantic_search_enabled),
                site.retention_days,
                json.dumps(site.capacity_budget, sort_keys=True),
            ),
        )
        self._connection.commit()

    def get_site(self, site_id: str) -> SiteRecord | None:
        row = self._connection.execute(
            "SELECT * FROM sites WHERE site_id = ?", (site_id,)
        ).fetchone()
        if row is None:
            return None
        semantic = row["semantic_search_enabled"]
        return SiteRecord(
            site_id=row["site_id"],
            name=row["name"],
            semantic_search_enabled=None if semantic is None else bool(semantic),
            retention_days=row["retention_days"],
            capacity_budget=json.loads(row["capacity_budget"]),
        )

    def list_sites(self) -> list[SiteRecord]:
        rows = self._connection.execute(
            "SELECT site_id FROM sites ORDER BY site_id"
        ).fetchall()
        sites: list[SiteRecord] = []
        for row in rows:
            site = self.get_site(row["site_id"])
            if site is not None:
                sites.append(site)
        return sites

    def upsert_camera(self, camera: CameraRecord) -> None:
        self._connection.execute(
            """
            INSERT INTO cameras (
                camera_id, site_id, display_name, camera_groups
            ) VALUES (?, ?, ?, ?)
            ON CONFLICT(camera_id) DO UPDATE SET
                site_id = excluded.site_id,
                display_name = excluded.display_name,
                camera_groups = excluded.camera_groups
            """,
            (
                camera.camera_id,
                camera.site_id,
                camera.display_name,
                json.dumps(list(camera.camera_groups)),
            ),
        )
        self._connection.commit()

    def get_camera(self, camera_id: str) -> CameraRecord | None:
        row = self._connection.execute(
            "SELECT * FROM cameras WHERE camera_id = ?", (camera_id,)
        ).fetchone()
        if row is None:
            return None
        return CameraRecord(
            camera_id=row["camera_id"],
            site_id=row["site_id"],
            display_name=row["display_name"],
            camera_groups=tuple(json.loads(row["camera_groups"])),
        )

    def list_cameras(self, *, site_id: str | None = None) -> list[CameraRecord]:
        if site_id is None:
            rows = self._connection.execute(
                "SELECT camera_id FROM cameras ORDER BY camera_id"
            ).fetchall()
        else:
            rows = self._connection.execute(
                "SELECT camera_id FROM cameras WHERE site_id = ? ORDER BY camera_id",
                (site_id,),
            ).fetchall()
        cameras: list[CameraRecord] = []
        for row in rows:
            camera = self.get_camera(row["camera_id"])
            if camera is not None:
                cameras.append(camera)
        return cameras

    def upsert_node(self, node: EdgeNodeRecord) -> None:
        self._connection.execute(
            """
            INSERT INTO nodes (
                node_id, site_id, version, capabilities, capacity, healthy,
                registered_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(node_id) DO UPDATE SET
                site_id = excluded.site_id,
                version = excluded.version,
                capabilities = excluded.capabilities,
                capacity = excluded.capacity,
                healthy = excluded.healthy,
                registered_at = excluded.registered_at
            """,
            (
                node.node_id,
                node.site_id,
                node.version,
                json.dumps(sorted(node.capabilities)),
                json.dumps(node.capacity, sort_keys=True),
                int(node.healthy),
                float(node.registered_at),
            ),
        )
        self._connection.commit()

    def get_node(self, node_id: str) -> EdgeNodeRecord | None:
        row = self._connection.execute(
            "SELECT * FROM nodes WHERE node_id = ?", (node_id,)
        ).fetchone()
        if row is None:
            return None
        return EdgeNodeRecord(
            node_id=row["node_id"],
            site_id=row["site_id"],
            version=row["version"],
            capabilities=frozenset(json.loads(row["capabilities"])),
            capacity=json.loads(row["capacity"]),
            healthy=bool(row["healthy"]),
            registered_at=float(row["registered_at"]),
        )

    def list_nodes(self, *, site_id: str | None = None) -> list[EdgeNodeRecord]:
        if site_id is None:
            rows = self._connection.execute(
                "SELECT node_id FROM nodes ORDER BY node_id"
            ).fetchall()
        else:
            rows = self._connection.execute(
                "SELECT node_id FROM nodes WHERE site_id = ? ORDER BY node_id",
                (site_id,),
            ).fetchall()
        nodes: list[EdgeNodeRecord] = []
        for row in rows:
            node = self.get_node(row["node_id"])
            if node is not None:
                nodes.append(node)
        return nodes

    def save_event(self, event: EventRecord) -> None:
        self._connection.execute(
            """
            INSERT INTO events (
                event_id, site_id, camera_id, label, start_time, end_time,
                attributes, has_clip, has_snapshot
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(event_id) DO UPDATE SET
                site_id = excluded.site_id,
                camera_id = excluded.camera_id,
                label = excluded.label,
                start_time = excluded.start_time,
                end_time = excluded.end_time,
                attributes = excluded.attributes,
                has_clip = excluded.has_clip,
                has_snapshot = excluded.has_snapshot
            """,
            (
                event.event_id,
                event.site_id,
                event.camera_id,
                event.label,
                float(event.start_time),
                None if event.end_time is None else float(event.end_time),
                json.dumps(event.attributes, sort_keys=True),
                int(event.has_clip),
                int(event.has_snapshot),
            ),
        )
        self._connection.commit()

    def get_event(self, event_id: str) -> EventRecord | None:
        row = self._connection.execute(
            "SELECT * FROM events WHERE event_id = ?", (event_id,)
        ).fetchone()
        if row is None:
            return None
        return self._row_to_event(row)

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> EventRecord:
        end_time = row["end_time"]
        return EventRecord(
            event_id=row["event_id"],
            site_id=row["site_id"],
            camera_id=row["camera_id"],
            label=row["label"],
            start_time=float(row["start_time"]),
            end_time=None if end_time is None else float(end_time),
            attributes=json.loads(row["attributes"]),
            has_clip=bool(row["has_clip"]),
            has_snapshot=bool(row["has_snapshot"]),
        )

    def list_events(self, query: EventQuery) -> EventPage:
        cursor_key = validate_event_query(query)
        clauses: list[str] = []
        parameters: list[Any] = []
        for column, values in (
            ("site_id", query.site_ids),
            ("camera_id", query.camera_ids),
            ("label", query.labels),
        ):
            if values is None:
                continue
            if not values:
                return EventPage(())
            placeholders = ",".join("?" for _ in values)
            clauses.append(f"{column} IN ({placeholders})")
            parameters.extend(sorted(values))
        if query.start_time is not None:
            clauses.append("(end_time IS NULL OR end_time >= ?)")
            parameters.append(float(query.start_time))
        if query.end_time is not None:
            clauses.append("start_time <= ?")
            parameters.append(float(query.end_time))
        if cursor_key is not None:
            clauses.append("(start_time < ? OR (start_time = ? AND event_id < ?))")
            parameters.extend([cursor_key[0], cursor_key[0], cursor_key[1]])
        where_clause = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._connection.execute(
            f"""
            SELECT * FROM events
            {where_clause}
            ORDER BY start_time DESC, event_id DESC
            LIMIT ?
            """,
            [*parameters, query.limit + 1],
        ).fetchall()
        has_more = len(rows) > query.limit
        page = [self._row_to_event(row) for row in rows[: query.limit]]
        next_cursor = None
        if has_more and page:
            last = page[-1]
            next_cursor = encode_event_cursor(last.start_time, last.event_id)
        return EventPage(tuple(page), next_cursor)

    def delete_event(self, event_id: str) -> bool:
        cursor = self._connection.execute(
            "DELETE FROM events WHERE event_id = ?", (event_id,)
        )
        self._connection.commit()
        return cursor.rowcount > 0

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._connection.close()


class SqliteVectorStore:
    """SQLite BLOB test adapter implementing the vector store contract."""

    def __init__(self) -> None:
        self._connection = sqlite3.connect(":memory:")
        self._connection.row_factory = sqlite3.Row
        self._closed = False
        self._connection.executescript(
            """
            CREATE TABLE vectors (
                event_id TEXT NOT NULL,
                modality TEXT NOT NULL,
                model_id TEXT NOT NULL,
                model_version TEXT NOT NULL,
                dimensions INTEGER NOT NULL,
                preprocessing_version TEXT NOT NULL,
                site_id TEXT NOT NULL,
                camera_id TEXT NOT NULL,
                embedding BLOB NOT NULL,
                event_time REAL NOT NULL,
                label TEXT NOT NULL,
                attributes TEXT NOT NULL,
                time_partition TEXT NOT NULL,
                PRIMARY KEY (
                    event_id, modality, model_id, model_version, dimensions,
                    preprocessing_version
                )
            );
            """
        )

    def upsert(self, records: Sequence[VectorRecord]) -> None:
        for record in records:
            validate_vector_record(record)
        for record in records:
            embedding = struct.pack(f"<{len(record.embedding)}f", *record.embedding)
            self._connection.execute(
                """
                INSERT OR REPLACE INTO vectors (
                    event_id, modality, model_id, model_version, dimensions,
                    preprocessing_version, site_id, camera_id, embedding,
                    event_time, label, attributes, time_partition
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.event_id,
                    record.modality,
                    record.model.model_id,
                    record.model.model_version,
                    record.model.dimensions,
                    record.model.preprocessing_version,
                    record.site_id,
                    record.camera_id,
                    embedding,
                    float(record.event_time),
                    record.label,
                    json.dumps(record.attributes, sort_keys=True),
                    record.time_partition,
                ),
            )
        self._connection.commit()

    def delete(
        self,
        event_ids: Iterable[str],
        *,
        modality: str | None = None,
        model: ModelVersion | None = None,
    ) -> int:
        ids = set(event_ids)
        if not ids:
            return 0
        clauses = [f"event_id IN ({','.join('?' for _ in ids)})"]
        parameters: list[Any] = sorted(ids)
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
        cursor = self._connection.execute(
            f"DELETE FROM vectors WHERE {' AND '.join(clauses)}", parameters
        )
        self._connection.commit()
        return cursor.rowcount

    def search(self, query: VectorQuery) -> VectorSearchResult:
        validate_vector_query(query)
        cursor_key = (
            decode_vector_cursor(query.cursor) if query.cursor is not None else None
        )
        modalities = sorted(query.modalities)
        modality_placeholders = ",".join("?" for _ in modalities)
        rows = self._connection.execute(
            f"""
            SELECT * FROM vectors
            WHERE model_id = ? AND model_version = ?
                AND dimensions = ? AND preprocessing_version = ?
                AND modality IN ({modality_placeholders})
            """,
            [
                query.model.model_id,
                query.model.model_version,
                query.model.dimensions,
                query.model.preprocessing_version,
                *modalities,
            ],
        ).fetchall()
        scored: list[tuple[float, sqlite3.Row]] = []
        for row in rows:
            if not self._row_matches(row, query.filters):
                continue
            embedding = struct.unpack(f"<{row['dimensions']}f", row["embedding"])
            distance = cosine_distance(query.embedding, embedding)
            scored.append((distance, row))
        scored.sort(
            key=lambda item: (
                item[0],
                item[1]["event_id"],
                item[1]["modality"],
            )
        )
        if cursor_key is not None:
            scored = [
                item
                for item in scored
                if (item[0], item[1]["event_id"], item[1]["modality"]) > cursor_key
            ]
        page = scored[: query.limit]
        next_cursor = None
        if len(scored) > query.limit and page:
            distance, row = page[-1]
            next_cursor = encode_vector_cursor(
                distance, row["event_id"], row["modality"]
            )
        matches = tuple(
            VectorMatch(
                event_id=row["event_id"],
                modality=row["modality"],
                distance=distance,
                model=query.model,
                site_id=row["site_id"],
                camera_id=row["camera_id"],
                event_time=float(row["event_time"]),
                label=row["label"],
            )
            for distance, row in page
        )
        return VectorSearchResult(matches, next_cursor)

    @staticmethod
    def _row_matches(row: sqlite3.Row, filters: VectorFilter) -> bool:
        if filters.site_ids is not None and row["site_id"] not in filters.site_ids:
            return False
        if (
            filters.camera_ids is not None
            and row["camera_id"] not in filters.camera_ids
        ):
            return False
        if filters.labels is not None and row["label"] not in filters.labels:
            return False
        attributes = json.loads(row["attributes"])
        for key, value in filters.attributes.items():
            if key not in attributes or attributes[key] != value:
                return False
        event_time = float(row["event_time"])
        if filters.start_time is not None and event_time < filters.start_time:
            return False
        if filters.end_time is not None and event_time > filters.end_time:
            return False
        return True

    def count(
        self,
        *,
        model: ModelVersion | None = None,
        modality: str | None = None,
    ) -> int:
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
        row = self._connection.execute(
            f"SELECT COUNT(*) AS total FROM vectors {where_clause}", parameters
        ).fetchone()
        return int(row["total"])

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._connection.close()


_SENTINEL = object()


class _ThreadedSubscription:
    def __init__(self, bus: ThreadedQueueEventBus, subscription_id: int) -> None:
        self._bus = bus
        self._subscription_id = subscription_id
        self._closed = False

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._bus._remove_subscription(self._subscription_id)


class ThreadedQueueEventBus:
    """Background-worker queue event bus test adapter."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._closed = False
        self._sequence = 0
        self._next_subscription_id = 0
        self._subscriptions: dict[int, tuple[str, Callable[[BusMessage], None]]] = {}
        self._queue: queue.Queue[BusMessage | object] = queue.Queue()
        self._worker = threading.Thread(
            target=self._run, name="scale-test-event-bus", daemon=True
        )
        self._worker.start()

    def publish(
        self,
        topic: str,
        payload: Mapping[str, Any],
        *,
        key: str | None = None,
    ) -> BusMessage:
        with self._lock:
            if self._closed:
                raise EventBusClosedError("Cannot publish on a closed event bus")
            self._sequence += 1
            message = BusMessage(
                message_id=str(uuid.uuid4()),
                topic=topic,
                payload=dict(payload),
                key=key,
                sequence=self._sequence,
            )
            self._queue.put(message)
        return message

    def subscribe(
        self,
        topic_pattern: str,
        handler: Callable[[BusMessage], None],
    ) -> EventBusSubscription:
        with self._lock:
            if self._closed:
                raise EventBusClosedError("Cannot subscribe on a closed event bus")
            self._next_subscription_id += 1
            subscription_id = self._next_subscription_id
            self._subscriptions[subscription_id] = (topic_pattern, handler)
        return _ThreadedSubscription(self, subscription_id)

    def _remove_subscription(self, subscription_id: int) -> None:
        with self._lock:
            self._subscriptions.pop(subscription_id, None)

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is _SENTINEL:
                    return
                if not isinstance(item, BusMessage):
                    continue
                with self._lock:
                    handlers = [
                        handler
                        for pattern, handler in self._subscriptions.values()
                        if fnmatch.fnmatchcase(item.topic, pattern)
                    ]
                for handler in handlers:
                    try:
                        handler(item)
                    except Exception:
                        logger.exception("Event bus test handler failed")
            finally:
                self._queue.task_done()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._queue.put(_SENTINEL)
        self._worker.join(timeout=5.0)
        with self._lock:
            self._subscriptions.clear()


class SqliteMediaLocator:
    """SQLite media location and authorization test adapter."""

    def __init__(self) -> None:
        self._connection = sqlite3.connect(":memory:")
        self._connection.row_factory = sqlite3.Row
        self._closed = False
        self._connection.executescript(
            """
            CREATE TABLE media (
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
            CREATE TABLE node_availability (
                node_id TEXT PRIMARY KEY,
                available INTEGER NOT NULL,
                reason TEXT
            );
            """
        )

    def put(self, location: MediaLocation) -> None:
        self._connection.execute(
            """
            INSERT OR REPLACE INTO media (
                media_id, event_id, camera_id, kind, node_id, uri, available,
                unavailable_reason, expires_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                location.media_id,
                location.event_id,
                location.camera_id,
                location.kind,
                location.node_id,
                location.uri,
                int(location.available),
                location.unavailable_reason,
                None if location.expires_at is None else float(location.expires_at),
            ),
        )
        self._connection.commit()

    def get(self, media_id: str) -> MediaLocation | None:
        row = self._connection.execute(
            "SELECT * FROM media WHERE media_id = ?", (media_id,)
        ).fetchone()
        if row is None:
            return None
        expires_at = row["expires_at"]
        return MediaLocation(
            media_id=row["media_id"],
            event_id=row["event_id"],
            camera_id=row["camera_id"],
            kind=row["kind"],
            node_id=row["node_id"],
            uri=row["uri"],
            available=bool(row["available"]),
            unavailable_reason=row["unavailable_reason"],
            expires_at=None if expires_at is None else float(expires_at),
        )

    def update_availability(
        self,
        media_id: str,
        *,
        available: bool,
        reason: str | None = None,
    ) -> None:
        location = self.get(media_id)
        if location is None:
            raise MediaNotFoundError(media_id)
        self._connection.execute(
            """
            UPDATE media
            SET available = ?, unavailable_reason = ?
            WHERE media_id = ?
            """,
            (int(available), None if available else reason, media_id),
        )
        self._connection.commit()

    def set_node_availability(
        self,
        node_id: str,
        *,
        available: bool,
        reason: str | None = None,
    ) -> None:
        self._connection.execute(
            """
            INSERT INTO node_availability (node_id, available, reason)
            VALUES (?, ?, ?)
            ON CONFLICT(node_id) DO UPDATE SET
                available = excluded.available,
                reason = excluded.reason
            """,
            (node_id, int(available), None if available else reason),
        )
        self._connection.commit()

    def issue_access(
        self,
        media_id: str,
        subject: str,
        policy: MediaAccessPolicy,
        *,
        ttl_seconds: int = 300,
        now: float | None = None,
    ) -> MediaAccessGrant:
        if ttl_seconds <= 0:
            raise MediaLocatorError("ttl_seconds must be positive")
        location = self.get(media_id)
        if location is None:
            raise MediaNotFoundError(media_id)
        if not policy.can_access(subject, location):
            raise MediaAccessDeniedError(subject)
        current_time = time.time() if now is None else now
        if location.expires_at is not None and location.expires_at <= current_time:
            raise MediaUnavailableError("expired")
        if not location.available:
            raise MediaUnavailableError(location.unavailable_reason or "unavailable")
        if location.node_id is not None:
            row = self._connection.execute(
                "SELECT available, reason FROM node_availability WHERE node_id = ?",
                (location.node_id,),
            ).fetchone()
            if row is not None and not bool(row["available"]):
                raise MediaUnavailableError(row["reason"] or "node_unavailable")
        expires_at = current_time + ttl_seconds
        return MediaAccessGrant(
            media_id=media_id,
            subject=subject,
            url=build_media_access_url(location, subject, expires_at),
            expires_at=expires_at,
            node_id=location.node_id,
            kind=location.kind,
        )

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._connection.close()


class LeastLoadedNodeScheduler:
    """Alternative scheduler selecting the least loaded fitting node."""

    def select_node(
        self,
        demand: CameraDemand,
        candidates: Sequence[NodeCandidate],
    ) -> PlacementDecision:
        if not candidates:
            return PlacementDecision(False, None, PlacementReason.NO_CANDIDATES)
        eligible = [
            candidate for candidate in candidates if node_is_eligible(candidate, demand)
        ]
        if not eligible:
            return PlacementDecision(False, None, PlacementReason.NO_ELIGIBLE_NODE)
        fitting = [
            candidate for candidate in eligible if node_has_capacity(candidate, demand)
        ]
        if not fitting:
            return PlacementDecision(False, None, PlacementReason.CAPACITY_EXCEEDED)
        chosen = min(
            fitting, key=lambda candidate: (self._load(candidate), candidate.node_id)
        )
        return PlacementDecision(True, chosen.node_id, PlacementReason.ACCEPTED)

    @staticmethod
    def _ratio(used: float, capacity: float) -> float:
        if capacity <= 0:
            return 0.0 if used <= 0 else float("inf")
        return used / capacity

    def _load(self, candidate: NodeCandidate) -> float:
        capacity = candidate.capacity
        usage = candidate.usage
        return max(
            self._ratio(usage.cameras, capacity.max_cameras),
            self._ratio(usage.event_rate, capacity.max_event_rate),
            self._ratio(usage.embedding_rate, capacity.max_embedding_rate),
            self._ratio(usage.storage_bytes, capacity.max_storage_bytes),
            self._ratio(usage.accelerator_slots, capacity.max_accelerator_slots),
        )


class AlternatePolicyResolver:
    """Independent implementation of the policy inheritance contract."""

    def resolve_semantic_search_enabled(
        self,
        *,
        global_enabled: bool,
        site_enabled: bool | None,
        camera_enabled: bool | None,
    ) -> ResolvedPolicy[bool]:
        if not global_enabled:
            return ResolvedPolicy(False, "global")
        if camera_enabled is not None:
            return ResolvedPolicy(camera_enabled, "camera")
        if site_enabled is not None:
            return ResolvedPolicy(site_enabled, "site")
        return ResolvedPolicy(True, "global")

    def resolve_retention_days(
        self,
        *,
        default_days: int,
        global_days: int | None,
        site_days: int | None,
        camera_days: int | None,
    ) -> ResolvedPolicy[int]:
        for value in (default_days, global_days, site_days, camera_days):
            if value is not None and value < 1:
                raise PolicyError("Retention days must be positive")
        if camera_days is not None:
            return ResolvedPolicy(camera_days, "camera")
        if site_days is not None:
            return ResolvedPolicy(site_days, "site")
        if global_days is not None:
            return ResolvedPolicy(global_days, "global")
        return ResolvedPolicy(default_days, "default")

    def resolve_capacity_budget(
        self,
        *,
        default_budget: Mapping[str, Any],
        global_budget: Mapping[str, Any] | None,
        site_budget: Mapping[str, Any] | None,
        camera_budget: Mapping[str, Any] | None,
    ) -> ResolvedPolicy[dict[str, Any]]:
        merged = copy.deepcopy(dict(default_budget))
        source: PolicySource = "default"
        for budget, name in (
            (global_budget, "global"),
            (site_budget, "site"),
            (camera_budget, "camera"),
        ):
            if budget is not None:
                merged = self._merge(merged, budget)
                source = name
        return ResolvedPolicy(merged, source)

    def _merge(
        self, base: Mapping[str, Any], override: Mapping[str, Any]
    ) -> dict[str, Any]:
        result = copy.deepcopy(dict(base))
        for key, value in override.items():
            existing = result.get(key)
            if isinstance(existing, Mapping) and isinstance(value, Mapping):
                result[key] = self._merge(existing, value)
            else:
                result[key] = copy.deepcopy(value)
        return result


class InMemoryMetadataRepositoryContractTest(
    MetadataRepositoryContractMixin, unittest.TestCase
):
    def setUp(self) -> None:
        self.repository = InMemoryMetadataRepository()

    def tearDown(self) -> None:
        self.repository.close()


class SqliteMetadataRepositoryContractTest(
    MetadataRepositoryContractMixin, unittest.TestCase
):
    def setUp(self) -> None:
        self.repository = SqliteMetadataRepository()

    def tearDown(self) -> None:
        self.repository.close()


class InMemoryVectorStoreContractTest(VectorStoreContractMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.vector_store = InMemoryVectorStore()

    def tearDown(self) -> None:
        self.vector_store.close()


class SqliteVectorStoreContractTest(VectorStoreContractMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.vector_store = SqliteVectorStore()

    def tearDown(self) -> None:
        self.vector_store.close()


class InMemoryEventBusContractTest(EventBusContractMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.event_bus = InMemoryEventBus()

    def tearDown(self) -> None:
        self.event_bus.close()


class ThreadedQueueEventBusContractTest(EventBusContractMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.event_bus = ThreadedQueueEventBus()

    def tearDown(self) -> None:
        self.event_bus.close()


class InMemoryMediaLocatorContractTest(MediaLocatorContractMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.media_locator = InMemoryMediaLocator()

    def tearDown(self) -> None:
        self.media_locator.close()


class SqliteMediaLocatorContractTest(MediaLocatorContractMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.media_locator = SqliteMediaLocator()

    def tearDown(self) -> None:
        self.media_locator.close()


class FirstFitNodeSchedulerContractTest(NodeSchedulerContractMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.scheduler: NodeScheduler = FirstFitNodeScheduler()


class LeastLoadedNodeSchedulerContractTest(
    NodeSchedulerContractMixin, unittest.TestCase
):
    def setUp(self) -> None:
        self.scheduler = LeastLoadedNodeScheduler()


class InheritancePolicyResolverContractTest(
    PolicyResolverContractMixin, unittest.TestCase
):
    def setUp(self) -> None:
        from myVision.scale.policy import InheritancePolicyResolver

        self.policy_resolver = InheritancePolicyResolver()


class AlternatePolicyResolverContractTest(
    PolicyResolverContractMixin, unittest.TestCase
):
    def setUp(self) -> None:
        self.policy_resolver = AlternatePolicyResolver()
