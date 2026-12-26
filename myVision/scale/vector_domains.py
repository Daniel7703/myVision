"""Isolated non-event vector domains for triggers, face identities, and memory."""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, cast

from myVision.scale.edge_vectors import (
    InvalidEdgeVectorError,
    model_version_from_payload,
    model_version_to_payload,
)
from myVision.scale.local_state import LocalStateStore
from myVision.scale.vector import (
    ModelVersion,
    VectorDimensionError,
    cosine_distance,
)

EVENT_VECTOR_NAMESPACE = "event-vector"
TRIGGER_VECTOR_NAMESPACE = "trigger-vector"
FACE_IDENTITY_NAMESPACE = "face-identity"
AGENT_MEMORY_NAMESPACE = "agent-memory"
TRIGGER_CONFIG_STATE_NAMESPACE = "trigger-vector-config"
FACE_IDENTITY_MANIFEST_NAME = "face-identities.json"
AGENT_MEMORY_MAX_CONTENT_LENGTH = 2000
AGENT_MEMORY_DEFAULT_RECALL_LIMIT = 5
AGENT_MEMORY_MAX_RECALL_LIMIT = 20
AGENT_MEMORY_DEFAULT_MIN_SIMILARITY = 0.3
RESERVED_VECTOR_NAMESPACES = frozenset(
    {
        EVENT_VECTOR_NAMESPACE,
        TRIGGER_VECTOR_NAMESPACE,
        FACE_IDENTITY_NAMESPACE,
    }
)


class VectorDomainError(RuntimeError):
    """Base error for isolated vector domain operations."""


class InvalidVectorDomainError(VectorDomainError, ValueError):
    """Raised when vector domain input, payloads, or scopes are invalid."""


class VectorDomainDimensionError(VectorDomainError, ValueError):
    """Raised when a vector does not match the domain model dimensions."""


class VectorDomainClosedError(VectorDomainError):
    """Raised when using a closed vector domain store."""


class StaleTriggerVectorConfigError(VectorDomainError):
    """Raised when an edge node receives an older trigger config version."""


class TriggerVectorConfigConflictError(VectorDomainError):
    """Raised when one trigger config version carries different content."""


def _validate_nonempty_string(
    name: str, value: Any, *, max_length: int | None = None
) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidVectorDomainError(f"{name} must be a non-empty string")
    if max_length is not None and len(value) > max_length:
        raise InvalidVectorDomainError(
            f"{name} must be at most {max_length} characters"
        )
    return value


def _validate_finite_number(name: str, value: Any) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
    ):
        raise InvalidVectorDomainError(f"{name} must be a finite number")
    return float(value)


def _validate_positive_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise InvalidVectorDomainError(f"{name} must be a positive integer")
    return value


def _validate_similarity_threshold(name: str, value: Any) -> float:
    threshold = _validate_finite_number(name, value)
    if threshold < -1.0 or threshold > 1.0:
        raise InvalidVectorDomainError(f"{name} must be between -1 and 1")
    return threshold


def _validate_model(model: Any) -> ModelVersion:
    if not isinstance(model, ModelVersion):
        raise InvalidVectorDomainError("model must be a ModelVersion")
    _validate_nonempty_string("model_id", model.model_id)
    _validate_nonempty_string("model_version", model.model_version)
    _validate_positive_int("dimensions", model.dimensions)
    _validate_nonempty_string("preprocessing_version", model.preprocessing_version)
    return model


def _model_to_payload(model: ModelVersion) -> dict[str, Any]:
    try:
        return model_version_to_payload(_validate_model(model))
    except InvalidEdgeVectorError as exc:
        raise InvalidVectorDomainError(str(exc)) from exc


def _model_from_payload(payload: Any) -> ModelVersion:
    try:
        model = model_version_from_payload(payload)
    except InvalidEdgeVectorError as exc:
        raise InvalidVectorDomainError(str(exc)) from exc
    return _validate_model(model)


def _coerce_embedding(
    values: Any,
    name: str,
    *,
    dimensions: int | None = None,
) -> tuple[float, ...]:
    if isinstance(values, (str, bytes, bytearray)) or not isinstance(values, Sequence):
        raise InvalidVectorDomainError(f"{name} must be a sequence of numbers")
    embedding: list[float] = []
    for value in values:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
        ):
            raise InvalidVectorDomainError(f"{name} values must be finite numbers")
        embedding.append(float(value))
    if not embedding:
        raise InvalidVectorDomainError(f"{name} must not be empty")
    if dimensions is not None and len(embedding) != dimensions:
        raise VectorDomainDimensionError(
            f"{name} length {len(embedding)} does not match model dimensions "
            f"{dimensions}"
        )
    return tuple(embedding)


def _validate_embedding(
    values: Any, model: ModelVersion, name: str
) -> tuple[float, ...]:
    return _coerce_embedding(values, name, dimensions=model.dimensions)


def _canonical_json(value: Any, name: str) -> str:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise InvalidVectorDomainError(f"{name} must be JSON serializable") from exc


def _enum_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    return value


def _coerce_trigger_type(value: Any) -> str:
    normalized = _enum_value(value)
    if not isinstance(normalized, str) or not normalized.strip():
        raise InvalidVectorDomainError("trigger_type must be a non-empty string")
    normalized = normalized.strip()
    if normalized not in {"description", "thumbnail", "text"}:
        raise InvalidVectorDomainError(f"Unknown trigger type: {normalized!r}")
    return normalized


def _coerce_actions(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Iterable):
        raise InvalidVectorDomainError("actions must be an iterable of strings")
    actions: set[str] = set()
    for item in value:
        normalized = _enum_value(item)
        if not isinstance(normalized, str) or not normalized.strip():
            raise InvalidVectorDomainError("actions must contain non-empty strings")
        actions.add(normalized)
    return tuple(sorted(actions))


