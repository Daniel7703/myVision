"""Model-versioned shadow indexes, active alias switching, and rollback."""

from __future__ import annotations

import copy
import logging
import math
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any, Protocol, cast

from myVision.scale.local_state import (
    InvalidLocalStateError,
    LocalStateError,
    LocalStateStore,
)
from myVision.scale.semantic_index import (
    SemanticSearchIndexStateMachine,
)
from myVision.scale.vector import (
    ModelVersion,
    VectorQuery,
    VectorRecord,
    VectorSearchResult,
    VectorStore,
)
from myVision.scale.vector_backfill import (
    DEFAULT_SHARD_SECONDS,
    BackfillCheckpointStore,
    BackfillEmbedder,
    BackfillEventSource,
    BackfillProgress,
    BackfillRunResult,
    RateLimiter,
    VectorBackfillEngine,
)

logger = logging.getLogger(__name__)

SHADOW_STATE_VERSION = 1
DEFAULT_SHADOW_NAMESPACE = "shadow-index"
DEFAULT_STATE_KEY = "state"
DEFAULT_CLEANUP_DELAY_SECONDS = 3600.0


class ShadowIndexError(RuntimeError):
    """Base error for shadow index operations."""


class InvalidShadowIndexError(ShadowIndexError, ValueError):
    """Raised when shadow index input or metadata is invalid."""


class ShadowIndexStateError(ShadowIndexError):
    """Raised when persisted shadow index state cannot be loaded or saved."""


class ShadowGenerationNotFoundError(ShadowIndexError):
    """Raised when a generation identifier is unknown."""


class ShadowGenerationConflictError(ShadowIndexError):
    """Raised when a generation conflicts with existing model state."""


class ShadowValidationError(ShadowIndexError):
    """Raised when a shadow generation fails validation before activation."""


class ShadowIndexUnavailableError(ShadowIndexError):
    """Raised when a query has no active generation alias."""


class ShadowGenerationState(str, Enum):
    """Lifecycle state of a model-versioned vector generation."""

    SHADOW = "shadow"
    READY = "ready"
    ACTIVE = "active"
    RETAINED = "retained"
    CLEANED = "cleaned"


def _validate_nonempty_string(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidShadowIndexError(f"{name} must be a non-empty string")
    return value


def _validate_finite_number(name: str, value: Any) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
    ):
        raise InvalidShadowIndexError(f"{name} must be a finite number")
    return float(value)


def _validate_optional_timestamp(name: str, value: Any) -> float | None:
    if value is None:
        return None
    return _validate_finite_number(name, value)


def _validate_model_version(model: ModelVersion) -> None:
    if not isinstance(model, ModelVersion):
        raise InvalidShadowIndexError("model must be a ModelVersion")
    _validate_nonempty_string("model_id", model.model_id)
    _validate_nonempty_string("model_version", model.model_version)
    if (
        isinstance(model.dimensions, bool)
        or not isinstance(model.dimensions, int)
        or model.dimensions < 1
    ):
        raise InvalidShadowIndexError("model dimensions must be a positive integer")
    _validate_nonempty_string("preprocessing_version", model.preprocessing_version)


def generation_id_for_model(model: ModelVersion) -> str:
    """Return the default stable generation identifier for a model version."""
    _validate_model_version(model)
    return (
        f"{model.model_id}:{model.model_version}:"
        f"{model.dimensions}:{model.preprocessing_version}"
    )


def _model_to_dict(model: ModelVersion) -> dict[str, Any]:
    return {
        "model_id": model.model_id,
        "model_version": model.model_version,
        "dimensions": model.dimensions,
        "preprocessing_version": model.preprocessing_version,
    }


def _model_from_dict(payload: Mapping[str, Any]) -> ModelVersion:
    try:
        model = ModelVersion(
            model_id=payload["model_id"],
            model_version=payload["model_version"],
            dimensions=payload["dimensions"],
            preprocessing_version=payload["preprocessing_version"],
        )
    except (KeyError, TypeError) as exc:
        raise InvalidShadowIndexError("Invalid serialized model version") from exc
    _validate_model_version(model)
    return model


