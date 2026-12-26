"""Edge event vector generation, outbox payloads, and single-node indexing."""

from __future__ import annotations

import hashlib
import json
import math
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from myVision.scale.vector import (
    ModelVersion,
    VectorRecord,
    VectorStore,
    VectorStoreError,
    validate_vector_record,
)
from myVision.scale.vector_backfill import (
    DESCRIPTION_MODALITY,
    THUMBNAIL_MODALITY,
    BackfillEmbedder,
    BackfillEvent,
    NonVectorizableRecord,
)

VECTOR_ITEM_KIND = "vector"


class EdgeVectorError(RuntimeError):
    """Base error for edge vector generation and delivery."""


class InvalidEdgeVectorError(EdgeVectorError, ValueError):
    """Raised when edge vector input or payload data is invalid."""


def _validate_string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidEdgeVectorError(f"{name} must be a non-empty string")
    return value


def _validate_finite_number(value: Any, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
    ):
        raise InvalidEdgeVectorError(f"{name} must be a finite number")
    return float(value)


def _validate_model_version(model: Any) -> ModelVersion:
    if not isinstance(model, ModelVersion):
        raise InvalidEdgeVectorError("model must be a ModelVersion")
    if not isinstance(model.model_id, str) or not model.model_id.strip():
        raise InvalidEdgeVectorError("model_id must be a non-empty string")
    if not isinstance(model.model_version, str) or not model.model_version.strip():
        raise InvalidEdgeVectorError("model_version must be a non-empty string")
    if (
        isinstance(model.dimensions, bool)
        or not isinstance(model.dimensions, int)
        or model.dimensions < 1
    ):
        raise InvalidEdgeVectorError("model dimensions must be a positive integer")
    if (
        not isinstance(model.preprocessing_version, str)
        or not model.preprocessing_version.strip()
    ):
        raise InvalidEdgeVectorError("preprocessing_version must be a non-empty string")
    return model


def model_version_to_payload(model: ModelVersion) -> dict[str, Any]:
    """Serialize a model identity for compact outbox transport."""
    validated = _validate_model_version(model)
    return {
        "model_id": validated.model_id,
        "model_version": validated.model_version,
        "dimensions": validated.dimensions,
        "preprocessing_version": validated.preprocessing_version,
    }


def model_version_from_payload(payload: Any) -> ModelVersion:
    """Deserialize and validate a model identity payload."""
    if not isinstance(payload, Mapping):
        raise InvalidEdgeVectorError("model payload must be a mapping")
    try:
        model = ModelVersion(
            model_id=payload["model_id"],
            model_version=payload["model_version"],
            dimensions=payload["dimensions"],
            preprocessing_version=payload["preprocessing_version"],
        )
    except KeyError as exc:
        raise InvalidEdgeVectorError(f"model payload missing {exc.args[0]}") from exc
    return _validate_model_version(model)


def vector_record_to_payload(record: VectorRecord) -> dict[str, Any]:
    """Serialize one vector record into a compact JSON-compatible payload."""
    if not isinstance(record, VectorRecord):
        raise InvalidEdgeVectorError("record must be a VectorRecord")
    try:
        validate_vector_record(record)
    except VectorStoreError as exc:
        raise InvalidEdgeVectorError(str(exc)) from exc
    if not record.site_id or not record.camera_id:
        raise InvalidEdgeVectorError("record requires site_id and camera_id")
    payload = {
        "event_id": record.event_id,
        "site_id": record.site_id,
        "camera_id": record.camera_id,
        "modality": record.modality,
        "model": model_version_to_payload(record.model),
        "embedding": [float(value) for value in record.embedding],
        "event_time": float(record.event_time),
        "label": record.label,
        "attributes": dict(record.attributes),
        "time_partition": record.time_partition,
    }
    try:
        normalized = json.loads(
            json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
        )
    except (TypeError, ValueError) as exc:
        raise InvalidEdgeVectorError(
            "vector record payload must be JSON serializable"
        ) from exc
    if not isinstance(normalized, dict):
        raise InvalidEdgeVectorError("vector record payload must be a mapping")
    return normalized