@dataclass(frozen=True, slots=True)
class TriggerVector:
    """One trigger definition with its embedding in a versioned config."""

    name: str
    trigger_type: str
    embedding: tuple[float, ...]
    threshold: float = 0.8
    data: str = ""
    friendly_name: str | None = None
    enabled: bool = True
    actions: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        name = _validate_nonempty_string("name", self.name, max_length=128)
        trigger_type = _coerce_trigger_type(self.trigger_type)
        embedding = _coerce_embedding(self.embedding, "trigger embedding")
        threshold = _validate_finite_number("threshold", self.threshold)
        if threshold <= 0.0 or threshold > 1.0:
            raise InvalidVectorDomainError(
                "threshold must be greater than 0 and at most 1"
            )
        if not isinstance(self.data, str):
            raise InvalidVectorDomainError("data must be a string")
        if self.friendly_name is not None and not isinstance(self.friendly_name, str):
            raise InvalidVectorDomainError("friendly_name must be a string or null")
        if not isinstance(self.enabled, bool):
            raise InvalidVectorDomainError("enabled must be a boolean")
        actions = _coerce_actions(self.actions)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "trigger_type", trigger_type)
        object.__setattr__(self, "embedding", embedding)
        object.__setattr__(self, "threshold", threshold)
        object.__setattr__(self, "actions", actions)

    def to_payload(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "trigger_type": self.trigger_type,
            "embedding": list(self.embedding),
            "threshold": self.threshold,
            "data": self.data,
            "friendly_name": self.friendly_name,
            "enabled": self.enabled,
            "actions": list(self.actions),
        }

    @classmethod
    def from_payload(cls, payload: Any) -> TriggerVector:
        if not isinstance(payload, Mapping):
            raise InvalidVectorDomainError("trigger payload must be a mapping")
        try:
            name = payload["name"]
            trigger_type = payload["trigger_type"]
            embedding = payload["embedding"]
        except KeyError as exc:
            raise InvalidVectorDomainError(
                f"trigger payload missing {exc.args[0]}"
            ) from exc
        return cls(
            name=name,
            trigger_type=trigger_type,
            embedding=embedding,
            threshold=payload.get("threshold", 0.8),
            data=payload.get("data", ""),
            friendly_name=payload.get("friendly_name"),
            enabled=payload.get("enabled", True),
            actions=payload.get("actions", ()),
        )


def _normalize_trigger_values(value: Any) -> tuple[TriggerVector, ...]:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Iterable):
        raise InvalidVectorDomainError("triggers must be an iterable of TriggerVector")
    triggers: list[TriggerVector] = []
    for trigger in value:
        if not isinstance(trigger, TriggerVector):
            raise InvalidVectorDomainError("triggers must contain TriggerVector values")
        triggers.append(trigger)
    return tuple(triggers)


def _trigger_config_etag(
    camera_id: str,
    model: ModelVersion,
    triggers: tuple[TriggerVector, ...],
    version: int,
) -> str:
    canonical = _canonical_json(
        {
            "camera_id": camera_id,
            "model": _model_to_payload(model),
            "triggers": [trigger.to_payload() for trigger in triggers],
            "version": version,
        },
        "trigger vector config",
    )
    return f"sha256:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"


@dataclass(frozen=True, slots=True)
class TriggerVectorConfig:
    """Versioned trigger vector configuration synchronized to an edge node."""

    camera_id: str
    model: ModelVersion
    triggers: tuple[TriggerVector, ...] = ()
    version: int = 1
    etag: str = ""

    def __post_init__(self) -> None:
        camera_id = _validate_nonempty_string(
            "camera_id", self.camera_id, max_length=128
        )
        model = _validate_model(self.model)
        triggers = _normalize_trigger_values(self.triggers)
        for trigger in triggers:
            if len(trigger.embedding) != model.dimensions:
                raise VectorDomainDimensionError(
                    f"Trigger '{trigger.name}' embedding length "
                    f"{len(trigger.embedding)} does not match model dimensions "
                    f"{model.dimensions}"
                )
        ordered_triggers = tuple(sorted(triggers, key=lambda trigger: trigger.name))
        seen_names: set[str] = set()
        for trigger in ordered_triggers:
            if trigger.name in seen_names:
                raise InvalidVectorDomainError(
                    f"Duplicate trigger name: {trigger.name}"
                )
            seen_names.add(trigger.name)
        version = _validate_positive_int("version", self.version)
        computed_etag = _trigger_config_etag(
            camera_id, model, ordered_triggers, version
        )
        etag = self.etag
        if not isinstance(etag, str):
            raise InvalidVectorDomainError("etag must be a string")
        if etag:
            if etag != computed_etag:
                raise InvalidVectorDomainError(
                    "Trigger vector config etag does not match its content"
                )
        else:
            etag = computed_etag
        object.__setattr__(self, "camera_id", camera_id)
        object.__setattr__(self, "model", model)
        object.__setattr__(self, "triggers", ordered_triggers)
        object.__setattr__(self, "version", version)
        object.__setattr__(self, "etag", etag)

    @property
    def enabled_triggers(self) -> tuple[TriggerVector, ...]:
        return tuple(trigger for trigger in self.triggers if trigger.enabled)

    def to_payload(self) -> dict[str, Any]:
        return {
            "camera_id": self.camera_id,
            "version": self.version,
            "etag": self.etag,
            "model": _model_to_payload(self.model),
            "triggers": [trigger.to_payload() for trigger in self.triggers],
        }

    @classmethod
    def from_payload(cls, payload: Any) -> TriggerVectorConfig:
        if not isinstance(payload, Mapping):
            raise InvalidVectorDomainError(
                "trigger vector config payload must be a mapping"
            )
        try:
            camera_id = payload["camera_id"]
            version = payload["version"]
            etag = payload["etag"]
            model = _model_from_payload(payload["model"])
            raw_triggers = payload["triggers"]
        except KeyError as exc:
            raise InvalidVectorDomainError(
                f"trigger vector config payload missing {exc.args[0]}"
            ) from exc
        if isinstance(raw_triggers, (str, bytes, bytearray)) or not isinstance(
            raw_triggers, Sequence
        ):
            raise InvalidVectorDomainError(
                "trigger vector config triggers must be a sequence"
            )
        triggers = tuple(TriggerVector.from_payload(item) for item in raw_triggers)
        return cls(
            camera_id=camera_id,
            model=model,
            triggers=triggers,
            version=version,
            etag=etag,
        )


