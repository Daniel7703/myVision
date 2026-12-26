"""Incremental retained-history backfill for semantic search vectors."""

from __future__ import annotations

import copy
import logging
import math
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, cast

from myVision.scale.config_policy import (
    DEFAULT_RETENTION_DAYS,
    is_semantic_search_enabled,
)
from myVision.scale.local_state import (
    InvalidLocalStateError,
    LocalStateError,
    LocalStateStore,
)
from myVision.scale.policy import InheritancePolicyResolver, PolicyResolver
from myVision.scale.semantic_index import (
    SemanticIndexState,
    SemanticSearchIndexStateMachine,
)
from myVision.scale.vector import (
    ModelVersion,
    VectorRecord,
    VectorStore,
    validate_vector_record,
)

logger = logging.getLogger(__name__)

DEFAULT_SITE_ID = "default"
DEFAULT_SHARD_SECONDS = 86400
CHECKPOINT_VERSION = 1
CHECKPOINT_PREFIX = "vector-backfill"
THUMBNAIL_MODALITY = "thumbnail"
DESCRIPTION_MODALITY = "description"
NON_VECTORIZABLE_REASON = "missing_source_data"


class BackfillError(RuntimeError):
    """Base error for semantic search vector backfill operations."""


class InvalidBackfillError(BackfillError, ValueError):
    """Raised when backfill input or configuration is invalid."""


class BackfillCheckpointError(BackfillError):
    """Raised when a persisted backfill checkpoint cannot be used."""


def _validate_nonempty_string(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidBackfillError(f"{name} must be a non-empty string")
    return value


def _validate_finite_number(name: str, value: Any) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
    ):
        raise InvalidBackfillError(f"{name} must be a finite number")
    return float(value)


def _validate_nonnegative_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InvalidBackfillError(f"{name} must be a non-negative integer")
    return value


def _event_time_to_epoch(value: Any) -> float:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC).timestamp()
        return value.timestamp()
    return _validate_finite_number("event start_time", value)


@dataclass(frozen=True, slots=True)
class BackfillEvent:
    """Source event data needed to generate semantic search vectors."""

    event_id: str
    camera_id: str
    start_time: float
    site_id: str = DEFAULT_SITE_ID
    label: str = ""
    attributes: Mapping[str, Any] = field(default_factory=dict)
    thumbnail: bytes | None = None
    description: str = ""

    def __post_init__(self) -> None:
        event_id = _validate_nonempty_string("event_id", self.event_id)
        camera_id = _validate_nonempty_string("camera_id", self.camera_id)
        site_id = _validate_nonempty_string("site_id", self.site_id)
        start_time = _validate_finite_number("start_time", self.start_time)
        label_value: Any = self.label
        if label_value is None:
            label = ""
        elif not isinstance(label_value, str):
            raise InvalidBackfillError("label must be a string")
        else:
            label = label_value
        if not isinstance(self.attributes, Mapping):
            raise InvalidBackfillError("attributes must be a mapping")
        description_value: Any = self.description
        if description_value is None:
            description = ""
        elif not isinstance(description_value, str):
            raise InvalidBackfillError("description must be a string")
        else:
            description = description_value.strip()
        thumbnail_value: Any = self.thumbnail
        thumbnail: bytes | None
        if thumbnail_value is None:
            thumbnail = None
        elif isinstance(thumbnail_value, bytes):
            thumbnail = thumbnail_value or None
        elif isinstance(thumbnail_value, (bytearray, memoryview)):
            thumbnail = bytes(thumbnail_value) or None
        else:
            raise InvalidBackfillError("thumbnail must be bytes or None")
        object.__setattr__(self, "event_id", event_id)
        object.__setattr__(self, "camera_id", camera_id)
        object.__setattr__(self, "site_id", site_id)
        object.__setattr__(self, "start_time", start_time)
        object.__setattr__(self, "label", label)
        object.__setattr__(self, "attributes", dict(self.attributes))
        object.__setattr__(self, "thumbnail", thumbnail)
        object.__setattr__(self, "description", description)

    @property
    def has_thumbnail(self) -> bool:
        """Whether a usable thumbnail is available for embedding."""
        return self.thumbnail is not None

    @property
    def has_description(self) -> bool:
        """Whether a non-empty description is available for embedding."""
        return bool(self.description)

    @property
    def missing_modalities(self) -> tuple[str, ...]:
        """Return the modalities that cannot be vectorized for this event."""
        missing: list[str] = []
        if not self.has_thumbnail:
            missing.append(THUMBNAIL_MODALITY)
        if not self.has_description:
            missing.append(DESCRIPTION_MODALITY)
        return tuple(missing)


class BackfillEventSource(Protocol):
    """Historical event source ordered newest first within a shard."""

    def iter_events(
        self,
        camera_id: str,
        start_time: float,
        end_time: float,
        *,
        site_id: str = DEFAULT_SITE_ID,
        before: tuple[float, str] | None = None,
        limit: int | None = None,
    ) -> Iterable[BackfillEvent]: ...