@dataclass(frozen=True, slots=True)
class ShadowIndexGeneration:
    """Persisted metadata and progress for one model-versioned generation."""

    generation_id: str
    model: ModelVersion
    state: ShadowGenerationState = ShadowGenerationState.SHADOW
    created_at: float = 0.0
    updated_at: float = 0.0
    ready_at: float | None = None
    activated_at: float | None = None
    retired_at: float | None = None
    cleanup_not_before: float | None = None
    cleaned_at: float | None = None
    expected_event_count: int | None = None
    coverage_start: float | None = None
    coverage_end: float | None = None
    validation_passed: bool | None = None
    coverage_ratio: float | None = None
    quality_score: float | None = None
    validation_failures: tuple[str, ...] = ()
    validated_at: float | None = None
    failure_reason: str | None = None
    event_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        generation_id = _validate_nonempty_string("generation_id", self.generation_id)
        _validate_model_version(self.model)
        if not isinstance(self.state, ShadowGenerationState):
            raise InvalidShadowIndexError("state must be a ShadowGenerationState")
        created_at = _validate_finite_number("created_at", self.created_at)
        updated_at = _validate_finite_number("updated_at", self.updated_at)
        ready_at = _validate_optional_timestamp("ready_at", self.ready_at)
        activated_at = _validate_optional_timestamp("activated_at", self.activated_at)
        retired_at = _validate_optional_timestamp("retired_at", self.retired_at)
        cleanup_not_before = _validate_optional_timestamp(
            "cleanup_not_before", self.cleanup_not_before
        )
        cleaned_at = _validate_optional_timestamp("cleaned_at", self.cleaned_at)
        if self.expected_event_count is not None and (
            isinstance(self.expected_event_count, bool)
            or not isinstance(self.expected_event_count, int)
            or self.expected_event_count < 0
        ):
            raise InvalidShadowIndexError(
                "expected_event_count must be a non-negative integer"
            )
        coverage_start = _validate_optional_timestamp(
            "coverage_start", self.coverage_start
        )
        coverage_end = _validate_optional_timestamp("coverage_end", self.coverage_end)
        if (
            coverage_start is not None
            and coverage_end is not None
            and coverage_end < coverage_start
        ):
            raise InvalidShadowIndexError(
                "coverage_end must not precede coverage_start"
            )
        coverage_ratio = (
            _validate_finite_number("coverage_ratio", self.coverage_ratio)
            if self.coverage_ratio is not None
            else None
        )
        if coverage_ratio is not None and not 0.0 <= coverage_ratio <= 1.0:
            raise InvalidShadowIndexError("coverage_ratio must be between 0 and 1")
        quality_score = (
            _validate_finite_number("quality_score", self.quality_score)
            if self.quality_score is not None
            else None
        )
        validated_at = _validate_optional_timestamp("validated_at", self.validated_at)
        if self.validation_passed is not None and not isinstance(
            self.validation_passed, bool
        ):
            raise InvalidShadowIndexError("validation_passed must be a boolean or None")
        failures = tuple(
            _validate_nonempty_string("validation failure", item)
            for item in self.validation_failures
        )
        event_ids = tuple(
            sorted(
                {
                    _validate_nonempty_string("event_id", event_id)
                    for event_id in self.event_ids
                }
            )
        )
        object.__setattr__(self, "generation_id", generation_id)
        object.__setattr__(self, "created_at", created_at)
        object.__setattr__(self, "updated_at", updated_at)
        object.__setattr__(self, "ready_at", ready_at)
        object.__setattr__(self, "activated_at", activated_at)
        object.__setattr__(self, "retired_at", retired_at)
        object.__setattr__(self, "cleanup_not_before", cleanup_not_before)
        object.__setattr__(self, "cleaned_at", cleaned_at)
        object.__setattr__(self, "coverage_start", coverage_start)
        object.__setattr__(self, "coverage_end", coverage_end)
        object.__setattr__(self, "coverage_ratio", coverage_ratio)
        object.__setattr__(self, "quality_score", quality_score)
        object.__setattr__(self, "validation_failures", failures)
        object.__setattr__(self, "validated_at", validated_at)
        object.__setattr__(self, "event_ids", event_ids)

    @property
    def event_count(self) -> int:
        """Return the number of unique events written to this generation."""
        return len(self.event_ids)

    def to_dict(self) -> dict[str, Any]:
        return {
            "generation_id": self.generation_id,
            "model": _model_to_dict(self.model),
            "state": self.state.value,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "ready_at": self.ready_at,
            "activated_at": self.activated_at,
            "retired_at": self.retired_at,
            "cleanup_not_before": self.cleanup_not_before,
            "cleaned_at": self.cleaned_at,
            "expected_event_count": self.expected_event_count,
            "coverage_start": self.coverage_start,
            "coverage_end": self.coverage_end,
            "validation_passed": self.validation_passed,
            "coverage_ratio": self.coverage_ratio,
            "quality_score": self.quality_score,
            "validation_failures": list(self.validation_failures),
            "validated_at": self.validated_at,
            "failure_reason": self.failure_reason,
            "event_ids": list(self.event_ids),
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> ShadowIndexGeneration:
        if not isinstance(payload, Mapping):
            raise InvalidShadowIndexError("Generation payload must be a mapping")
        try:
            state = ShadowGenerationState(payload.get("state"))
            model = _model_from_dict(payload.get("model", {}))
            return cls(
                generation_id=cast(str, payload.get("generation_id")),
                model=model,
                state=state,
                created_at=cast(float, payload.get("created_at")),
                updated_at=cast(float, payload.get("updated_at")),
                ready_at=payload.get("ready_at"),
                activated_at=payload.get("activated_at"),
                retired_at=payload.get("retired_at"),
                cleanup_not_before=payload.get("cleanup_not_before"),
                cleaned_at=payload.get("cleaned_at"),
                expected_event_count=payload.get("expected_event_count"),
                coverage_start=payload.get("coverage_start"),
                coverage_end=payload.get("coverage_end"),
                validation_passed=payload.get("validation_passed"),
                coverage_ratio=payload.get("coverage_ratio"),
                quality_score=payload.get("quality_score"),
                validation_failures=tuple(payload.get("validation_failures", ())),
                validated_at=payload.get("validated_at"),
                failure_reason=payload.get("failure_reason"),
                event_ids=tuple(payload.get("event_ids", ())),
            )
        except (TypeError, ValueError) as exc:
            if isinstance(exc, InvalidShadowIndexError):
                raise
            raise InvalidShadowIndexError("Invalid serialized generation") from exc


@dataclass(frozen=True, slots=True)
class ShadowIndexSnapshot:
    """Consistent view of the active alias and all known generations."""

    active_generation_id: str | None
    active_model: ModelVersion | None
    previous_generation_id: str | None
    generations: tuple[ShadowIndexGeneration, ...]

    @property
    def active_generation(self) -> ShadowIndexGeneration | None:
        if self.active_generation_id is None:
            return None
        for generation in self.generations:
            if generation.generation_id == self.active_generation_id:
                return generation
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_generation_id": self.active_generation_id,
            "active_model": (
                _model_to_dict(self.active_model)
                if self.active_model is not None
                else None
            ),
            "previous_generation_id": self.previous_generation_id,
            "generations": [generation.to_dict() for generation in self.generations],
        }


@dataclass(frozen=True, slots=True)
class ShadowIndexSwitchResult:
    """Result of an active alias activation or rollback."""

    previous_generation_id: str | None
    active_generation_id: str
    active_model: ModelVersion
    switched_at: float
    rollback: bool
    previous_cleanup_not_before: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "previous_generation_id": self.previous_generation_id,
            "active_generation_id": self.active_generation_id,
            "active_model": _model_to_dict(self.active_model),
            "switched_at": self.switched_at,
            "rollback": self.rollback,
            "previous_cleanup_not_before": self.previous_cleanup_not_before,
        }