def _mapping_or_attribute(raw: Any, name: str, default: Any) -> Any:
    if isinstance(raw, Mapping):
        return raw.get(name, default)
    return getattr(raw, name, default)


def build_trigger_vectors(
    model: ModelVersion,
    triggers: Mapping[str, Any],
    embeddings: Mapping[str, Sequence[float]],
) -> tuple[TriggerVector, ...]:
    """Build trigger vectors from camera trigger config and embeddings."""
    validated_model = _validate_model(model)
    if not isinstance(triggers, Mapping):
        raise InvalidVectorDomainError("triggers must be a mapping")
    if not isinstance(embeddings, Mapping):
        raise InvalidVectorDomainError("embeddings must be a mapping")
    vectors: list[TriggerVector] = []
    for raw_name in sorted(triggers.keys()):
        name = _validate_nonempty_string("trigger name", raw_name)
        raw = triggers[raw_name]
        trigger_type = _mapping_or_attribute(raw, "type", "description")
        data = _mapping_or_attribute(raw, "data", "")
        threshold = _mapping_or_attribute(raw, "threshold", 0.8)
        friendly_name = _mapping_or_attribute(raw, "friendly_name", None)
        enabled = _mapping_or_attribute(raw, "enabled", True)
        if not isinstance(enabled, bool):
            raise InvalidVectorDomainError(
                f"Trigger '{name}' enabled must be a boolean"
            )
        actions = _mapping_or_attribute(raw, "actions", ())
        raw_embedding = embeddings.get(name)
        if raw_embedding is None:
            if not enabled:
                continue
            raise InvalidVectorDomainError(f"Missing embedding for trigger '{name}'")
        embedding = _validate_embedding(
            raw_embedding, validated_model, f"trigger '{name}' embedding"
        )
        vectors.append(
            TriggerVector(
                name=name,
                trigger_type=trigger_type,
                embedding=embedding,
                threshold=threshold,
                data=data,
                friendly_name=friendly_name,
                enabled=enabled,
                actions=actions,
            )
        )
    return tuple(vectors)