class PeeweeEventSource:
    """Event source reading retained Event rows and their source media."""

    def __init__(
        self,
        *,
        event_model: Any | None = None,
        thumbnail_loader: Callable[[Any], bytes | None] | None = None,
    ) -> None:
        self._event_model = event_model
        self._thumbnail_loader = thumbnail_loader

    def _model(self) -> Any:
        if self._event_model is not None:
            return self._event_model
        from myVision.models import Event

        return Event

    def _load_thumbnail(self, event: Any) -> bytes | None:
        loader = self._thumbnail_loader
        if loader is None:
            from myVision.util.file import get_event_thumbnail_bytes

            loader = get_event_thumbnail_bytes
        try:
            thumbnail: Any = loader(event)
        except (OSError, ValueError):
            return None
        if isinstance(thumbnail, (bytearray, memoryview)):
            thumbnail = bytes(thumbnail)
        if not isinstance(thumbnail, bytes) or not thumbnail:
            return None
        return thumbnail

    def iter_events(
        self,
        camera_id: str,
        start_time: float,
        end_time: float,
        *,
        site_id: str = DEFAULT_SITE_ID,
        before: tuple[float, str] | None = None,
        limit: int | None = None,
    ) -> Iterator[BackfillEvent]:
        camera_id = _validate_nonempty_string("camera_id", camera_id)
        site_id = _validate_nonempty_string("site_id", site_id)
        start = _validate_finite_number("start_time", start_time)
        end = _validate_finite_number("end_time", end_time)
        if end <= start:
            return
        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or limit < 1
        ):
            raise InvalidBackfillError("limit must be a positive integer")
        if before is not None:
            if len(before) != 2:
                raise InvalidBackfillError("before must be (start_time, event_id)")
            before_time = _validate_finite_number("before start_time", before[0])
            before_id = _validate_nonempty_string("before event_id", before[1])
        else:
            before_time = None
            before_id = ""

        model = self._model()
        query = model.select().where(
            (model.camera == camera_id)
            & (model.start_time >= start)
            & (model.start_time < end)
        )
        if before_time is not None:
            query = query.where(
                (model.start_time < before_time)
                | ((model.start_time == before_time) & (model.id < before_id))
            )
        query = query.order_by(model.start_time.desc(), model.id.desc())
        if limit is not None:
            query = query.limit(limit)

        for event in query:
            data = event.data if isinstance(event.data, Mapping) else {}
            raw_description = data.get("description")
            description = (
                raw_description.strip() if isinstance(raw_description, str) else ""
            )
            attributes = {
                str(key): value for key, value in data.items() if key != "description"
            }
            yield BackfillEvent(
                event_id=str(event.id),
                camera_id=str(event.camera),
                site_id=site_id,
                start_time=_event_time_to_epoch(event.start_time),
                label=str(getattr(event, "label", "") or ""),
                attributes=attributes,
                thumbnail=self._load_thumbnail(event),
                description=description,
            )


class BackfillEmbedder(Protocol):
    """Embedding boundary used by retained-history backfill."""

    def embed_thumbnail(
        self, event: BackfillEvent, thumbnail: bytes
    ) -> Sequence[float]: ...

    def embed_description(
        self, event: BackfillEvent, description: str
    ) -> Sequence[float]: ...


class EmbeddingsBackfillEmbedder:
    """Backfill embedder backed by the running Embeddings processor."""

    def __init__(
        self,
        embeddings: Any,
        *,
        timeout: float | None = None,
    ) -> None:
        self._embeddings = embeddings
        self._timeout = timeout

    def embed_thumbnail(
        self, event: BackfillEvent, thumbnail: bytes
    ) -> tuple[float, ...]:
        values = self._embeddings.embed_thumbnail(
            event.event_id,
            thumbnail,
            upsert=False,
            timeout=self._timeout,
        )
        return tuple(float(value) for value in values)

    def embed_description(
        self, event: BackfillEvent, description: str
    ) -> tuple[float, ...]:
        values = self._embeddings.embed_description(
            event.event_id,
            description,
            upsert=False,
            timeout=self._timeout,
        )
        return tuple(float(value) for value in values)


@dataclass(frozen=True, slots=True)
class BackfillCameraTarget:
    """Camera scope and retention boundary to backfill."""

    camera_id: str
    site_id: str = DEFAULT_SITE_ID
    retention_days: int = DEFAULT_RETENTION_DAYS

    def __post_init__(self) -> None:
        camera_id = _validate_nonempty_string("camera_id", self.camera_id)
        site_id = _validate_nonempty_string("site_id", self.site_id)
        if (
            isinstance(self.retention_days, bool)
            or not isinstance(self.retention_days, int)
            or self.retention_days < 1
        ):
            raise InvalidBackfillError("retention_days must be a positive integer")
        object.__setattr__(self, "camera_id", camera_id)
        object.__setattr__(self, "site_id", site_id)


