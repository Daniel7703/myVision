"""Internal vector store contract with model version and filter isolation."""

from __future__ import annotations

import base64
import binascii
import json
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol


class VectorStoreError(RuntimeError):
    """Raised when a vector store operation cannot be completed."""


class VectorDimensionError(VectorStoreError):
    """Raised when a vector does not match its declared model dimensions."""


def time_partition_for_event(event_time: float) -> str:
    """Return the UTC day partition used to organize a vector record."""
    timestamp = float(event_time)
    if not math.isfinite(timestamp):
        raise VectorStoreError("Event time must be finite")
    try:
        moment = datetime.fromtimestamp(timestamp, tz=UTC)
    except (OverflowError, OSError, ValueError) as exc:
        raise VectorStoreError("Event time is out of range") from exc
    return moment.strftime("%Y-%m-%d")


@dataclass(frozen=True, slots=True)
class ModelVersion:
    """Identity of an embedding model and its preprocessing pipeline."""

    model_id: str
    model_version: str
    dimensions: int
    preprocessing_version: str


@dataclass(frozen=True, slots=True)
class VectorRecord:
    """A derived event embedding scoped by modality, model, and time partition."""

    event_id: str
    site_id: str
    camera_id: str
    modality: str
    model: ModelVersion
    embedding: tuple[float, ...]
    event_time: float
    label: str = ""
    attributes: Mapping[str, Any] = field(default_factory=dict)
    time_partition: str = ""

    def __post_init__(self) -> None:
        partition = self.time_partition.strip()
        if not partition:
            partition = time_partition_for_event(self.event_time)
        object.__setattr__(self, "time_partition", partition)


@dataclass(frozen=True, slots=True)
class VectorFilter:
    """Candidate filters pushed into the vector store.

    ``None`` means unrestricted while an empty set matches no records.
    ``attributes`` requires exact equality for every supplied key.
    """

    site_ids: frozenset[str] | None = None
    camera_ids: frozenset[str] | None = None
    labels: frozenset[str] | None = None
    attributes: Mapping[str, Any] = field(default_factory=dict)
    start_time: float | None = None
    end_time: float | None = None


@dataclass(frozen=True, slots=True)
class VectorQuery:
    embedding: tuple[float, ...]
    model: ModelVersion
    modalities: frozenset[str]
    filters: VectorFilter = field(default_factory=VectorFilter)
    limit: int = 20
    cursor: str | None = None


@dataclass(frozen=True, slots=True)
class VectorMatch:
    event_id: str
    modality: str
    distance: float
    model: ModelVersion
    site_id: str
    camera_id: str
    event_time: float
    label: str = ""


@dataclass(frozen=True, slots=True)
class VectorSearchResult:
    matches: tuple[VectorMatch, ...]
    next_cursor: str | None = None


class VectorStore(Protocol):
    """Persistence and nearest-neighbor query boundary for embedding vectors."""

    def upsert(self, records: Sequence[VectorRecord]) -> None: ...

    def delete(
        self,
        event_ids: Iterable[str],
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


def validate_vector_record(record: VectorRecord) -> None:
    """Validate a vector record before an adapter persists it."""
    if not record.event_id:
        raise VectorStoreError("Vector record requires an event_id")
    if not record.modality:
        raise VectorStoreError("Vector record requires a modality")
    if not record.model.model_id:
        raise VectorStoreError("Vector record requires a model_id")
    if not record.model.model_version:
        raise VectorStoreError("Vector record requires a model_version")
    if record.model.dimensions <= 0:
        raise VectorStoreError("Vector dimensions must be positive")
    if not record.model.preprocessing_version:
        raise VectorStoreError("Vector record requires a preprocessing_version")
    if not math.isfinite(float(record.event_time)):
        raise VectorStoreError("Event time must be finite")
    if not record.time_partition:
        raise VectorStoreError("Vector record requires a time_partition")
    if len(record.embedding) != record.model.dimensions:
        raise VectorDimensionError("Embedding length does not match model dimensions")
    if any(not math.isfinite(float(value)) for value in record.embedding):
        raise VectorStoreError("Embedding values must be finite")


def validate_vector_query(query: VectorQuery) -> None:
    """Validate a vector search request before executing it."""
    if not query.model.model_id:
        raise VectorStoreError("Query requires a model_id")
    if not query.model.model_version:
        raise VectorStoreError("Query requires a model_version")
    if query.model.dimensions <= 0:
        raise VectorStoreError("Query dimensions must be positive")
    if not query.model.preprocessing_version:
        raise VectorStoreError("Query requires a preprocessing_version")
    if len(query.embedding) != query.model.dimensions:
        raise VectorDimensionError(
            "Query embedding length does not match model dimensions"
        )
    if any(not math.isfinite(float(value)) for value in query.embedding):
        raise VectorStoreError("Query embedding values must be finite")
    if not query.modalities:
        raise VectorStoreError("Query requires at least one modality")
    if query.limit <= 0:
        raise VectorStoreError("Query limit must be positive")


def cosine_distance(left: Sequence[float], right: Sequence[float]) -> float:
    """Compute cosine distance in [0, 2] for equally sized vectors."""
    if len(left) != len(right):
        raise VectorDimensionError("Vectors must have the same dimensions")
    dot = 0.0
    left_norm = 0.0
    right_norm = 0.0
    for left_value, right_value in zip(left, right, strict=True):
        dot += left_value * right_value
        left_norm += left_value * left_value
        right_norm += right_value * right_value
    if left_norm == 0.0 or right_norm == 0.0:
        return 1.0
    similarity = dot / math.sqrt(left_norm * right_norm)
    similarity = max(-1.0, min(1.0, similarity))
    return 1.0 - similarity


def encode_vector_cursor(distance: float, event_id: str, modality: str) -> str:
    """Encode the last vector sort key as an opaque pagination cursor."""
    payload = json.dumps([distance, event_id, modality], separators=(",", ":")).encode(
        "utf-8"
    )
    return base64.urlsafe_b64encode(payload).decode("ascii")


def decode_vector_cursor(cursor: str) -> tuple[float, str, str]:
    """Decode an opaque vector cursor and reject malformed tokens."""
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii"))
        payload = json.loads(raw)
        if (
            not isinstance(payload, list)
            or len(payload) != 3
            or isinstance(payload[0], bool)
            or not isinstance(payload[1], str)
            or not isinstance(payload[2], str)
        ):
            raise ValueError("cursor payload must be [distance, event_id, modality]")
        return float(payload[0]), payload[1], payload[2]
    except (
        binascii.Error,
        TypeError,
        ValueError,
        UnicodeDecodeError,
    ) as exc:
        raise VectorStoreError("Invalid vector cursor") from exc