def _coerce_payload_embedding(values: Any) -> tuple[float, ...]:
    if isinstance(values, (str, bytes, bytearray)) or not isinstance(values, Sequence):
        raise InvalidEdgeVectorError("embedding must be a sequence of numbers")
    result: list[float] = []
    for value in values:
        result.append(_validate_finite_number(value, "embedding value"))
    return tuple(result)


def vector_record_from_payload(payload: Any) -> VectorRecord:
    """Parse and validate one compact vector record payload."""
    if not isinstance(payload, Mapping):
        raise InvalidEdgeVectorError("vector payload must be a mapping")
    try:
        event_id = payload["event_id"]
        site_id = payload["site_id"]
        camera_id = payload["camera_id"]
        modality = payload["modality"]
        model_payload = payload["model"]
        embedding_payload = payload["embedding"]
        event_time_payload = payload["event_time"]
    except KeyError as exc:
        raise InvalidEdgeVectorError(f"vector payload missing {exc.args[0]}") from exc
    event_id = _validate_string(event_id, "event_id")
    site_id = _validate_string(site_id, "site_id")
    camera_id = _validate_string(camera_id, "camera_id")
    modality = _validate_string(modality, "modality")
    model = model_version_from_payload(model_payload)
    embedding = _coerce_payload_embedding(embedding_payload)
    event_time = _validate_finite_number(event_time_payload, "event_time")
    raw_label = payload.get("label", "")
    if raw_label is None:
        label = ""
    elif isinstance(raw_label, str):
        label = raw_label
    else:
        raise InvalidEdgeVectorError("label must be a string")
    raw_attributes = payload.get("attributes", {})
    if raw_attributes is None:
        attributes: dict[str, Any] = {}
    elif isinstance(raw_attributes, Mapping):
        try:
            normalized_attributes = json.loads(
                json.dumps(
                    dict(raw_attributes),
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                    allow_nan=False,
                )
            )
        except (TypeError, ValueError) as exc:
            raise InvalidEdgeVectorError(
                "vector attributes must be JSON serializable"
            ) from exc
        if not isinstance(normalized_attributes, dict):
            raise InvalidEdgeVectorError("attributes must be a mapping")
        attributes = normalized_attributes
    else:
        raise InvalidEdgeVectorError("attributes must be a mapping")
    raw_partition = payload.get("time_partition", "")
    if raw_partition is None:
        time_partition = ""
    elif isinstance(raw_partition, str):
        time_partition = raw_partition
    else:
        raise InvalidEdgeVectorError("time_partition must be a string")
    record = VectorRecord(
        event_id=event_id,
        site_id=site_id,
        camera_id=camera_id,
        modality=modality,
        model=model,
        embedding=embedding,
        event_time=event_time,
        label=label,
        attributes=attributes,
        time_partition=time_partition,
    )
    try:
        validate_vector_record(record)
    except VectorStoreError as exc:
        raise InvalidEdgeVectorError(str(exc)) from exc
    return record


def _coerce_embedding(
    values: Any,
    model: ModelVersion,
    modality: str,
) -> tuple[float, ...]:
    if isinstance(values, (str, bytes, bytearray)) or not isinstance(values, Sequence):
        raise InvalidEdgeVectorError(
            f"{modality} embedder must return a sequence of numbers"
        )
    embedding: list[float] = []
    for value in values:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
        ):
            raise InvalidEdgeVectorError(
                f"{modality} embedding values must be finite numbers"
            )
        embedding.append(float(value))
    if len(embedding) != model.dimensions:
        raise InvalidEdgeVectorError(
            f"{modality} embedding length {len(embedding)} does not match "
            f"model dimensions {model.dimensions}"
        )
    return tuple(embedding)