def _retention_policy_days(policy: Any) -> int | None:
    if policy is None:
        return None
    resolved_days = getattr(policy, "resolved_days", None)
    if callable(resolved_days):
        value = resolved_days()
    else:
        value = getattr(policy, "retention_days", None)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise InvalidBackfillError("Retention days must be positive")
    return value


def resolve_backfill_targets(
    config: Any,
    resolver: PolicyResolver | None = None,
) -> tuple[BackfillCameraTarget, ...]:
    """Resolve enabled cameras and effective retention bounds from config."""
    cameras = getattr(config, "cameras", None)
    if not isinstance(cameras, Mapping):
        return ()
    policy_resolver = resolver or InheritancePolicyResolver()
    sites = getattr(config, "sites", None)
    global_days = _retention_policy_days(getattr(config, "retention_policy", None))

    targets: list[BackfillCameraTarget] = []
    for camera_id in sorted(
        key for key in cameras.keys() if isinstance(key, str) and key.strip()
    ):
        if not is_semantic_search_enabled(config, camera_id, policy_resolver):
            continue
        camera = cameras[camera_id]
        raw_site = getattr(camera, "site", None)
        site_id = (
            raw_site
            if isinstance(raw_site, str) and raw_site.strip()
            else DEFAULT_SITE_ID
        )
        site = (
            sites.get(site_id)
            if isinstance(sites, Mapping) and site_id != DEFAULT_SITE_ID
            else None
        )
        resolved = policy_resolver.resolve_retention_days(
            default_days=DEFAULT_RETENTION_DAYS,
            global_days=global_days,
            site_days=(
                _retention_policy_days(getattr(site, "retention_policy", None))
                if site is not None
                else None
            ),
            camera_days=_retention_policy_days(
                getattr(camera, "retention_policy", None)
            ),
        )
        targets.append(
            BackfillCameraTarget(
                camera_id=camera_id,
                site_id=site_id,
                retention_days=resolved.value,
            )
        )
    return tuple(targets)


@dataclass(frozen=True, slots=True)
class BackfillShard:
    """One deterministic camera/time slice of retained history."""

    camera_id: str
    site_id: str
    start_time: float
    end_time: float

    def __post_init__(self) -> None:
        camera_id = _validate_nonempty_string("camera_id", self.camera_id)
        site_id = _validate_nonempty_string("site_id", self.site_id)
        start = _validate_finite_number("start_time", self.start_time)
        end = _validate_finite_number("end_time", self.end_time)
        if end <= start:
            raise InvalidBackfillError("shard end_time must exceed start_time")
        object.__setattr__(self, "camera_id", camera_id)
        object.__setattr__(self, "site_id", site_id)
        object.__setattr__(self, "start_time", start)
        object.__setattr__(self, "end_time", end)

    @property
    def key(self) -> str:
        """Return a stable key used by checkpoints and progress events."""
        return f"{self.camera_id}:{self.start_time:.6f}:{self.end_time:.6f}"


def plan_backfill_shards(
    targets: Iterable[BackfillCameraTarget],
    *,
    now: float,
    shard_seconds: int = DEFAULT_SHARD_SECONDS,
) -> tuple[BackfillShard, ...]:
    """Plan aligned, clipped camera/time shards ordered newest first."""
    current_time = _validate_finite_number("now", now)
    if (
        isinstance(shard_seconds, bool)
        or not isinstance(shard_seconds, int)
        or shard_seconds < 1
    ):
        raise InvalidBackfillError("shard_seconds must be a positive integer")
    normalized_targets = list(targets)
    seen: set[str] = set()
    for target in normalized_targets:
        if not isinstance(target, BackfillCameraTarget):
            raise InvalidBackfillError(
                "targets must contain BackfillCameraTarget values"
            )
        if target.camera_id in seen:
            raise InvalidBackfillError(
                f"Duplicate backfill target for camera '{target.camera_id}'"
            )
        seen.add(target.camera_id)

    shards: list[BackfillShard] = []
    for target in normalized_targets:
        retention_start = current_time - target.retention_days * 86400.0
        first_bucket = math.floor(retention_start / shard_seconds)
        last_bucket = math.ceil(current_time / shard_seconds) - 1
        for bucket in range(last_bucket, first_bucket - 1, -1):
            bucket_start = float(bucket * shard_seconds)
            start = max(bucket_start, retention_start)
            end = min(bucket_start + shard_seconds, current_time)
            if end <= start:
                continue
            shards.append(
                BackfillShard(
                    camera_id=target.camera_id,
                    site_id=target.site_id,
                    start_time=start,
                    end_time=end,
                )
            )
    shards.sort(
        key=lambda shard: (
            -shard.start_time,
            -shard.end_time,
            shard.camera_id,
            shard.site_id,
        )
    )
    return tuple(shards)