@dataclass(frozen=True, slots=True)
class ShadowValidationResult:
    """Coverage and quality validation outcome for one generation."""

    generation_id: str
    model: ModelVersion
    passed: bool
    vector_count: int
    tracked_event_count: int
    expected_event_count: int | None
    coverage_ratio: float
    quality_score: float | None
    failures: tuple[str, ...]
    validated_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "generation_id": self.generation_id,
            "model": _model_to_dict(self.model),
            "passed": self.passed,
            "vector_count": self.vector_count,
            "tracked_event_count": self.tracked_event_count,
            "expected_event_count": self.expected_event_count,
            "coverage_ratio": self.coverage_ratio,
            "quality_score": self.quality_score,
            "failures": list(self.failures),
            "validated_at": self.validated_at,
        }


@dataclass(frozen=True, slots=True)
class ShadowCleanupEntry:
    """One retained generation cleaned after its delay elapsed."""

    generation_id: str
    model: ModelVersion
    deleted_vectors: int
    cleaned_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "generation_id": self.generation_id,
            "model": _model_to_dict(self.model),
            "deleted_vectors": self.deleted_vectors,
            "cleaned_at": self.cleaned_at,
        }


@dataclass(frozen=True, slots=True)
class ShadowCleanupResult:
    """Summary of a delayed cleanup pass over retained generations."""

    cleaned: tuple[ShadowCleanupEntry, ...]
    retained_generation_ids: tuple[str, ...]
    checked_at: float

    @property
    def deleted_vectors(self) -> int:
        return sum(entry.deleted_vectors for entry in self.cleaned)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cleaned": [entry.to_dict() for entry in self.cleaned],
            "retained_generation_ids": list(self.retained_generation_ids),
            "checked_at": self.checked_at,
            "deleted_vectors": self.deleted_vectors,
        }


@dataclass(frozen=True, slots=True)
class DualWriteResult:
    """Summary of writing one event batch across active and shadow models."""

    generation_ids: tuple[str, ...]
    event_ids: tuple[str, ...]
    vector_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "generation_ids": list(self.generation_ids),
            "event_ids": list(self.event_ids),
            "vector_count": self.vector_count,
        }


@dataclass(frozen=True, slots=True)
class ShadowQueryResult:
    """Search result paired with the generation alias pinned for the query."""

    generation_id: str
    model: ModelVersion
    result: VectorSearchResult

    def to_dict(self) -> dict[str, Any]:
        return {
            "generation_id": self.generation_id,
            "model": _model_to_dict(self.model),
            "next_cursor": self.result.next_cursor,
            "matches": [
                {
                    "event_id": match.event_id,
                    "modality": match.modality,
                    "distance": match.distance,
                    "model": _model_to_dict(match.model),
                    "site_id": match.site_id,
                    "camera_id": match.camera_id,
                    "event_time": match.event_time,
                    "label": match.label,
                }
                for match in self.result.matches
            ],
        }


class ShadowIndexStateStore(Protocol):
    """Persistence boundary for generation metadata and the active alias."""

    def load(self, namespace: str) -> Mapping[str, Any] | None: ...

    def save(self, namespace: str, payload: Mapping[str, Any]) -> None: ...