@dataclass(frozen=True, slots=True)
class EdgeVectorBatch:
    """Generated vectors and unavailable modalities for one event."""

    records: tuple[VectorRecord, ...]
    missing_modalities: tuple[str, ...] = ()

    @property
    def indexed_modalities(self) -> tuple[str, ...]:
        return tuple(
            THUMBNAIL_MODALITY
            if record.modality == THUMBNAIL_MODALITY
            else DESCRIPTION_MODALITY
            for record in self.records
        )


class EdgeVectorGenerator:
    """Generate versioned event vectors from available local event source data."""

    def __init__(self, embedder: BackfillEmbedder, model: ModelVersion) -> None:
        self._model = _validate_model_version(model)
        if not callable(getattr(embedder, "embed_thumbnail", None)):
            raise InvalidEdgeVectorError("embedder must provide embed_thumbnail")
        if not callable(getattr(embedder, "embed_description", None)):
            raise InvalidEdgeVectorError("embedder must provide embed_description")
        self._embedder = embedder

    @property
    def model(self) -> ModelVersion:
        return self._model

    def generate(self, event: BackfillEvent) -> tuple[VectorRecord, ...]:
        """Return vectors for all available modalities of an event."""
        return self.generate_batch(event).records

    def generate_batch(self, event: BackfillEvent) -> EdgeVectorBatch:
        """Return generated vectors and the source modalities that are missing."""
        if not isinstance(event, BackfillEvent):
            raise InvalidEdgeVectorError("event must be a BackfillEvent")
        records: list[VectorRecord] = []
        attributes = dict(event.attributes)
        if event.thumbnail is not None:
            try:
                raw_thumbnail = self._embedder.embed_thumbnail(event, event.thumbnail)
            except InvalidEdgeVectorError:
                raise
            except Exception as exc:
                raise EdgeVectorError(
                    f"thumbnail embedding failed for event {event.event_id}"
                ) from exc
            embedding = _coerce_embedding(
                raw_thumbnail, self._model, THUMBNAIL_MODALITY
            )
            record = VectorRecord(
                event_id=event.event_id,
                site_id=event.site_id,
                camera_id=event.camera_id,
                modality=THUMBNAIL_MODALITY,
                model=self._model,
                embedding=embedding,
                event_time=event.start_time,
                label=event.label,
                attributes=attributes,
            )
            try:
                validate_vector_record(record)
            except VectorStoreError as exc:
                raise InvalidEdgeVectorError(str(exc)) from exc
            records.append(record)
        if event.description:
            try:
                raw_description = self._embedder.embed_description(
                    event, event.description
                )
            except InvalidEdgeVectorError:
                raise
            except Exception as exc:
                raise EdgeVectorError(
                    f"description embedding failed for event {event.event_id}"
                ) from exc
            embedding = _coerce_embedding(
                raw_description, self._model, DESCRIPTION_MODALITY
            )
            record = VectorRecord(
                event_id=event.event_id,
                site_id=event.site_id,
                camera_id=event.camera_id,
                modality=DESCRIPTION_MODALITY,
                model=self._model,
                embedding=embedding,
                event_time=event.start_time,
                label=event.label,
                attributes=attributes,
            )
            try:
                validate_vector_record(record)
            except VectorStoreError as exc:
                raise InvalidEdgeVectorError(str(exc)) from exc
            records.append(record)
        return EdgeVectorBatch(
            records=tuple(records),
            missing_modalities=event.missing_modalities,
        )


def vector_outbox_identity(
    event_id: str,
    modality: str,
    model: ModelVersion,
    *,
    node_id: str | None = None,
) -> tuple[str, str]:
    """Return deterministic, token-safe outbox identifiers for a vector."""
    event_id = _validate_string(event_id, "event_id")
    modality = _validate_string(modality, "modality")
    validated_model = _validate_model_version(model)
    if node_id is not None:
        node_id = _validate_string(node_id, "node_id")
    identity = json.dumps(
        [
            node_id or "",
            event_id,
            modality,
            validated_model.model_id,
            validated_model.model_version,
            validated_model.dimensions,
            validated_model.preprocessing_version,
        ],
        separators=(",", ":"),
        ensure_ascii=False,
    )
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return f"vec-{digest[:32]}", f"vector:{digest[:48]}"