@dataclass(frozen=True, slots=True)
class NonVectorizableRecord:
    """Record of an event whose missing source modalities were skipped."""

    event_id: str
    camera_id: str
    site_id: str
    event_time: float
    missing_modalities: tuple[str, ...]
    reason: str = NON_VECTORIZABLE_REASON

    def __post_init__(self) -> None:
        event_id = _validate_nonempty_string("event_id", self.event_id)
        camera_id = _validate_nonempty_string("camera_id", self.camera_id)
        site_id = _validate_nonempty_string("site_id", self.site_id)
        event_time = _validate_finite_number("event_time", self.event_time)
        if not self.missing_modalities:
            raise InvalidBackfillError("missing_modalities must not be empty")
        if any(
            modality not in (THUMBNAIL_MODALITY, DESCRIPTION_MODALITY)
            for modality in self.missing_modalities
        ):
            raise InvalidBackfillError("Unknown missing modality")
        if not self.reason:
            raise InvalidBackfillError("reason must not be empty")
        object.__setattr__(self, "event_id", event_id)
        object.__setattr__(self, "camera_id", camera_id)
        object.__setattr__(self, "site_id", site_id)
        object.__setattr__(self, "event_time", event_time)
        object.__setattr__(self, "missing_modalities", tuple(self.missing_modalities))

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "camera_id": self.camera_id,
            "site_id": self.site_id,
            "event_time": self.event_time,
            "missing_modalities": list(self.missing_modalities),
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class BackfillProgress:
    """Progress snapshot emitted during and after a backfill run."""

    phase: Literal["started", "event", "shard", "completed"]
    total_shards: int
    completed_shards: int
    processed_events: int
    embedded_thumbnails: int
    embedded_descriptions: int
    non_vectorizable: int
    coverage_start: float | None
    coverage_end: float | None
    current_shard: str | None = None
    current_camera_id: str | None = None

    @property
    def progress(self) -> float:
        if self.total_shards <= 0:
            return 1.0 if self.phase == "completed" else 0.0
        return min(1.0, self.completed_shards / self.total_shards)

    def to_dict(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "progress": self.progress,
            "total_shards": self.total_shards,
            "completed_shards": self.completed_shards,
            "processed_events": self.processed_events,
            "embedded_thumbnails": self.embedded_thumbnails,
            "embedded_descriptions": self.embedded_descriptions,
            "non_vectorizable": self.non_vectorizable,
            "coverage_start": self.coverage_start,
            "coverage_end": self.coverage_end,
            "current_shard": self.current_shard,
            "current_camera_id": self.current_camera_id,
        }


@dataclass(frozen=True, slots=True)
class BackfillRunResult:
    """Summary of one backfill invocation and its cumulative progress."""

    completed: bool
    total_shards: int
    completed_shards: int
    processed_events: int
    total_processed_events: int
    embedded_thumbnails: int
    embedded_descriptions: int
    total_embedded_thumbnails: int
    total_embedded_descriptions: int
    non_vectorizable: tuple[NonVectorizableRecord, ...]
    coverage_start: float | None
    coverage_end: float | None
    resumed: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "completed": self.completed,
            "total_shards": self.total_shards,
            "completed_shards": self.completed_shards,
            "processed_events": self.processed_events,
            "total_processed_events": self.total_processed_events,
            "embedded_thumbnails": self.embedded_thumbnails,
            "embedded_descriptions": self.embedded_descriptions,
            "total_embedded_thumbnails": self.total_embedded_thumbnails,
            "total_embedded_descriptions": self.total_embedded_descriptions,
            "non_vectorizable": [record.to_dict() for record in self.non_vectorizable],
            "coverage_start": self.coverage_start,
            "coverage_end": self.coverage_end,
            "resumed": self.resumed,
        }


class BackfillCheckpointStore(Protocol):
    """Persistence boundary for resumable backfill checkpoints."""

    def load(self, key: str) -> Mapping[str, Any] | None: ...

    def save(self, key: str, payload: Mapping[str, Any]) -> None: ...