class MemoryShadowIndexStateStore:
    """In-memory shadow index metadata store for tests and ephemeral nodes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._payloads: dict[str, dict[str, Any]] = {}

    def load(self, namespace: str) -> Mapping[str, Any] | None:
        _validate_nonempty_string("namespace", namespace)
        with self._lock:
            payload = self._payloads.get(namespace)
            return copy.deepcopy(payload) if payload is not None else None

    def save(self, namespace: str, payload: Mapping[str, Any]) -> None:
        _validate_nonempty_string("namespace", namespace)
        with self._lock:
            self._payloads[namespace] = copy.deepcopy(dict(payload))


class LocalStateShadowIndexStateStore:
    """Shadow index metadata store backed by the node LocalStateStore."""

    def __init__(
        self,
        store: LocalStateStore,
        *,
        state_key: str = DEFAULT_STATE_KEY,
    ) -> None:
        if not isinstance(store, LocalStateStore):
            raise InvalidShadowIndexError("store must be a LocalStateStore")
        self._store = store
        self._state_key = _validate_nonempty_string("state_key", state_key)

    def load(self, namespace: str) -> Mapping[str, Any] | None:
        _validate_nonempty_string("namespace", namespace)
        try:
            payload = self._store.get_state(namespace, self._state_key)
        except (LocalStateError, InvalidLocalStateError) as exc:
            raise ShadowIndexStateError(
                f"Unable to load shadow index state: {exc}"
            ) from exc
        if payload is None:
            return None
        if not isinstance(payload, Mapping):
            raise ShadowIndexStateError("Shadow index state payload must be a mapping")
        return cast(Mapping[str, Any], payload)

    def save(self, namespace: str, payload: Mapping[str, Any]) -> None:
        _validate_nonempty_string("namespace", namespace)
        try:
            self._store.put_state(namespace, self._state_key, dict(payload))
        except (LocalStateError, InvalidLocalStateError) as exc:
            raise ShadowIndexStateError(
                f"Unable to save shadow index state: {exc}"
            ) from exc


class ShadowIndexManager:
    """Coordinates model generations, active alias switching, and rollback.

    The manager persists generation metadata and the active alias through a
    JSON state store. Mutating alias operations and searches synchronize on an
    internal lock so a query is pinned to one generation model version even
    while another generation is activated or retired.
    """

    def __init__(
        self,
        store: VectorStore,
        *,
        state_store: ShadowIndexStateStore | None = None,
        namespace: str = DEFAULT_SHADOW_NAMESPACE,
        clock: Callable[[], float] = time.time,
        cleanup_delay_seconds: float = DEFAULT_CLEANUP_DELAY_SECONDS,
        on_change: Callable[[ShadowIndexSnapshot], None] | None = None,
    ) -> None:
        namespace = _validate_nonempty_string("namespace", namespace)
        if not callable(clock):
            raise InvalidShadowIndexError("clock must be callable")
        delay = _validate_finite_number("cleanup_delay_seconds", cleanup_delay_seconds)
        if delay < 0:
            raise InvalidShadowIndexError("cleanup_delay_seconds must not be negative")
        self._store = store
        self._state_store: ShadowIndexStateStore = (
            state_store if state_store is not None else MemoryShadowIndexStateStore()
        )
        self._namespace = namespace
        self._clock = clock
        self._cleanup_delay_seconds = delay
        self._on_change = on_change
        self._lock = threading.RLock()
        self._generations: dict[str, ShadowIndexGeneration] = {}
        self._active_generation_id: str | None = None
        self._previous_generation_id: str | None = None
        self._load_state()

    @property
    def namespace(self) -> str:
        return self._namespace

    @property
    def cleanup_delay_seconds(self) -> float:
        return self._cleanup_delay_seconds

    @property
    def active_generation_id(self) -> str | None:
        with self._lock:
            return self._active_generation_id

    @property
    def active_model(self) -> ModelVersion | None:
        with self._lock:
            generation = self._active_generation_locked()
            return generation.model if generation is not None else None

    def snapshot(self) -> ShadowIndexSnapshot:
        """Return a consistent view of the active alias and generations."""
        with self._lock:
            return self._snapshot_locked()

    def generations(self) -> tuple[ShadowIndexGeneration, ...]:
        """Return all known generation records sorted by creation order."""
        with self._lock:
            return self._sorted_generations_locked()

    def generation(self, generation_id: str) -> ShadowIndexGeneration:
        """Return one generation or raise when it does not exist."""
        generation_id = _validate_nonempty_string("generation_id", generation_id)
        with self._lock:
            return self._require_generation_locked(generation_id)

    def active_generation(self) -> ShadowIndexGeneration | None:
        """Return the currently active generation, if any."""
        with self._lock:
            return self._active_generation_locked()

    def active_model_version(self) -> ModelVersion | None:
        """Return the model version currently pinned by the active alias."""
        with self._lock:
            generation = self._active_generation_locked()
            return generation.model if generation is not None else None

    def create_shadow_generation(
        self,
        model: ModelVersion,
        *,
        generation_id: str | None = None,
        expected_event_count: int | None = None,
        coverage_start: float | None = None,
        coverage_end: float | None = None,
        created_at: float | None = None,
    ) -> ShadowIndexGeneration:
        """Create a shadow generation for a new model version."""
        _validate_model_version(model)
        with self._lock:
            if generation_id is None:
                generation_id = generation_id_for_model(model)
            else:
                generation_id = _validate_nonempty_string(
                    "generation_id", generation_id
                )
            if generation_id in self._generations:
                raise ShadowGenerationConflictError(
                    f"Generation '{generation_id}' already exists"
                )
            for existing in self._generations.values():
                if (
                    existing.state is not ShadowGenerationState.CLEANED
                    and existing.model == model
                ):
                    raise ShadowGenerationConflictError(
                        "A non-cleaned generation already uses this model"
                    )
            if expected_event_count is not None and (
                isinstance(expected_event_count, bool)
                or not isinstance(expected_event_count, int)
                or expected_event_count < 0
            ):
                raise InvalidShadowIndexError(
                    "expected_event_count must be a non-negative integer"
                )
            timestamp = (
                self._now()
                if created_at is None
                else _validate_finite_number("created_at", created_at)
            )
            generation = ShadowIndexGeneration(
                generation_id=generation_id,
                model=model,
                state=ShadowGenerationState.SHADOW,
                created_at=timestamp,
                updated_at=timestamp,
                expected_event_count=expected_event_count,
                coverage_start=coverage_start,
                coverage_end=coverage_end,
            )
            self._generations[generation_id] = generation
            self._persist_locked()
            snapshot = self._snapshot_locked()
        self._notify(snapshot)
        return generation

    def create_shadow(
        self,
        model: ModelVersion,
        **kwargs: Any,
    ) -> ShadowIndexGeneration:
        """Alias for create_shadow_generation."""
        return self.create_shadow_generation(model, **kwargs)

    def upsert(self, records: Sequence[VectorRecord]) -> None:
        """Write records for known generations and track their event IDs."""
        self._upsert_records(records)

    def dual_write(self, records: Sequence[VectorRecord]) -> DualWriteResult:
        """Write one event batch across active and shadow generation models."""
        return self._upsert_records(records)

    def write_new_event(self, records: Sequence[VectorRecord]) -> DualWriteResult:
        """Alias for dual_write used by new event processing paths."""
        return self._upsert_records(records)

    def _upsert_records(self, records: Sequence[VectorRecord]) -> DualWriteResult:
        batch = list(records)
        if not batch:
            return DualWriteResult((), (), 0)
        with self._lock:
            generation_by_model: dict[ModelVersion, ShadowIndexGeneration] = {}
            generation_ids: set[str] = set()
            event_ids: set[str] = set()
            unknown_models: list[str] = []
            for record in batch:
                if not isinstance(record, VectorRecord):
                    raise InvalidShadowIndexError(
                        "records must contain VectorRecord values"
                    )
                generation = generation_by_model.get(record.model)
                if generation is None:
                    generation = self._generation_for_model_locked(record.model)
                    if generation is None:
                        unknown_models.append(generation_id_for_model(record.model))
                        continue
                    generation_by_model[record.model] = generation
                if generation.state is ShadowGenerationState.CLEANED:
                    raise ShadowGenerationConflictError(
                        f"Generation '{generation.generation_id}' is cleaned"
                    )
                generation_ids.add(generation.generation_id)
                event_ids.add(record.event_id)
            if unknown_models:
                raise InvalidShadowIndexError(
                    "Unknown model version for shadow index write: "
                    + ", ".join(sorted(set(unknown_models)))
                )
            self._store.upsert(batch)
            timestamp = self._now()
            for generation in generation_by_model.values():
                batch_events = {
                    record.event_id
                    for record in batch
                    if record.model == generation.model
                }
                merged_events = tuple(sorted(set(generation.event_ids) | batch_events))
                self._generations[generation.generation_id] = replace(
                    generation,
                    updated_at=timestamp,
                    event_ids=merged_events,
                )
            self._persist_locked()
            result = DualWriteResult(
                generation_ids=tuple(sorted(generation_ids)),
                event_ids=tuple(sorted(event_ids)),
                vector_count=len(batch),
            )
            snapshot = self._snapshot_locked()
        self._notify(snapshot)
        return result

    def validate_generation(
        self,
        generation_id: str,
        *,
        expected_event_count: int | None = None,
        expected_event_ids: Iterable[str] | None = None,
        min_coverage_ratio: float = 1.0,
        quality_score: float | None = None,
        min_quality_score: float | None = None,
        quality_check: (
            Callable[[ShadowIndexGeneration, int], bool | float] | None
        ) = None,
        validated_at: float | None = None,
    ) -> ShadowValidationResult:
        """Validate generation coverage and optional quality before activation."""
        generation_id = _validate_nonempty_string("generation_id", generation_id)
        min_coverage = _validate_finite_number("min_coverage_ratio", min_coverage_ratio)
        if not 0.0 <= min_coverage <= 1.0:
            raise InvalidShadowIndexError("min_coverage_ratio must be between 0 and 1")
        if expected_event_count is not None and (
            isinstance(expected_event_count, bool)
            or not isinstance(expected_event_count, int)
            or expected_event_count < 0
        ):
            raise InvalidShadowIndexError(
                "expected_event_count must be a non-negative integer"
            )
        if expected_event_ids is not None:
            expected_ids = {
                _validate_nonempty_string("expected event_id", event_id)
                for event_id in expected_event_ids
            }
        else:
            expected_ids = None
        if quality_score is not None:
            quality_score = _validate_finite_number("quality_score", quality_score)
        if min_quality_score is not None:
            min_quality_score = _validate_finite_number(
                "min_quality_score", min_quality_score
            )
        if not callable(quality_check) and quality_check is not None:
            raise InvalidShadowIndexError("quality_check must be callable")
        timestamp = (
            self._now()
            if validated_at is None
            else _validate_finite_number("validated_at", validated_at)
        )

        with self._lock:
            generation = self._require_generation_locked(generation_id)
            if generation.state is ShadowGenerationState.CLEANED:
                raise ShadowGenerationConflictError(
                    f"Generation '{generation_id}' is cleaned"
                )
            result, updated = self._validate_locked(
                generation,
                expected_event_count=expected_event_count,
                expected_ids=expected_ids,
                min_coverage_ratio=min_coverage,
                quality_score=quality_score,
                min_quality_score=min_quality_score,
                quality_check=quality_check,
                validated_at=timestamp,
            )
            self._generations[generation_id] = updated
            self._persist_locked()
            snapshot = self._snapshot_locked()
        self._notify(snapshot)
        return result

    def _validate_locked(
        self,
        generation: ShadowIndexGeneration,
        *,
        expected_event_count: int | None,
        expected_ids: set[str] | None,
        min_coverage_ratio: float,
        quality_score: float | None,
        min_quality_score: float | None,
        quality_check: (Callable[[ShadowIndexGeneration, int], bool | float] | None),
        validated_at: float,
    ) -> tuple[ShadowValidationResult, ShadowIndexGeneration]:
        vector_count = int(self._store.count(model=generation.model))
        tracked_events = set(generation.event_ids)
        tracked_count = len(tracked_events)
        failures: list[str] = []
        coverage_ratio: float
        expected_count: int | None
        if expected_ids is not None:
            expected_count = len(expected_ids)
            coverage_ratio = (
                len(expected_ids & tracked_events) / expected_count
                if expected_count
                else 1.0
            )
            missing_count = expected_count - len(expected_ids & tracked_events)
            if missing_count > 0:
                failures.append(f"missing {missing_count} expected events")
        else:
            expected_count = (
                expected_event_count
                if expected_event_count is not None
                else generation.expected_event_count
            )
            if expected_count is not None:
                coverage_ratio = (
                    min(1.0, tracked_count / expected_count)
                    if expected_count > 0
                    else 1.0
                )
                if tracked_count < expected_count:
                    failures.append(
                        f"tracked {tracked_count} of {expected_count} events"
                    )
            else:
                coverage_ratio = 1.0 if tracked_count or vector_count else 0.0
                if tracked_count == 0 and vector_count == 0:
                    failures.append("generation has no vectors")
        if coverage_ratio + 1e-12 < min_coverage_ratio:
            failures.append(
                f"coverage ratio {coverage_ratio:.4f} is below {min_coverage_ratio:.4f}"
            )
        if expected_count is not None and expected_count > 0 and vector_count <= 0:
            failures.append("generation has no stored vectors")
        elif expected_count is None and vector_count <= 0:
            failures.append("generation has no stored vectors")

        resolved_quality = (
            quality_score if quality_score is not None else generation.quality_score
        )
        if quality_check is not None:
            checked = quality_check(generation, vector_count)
            if isinstance(checked, bool):
                if not checked:
                    failures.append("quality check failed")
            elif isinstance(checked, (int, float)) and not isinstance(checked, bool):
                checked_score = _validate_finite_number("quality_check score", checked)
                resolved_quality = (
                    checked_score
                    if resolved_quality is None
                    else min(resolved_quality, checked_score)
                )
            else:
                raise InvalidShadowIndexError(
                    "quality_check must return a bool or number"
                )
        if min_quality_score is not None and (
            resolved_quality is None or resolved_quality < min_quality_score
        ):
            failures.append(
                "quality score "
                f"{resolved_quality if resolved_quality is not None else 'missing'} "
                f"is below {min_quality_score}"
            )
        passed = not failures
        updated = replace(
            generation,
            state=(
                ShadowGenerationState.READY
                if passed and generation.state is ShadowGenerationState.SHADOW
                else generation.state
            ),
            updated_at=validated_at,
            ready_at=(
                validated_at
                if passed and generation.ready_at is None
                else generation.ready_at
            ),
            validation_passed=passed,
            coverage_ratio=coverage_ratio,
            quality_score=resolved_quality,
            validation_failures=tuple(failures),
            validated_at=validated_at,
            failure_reason=None if passed else "; ".join(failures),
        )
        result = ShadowValidationResult(
            generation_id=generation.generation_id,
            model=generation.model,
            passed=passed,
            vector_count=vector_count,
            tracked_event_count=tracked_count,
            expected_event_count=expected_count,
            coverage_ratio=coverage_ratio,
            quality_score=resolved_quality,
            failures=tuple(failures),
            validated_at=validated_at,
        )
        return result, updated

    def backfill_generation(
        self,
        generation_id: str,
        source: BackfillEventSource,
        embedder: BackfillEmbedder,
        *,
        targets: Iterable[Any] | None = None,
        config: Any | None = None,
        now: float | None = None,
        checkpoint_store: BackfillCheckpointStore | None = None,
        checkpoint_key: str | None = None,
        state_machine: SemanticSearchIndexStateMachine | None = None,
        rate_limiter: RateLimiter | None = None,
        max_embeddings_per_second: float | None = None,
        shard_seconds: int = DEFAULT_SHARD_SECONDS,
        on_progress: Callable[[BackfillProgress], None] | None = None,
    ) -> BackfillRunResult:
        """Backfill one generation while tracking event coverage."""
        generation_id = _validate_nonempty_string("generation_id", generation_id)
        with self._lock:
            generation = self._require_generation_locked(generation_id)
            if generation.state is ShadowGenerationState.CLEANED:
                raise ShadowGenerationConflictError(
                    f"Generation '{generation_id}' is cleaned"
                )
            model = generation.model
        key = checkpoint_key or f"{self._namespace}:{generation_id}"
        engine = VectorBackfillEngine(
            source,
            self,
            embedder,
            model,
            checkpoint_store=checkpoint_store,
            checkpoint_key=key,
            state_machine=state_machine,
            rate_limiter=rate_limiter,
            max_embeddings_per_second=max_embeddings_per_second,
            shard_seconds=shard_seconds,
            clock=self._clock,
            on_progress=on_progress,
        )
        try:
            result = engine.run(targets=targets, config=config, now=now)
        except Exception:
            with self._lock:
                current = self._generations.get(generation_id)
                if current is not None:
                    self._generations[generation_id] = replace(
                        current,
                        updated_at=self._now(),
                        failure_reason="backfill failed",
                    )
                    self._persist_locked()
            raise
        with self._lock:
            current = self._require_generation_locked(generation_id)
            updated = replace(
                current,
                updated_at=self._now(),
                coverage_start=(
                    result.coverage_start
                    if result.coverage_start is not None
                    else current.coverage_start
                ),
                coverage_end=(
                    result.coverage_end
                    if result.coverage_end is not None
                    else current.coverage_end
                ),
                expected_event_count=(
                    result.total_processed_events
                    if result.total_processed_events > 0
                    else current.expected_event_count
                ),
                failure_reason=None,
            )
            self._generations[generation_id] = updated
            self._persist_locked()
            snapshot = self._snapshot_locked()
        self._notify(snapshot)
        return result

    def activate(
        self,
        generation_id: str,
        *,
        require_validation: bool = True,
        cleanup_delay_seconds: float | None = None,
        now: float | None = None,
    ) -> ShadowIndexSwitchResult:
        """Atomically switch the active alias to a ready generation."""
        generation_id = _validate_nonempty_string("generation_id", generation_id)
        timestamp = self._now() if now is None else _validate_finite_number("now", now)
        delay = (
            self._cleanup_delay_seconds
            if cleanup_delay_seconds is None
            else _validate_finite_number("cleanup_delay_seconds", cleanup_delay_seconds)
        )
        if delay < 0:
            raise InvalidShadowIndexError("cleanup_delay_seconds must not be negative")
        with self._lock:
            generation = self._require_generation_locked(generation_id)
            if generation.state is ShadowGenerationState.CLEANED:
                raise ShadowGenerationConflictError(
                    f"Generation '{generation_id}' is cleaned"
                )
            if generation.state is ShadowGenerationState.ACTIVE:
                return ShadowIndexSwitchResult(
                    previous_generation_id=self._active_generation_id,
                    active_generation_id=generation_id,
                    active_model=generation.model,
                    switched_at=timestamp,
                    rollback=False,
                    previous_cleanup_not_before=None,
                )
            if require_validation and not generation.validation_passed:
                validation, updated = self._validate_locked(
                    generation,
                    expected_event_count=None,
                    expected_ids=None,
                    min_coverage_ratio=0.0,
                    quality_score=None,
                    min_quality_score=None,
                    quality_check=None,
                    validated_at=timestamp,
                )
                self._generations[generation_id] = updated
                generation = updated
                if not validation.passed:
                    self._persist_locked()
                    raise ShadowValidationError(
                        "Generation validation failed: "
                        + "; ".join(validation.failures)
                    )
            previous_id = self._active_generation_id
            previous_cleanup_not_before: float | None = None
            if (
                previous_id is not None
                and previous_id != generation_id
                and previous_id in self._generations
            ):
                previous = self._generations[previous_id]
                previous_cleanup_not_before = timestamp + delay
                self._generations[previous_id] = replace(
                    previous,
                    state=ShadowGenerationState.RETAINED,
                    updated_at=timestamp,
                    retired_at=timestamp,
                    cleanup_not_before=previous_cleanup_not_before,
                )
            self._generations[generation_id] = replace(
                generation,
                state=ShadowGenerationState.ACTIVE,
                updated_at=timestamp,
                activated_at=timestamp,
                retired_at=None,
                cleanup_not_before=None,
                cleaned_at=None,
                failure_reason=None,
            )
            self._active_generation_id = generation_id
            self._previous_generation_id = previous_id
            self._persist_locked()
            result = ShadowIndexSwitchResult(
                previous_generation_id=previous_id,
                active_generation_id=generation_id,
                active_model=generation.model,
                switched_at=timestamp,
                rollback=False,
                previous_cleanup_not_before=previous_cleanup_not_before,
            )
            snapshot = self._snapshot_locked()
        self._notify(snapshot)
        return result

    def rollback(
        self,
        target_generation_id: str | None = None,
        *,
        cleanup_delay_seconds: float | None = None,
        now: float | None = None,
    ) -> ShadowIndexSwitchResult:
        """Restore a retained generation as the active alias without rebuild."""
        timestamp = self._now() if now is None else _validate_finite_number("now", now)
        delay = (
            self._cleanup_delay_seconds
            if cleanup_delay_seconds is None
            else _validate_finite_number("cleanup_delay_seconds", cleanup_delay_seconds)
        )
        if delay < 0:
            raise InvalidShadowIndexError("cleanup_delay_seconds must not be negative")
        with self._lock:
            if target_generation_id is None:
                candidate = self._previous_generation_id
                if candidate is None:
                    candidate = self._most_recent_retained_locked()
            else:
                candidate = _validate_nonempty_string(
                    "target_generation_id", target_generation_id
                )
            if candidate is None:
                raise ShadowGenerationNotFoundError(
                    "No retained generation is available for rollback"
                )
            target = self._require_generation_locked(candidate)
            if target.state is ShadowGenerationState.CLEANED:
                raise ShadowGenerationConflictError(
                    f"Generation '{candidate}' is cleaned and cannot roll back"
                )
            if target.state is ShadowGenerationState.ACTIVE:
                return ShadowIndexSwitchResult(
                    previous_generation_id=self._active_generation_id,
                    active_generation_id=candidate,
                    active_model=target.model,
                    switched_at=timestamp,
                    rollback=True,
                    previous_cleanup_not_before=None,
                )
            if target.validation_passed is not True:
                raise ShadowValidationError(
                    "Rollback target generation has not passed validation"
                )
            previous_id = self._active_generation_id
            previous_cleanup_not_before: float | None = None
            if (
                previous_id is not None
                and previous_id != candidate
                and previous_id in self._generations
            ):
                previous = self._generations[previous_id]
                previous_cleanup_not_before = timestamp + delay
                self._generations[previous_id] = replace(
                    previous,
                    state=ShadowGenerationState.RETAINED,
                    updated_at=timestamp,
                    retired_at=timestamp,
                    cleanup_not_before=previous_cleanup_not_before,
                )
            self._generations[candidate] = replace(
                target,
                state=ShadowGenerationState.ACTIVE,
                updated_at=timestamp,
                activated_at=timestamp,
                retired_at=None,
                cleanup_not_before=None,
                cleaned_at=None,
                failure_reason=None,
            )
            self._active_generation_id = candidate
            self._previous_generation_id = previous_id
            self._persist_locked()
            result = ShadowIndexSwitchResult(
                previous_generation_id=previous_id,
                active_generation_id=candidate,
                active_model=target.model,
                switched_at=timestamp,
                rollback=True,
                previous_cleanup_not_before=previous_cleanup_not_before,
            )
            snapshot = self._snapshot_locked()
        self._notify(snapshot)
        return result

    def cleanup_expired(self, *, now: float | None = None) -> ShadowCleanupResult:
        """Delete vectors for retained generations past their cleanup delay."""
        timestamp = self._now() if now is None else _validate_finite_number("now", now)
        with self._lock:
            cleaned_entries: list[ShadowCleanupEntry] = []
            retained_ids: list[str] = []
            changed = False
            for generation_id in sorted(self._generations):
                generation = self._generations[generation_id]
                if generation.state is not ShadowGenerationState.RETAINED:
                    continue
                if generation_id == self._active_generation_id:
                    continue
                cleanup_at = generation.cleanup_not_before
                if cleanup_at is None:
                    cleanup_at = timestamp + self._cleanup_delay_seconds
                    self._generations[generation_id] = replace(
                        generation,
                        cleanup_not_before=cleanup_at,
                        updated_at=timestamp,
                    )
                    changed = True
                    retained_ids.append(generation_id)
                    continue
                if cleanup_at > timestamp:
                    retained_ids.append(generation_id)
                    continue
                deleted = 0
                if generation.event_ids:
                    deleted = int(
                        self._store.delete(
                            generation.event_ids,
                            model=generation.model,
                        )
                    )
                self._generations[generation_id] = replace(
                    generation,
                    state=ShadowGenerationState.CLEANED,
                    updated_at=timestamp,
                    cleaned_at=timestamp,
                    event_ids=(),
                    cleanup_not_before=cleanup_at,
                )
                cleaned_entries.append(
                    ShadowCleanupEntry(
                        generation_id=generation_id,
                        model=generation.model,
                        deleted_vectors=deleted,
                        cleaned_at=timestamp,
                    )
                )
                changed = True
            if changed:
                self._persist_locked()
                snapshot = self._snapshot_locked()
            else:
                snapshot = None
            result = ShadowCleanupResult(
                cleaned=tuple(cleaned_entries),
                retained_generation_ids=tuple(retained_ids),
                checked_at=timestamp,
            )
        if snapshot is not None:
            self._notify(snapshot)
        return result

    def search_with_metadata(self, query: VectorQuery) -> ShadowQueryResult:
        """Search the active alias and return the pinned generation metadata."""
        with self._lock:
            generation = self._active_generation_locked()
            if generation is None:
                raise ShadowIndexUnavailableError(
                    "No active shadow index generation is configured"
                )
            if generation.state is not ShadowGenerationState.ACTIVE:
                raise ShadowIndexUnavailableError(
                    "Active shadow index generation is not active"
                )
            pinned_query = replace(query, model=generation.model)
            result = self._store.search(pinned_query)
            return ShadowQueryResult(
                generation_id=generation.generation_id,
                model=generation.model,
                result=result,
            )

    def search(self, query: VectorQuery) -> VectorSearchResult:
        """Search using the active alias model version pinned under lock."""
        return self.search_with_metadata(query).result

    def count(
        self,
        *,
        model: ModelVersion | None = None,
        modality: str | None = None,
    ) -> int:
        """Count vectors in the underlying store."""
        with self._lock:
            return int(self._store.count(model=model, modality=modality))

    def delete(
        self,
        event_ids: Iterable[str],
        *,
        modality: str | None = None,
        model: ModelVersion | None = None,
    ) -> int:
        """Delete vectors and remove deleted event IDs from generation metadata."""
        ids = tuple(event_ids)
        with self._lock:
            deleted = int(self._store.delete(ids, modality=modality, model=model))
            changed = False
            if modality is None:
                for generation_id, generation in list(self._generations.items()):
                    if model is not None and generation.model != model:
                        continue
                    remaining = tuple(
                        event_id
                        for event_id in generation.event_ids
                        if event_id not in set(ids)
                    )
                    if remaining != generation.event_ids:
                        self._generations[generation_id] = replace(
                            generation, event_ids=remaining
                        )
                        changed = True
            if changed:
                self._persist_locked()
        return deleted

    def close(self) -> None:
        """Close the underlying vector store."""
        self._store.close()

    def _require_generation_locked(self, generation_id: str) -> ShadowIndexGeneration:
        generation = self._generations.get(generation_id)
        if generation is None:
            raise ShadowGenerationNotFoundError(
                f"Unknown shadow index generation '{generation_id}'"
            )
        return generation

    def _active_generation_locked(self) -> ShadowIndexGeneration | None:
        if self._active_generation_id is None:
            return None
        return self._generations.get(self._active_generation_id)

    def _generation_for_model_locked(
        self, model: ModelVersion
    ) -> ShadowIndexGeneration | None:
        matches = [
            generation
            for generation in self._generations.values()
            if generation.model == model
            and generation.state is not ShadowGenerationState.CLEANED
        ]
        if len(matches) > 1:
            raise ShadowGenerationConflictError(
                "Multiple non-cleaned generations use the same model"
            )
        return matches[0] if matches else None

    def _most_recent_retained_locked(self) -> str | None:
        retained = [
            generation
            for generation in self._generations.values()
            if generation.state is ShadowGenerationState.RETAINED
        ]
        if not retained:
            return None
        retained.sort(
            key=lambda generation: (
                generation.retired_at if generation.retired_at is not None else -1.0,
                generation.generation_id,
            ),
            reverse=True,
        )
        return retained[0].generation_id

    def _sorted_generations_locked(self) -> tuple[ShadowIndexGeneration, ...]:
        return tuple(
            sorted(
                self._generations.values(),
                key=lambda generation: (
                    generation.created_at,
                    generation.generation_id,
                ),
            )
        )

    def _snapshot_locked(self) -> ShadowIndexSnapshot:
        active = self._active_generation_locked()
        return ShadowIndexSnapshot(
            active_generation_id=self._active_generation_id,
            active_model=active.model if active is not None else None,
            previous_generation_id=self._previous_generation_id,
            generations=self._sorted_generations_locked(),
        )

    def _now(self) -> float:
        return _validate_finite_number("clock", self._clock())

    def _persist_locked(self) -> None:
        active = self._active_generation_locked()
        payload = {
            "version": SHADOW_STATE_VERSION,
            "active_generation_id": self._active_generation_id,
            "active_model": (
                _model_to_dict(active.model) if active is not None else None
            ),
            "previous_generation_id": self._previous_generation_id,
            "generations": [
                generation.to_dict() for generation in self._sorted_generations_locked()
            ],
        }
        try:
            self._state_store.save(self._namespace, payload)
        except ShadowIndexStateError:
            raise
        except Exception as exc:
            raise ShadowIndexStateError(
                f"Unable to save shadow index state: {exc}"
            ) from exc

    def _load_state(self) -> None:
        try:
            payload = self._state_store.load(self._namespace)
        except ShadowIndexStateError:
            raise
        except Exception as exc:
            raise ShadowIndexStateError(
                f"Unable to load shadow index state: {exc}"
            ) from exc
        if payload is None:
            return
        if not isinstance(payload, Mapping):
            raise ShadowIndexStateError("Shadow index state payload must be a mapping")
        version = payload.get("version")
        if version != SHADOW_STATE_VERSION:
            raise ShadowIndexStateError(
                f"Unsupported shadow index state version: {version!r}"
            )
        raw_generations = payload.get("generations", [])
        if not isinstance(raw_generations, list):
            raise ShadowIndexStateError("generations must be a list")
        try:
            generations = {
                generation.generation_id: generation
                for generation in (
                    ShadowIndexGeneration.from_dict(item) for item in raw_generations
                )
            }
        except InvalidShadowIndexError as exc:
            raise ShadowIndexStateError(
                f"Invalid persisted shadow generation: {exc}"
            ) from exc
        active_id = payload.get("active_generation_id")
        if active_id is not None:
            active_id = _validate_nonempty_string("active_generation_id", active_id)
            active = generations.get(active_id)
            if active is None:
                raise ShadowIndexStateError("Active shadow index generation is missing")
            if active.state is not ShadowGenerationState.ACTIVE:
                raise ShadowIndexStateError(
                    "Active shadow index generation is not active"
                )
        previous_id = payload.get("previous_generation_id")
        if previous_id is not None:
            previous_id = _validate_nonempty_string(
                "previous_generation_id", previous_id
            )
            if previous_id not in generations:
                raise ShadowIndexStateError(
                    "Previous shadow index generation is missing"
                )
        for generation_id, generation in generations.items():
            if (
                generation.state is ShadowGenerationState.ACTIVE
                and generation_id != active_id
            ):
                raise ShadowIndexStateError(
                    "Multiple active shadow index generations found"
                )
        active_count = sum(
            1
            for generation in generations.values()
            if generation.state is ShadowGenerationState.ACTIVE
        )
        if active_count > 1:
            raise ShadowIndexStateError(
                "Multiple active shadow index generations found"
            )
        if active_id is not None and active_count != 1:
            raise ShadowIndexStateError(
                "Active shadow index generation is not marked active"
            )
        self._generations = generations
        self._active_generation_id = active_id
        self._previous_generation_id = previous_id

    def _notify(self, snapshot: ShadowIndexSnapshot) -> None:
        if self._on_change is None:
            return
        try:
            self._on_change(snapshot)
        except Exception:
            logger.exception("Shadow index change callback failed")