def vector_record_identity(
    record: VectorRecord,
    *,
    node_id: str | None = None,
) -> tuple[str, str]:
    if not isinstance(record, VectorRecord):
        raise InvalidEdgeVectorError("record must be a VectorRecord")
    return vector_outbox_identity(
        record.event_id,
        record.modality,
        record.model,
        node_id=node_id,
    )


@dataclass(frozen=True, slots=True)
class EdgeVectorOutboxItem:
    """One compact vector outbox item ready for persistent enqueue."""

    item_id: str
    idempotency_key: str
    payload: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "idempotency_key": self.idempotency_key,
            "kind": VECTOR_ITEM_KIND,
            "payload": dict(self.payload),
        }


class EdgeVectorPublisher:
    """Build and publish compact vector records through an enqueue callback."""

    def __init__(
        self,
        generator: EdgeVectorGenerator,
        *,
        node_id: str | None = None,
        priority: int = 7,
    ) -> None:
        if not isinstance(generator, EdgeVectorGenerator):
            raise InvalidEdgeVectorError("generator must be an EdgeVectorGenerator")
        if node_id is not None:
            node_id = _validate_string(node_id, "node_id")
        if isinstance(priority, bool) or not isinstance(priority, int) or priority < 0:
            raise InvalidEdgeVectorError("priority must be a non-negative integer")
        self._generator = generator
        self._node_id = node_id
        self._priority = priority

    @property
    def priority(self) -> int:
        return self._priority

    def build_items(
        self,
        event: BackfillEvent,
    ) -> tuple[EdgeVectorOutboxItem, ...]:
        """Generate vectors and convert them into compact outbox items."""
        records = self._generator.generate(event)
        items: list[EdgeVectorOutboxItem] = []
        for record in records:
            item_id, idempotency_key = vector_record_identity(
                record, node_id=self._node_id
            )
            items.append(
                EdgeVectorOutboxItem(
                    item_id=item_id,
                    idempotency_key=idempotency_key,
                    payload=vector_record_to_payload(record),
                )
            )
        return tuple(items)

    def publish(
        self,
        event: BackfillEvent,
        enqueue: Callable[..., Any],
    ) -> tuple[EdgeVectorOutboxItem, ...]:
        """Invoke the enqueue callback for each generated vector item."""
        if not callable(enqueue):
            raise InvalidEdgeVectorError("enqueue must be callable")
        items = self.build_items(event)
        for item in items:
            enqueue(
                VECTOR_ITEM_KIND,
                item.payload,
                item_id=item.item_id,
                idempotency_key=item.idempotency_key,
                priority=self._priority,
            )
        return items


class VectorIngestApplier:
    """Center-side ingest applier that writes vector payloads idempotently."""

    def __init__(self, store: VectorStore) -> None:
        if not callable(getattr(store, "upsert", None)):
            raise InvalidEdgeVectorError("store must provide upsert")
        self._store = store

    @property
    def store(self) -> VectorStore:
        return self._store

    def apply(self, payload: Mapping[str, Any]) -> None:
        if not isinstance(payload, Mapping):
            raise InvalidEdgeVectorError("vector payload must be a mapping")
        if "records" in payload:
            raw_records = payload.get("records")
            if isinstance(raw_records, (str, bytes, bytearray)) or not isinstance(
                raw_records, Sequence
            ):
                raise InvalidEdgeVectorError("records must be a sequence")
            if not raw_records:
                raise InvalidEdgeVectorError("records must not be empty")
            records = tuple(vector_record_from_payload(item) for item in raw_records)
        else:
            records = (vector_record_from_payload(payload),)
        self._store.upsert(records)

    def __call__(self, payload: Mapping[str, Any]) -> None:
        self.apply(payload)