class TriggerVectorConfigPublisher:
    """Center-side authoring of monotonically versioned trigger configs."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._configs: dict[str, TriggerVectorConfig] = {}

    @property
    def namespace(self) -> str:
        return TRIGGER_VECTOR_NAMESPACE

    def current_config(self, camera_id: str) -> TriggerVectorConfig | None:
        resolved_camera = _validate_nonempty_string(
            "camera_id", camera_id, max_length=128
        )
        with self._lock:
            return self._configs.get(resolved_camera)

    def list_configs(self) -> tuple[TriggerVectorConfig, ...]:
        with self._lock:
            return tuple(
                self._configs[camera_id] for camera_id in sorted(self._configs)
            )

    def create_config(
        self,
        camera_id: str,
        model: ModelVersion,
        triggers: Iterable[TriggerVector] = (),
        *,
        version: int | None = None,
    ) -> TriggerVectorConfig:
        resolved_camera = _validate_nonempty_string(
            "camera_id", camera_id, max_length=128
        )
        trigger_tuple = _normalize_trigger_values(triggers)
        with self._lock:
            previous = self._configs.get(resolved_camera)
            if version is None:
                resolved_version = 1 if previous is None else previous.version + 1
            else:
                resolved_version = _validate_positive_int("version", version)
                if previous is not None and resolved_version <= previous.version:
                    raise InvalidVectorDomainError(
                        "Trigger config version must increase"
                    )
            config = TriggerVectorConfig(
                camera_id=resolved_camera,
                model=model,
                triggers=trigger_tuple,
                version=resolved_version,
            )
            self._configs[resolved_camera] = config
            return config

    def create_config_from_camera(
        self,
        camera_id: str,
        model: ModelVersion,
        triggers: Mapping[str, Any],
        embeddings: Mapping[str, Sequence[float]],
        *,
        version: int | None = None,
    ) -> TriggerVectorConfig:
        vectors = build_trigger_vectors(model, triggers, embeddings)
        return self.create_config(camera_id, model, vectors, version=version)


@dataclass(frozen=True, slots=True)
class TriggerConfigApplyResult:
    """Result of applying a versioned trigger config on an edge cache."""

    camera_id: str
    applied: bool
    duplicate: bool
    previous_version: int | None
    version: int
    etag: str

    @property
    def status(self) -> str:
        return "applied" if self.applied else "duplicate"

    def to_dict(self) -> dict[str, Any]:
        return {
            "camera_id": self.camera_id,
            "status": self.status,
            "applied": self.applied,
            "duplicate": self.duplicate,
            "previous_version": self.previous_version,
            "version": self.version,
            "etag": self.etag,
        }


class EdgeTriggerConfigCache:
    """Edge-local versioned trigger config cache with optional persistence."""

    def __init__(
        self,
        *,
        state_store: LocalStateStore | None = None,
        state_namespace: str = TRIGGER_CONFIG_STATE_NAMESPACE,
    ) -> None:
        resolved_namespace = _validate_nonempty_string(
            "state_namespace", state_namespace, max_length=128
        )
        if resolved_namespace in RESERVED_VECTOR_NAMESPACES:
            raise InvalidVectorDomainError(
                f"State namespace '{resolved_namespace}' is reserved for a "
                "vector domain"
            )
        if state_store is not None:
            for method_name in ("list_state", "put_state", "delete_state"):
                if not callable(getattr(state_store, method_name, None)):
                    raise InvalidVectorDomainError(
                        "state_store must support local state operations"
                    )
        self._lock = threading.RLock()
        self._state_store = state_store
        self._state_namespace = resolved_namespace
        self._configs: dict[str, TriggerVectorConfig] = {}
        if state_store is not None:
            self._load_persisted(state_store)

    @property
    def namespace(self) -> str:
        return TRIGGER_VECTOR_NAMESPACE

    def _load_persisted(self, state_store: LocalStateStore) -> None:
        try:
            entries = state_store.list_state(self._state_namespace)
        except Exception as exc:
            raise VectorDomainError(
                "Failed to load persisted trigger vector configs"
            ) from exc
        for entry in entries:
            config = TriggerVectorConfig.from_payload(entry.value)
            if config.camera_id != entry.key:
                raise InvalidVectorDomainError(
                    "Persisted trigger config camera_id does not match state key"
                )
            self._configs[config.camera_id] = config

    def apply_config(self, config: TriggerVectorConfig) -> TriggerConfigApplyResult:
        if not isinstance(config, TriggerVectorConfig):
            raise InvalidVectorDomainError("config must be a TriggerVectorConfig")
        with self._lock:
            existing = self._configs.get(config.camera_id)
            if existing is not None:
                if config.version < existing.version:
                    raise StaleTriggerVectorConfigError(
                        f"Trigger config version {config.version} is older than "
                        f"active version {existing.version} for camera "
                        f"'{config.camera_id}'"
                    )
                if config.version == existing.version:
                    if config.etag != existing.etag:
                        raise TriggerVectorConfigConflictError(
                            f"Trigger config version {config.version} conflicts "
                            f"with active config for camera '{config.camera_id}'"
                        )
                    return TriggerConfigApplyResult(
                        camera_id=config.camera_id,
                        applied=False,
                        duplicate=True,
                        previous_version=existing.version,
                        version=existing.version,
                        etag=existing.etag,
                    )
            if self._state_store is not None:
                try:
                    self._state_store.put_state(
                        self._state_namespace,
                        config.camera_id,
                        config.to_payload(),
                    )
                except Exception as exc:
                    raise VectorDomainError(
                        "Failed to persist trigger vector config"
                    ) from exc
            previous_version = None if existing is None else existing.version
            self._configs[config.camera_id] = config
            return TriggerConfigApplyResult(
                camera_id=config.camera_id,
                applied=True,
                duplicate=False,
                previous_version=previous_version,
                version=config.version,
                etag=config.etag,
            )

    def apply_payload(self, payload: Any) -> TriggerConfigApplyResult:
        return self.apply_config(TriggerVectorConfig.from_payload(payload))

    def get_config(self, camera_id: str) -> TriggerVectorConfig | None:
        resolved_camera = _validate_nonempty_string(
            "camera_id", camera_id, max_length=128
        )
        with self._lock:
            return self._configs.get(resolved_camera)

    def list_configs(self) -> tuple[TriggerVectorConfig, ...]:
        with self._lock:
            return tuple(
                self._configs[camera_id] for camera_id in sorted(self._configs)
            )

    def remove_config(self, camera_id: str) -> bool:
        resolved_camera = _validate_nonempty_string(
            "camera_id", camera_id, max_length=128
        )
        with self._lock:
            existed = self._configs.pop(resolved_camera, None) is not None
            if self._state_store is not None:
                try:
                    self._state_store.delete_state(
                        self._state_namespace, resolved_camera
                    )
                except Exception as exc:
                    raise VectorDomainError(
                        "Failed to remove trigger vector config"
                    ) from exc
            return existed


@dataclass(frozen=True, slots=True)
class TriggerVectorMatch:
    """One locally evaluated trigger activation on an edge node."""

    camera_id: str
    name: str
    trigger_type: str
    score: float
    threshold: float
    data: str
    friendly_name: str | None
    actions: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "camera_id": self.camera_id,
            "name": self.name,
            "trigger_type": self.trigger_type,
            "score": self.score,
            "threshold": self.threshold,
            "data": self.data,
            "friendly_name": self.friendly_name,
            "actions": list(self.actions),
        }


class EdgeTriggerEvaluator:
    """Evaluate edge trigger vectors locally without center dependencies."""

    def __init__(self, cache: EdgeTriggerConfigCache) -> None:
        if not isinstance(cache, EdgeTriggerConfigCache):
            raise InvalidVectorDomainError("cache must be an EdgeTriggerConfigCache")
        self._cache = cache

    @property
    def namespace(self) -> str:
        return TRIGGER_VECTOR_NAMESPACE

    def evaluate(
        self,
        camera_id: str,
        *,
        thumbnail_embedding: Sequence[float] | None = None,
        description_embedding: Sequence[float] | None = None,
        model: ModelVersion | None = None,
    ) -> tuple[TriggerVectorMatch, ...]:
        config = self._cache.get_config(camera_id)
        if config is None:
            return ()
        if model is not None:
            validated_model = _validate_model(model)
            if validated_model != config.model:
                raise InvalidVectorDomainError(
                    "Evaluation model does not match trigger config model"
                )
        thumbnail = (
            None
            if thumbnail_embedding is None
            else _validate_embedding(
                thumbnail_embedding, config.model, "thumbnail embedding"
            )
        )
        description = (
            None
            if description_embedding is None
            else _validate_embedding(
                description_embedding, config.model, "description embedding"
            )
        )
        matches: list[TriggerVectorMatch] = []
        for trigger in config.enabled_triggers:
            if trigger.trigger_type == "description":
                candidate = description
            else:
                candidate = thumbnail
            if candidate is None:
                continue
            try:
                score = 1.0 - cosine_distance(trigger.embedding, candidate)
            except VectorDimensionError as exc:
                raise VectorDomainDimensionError(str(exc)) from exc
            score = max(-1.0, min(1.0, score))
            if score >= trigger.threshold:
                matches.append(
                    TriggerVectorMatch(
                        camera_id=config.camera_id,
                        name=trigger.name,
                        trigger_type=trigger.trigger_type,
                        score=score,
                        threshold=trigger.threshold,
                        data=trigger.data,
                        friendly_name=trigger.friendly_name,
                        actions=trigger.actions,
                    )
                )
        matches.sort(key=lambda match: (-match.score, match.name))
        return tuple(matches)


@dataclass(frozen=True, slots=True)
class FaceIdentityRecord:
    """One face identity embedding kept in the local directory."""

    name: str
    embedding: tuple[float, ...]

    def __post_init__(self) -> None:
        name = _validate_nonempty_string("name", self.name, max_length=128)
        embedding = _coerce_embedding(self.embedding, "face identity embedding")
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "embedding", embedding)

    def to_payload(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "embedding": list(self.embedding),
        }


@dataclass(frozen=True, slots=True)
class FaceIdentityMatch:
    """One local face directory similarity match."""

    name: str
    score: float

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "score": self.score}


class FaceIdentityDirectory:
    """Local directory-backed face identity vectors isolated from events."""

    def __init__(self, directory: str | Path, model: ModelVersion) -> None:
        self._model = _validate_model(model)
        try:
            self._directory = Path(directory)
        except TypeError as exc:
            raise InvalidVectorDomainError(
                "directory must be a filesystem path"
            ) from exc
        try:
            self._directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise VectorDomainError(
                "Failed to prepare face identity directory"
            ) from exc
        self._manifest_path = self._directory / FACE_IDENTITY_MANIFEST_NAME
        self._lock = threading.RLock()
        self._records: dict[str, FaceIdentityRecord] = {}
        self._load()

    @property
    def namespace(self) -> str:
        return FACE_IDENTITY_NAMESPACE

    @property
    def model(self) -> ModelVersion:
        return self._model

    @property
    def directory(self) -> Path:
        return self._directory

    def _load(self) -> None:
        with self._lock:
            if not self._manifest_path.exists():
                return
            try:
                raw = json.loads(self._manifest_path.read_text(encoding="utf-8"))
            except OSError as exc:
                raise VectorDomainError(
                    "Failed to read face identity directory"
                ) from exc
            except json.JSONDecodeError as exc:
                raise InvalidVectorDomainError(
                    "Face identity directory manifest is not valid JSON"
                ) from exc
            if not isinstance(raw, Mapping):
                raise InvalidVectorDomainError(
                    "Face identity directory manifest must be a mapping"
                )
            if raw.get("namespace") != FACE_IDENTITY_NAMESPACE:
                raise InvalidVectorDomainError(
                    "Face identity manifest namespace is invalid"
                )
            stored_model = _model_from_payload(raw.get("model"))
            if stored_model.dimensions != self._model.dimensions:
                raise VectorDomainDimensionError(
                    f"Face identity directory dimensions "
                    f"{stored_model.dimensions} do not match model dimensions "
                    f"{self._model.dimensions}"
                )
            if stored_model != self._model:
                raise InvalidVectorDomainError(
                    "Face identity directory model does not match configured model"
                )
            raw_identities = raw.get("identities")
            if isinstance(raw_identities, (str, bytes, bytearray)) or not isinstance(
                raw_identities, Sequence
            ):
                raise InvalidVectorDomainError(
                    "Face identity manifest identities must be a sequence"
                )
            records: dict[str, FaceIdentityRecord] = {}
            for item in raw_identities:
                if not isinstance(item, Mapping):
                    raise InvalidVectorDomainError(
                        "Face identity entry must be a mapping"
                    )
                try:
                    name = item["name"]
                    embedding = item["embedding"]
                except KeyError as exc:
                    raise InvalidVectorDomainError(
                        f"Face identity entry missing {exc.args[0]}"
                    ) from exc
                record = FaceIdentityRecord(
                    name=name,
                    embedding=_validate_embedding(
                        embedding, self._model, "face identity embedding"
                    ),
                )
                if record.name in records:
                    raise InvalidVectorDomainError(
                        f"Duplicate face identity name: {record.name}"
                    )
                records[record.name] = record
            self._records = records

    def _save_locked(self) -> None:
        payload = {
            "namespace": FACE_IDENTITY_NAMESPACE,
            "model": _model_to_payload(self._model),
            "identities": [
                self._records[name].to_payload() for name in sorted(self._records)
            ],
        }
        data = _canonical_json(payload, "face identity manifest")
        temp_path = self._manifest_path.with_name(
            f".{self._manifest_path.name}.{uuid.uuid4().hex}.tmp"
        )
        try:
            temp_path.write_text(data, encoding="utf-8")
            os.replace(temp_path, self._manifest_path)
        except OSError as exc:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise VectorDomainError(
                "Failed to persist face identity directory"
            ) from exc

    def upsert(self, name: str, embedding: Sequence[float]) -> FaceIdentityRecord:
        validated_name = _validate_nonempty_string("name", name, max_length=128)
        vector = _validate_embedding(embedding, self._model, "face identity embedding")
        record = FaceIdentityRecord(validated_name, vector)
        with self._lock:
            self._records[validated_name] = record
            self._save_locked()
        return record

    def upsert_identity(
        self, name: str, embedding: Sequence[float]
    ) -> FaceIdentityRecord:
        return self.upsert(name, embedding)

    def get(self, name: str) -> FaceIdentityRecord | None:
        validated_name = _validate_nonempty_string("name", name, max_length=128)
        with self._lock:
            return self._records.get(validated_name)

    def remove(self, name: str) -> bool:
        validated_name = _validate_nonempty_string("name", name, max_length=128)
        with self._lock:
            if validated_name not in self._records:
                return False
            del self._records[validated_name]
            self._save_locked()
            return True

    def list_identities(self) -> tuple[FaceIdentityRecord, ...]:
        with self._lock:
            return tuple(self._records[name] for name in sorted(self._records))

    def count(self) -> int:
        with self._lock:
            return len(self._records)

    def match(
        self,
        query_embedding: Sequence[float],
        *,
        threshold: float = 0.0,
        limit: int = 5,
    ) -> tuple[FaceIdentityMatch, ...]:
        query = _validate_embedding(
            query_embedding, self._model, "face query embedding"
        )
        resolved_threshold = _validate_similarity_threshold("threshold", threshold)
        resolved_limit = _validate_positive_int("limit", limit)
        with self._lock:
            records = tuple(self._records.values())
        matches: list[FaceIdentityMatch] = []
        for record in records:
            try:
                score = 1.0 - cosine_distance(query, record.embedding)
            except VectorDimensionError as exc:
                raise VectorDomainDimensionError(str(exc)) from exc
            score = max(-1.0, min(1.0, score))
            if score >= resolved_threshold:
                matches.append(FaceIdentityMatch(record.name, score))
        matches.sort(key=lambda match: (-match.score, match.name))
        return tuple(matches[:resolved_limit])


@dataclass(frozen=True, slots=True)
class AgentMemoryEntry:
    """One scoped agent memory embedding in an independent namespace."""

    memory_id: str
    namespace: str
    user: str
    conversation_id: str
    content: str
    embedding: tuple[float, ...]
    created_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "namespace": self.namespace,
            "user": self.user,
            "conversation_id": self.conversation_id,
            "content": self.content,
            "embedding": list(self.embedding),
            "created_at": self.created_at,
        }


@dataclass(frozen=True, slots=True)
class AgentMemoryMatch:
    """One scope-filtered agent memory similarity match."""

    entry: AgentMemoryEntry
    score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry": self.entry.to_dict(),
            "score": self.score,
        }


def _validate_agent_memory_namespace(namespace: Any) -> str:
    resolved = _validate_nonempty_string("namespace", namespace, max_length=128)
    if resolved in RESERVED_VECTOR_NAMESPACES:
        raise InvalidVectorDomainError(
            f"Namespace '{resolved}' is reserved for another vector domain"
        )
    return resolved


def validate_agent_memory_namespace(namespace: str) -> str:
    """Validate that an agent memory namespace is isolated from event domains."""
    return _validate_agent_memory_namespace(namespace)


def _validate_scope_value(name: str, value: Any) -> str:
    return _validate_nonempty_string(name, value, max_length=256)


def _validate_memory_content(content: Any) -> str:
    if not isinstance(content, str) or not content.strip():
        raise InvalidVectorDomainError("content must be a non-empty string")
    if len(content) > AGENT_MEMORY_MAX_CONTENT_LENGTH:
        raise InvalidVectorDomainError(
            f"content must be at most {AGENT_MEMORY_MAX_CONTENT_LENGTH} characters"
        )
    return content


_AGENT_MEMORY_SCHEMA = """
CREATE TABLE IF NOT EXISTS scale_agent_memory_namespaces (
    namespace TEXT PRIMARY KEY,
    model_json TEXT NOT NULL,
    dimensions INTEGER NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS scale_agent_memory_entries (
    memory_id TEXT NOT NULL,
    namespace TEXT NOT NULL,
    user_id TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    content TEXT NOT NULL,
    embedding_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (namespace, memory_id)
);
CREATE INDEX IF NOT EXISTS idx_scale_agent_memory_scope
    ON scale_agent_memory_entries(namespace, user_id, conversation_id);
"""


class NamespacedAgentMemoryStore:
    """Scoped agent memory vectors stored outside event vector tables."""

    def __init__(
        self,
        path: str | os.PathLike[str] = ":memory:",
        *,
        model: ModelVersion,
        namespace: str = AGENT_MEMORY_NAMESPACE,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._model = _validate_model(model)
        self._namespace = _validate_agent_memory_namespace(namespace)
        if not callable(clock):
            raise InvalidVectorDomainError("clock must be callable")
        self._clock = clock
        self._path = os.fspath(path)
        if self._path != ":memory:":
            try:
                Path(self._path).parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise VectorDomainError(
                    "Failed to prepare agent memory directory"
                ) from exc
        try:
            connection = sqlite3.connect(
                self._path,
                check_same_thread=False,
                timeout=30.0,
            )
        except sqlite3.Error as exc:
            raise VectorDomainError("Failed to open agent memory store") from exc
        connection.row_factory = sqlite3.Row
        self._connection = connection
        self._closed = False
        self._lock = threading.RLock()
        try:
            self._initialize()
        except Exception:
            connection.close()
            raise

    @property
    def namespace(self) -> str:
        return self._namespace

    @property
    def model(self) -> ModelVersion:
        return self._model

    @property
    def closed(self) -> bool:
        return self._closed

    def _initialize(self) -> None:
        with self._lock:
            try:
                with self._connection:
                    self._connection.executescript(_AGENT_MEMORY_SCHEMA)
                    row = self._connection.execute(
                        "SELECT model_json FROM scale_agent_memory_namespaces "
                        "WHERE namespace = ?",
                        (self._namespace,),
                    ).fetchone()
                    if row is None:
                        self._connection.execute(
                            "INSERT INTO scale_agent_memory_namespaces ("
                            "namespace, model_json, dimensions, updated_at"
                            ") VALUES (?, ?, ?, ?)",
                            (
                                self._namespace,
                                _canonical_json(
                                    _model_to_payload(self._model),
                                    "agent memory model",
                                ),
                                self._model.dimensions,
                                self._now(),
                            ),
                        )
                        return
                    stored_payload = json.loads(str(row["model_json"]))
                    stored_model = _model_from_payload(stored_payload)
                    if stored_model.dimensions != self._model.dimensions:
                        raise VectorDomainDimensionError(
                            f"Agent memory namespace '{self._namespace}' "
                            f"requires {stored_model.dimensions} dimensions, "
                            f"got {self._model.dimensions}"
                        )
                    if stored_model != self._model:
                        raise InvalidVectorDomainError(
                            f"Agent memory namespace '{self._namespace}' "
                            "model does not match configured model"
                        )
            except (VectorDomainDimensionError, InvalidVectorDomainError):
                raise
            except (sqlite3.Error, json.JSONDecodeError, TypeError, ValueError) as exc:
                raise VectorDomainError(
                    "Failed to initialize agent memory store"
                ) from exc

    def _now(self) -> float:
        return _validate_finite_number("clock", self._clock())

    def _ensure_open_locked(self) -> None:
        if self._closed:
            raise VectorDomainClosedError("Agent memory store is closed")

    def _row_to_entry(self, row: sqlite3.Row) -> AgentMemoryEntry:
        try:
            raw_embedding = json.loads(str(row["embedding_json"]))
        except (json.JSONDecodeError, TypeError) as exc:
            raise VectorDomainError("Stored agent memory embedding is invalid") from exc
        embedding = _validate_embedding(
            raw_embedding, self._model, "stored memory embedding"
        )
        return AgentMemoryEntry(
            memory_id=str(row["memory_id"]),
            namespace=str(row["namespace"]),
            user=str(row["user_id"]),
            conversation_id=str(row["conversation_id"]),
            content=str(row["content"]),
            embedding=embedding,
            created_at=float(row["created_at"]),
        )

    def save(
        self,
        *,
        user: str,
        conversation_id: str,
        content: str,
        embedding: Sequence[float],
        memory_id: str | None = None,
    ) -> AgentMemoryEntry:
        resolved_user = _validate_scope_value("user", user)
        resolved_conversation = _validate_scope_value(
            "conversation_id", conversation_id
        )
        resolved_content = _validate_memory_content(content)
        resolved_embedding = _validate_embedding(
            embedding, self._model, "memory embedding"
        )
        if memory_id is None:
            resolved_memory_id = f"mem-{uuid.uuid4().hex}"
        else:
            resolved_memory_id = _validate_nonempty_string(
                "memory_id", memory_id, max_length=128
            )
        created_at = self._now()
        entry = AgentMemoryEntry(
            memory_id=resolved_memory_id,
            namespace=self._namespace,
            user=resolved_user,
            conversation_id=resolved_conversation,
            content=resolved_content,
            embedding=resolved_embedding,
            created_at=created_at,
        )
        with self._lock:
            self._ensure_open_locked()
            try:
                with self._connection:
                    self._connection.execute(
                        "INSERT INTO scale_agent_memory_entries ("
                        "memory_id, namespace, user_id, conversation_id, "
                        "content, embedding_json, created_at"
                        ") VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            entry.memory_id,
                            entry.namespace,
                            entry.user,
                            entry.conversation_id,
                            entry.content,
                            _canonical_json(list(entry.embedding), "memory embedding"),
                            entry.created_at,
                        ),
                    )
            except sqlite3.IntegrityError as exc:
                raise InvalidVectorDomainError(
                    f"Duplicate memory_id: {entry.memory_id}"
                ) from exc
            except sqlite3.Error as exc:
                raise VectorDomainError("Failed to save agent memory") from exc
        return entry

    def recall(
        self,
        *,
        user: str,
        conversation_id: str,
        query_embedding: Sequence[float],
        limit: int = AGENT_MEMORY_DEFAULT_RECALL_LIMIT,
        min_similarity: float = AGENT_MEMORY_DEFAULT_MIN_SIMILARITY,
    ) -> tuple[AgentMemoryMatch, ...]:
        resolved_user = _validate_scope_value("user", user)
        resolved_conversation = _validate_scope_value(
            "conversation_id", conversation_id
        )
        query = _validate_embedding(
            query_embedding, self._model, "memory query embedding"
        )
        resolved_limit = _validate_positive_int("limit", limit)
        if resolved_limit > AGENT_MEMORY_MAX_RECALL_LIMIT:
            raise InvalidVectorDomainError(
                f"limit must be at most {AGENT_MEMORY_MAX_RECALL_LIMIT}"
            )
        resolved_min_similarity = _validate_similarity_threshold(
            "min_similarity", min_similarity
        )
        with self._lock:
            self._ensure_open_locked()
            try:
                rows = cast(
                    list[sqlite3.Row],
                    self._connection.execute(
                        "SELECT * FROM scale_agent_memory_entries WHERE "
                        "namespace = ? AND user_id = ? AND conversation_id = ?",
                        (
                            self._namespace,
                            resolved_user,
                            resolved_conversation,
                        ),
                    ).fetchall(),
                )
            except sqlite3.Error as exc:
                raise VectorDomainError("Failed to recall agent memory") from exc
        matches: list[AgentMemoryMatch] = []
        for row in rows:
            entry = self._row_to_entry(row)
            try:
                score = 1.0 - cosine_distance(query, entry.embedding)
            except VectorDimensionError as exc:
                raise VectorDomainDimensionError(str(exc)) from exc
            score = max(-1.0, min(1.0, score))
            if score >= resolved_min_similarity:
                matches.append(AgentMemoryMatch(entry=entry, score=score))
        matches.sort(
            key=lambda match: (
                -match.score,
                -match.entry.created_at,
                match.entry.memory_id,
            )
        )
        return tuple(matches[:resolved_limit])

    def delete(
        self,
        *,
        user: str,
        conversation_id: str,
        memory_id: str,
    ) -> bool:
        resolved_user = _validate_scope_value("user", user)
        resolved_conversation = _validate_scope_value(
            "conversation_id", conversation_id
        )
        resolved_memory_id = _validate_nonempty_string(
            "memory_id", memory_id, max_length=128
        )
        with self._lock:
            self._ensure_open_locked()
            try:
                with self._connection:
                    cursor = self._connection.execute(
                        "DELETE FROM scale_agent_memory_entries WHERE "
                        "memory_id = ? AND namespace = ? AND user_id = ? AND "
                        "conversation_id = ?",
                        (
                            resolved_memory_id,
                            self._namespace,
                            resolved_user,
                            resolved_conversation,
                        ),
                    )
            except sqlite3.Error as exc:
                raise VectorDomainError("Failed to delete agent memory") from exc
            return cursor.rowcount > 0

    def clear(self, *, user: str, conversation_id: str) -> int:
        resolved_user = _validate_scope_value("user", user)
        resolved_conversation = _validate_scope_value(
            "conversation_id", conversation_id
        )
        with self._lock:
            self._ensure_open_locked()
            try:
                with self._connection:
                    cursor = self._connection.execute(
                        "DELETE FROM scale_agent_memory_entries WHERE "
                        "namespace = ? AND user_id = ? AND conversation_id = ?",
                        (
                            self._namespace,
                            resolved_user,
                            resolved_conversation,
                        ),
                    )
            except sqlite3.Error as exc:
                raise VectorDomainError("Failed to clear agent memory scope") from exc
            return cursor.rowcount

    def clear_namespace(self) -> int:
        with self._lock:
            self._ensure_open_locked()
            try:
                with self._connection:
                    cursor = self._connection.execute(
                        "DELETE FROM scale_agent_memory_entries WHERE namespace = ?",
                        (self._namespace,),
                    )
            except sqlite3.Error as exc:
                raise VectorDomainError(
                    "Failed to clear agent memory namespace"
                ) from exc
            return cursor.rowcount

    def _list_filtered_locked(
        self,
        *,
        user: str | None,
        conversation_id: str | None,
    ) -> list[AgentMemoryEntry]:
        clauses = ["namespace = ?"]
        parameters: list[Any] = [self._namespace]
        if user is not None:
            resolved_user = _validate_scope_value("user", user)
            clauses.append("user_id = ?")
            parameters.append(resolved_user)
        if conversation_id is not None:
            if user is None:
                raise InvalidVectorDomainError("conversation_id filter requires user")
            resolved_conversation = _validate_scope_value(
                "conversation_id", conversation_id
            )
            clauses.append("conversation_id = ?")
            parameters.append(resolved_conversation)
        query = (
            "SELECT * FROM scale_agent_memory_entries WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at ASC, memory_id ASC"
        )
        try:
            rows = cast(
                list[sqlite3.Row],
                self._connection.execute(query, parameters).fetchall(),
            )
        except sqlite3.Error as exc:
            raise VectorDomainError("Failed to list agent memory") from exc
        return [self._row_to_entry(row) for row in rows]

    def list_entries(
        self,
        *,
        user: str | None = None,
        conversation_id: str | None = None,
    ) -> tuple[AgentMemoryEntry, ...]:
        with self._lock:
            self._ensure_open_locked()
            return tuple(
                self._list_filtered_locked(user=user, conversation_id=conversation_id)
            )

    def count(
        self,
        *,
        user: str | None = None,
        conversation_id: str | None = None,
    ) -> int:
        with self._lock:
            self._ensure_open_locked()
            return len(
                self._list_filtered_locked(user=user, conversation_id=conversation_id)
            )

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._connection.close()
            except sqlite3.Error:
                pass

    def __enter__(self) -> NamespacedAgentMemoryStore:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()


__all__ = [
    "AGENT_MEMORY_DEFAULT_MIN_SIMILARITY",
    "AGENT_MEMORY_DEFAULT_RECALL_LIMIT",
    "AGENT_MEMORY_MAX_CONTENT_LENGTH",
    "AGENT_MEMORY_MAX_RECALL_LIMIT",
    "AGENT_MEMORY_NAMESPACE",
    "EVENT_VECTOR_NAMESPACE",
    "FACE_IDENTITY_MANIFEST_NAME",
    "FACE_IDENTITY_NAMESPACE",
    "RESERVED_VECTOR_NAMESPACES",
    "TRIGGER_CONFIG_STATE_NAMESPACE",
    "TRIGGER_VECTOR_NAMESPACE",
    "AgentMemoryEntry",
    "AgentMemoryMatch",
    "EdgeTriggerConfigCache",
    "EdgeTriggerEvaluator",
    "FaceIdentityDirectory",
    "FaceIdentityMatch",
    "FaceIdentityRecord",
    "InvalidVectorDomainError",
    "NamespacedAgentMemoryStore",
    "StaleTriggerVectorConfigError",
    "TriggerConfigApplyResult",
    "TriggerVector",
    "TriggerVectorConfig",
    "TriggerVectorConfigConflictError",
    "TriggerVectorConfigPublisher",
    "TriggerVectorMatch",
    "VectorDomainClosedError",
    "VectorDomainDimensionError",
    "VectorDomainError",
    "build_trigger_vectors",
    "validate_agent_memory_namespace",
]