class MemoryBackfillCheckpointStore:
    """In-memory checkpoint store useful for tests and short-lived tasks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._payloads: dict[str, dict[str, Any]] = {}

    def load(self, key: str) -> Mapping[str, Any] | None:
        _validate_nonempty_string("checkpoint key", key)
        with self._lock:
            payload = self._payloads.get(key)
            return copy.deepcopy(payload) if payload is not None else None

    def save(self, key: str, payload: Mapping[str, Any]) -> None:
        _validate_nonempty_string("checkpoint key", key)
        with self._lock:
            self._payloads[key] = copy.deepcopy(dict(payload))


class LocalStateBackfillCheckpointStore:
    """Checkpoint store backed by the node LocalStateStore SQLite database."""

    def __init__(
        self,
        store: LocalStateStore,
        *,
        prefix: str = CHECKPOINT_PREFIX,
    ) -> None:
        if not isinstance(store, LocalStateStore):
            raise InvalidBackfillError("store must be a LocalStateStore")
        prefix = _validate_nonempty_string("prefix", prefix)
        self._store = store
        self._prefix = prefix

    def _name(self, key: str) -> str:
        normalized = _validate_nonempty_string("checkpoint key", key)
        return f"{self._prefix}:{normalized}"

    def load(self, key: str) -> Mapping[str, Any] | None:
        try:
            checkpoint = self._store.load_checkpoint(self._name(key))
        except (LocalStateError, InvalidLocalStateError) as exc:
            raise BackfillCheckpointError(
                f"Unable to load backfill checkpoint: {exc}"
            ) from exc
        if checkpoint is None:
            return None
        if not isinstance(checkpoint.payload, Mapping):
            raise BackfillCheckpointError(
                "Backfill checkpoint payload must be a mapping"
            )
        return cast(Mapping[str, Any], checkpoint.payload)

    def save(self, key: str, payload: Mapping[str, Any]) -> None:
        try:
            self._store.save_checkpoint(self._name(key), dict(payload))
        except (LocalStateError, InvalidLocalStateError) as exc:
            raise BackfillCheckpointError(
                f"Unable to save backfill checkpoint: {exc}"
            ) from exc


def _checkpoint_payload(state: _BackfillState) -> dict[str, Any]:
    return {
        "version": CHECKPOINT_VERSION,
        "completed_shards": sorted(state.completed_shards),
        "cursors": {
            key: [cursor_time, cursor_event_id]
            for key, (cursor_time, cursor_event_id) in sorted(state.cursors.items())
        },
        "non_vectorizable": [
            record.to_dict()
            for record in sorted(
                state.non_vectorizable.values(),
                key=lambda record: record.event_id,
            )
        ],
        "processed_events": state.processed_events,
        "embedded_thumbnails": state.embedded_thumbnails,
        "embedded_descriptions": state.embedded_descriptions,
    }


@dataclass(slots=True)
class _BackfillState:
    completed_shards: set[str] = field(default_factory=set)
    cursors: dict[str, tuple[float, str]] = field(default_factory=dict)
    non_vectorizable: dict[str, NonVectorizableRecord] = field(default_factory=dict)
    processed_events: int = 0
    embedded_thumbnails: int = 0
    embedded_descriptions: int = 0


def _parse_checkpoint(
    payload: Mapping[str, Any] | None,
) -> _BackfillState:
    state = _BackfillState()
    if payload is None:
        return state
    if not isinstance(payload, Mapping):
        raise BackfillCheckpointError("Backfill checkpoint payload must be a mapping")
    version = payload.get("version")
    if version != CHECKPOINT_VERSION:
        raise BackfillCheckpointError(
            f"Unsupported backfill checkpoint version: {version!r}"
        )
    raw_completed = payload.get("completed_shards", [])
    if not isinstance(raw_completed, list):
        raise BackfillCheckpointError("completed_shards must be a list")
    for item in raw_completed:
        if not isinstance(item, str) or not item.strip():
            raise BackfillCheckpointError("completed_shards entries must be strings")
        state.completed_shards.add(item)
    raw_cursors = payload.get("cursors", {})
    if not isinstance(raw_cursors, Mapping):
        raise BackfillCheckpointError("cursors must be a mapping")
    for key, value in raw_cursors.items():
        if not isinstance(key, str) or not key.strip():
            raise BackfillCheckpointError("cursor keys must be strings")
        if not isinstance(value, list) or len(value) != 2:
            raise BackfillCheckpointError(
                "cursor values must be [start_time, event_id]"
            )
        cursor_time = _checkpoint_float(value[0], "cursor start_time")
        cursor_event_id = value[1]
        if not isinstance(cursor_event_id, str) or not cursor_event_id.strip():
            raise BackfillCheckpointError("cursor event_id must be a string")
        state.cursors[key] = (cursor_time, cursor_event_id)
    raw_non_vectorizable = payload.get("non_vectorizable", [])
    if not isinstance(raw_non_vectorizable, list):
        raise BackfillCheckpointError("non_vectorizable must be a list")
    for item in raw_non_vectorizable:
        if not isinstance(item, Mapping):
            raise BackfillCheckpointError("non_vectorizable entries must be mappings")
        try:
            missing_raw = item.get("missing_modalities")
            if not isinstance(missing_raw, list):
                raise InvalidBackfillError("missing_modalities must be a list")
            event_id_value: Any = item.get("event_id")
            camera_id_value: Any = item.get("camera_id")
            site_id_value: Any = item.get("site_id", DEFAULT_SITE_ID)
            event_time_value: Any = item.get("event_time")
            reason_value: Any = item.get("reason", NON_VECTORIZABLE_REASON)
            record = NonVectorizableRecord(
                event_id=event_id_value,
                camera_id=camera_id_value,
                site_id=site_id_value,
                event_time=event_time_value,
                missing_modalities=tuple(missing_raw),
                reason=reason_value,
            )
        except InvalidBackfillError as exc:
            raise BackfillCheckpointError(
                f"Invalid non_vectorizable checkpoint entry: {exc}"
            ) from exc
        state.non_vectorizable[record.event_id] = record
    state.processed_events = _checkpoint_count(
        payload.get("processed_events", 0), "processed_events"
    )
    state.embedded_thumbnails = _checkpoint_count(
        payload.get("embedded_thumbnails", 0), "embedded_thumbnails"
    )
    state.embedded_descriptions = _checkpoint_count(
        payload.get("embedded_descriptions", 0), "embedded_descriptions"
    )
    return state


def _checkpoint_float(value: Any, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
    ):
        raise BackfillCheckpointError(f"{name} must be a finite number")
    return float(value)


def _checkpoint_count(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise BackfillCheckpointError(f"{name} must be a non-negative integer")
    return value


class RateLimiter(Protocol):
    """Rate limiting boundary used before each embedding request."""

    def acquire(self, amount: int = 1) -> None: ...


class TokenBucketRateLimiter:
    """Thread-safe token bucket rate limiter with injectable clock and sleep."""

    def __init__(
        self,
        rate_per_second: float,
        *,
        burst: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if (
            isinstance(rate_per_second, bool)
            or not isinstance(rate_per_second, (int, float))
            or not math.isfinite(float(rate_per_second))
            or rate_per_second <= 0
        ):
            raise InvalidBackfillError(
                "rate_per_second must be a positive finite number"
            )
        capacity = max(1.0, float(rate_per_second)) if burst is None else burst
        if (
            isinstance(capacity, bool)
            or not isinstance(capacity, (int, float))
            or not math.isfinite(float(capacity))
            or capacity < 1.0
        ):
            raise InvalidBackfillError("burst must be a finite number of at least 1")
        self._rate = float(rate_per_second)
        self._capacity = float(capacity)
        self._tokens = self._capacity
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._updated_at: float | None = None

    @property
    def rate_per_second(self) -> float:
        return self._rate

    @property
    def burst(self) -> float:
        return self._capacity

    def acquire(self, amount: int = 1) -> None:
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 1:
            raise InvalidBackfillError("amount must be a positive integer")
        if amount > self._capacity:
            raise InvalidBackfillError("amount must not exceed burst capacity")
        while True:
            with self._lock:
                now = _validate_finite_number("clock", self._clock())
                if self._updated_at is None:
                    self._updated_at = now
                else:
                    elapsed = max(0.0, now - self._updated_at)
                    self._tokens = min(
                        self._capacity, self._tokens + elapsed * self._rate
                    )
                    self._updated_at = now
                if self._tokens >= amount:
                    self._tokens -= amount
                    return
                wait = (amount - self._tokens) / self._rate
            self._sleep(wait)


class VectorBackfillEngine:
    """Checkpointed, sharded, idempotent semantic search vector backfill."""

    def __init__(
        self,
        source: BackfillEventSource,
        writer: VectorStore,
        embedder: BackfillEmbedder,
        model: ModelVersion,
        *,
        checkpoint_store: BackfillCheckpointStore | None = None,
        checkpoint_key: str = "vector-backfill",
        state_machine: SemanticSearchIndexStateMachine | None = None,
        rate_limiter: RateLimiter | None = None,
        max_embeddings_per_second: float | None = None,
        shard_seconds: int = DEFAULT_SHARD_SECONDS,
        clock: Callable[[], float] = time.time,
        on_progress: Callable[[BackfillProgress], None] | None = None,
    ) -> None:
        if not isinstance(model, ModelVersion):
            raise InvalidBackfillError("model must be a ModelVersion")
        _validate_model_version(model)
        checkpoint_key = _validate_nonempty_string("checkpoint_key", checkpoint_key)
        if (
            isinstance(shard_seconds, bool)
            or not isinstance(shard_seconds, int)
            or shard_seconds < 1
        ):
            raise InvalidBackfillError("shard_seconds must be a positive integer")
        if rate_limiter is not None and max_embeddings_per_second is not None:
            raise InvalidBackfillError(
                "Provide either rate_limiter or max_embeddings_per_second"
            )
        if max_embeddings_per_second is not None:
            rate_limiter = TokenBucketRateLimiter(max_embeddings_per_second)
        if not callable(clock):
            raise InvalidBackfillError("clock must be callable")
        self._source = source
        self._writer = writer
        self._embedder = embedder
        self._model = model
        self._checkpoint_store: BackfillCheckpointStore = (
            checkpoint_store
            if checkpoint_store is not None
            else MemoryBackfillCheckpointStore()
        )
        self._checkpoint_key = checkpoint_key
        self._state_machine = state_machine
        self._rate_limiter = rate_limiter
        self._shard_seconds = shard_seconds
        self._clock = clock
        self._on_progress = on_progress
        self._last_progress: BackfillProgress | None = None

    @property
    def last_progress(self) -> BackfillProgress | None:
        """Return the most recent progress snapshot emitted by this engine."""
        return self._last_progress

    def run(
        self,
        *,
        targets: Iterable[BackfillCameraTarget] | None = None,
        config: Any | None = None,
        now: float | None = None,
    ) -> BackfillRunResult:
        if targets is None:
            if config is None:
                raise InvalidBackfillError("targets or config is required")
            resolved_targets = resolve_backfill_targets(config)
        else:
            resolved_targets = tuple(targets)
        if now is None:
            current_time = _validate_finite_number("clock", self._clock())
        else:
            current_time = _validate_finite_number("now", now)
        shards = plan_backfill_shards(
            resolved_targets,
            now=current_time,
            shard_seconds=self._shard_seconds,
        )
        coverage_start: float | None
        coverage_end: float | None
        if resolved_targets:
            coverage_start = min(
                current_time - target.retention_days * 86400.0
                for target in resolved_targets
            )
            coverage_end = current_time
        else:
            coverage_start = None
            coverage_end = None

        try:
            raw_checkpoint = self._checkpoint_store.load(self._checkpoint_key)
        except BackfillCheckpointError:
            raise
        except Exception as exc:
            raise BackfillCheckpointError(
                f"Unable to load backfill checkpoint: {exc}"
            ) from exc
        resumed = raw_checkpoint is not None
        state = _parse_checkpoint(raw_checkpoint)
        completed_in_plan = sum(
            1 for shard in shards if shard.key in state.completed_shards
        )
        run_processed = 0
        run_thumbnails = 0
        run_descriptions = 0
        total_shards = len(shards)
        try:
            if self._state_machine is not None:
                self._state_machine.start_backfill(
                    total_shards,
                    completed_units=completed_in_plan,
                    coverage_start=coverage_start,
                    coverage_end=coverage_end,
                )
            self._emit(
                "started",
                total_shards=total_shards,
                completed_shards=completed_in_plan,
                state=state,
                coverage_start=coverage_start,
                coverage_end=coverage_end,
            )
            for shard in shards:
                if shard.key in state.completed_shards:
                    continue
                cursor = state.cursors.get(shard.key)
                events = self._source.iter_events(
                    shard.camera_id,
                    shard.start_time,
                    shard.end_time,
                    site_id=shard.site_id,
                    before=cursor,
                )
                for event in events:
                    (
                        thumbnail_count,
                        description_count,
                    ) = self._process_event(event, shard, state)
                    run_processed += 1
                    run_thumbnails += thumbnail_count
                    run_descriptions += description_count
                    self._save_checkpoint(state)
                    self._emit(
                        "event",
                        total_shards=total_shards,
                        completed_shards=completed_in_plan,
                        state=state,
                        coverage_start=coverage_start,
                        coverage_end=coverage_end,
                        current_shard=shard,
                    )
                state.cursors.pop(shard.key, None)
                state.completed_shards.add(shard.key)
                completed_in_plan += 1
                self._save_checkpoint(state)
                if self._state_machine is not None:
                    self._state_machine.update_backfill(
                        completed_units=completed_in_plan,
                        total_units=total_shards,
                    )
                self._emit(
                    "shard",
                    total_shards=total_shards,
                    completed_shards=completed_in_plan,
                    state=state,
                    coverage_start=coverage_start,
                    coverage_end=coverage_end,
                    current_shard=shard,
                )
            if self._state_machine is not None:
                self._state_machine.mark_ready(
                    coverage_start=coverage_start,
                    coverage_end=coverage_end,
                    lag_seconds=0.0,
                )
            self._emit(
                "completed",
                total_shards=total_shards,
                completed_shards=total_shards,
                state=state,
                coverage_start=coverage_start,
                coverage_end=coverage_end,
            )
        except Exception as exc:
            if (
                self._state_machine is not None
                and self._state_machine.state is not SemanticIndexState.DISABLED
            ):
                try:
                    self._state_machine.mark_degraded(f"backfill failed: {exc}")
                except Exception:
                    logger.exception(
                        "Unable to mark semantic index degraded after backfill failure"
                    )
            raise
        return BackfillRunResult(
            completed=True,
            total_shards=total_shards,
            completed_shards=completed_in_plan,
            processed_events=run_processed,
            total_processed_events=state.processed_events,
            embedded_thumbnails=run_thumbnails,
            embedded_descriptions=run_descriptions,
            total_embedded_thumbnails=state.embedded_thumbnails,
            total_embedded_descriptions=state.embedded_descriptions,
            non_vectorizable=tuple(
                sorted(
                    state.non_vectorizable.values(),
                    key=lambda record: record.event_id,
                )
            ),
            coverage_start=coverage_start,
            coverage_end=coverage_end,
            resumed=resumed,
        )

    def _process_event(
        self,
        event: BackfillEvent,
        shard: BackfillShard,
        state: _BackfillState,
    ) -> tuple[int, int]:
        if not isinstance(event, BackfillEvent):
            raise InvalidBackfillError("source must yield BackfillEvent values")
        records: list[VectorRecord] = []
        thumbnail_count = 0
        description_count = 0
        attributes = dict(event.attributes)
        if event.thumbnail is not None:
            if self._rate_limiter is not None:
                self._rate_limiter.acquire()
            embedding = _coerce_embedding(
                self._embedder.embed_thumbnail(event, event.thumbnail),
                self._model,
                THUMBNAIL_MODALITY,
            )
            record = VectorRecord(
                event_id=event.event_id,
                site_id=shard.site_id,
                camera_id=shard.camera_id,
                modality=THUMBNAIL_MODALITY,
                model=self._model,
                embedding=embedding,
                event_time=event.start_time,
                label=event.label,
                attributes=attributes,
            )
            validate_vector_record(record)
            records.append(record)
            thumbnail_count = 1
        if event.description:
            if self._rate_limiter is not None:
                self._rate_limiter.acquire()
            embedding = _coerce_embedding(
                self._embedder.embed_description(event, event.description),
                self._model,
                DESCRIPTION_MODALITY,
            )
            record = VectorRecord(
                event_id=event.event_id,
                site_id=shard.site_id,
                camera_id=shard.camera_id,
                modality=DESCRIPTION_MODALITY,
                model=self._model,
                embedding=embedding,
                event_time=event.start_time,
                label=event.label,
                attributes=attributes,
            )
            validate_vector_record(record)
            records.append(record)
            description_count = 1
        if records:
            self._writer.upsert(records)

        missing = event.missing_modalities
        if missing:
            state.non_vectorizable[event.event_id] = NonVectorizableRecord(
                event_id=event.event_id,
                camera_id=shard.camera_id,
                site_id=shard.site_id,
                event_time=event.start_time,
                missing_modalities=missing,
            )
        else:
            state.non_vectorizable.pop(event.event_id, None)
        state.cursors[shard.key] = (event.start_time, event.event_id)
        state.processed_events += 1
        state.embedded_thumbnails += thumbnail_count
        state.embedded_descriptions += description_count
        return thumbnail_count, description_count

    def _save_checkpoint(self, state: _BackfillState) -> None:
        payload = _checkpoint_payload(state)
        try:
            self._checkpoint_store.save(self._checkpoint_key, payload)
        except BackfillCheckpointError:
            raise
        except Exception as exc:
            raise BackfillCheckpointError(
                f"Unable to save backfill checkpoint: {exc}"
            ) from exc

    def _emit(
        self,
        phase: Literal["started", "event", "shard", "completed"],
        *,
        total_shards: int,
        completed_shards: int,
        state: _BackfillState,
        coverage_start: float | None,
        coverage_end: float | None,
        current_shard: BackfillShard | None = None,
    ) -> None:
        progress = BackfillProgress(
            phase=phase,
            total_shards=total_shards,
            completed_shards=completed_shards,
            processed_events=state.processed_events,
            embedded_thumbnails=state.embedded_thumbnails,
            embedded_descriptions=state.embedded_descriptions,
            non_vectorizable=len(state.non_vectorizable),
            coverage_start=coverage_start,
            coverage_end=coverage_end,
            current_shard=(current_shard.key if current_shard is not None else None),
            current_camera_id=(
                current_shard.camera_id if current_shard is not None else None
            ),
        )
        self._last_progress = progress
        if self._on_progress is not None:
            self._on_progress(progress)


def _validate_model_version(model: ModelVersion) -> None:
    if not isinstance(model.model_id, str) or not model.model_id.strip():
        raise InvalidBackfillError("model_id must be a non-empty string")
    if not isinstance(model.model_version, str) or not model.model_version.strip():
        raise InvalidBackfillError("model_version must be a non-empty string")
    if (
        isinstance(model.dimensions, bool)
        or not isinstance(model.dimensions, int)
        or model.dimensions < 1
    ):
        raise InvalidBackfillError("model dimensions must be a positive integer")
    if (
        not isinstance(model.preprocessing_version, str)
        or not model.preprocessing_version.strip()
    ):
        raise InvalidBackfillError("preprocessing_version must be a non-empty string")


def _coerce_embedding(
    values: Sequence[float],
    model: ModelVersion,
    modality: str,
) -> tuple[float, ...]:
    try:
        embedding = tuple(float(value) for value in values)
    except (TypeError, ValueError) as exc:
        raise InvalidBackfillError(
            f"Invalid {modality} embedding returned by embedder"
        ) from exc
    if len(embedding) != model.dimensions:
        raise InvalidBackfillError(
            f"{modality} embedding length {len(embedding)} does not match "
            f"model dimensions {model.dimensions}"
        )
    if any(not math.isfinite(value) for value in embedding):
        raise InvalidBackfillError(f"{modality} embedding contains non-finite values")
    return embedding