@dataclass(frozen=True, slots=True)
class SingleNodeIndexResult:
    """Summary of one direct single-node event vector indexing pass."""

    processed_events: int
    indexed_records: int
    indexed_thumbnails: int
    indexed_descriptions: int
    non_vectorizable: tuple[NonVectorizableRecord, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "processed_events": self.processed_events,
            "indexed_records": self.indexed_records,
            "indexed_thumbnails": self.indexed_thumbnails,
            "indexed_descriptions": self.indexed_descriptions,
            "non_vectorizable": [record.to_dict() for record in self.non_vectorizable],
        }


class SingleNodeVectorIndexer:
    """Direct local indexing path for single-node deployments."""

    def __init__(
        self,
        embedder: BackfillEmbedder,
        model: ModelVersion,
        store: VectorStore,
    ) -> None:
        self._generator = EdgeVectorGenerator(embedder, model)
        if not callable(getattr(store, "upsert", None)):
            raise InvalidEdgeVectorError("store must provide upsert")
        self._store = store
        self._lock = threading.RLock()
        self._non_vectorizable: dict[str, NonVectorizableRecord] = {}

    @property
    def model(self) -> ModelVersion:
        return self._generator.model

    @property
    def non_vectorizable(self) -> tuple[NonVectorizableRecord, ...]:
        with self._lock:
            return tuple(
                sorted(
                    self._non_vectorizable.values(),
                    key=lambda record: record.event_id,
                )
            )

    def get_non_vectorizable(self, event_id: str) -> NonVectorizableRecord | None:
        resolved = _validate_string(event_id, "event_id")
        with self._lock:
            return self._non_vectorizable.get(resolved)

    def index_event(self, event: BackfillEvent) -> tuple[VectorRecord, ...]:
        """Generate and upsert vectors for one event into the local store."""
        batch = self._generator.generate_batch(event)
        self._commit_batch(event, batch)
        return batch.records

    def _commit_batch(self, event: BackfillEvent, batch: EdgeVectorBatch) -> None:
        if batch.records:
            self._store.upsert(batch.records)
        with self._lock:
            if batch.missing_modalities:
                self._non_vectorizable[event.event_id] = NonVectorizableRecord(
                    event_id=event.event_id,
                    camera_id=event.camera_id,
                    site_id=event.site_id,
                    event_time=event.start_time,
                    missing_modalities=batch.missing_modalities,
                )
            else:
                self._non_vectorizable.pop(event.event_id, None)

    def index_events(self, events: Iterable[BackfillEvent]) -> SingleNodeIndexResult:
        """Index a stream of events and report progress and missing sources."""
        processed = 0
        thumbnails = 0
        descriptions = 0
        missing_records: list[NonVectorizableRecord] = []
        for event in events:
            if not isinstance(event, BackfillEvent):
                raise InvalidEdgeVectorError("events must yield BackfillEvent")
            batch = self._generator.generate_batch(event)
            self._commit_batch(event, batch)
            processed += 1
            thumbnails += sum(
                1 for record in batch.records if record.modality == THUMBNAIL_MODALITY
            )
            descriptions += sum(
                1 for record in batch.records if record.modality == DESCRIPTION_MODALITY
            )
            record = self.get_non_vectorizable(event.event_id)
            if batch.missing_modalities and record is not None:
                missing_records.append(record)
        missing_records.sort(key=lambda record: record.event_id)
        return SingleNodeIndexResult(
            processed_events=processed,
            indexed_records=thumbnails + descriptions,
            indexed_thumbnails=thumbnails,
            indexed_descriptions=descriptions,
            non_vectorizable=tuple(missing_records),
        )


__all__ = [
    "VECTOR_ITEM_KIND",
    "EdgeVectorBatch",
    "EdgeVectorError",
    "EdgeVectorGenerator",
    "EdgeVectorOutboxItem",
    "EdgeVectorPublisher",
    "InvalidEdgeVectorError",
    "SingleNodeIndexResult",
    "SingleNodeVectorIndexer",
    "VectorIngestApplier",
    "model_version_from_payload",
    "model_version_to_payload",
    "vector_outbox_identity",
    "vector_record_from_payload",
    "vector_record_identity",
    "vector_record_to_payload",
]
