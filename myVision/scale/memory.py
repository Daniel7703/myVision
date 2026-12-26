"""In-memory reference adapters for the scale contracts."""

from __future__ import annotations

import fnmatch
import json
import math
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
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
from myVision.scale.vector_store import InvalidVectorStoreError


def _json_comparable_value(value: Any) -> tuple[str, Any]:
    if value is None:
        return "null", None
    if isinstance(value, bool):
        return ("true", 1) if value else ("false", 0)
    if isinstance(value, int):
        return "integer", value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise InvalidVectorStoreError(
                "Vector attribute filter values must be finite"
            )
        return "real", value
    if isinstance(value, str):
        return "text", value
    if isinstance(value, Mapping):
        try:
            canonical = json.dumps(
                dict(value),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
        except (TypeError, ValueError) as exc:
            raise InvalidVectorStoreError(
                "Vector attribute filter values must be valid JSON"
            ) from exc
        return "object", canonical
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        try:
            canonical = json.dumps(
                list(value),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
        except (TypeError, ValueError) as exc:
            raise InvalidVectorStoreError(
                "Vector attribute filter values must be valid JSON"
            ) from exc
        return "array", canonical
    raise InvalidVectorStoreError(
        "Vector attribute filter values must be JSON-compatible"
    )


def _prepare_attribute_filters(
    attributes: Mapping[str, Any],
) -> tuple[tuple[str, tuple[str, Any]], ...]:
    prepared: list[tuple[str, tuple[str, Any]]] = []
    for key, value in sorted(attributes.items()):
        if not isinstance(key, str) or not key:
            raise InvalidVectorStoreError(
                "Vector attribute filter keys must be non-empty strings"
            )
        prepared.append((key, _json_comparable_value(value)))
    return tuple(prepared)


class InMemoryMetadataRepository:
    """Dictionary-backed metadata repository for tests and single-node defaults."""

    def __init__(self) -> None:
        self._sites: dict[str, SiteRecord] = {}
        self._cameras: dict[str, CameraRecord] = {}
        self._nodes: dict[str, EdgeNodeRecord] = {}
        self._events: dict[str, EventRecord] = {}

    def upsert_site(self, site: SiteRecord) -> None:
        self._sites[site.site_id] = site

    def get_site(self, site_id: str) -> SiteRecord | None:
        return self._sites.get(site_id)

    def list_sites(self) -> list[SiteRecord]:
        return [self._sites[key] for key in sorted(self._sites)]

    def upsert_camera(self, camera: CameraRecord) -> None:
        self._cameras[camera.camera_id] = camera

    def get_camera(self, camera_id: str) -> CameraRecord | None:
        return self._cameras.get(camera_id)

    def list_cameras(self, *, site_id: str | None = None) -> list[CameraRecord]:
        cameras = list(self._cameras.values())
        if site_id is not None:
            cameras = [camera for camera in cameras if camera.site_id == site_id]
        return sorted(cameras, key=lambda camera: camera.camera_id)

    def upsert_node(self, node: EdgeNodeRecord) -> None:
        self._nodes[node.node_id] = node

    def get_node(self, node_id: str) -> EdgeNodeRecord | None:
        return self._nodes.get(node_id)

    def list_nodes(self, *, site_id: str | None = None) -> list[EdgeNodeRecord]:
        nodes = list(self._nodes.values())
        if site_id is not None:
            nodes = [node for node in nodes if node.site_id == site_id]
        return sorted(nodes, key=lambda node: node.node_id)

    def save_event(self, event: EventRecord) -> None:
        self._events[event.event_id] = event

    def get_event(self, event_id: str) -> EventRecord | None:
        return self._events.get(event_id)

    def list_events(self, query: EventQuery) -> EventPage:
        cursor_key = validate_event_query(query)
        events = [
            event
            for event in self._events.values()
            if self._event_matches(event, query)
        ]
        events.sort(key=lambda event: (event.start_time, event.event_id), reverse=True)
        if cursor_key is not None:
            events = [
                event
                for event in events
                if (event.start_time, event.event_id) < cursor_key
            ]

        page = events[: query.limit]
        next_cursor = (
            encode_event_cursor(page[-1].start_time, page[-1].event_id)
            if len(events) > query.limit
            else None
        )
        return EventPage(tuple(page), next_cursor)

    @staticmethod
    def _event_matches(event: EventRecord, query: EventQuery) -> bool:
        if query.site_ids is not None and event.site_id not in query.site_ids:
            return False
        if query.camera_ids is not None and event.camera_id not in query.camera_ids:
            return False
        if query.labels is not None and event.label not in query.labels:
            return False
        if query.start_time is not None and (
            event.end_time is not None and event.end_time < query.start_time
        ):
            return False
        if query.end_time is not None and event.start_time > query.end_time:
            return False
        return True

    def delete_event(self, event_id: str) -> bool:
        return self._events.pop(event_id, None) is not None

    def close(self) -> None:
        pass


class InMemoryVectorStore:
    """Dictionary-backed vector store with exact cosine search."""

    def __init__(self) -> None:
        self._records: dict[tuple[str, str, ModelVersion], VectorRecord] = {}

    def upsert(self, records: Sequence[VectorRecord]) -> None:
        for record in records:
            validate_vector_record(record)
        for record in records:
            key = (record.event_id, record.modality, record.model)
            self._records[key] = record

    def delete(
        self,
        event_ids: Iterable[str],
        *,
        modality: str | None = None,
        model: ModelVersion | None = None,
    ) -> int:
        ids = set(event_ids)
        keys = [
            key
            for key, record in self._records.items()
            if key[0] in ids
            and (modality is None or record.modality == modality)
            and (model is None or record.model == model)
        ]
        for key in keys:
            del self._records[key]
        return len(keys)

    @staticmethod
    def _normalize_string_filter(values: Iterable[str], label: str) -> tuple[str, ...]:
        normalized: set[str] = set()
        for value in values:
            if not isinstance(value, str) or not value.strip():
                raise InvalidVectorStoreError(f"{label} must be non-empty strings")
            normalized.add(value)
        return tuple(sorted(normalized))

    def list_time_partitions(
        self, *, model: ModelVersion | None = None
    ) -> tuple[str, ...]:
        return tuple(
            sorted(
                {
                    record.time_partition
                    for record in self._records.values()
                    if model is None or record.model == model
                }
            )
        )

    def delete_time_partitions(
        self,
        partitions: Iterable[str],
        *,
        model: ModelVersion | None = None,
    ) -> int:
        normalized = self._normalize_string_filter(partitions, "Vector time partitions")
        if not normalized:
            return 0
        partition_set = set(normalized)
        keys = [
            key
            for key, record in self._records.items()
            if record.time_partition in partition_set
            and (model is None or record.model == model)
        ]
        for key in keys:
            del self._records[key]
        return len(keys)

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
        partition_set: set[str] | None = None
        if partitions is not None:
            normalized_partitions = self._normalize_string_filter(
                partitions, "Vector time partitions"
            )
            if not normalized_partitions:
                return 0
            partition_set = set(normalized_partitions)
        id_set: set[str] | None = None
        if event_ids is not None:
            normalized_ids = self._normalize_string_filter(
                event_ids, "Vector event IDs"
            )
            if not normalized_ids:
                return 0
            id_set = set(normalized_ids)
        for name, value in (
            ("camera_id", camera_id),
            ("site_id", site_id),
            ("modality", modality),
        ):
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise InvalidVectorStoreError(
                    f"Vector {name} must be a non-empty string"
                )
        cutoff: float | None = None
        if before is not None:
            if (
                isinstance(before, bool)
                or not isinstance(before, (int, float))
                or not math.isfinite(float(before))
            ):
                raise InvalidVectorStoreError(
                    "Vector deletion cutoff must be a finite number"
                )
            cutoff = float(before)
        if (
            partition_set is None
            and id_set is None
            and model is None
            and camera_id is None
            and site_id is None
            and modality is None
            and cutoff is None
        ):
            raise InvalidVectorStoreError(
                "At least one vector deletion filter is required"
            )
        keys: list[tuple[str, str, ModelVersion]] = []
        for key, record in self._records.items():
            if partition_set is not None and record.time_partition not in partition_set:
                continue
            if id_set is not None and key[0] not in id_set:
                continue
            if model is not None and record.model != model:
                continue
            if camera_id is not None and record.camera_id != camera_id:
                continue
            if site_id is not None and record.site_id != site_id:
                continue
            if modality is not None and record.modality != modality:
                continue
            if cutoff is not None and record.event_time >= cutoff:
                continue
            keys.append(key)
        for key in keys:
            del self._records[key]
        return len(keys)

    def delete_expired_before(
        self,
        cutoff: float,
        *,
        partition: str | None = None,
        camera_id: str | None = None,
        model: ModelVersion | None = None,
    ) -> int:
        if (
            isinstance(cutoff, bool)
            or not isinstance(cutoff, (int, float))
            or not math.isfinite(float(cutoff))
        ):
            raise InvalidVectorStoreError(
                "Vector deletion cutoff must be a finite number"
            )
        return self.delete_vectors(
            partitions=(partition,) if partition is not None else None,
            camera_id=camera_id,
            model=model,
            before=float(cutoff),
        )

    def search(self, query: VectorQuery) -> VectorSearchResult:
        validate_vector_query(query)
        attribute_filters = _prepare_attribute_filters(query.filters.attributes)
        cursor_key = (
            decode_vector_cursor(query.cursor) if query.cursor is not None else None
        )
        scored: list[tuple[float, VectorRecord]] = []
        for record in self._records.values():
            if record.model != query.model:
                continue
            if record.modality not in query.modalities:
                continue
            if not self._record_matches(record, query.filters, attribute_filters):
                continue
            distance = cosine_distance(query.embedding, record.embedding)
            scored.append((distance, record))

        scored.sort(key=lambda item: (item[0], item[1].event_id, item[1].modality))
        if cursor_key is not None:
            scored = [
                item
                for item in scored
                if (item[0], item[1].event_id, item[1].modality) > cursor_key
            ]

        page = scored[: query.limit]
        next_cursor = None
        if len(scored) > query.limit:
            distance, record = page[-1]
            next_cursor = encode_vector_cursor(
                distance, record.event_id, record.modality
            )
        matches = tuple(
            VectorMatch(
                event_id=record.event_id,
                modality=record.modality,
                distance=distance,
                model=record.model,
                site_id=record.site_id,
                camera_id=record.camera_id,
                event_time=record.event_time,
                label=record.label,
            )
            for distance, record in page
        )
        return VectorSearchResult(matches, next_cursor)

    @staticmethod
    def _record_matches(
        record: VectorRecord,
        filters: VectorFilter,
        attribute_filters: tuple[tuple[str, tuple[str, Any]], ...] | None = None,
    ) -> bool:
        if filters.site_ids is not None and record.site_id not in filters.site_ids:
            return False
        if (
            filters.camera_ids is not None
            and record.camera_id not in filters.camera_ids
        ):
            return False
        if filters.labels is not None and record.label not in filters.labels:
            return False
        if attribute_filters is None:
            attribute_filters = _prepare_attribute_filters(filters.attributes)
        for key, expected in attribute_filters:
            if key not in record.attributes:
                return False
            try:
                actual = _json_comparable_value(record.attributes[key])
            except InvalidVectorStoreError:
                return False
            if actual != expected:
                return False
        if filters.start_time is not None and record.event_time < filters.start_time:
            return False
        if filters.end_time is not None and record.event_time > filters.end_time:
            return False
        return True

    def count(
        self,
        *,
        model: ModelVersion | None = None,
        modality: str | None = None,
    ) -> int:
        return sum(
            1
            for record in self._records.values()
            if (model is None or record.model == model)
            and (modality is None or record.modality == modality)
        )

    def close(self) -> None:
        pass


class _InMemorySubscription:
    def __init__(
        self,
        bus: InMemoryEventBus,
        subscription_id: int,
    ) -> None:
        self._bus = bus
        self._subscription_id = subscription_id
        self._closed = False

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._bus._remove_subscription(self._subscription_id)


class InMemoryEventBus:
    """Synchronous in-process event bus with fnmatch topic subscriptions."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._closed = False
        self._sequence = 0
        self._next_subscription_id = 0
        self._subscriptions: dict[int, tuple[str, Callable[[BusMessage], None]]] = {}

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
            handlers = [
                handler
                for pattern, handler in self._subscriptions.values()
                if fnmatch.fnmatchcase(topic, pattern)
            ]

        for handler in handlers:
            handler(message)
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
        return _InMemorySubscription(self, subscription_id)

    def _remove_subscription(self, subscription_id: int) -> None:
        with self._lock:
            self._subscriptions.pop(subscription_id, None)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._subscriptions.clear()


class InMemoryMediaLocator:
    """Dictionary-backed media locator for tests and single-node defaults."""

    def __init__(self) -> None:
        self._locations: dict[str, MediaLocation] = {}
        self._nodes: dict[str, tuple[bool, str | None]] = {}

    def put(self, location: MediaLocation) -> None:
        self._locations[location.media_id] = location

    def get(self, media_id: str) -> MediaLocation | None:
        return self._locations.get(media_id)

    def update_availability(
        self,
        media_id: str,
        *,
        available: bool,
        reason: str | None = None,
    ) -> None:
        location = self._locations.get(media_id)
        if location is None:
            raise MediaNotFoundError(media_id)
        self._locations[media_id] = replace(
            location,
            available=available,
            unavailable_reason=None if available else reason,
        )

    def set_node_availability(
        self,
        node_id: str,
        *,
        available: bool,
        reason: str | None = None,
    ) -> None:
        self._nodes[node_id] = (available, None if available else reason)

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
        location = self._locations.get(media_id)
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
            node_state = self._nodes.get(location.node_id)
            if node_state is not None and not node_state[0]:
                raise MediaUnavailableError(node_state[1] or "node_unavailable")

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
        self._locations.clear()
        self._nodes.clear()
