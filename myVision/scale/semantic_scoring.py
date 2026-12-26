"""Versioned semantic normalization statistics and multimodal score fusion.

Normalization statistics and fusion weights are stored per model version in a
shared backing store so control-plane replicas read identical values instead
of relying on a node-local `.search_stats.json` file. Missing modalities are
reported explicitly and the available modality is used unchanged rather than
being combined with a zero or default score.
"""

from __future__ import annotations

import math
import sqlite3
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from myVision.scale.config_policy import (
    DEFAULT_DESCRIPTION_WEIGHT,
    DEFAULT_FUSION_VERSION,
    DEFAULT_VISUAL_WEIGHT,
    semantic_search_fusion_settings,
)
from myVision.scale.vector import ModelVersion

VISUAL_MODALITY = "thumbnail"
DESCRIPTION_MODALITY = "description"
FUSION_MODALITIES = (VISUAL_MODALITY, DESCRIPTION_MODALITY)
_WEIGHT_TOLERANCE = 1e-6


class SemanticScoringError(ValueError):
    """Base error for semantic normalization and fusion failures."""


class InvalidSemanticScoringError(SemanticScoringError):
    """Raised when a statistics snapshot, weight, or store value is invalid."""


def _finite_number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidSemanticScoringError(f"{name} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise InvalidSemanticScoringError(f"{name} must be a finite number")
    return number


def _non_negative_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InvalidSemanticScoringError(f"{name} must be a non-negative integer")
    return value


def _non_empty_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidSemanticScoringError(f"{name} must be a non-empty string")
    return value


def _canonical_modality(modality: object) -> str:
    value = _non_empty_text(modality, "modality")
    if value == "visual":
        return VISUAL_MODALITY
    return value


def _canonical_requested(
    requested_modalities: Iterable[str] | None,
) -> tuple[str, ...]:
    if requested_modalities is None:
        return FUSION_MODALITIES
    aliases: set[str] = set()
    for modality in requested_modalities:
        aliases.add(_canonical_modality(modality))
    ordered = [modality for modality in FUSION_MODALITIES if modality in aliases]
    ordered.extend(sorted(aliases.difference(FUSION_MODALITIES)))
    return tuple(ordered)


def _model_key(model: ModelVersion) -> tuple[str, str, int, str]:
    if not isinstance(model, ModelVersion):
        raise InvalidSemanticScoringError("model must be a ModelVersion")
    model_id = _non_empty_text(model.model_id, "model_id")
    model_version = _non_empty_text(model.model_version, "model_version")
    dimensions = _non_negative_int(model.dimensions, "dimensions")
    if dimensions < 1:
        raise InvalidSemanticScoringError("dimensions must be positive")
    preprocessing_version = _non_empty_text(
        model.preprocessing_version, "preprocessing_version"
    )
    return (model_id, model_version, dimensions, preprocessing_version)


@dataclass(frozen=True)
class NormalizationStats:
    """Immutable versioned Welford statistics for one model modality."""

    model: ModelVersion
    modality: str
    version: int = 0
    n: int = 0
    mean: float = 0.0
    m2: float = 0.0
    scale_factor: float = 1.0
    bias: float = 0.0

    def __post_init__(self) -> None:
        _model_key(self.model)
        modality = _canonical_modality(self.modality)
        version = _non_negative_int(self.version, "version")
        count = _non_negative_int(self.n, "n")
        mean = _finite_number(self.mean, "mean")
        m2 = _finite_number(self.m2, "m2")
        if m2 < 0:
            raise InvalidSemanticScoringError("m2 must be non-negative")
        scale_factor = _finite_number(self.scale_factor, "scale_factor")
        if scale_factor <= 0:
            raise InvalidSemanticScoringError("scale_factor must be positive")
        bias = _finite_number(self.bias, "bias")
        object.__setattr__(self, "modality", modality)
        object.__setattr__(self, "version", version)
        object.__setattr__(self, "n", count)
        object.__setattr__(self, "mean", mean)
        object.__setattr__(self, "m2", m2)
        object.__setattr__(self, "scale_factor", scale_factor)
        object.__setattr__(self, "bias", bias)

    @classmethod
    def initial(
        cls,
        model: ModelVersion,
        modality: str,
        *,
        scale_factor: float = 1.0,
        bias: float = 0.0,
    ) -> NormalizationStats:
        return cls(
            model=model,
            modality=modality,
            scale_factor=scale_factor,
            bias=bias,
        )

    @property
    def variance(self) -> float:
        return self.m2 / (self.n - 1) if self.n > 1 else 0.0

    @property
    def stddev(self) -> float:
        variance = self.variance
        return math.sqrt(variance) if variance > 0 else 0.0

    def normalize(self, distances: Iterable[float]) -> list[float]:
        values = [_finite_number(distance, "distance") for distance in distances]
        stddev = self.stddev
        if stddev == 0:
            return values
        return [
            (distance - self.mean) / stddev * self.scale_factor + self.bias
            for distance in values
        ]

    def score_from_distance(self, distance: float) -> float:
        raw_distance = _finite_number(distance, "distance")
        stddev = self.stddev
        if stddev == 0:
            return 0.5
        z = (raw_distance - self.mean) / stddev
        if z >= 0:
            exp = math.exp(-z)
            return exp / (1.0 + exp)
        exp = math.exp(z)
        return 1.0 / (1.0 + exp)

    def update(self, distances: Iterable[float]) -> NormalizationStats:
        count = self.n
        mean = self.mean
        m2 = self.m2
        values = [_finite_number(distance, "distance") for distance in distances]
        if not values:
            return self
        for value in values:
            count += 1
            delta = value - mean
            mean += delta / count
            delta2 = value - mean
            m2 += delta * delta2
        return NormalizationStats(
            model=self.model,
            modality=self.modality,
            version=self.version + 1,
            n=count,
            mean=mean,
            m2=m2,
            scale_factor=self.scale_factor,
            bias=self.bias,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_id": self.model.model_id,
            "model_version": self.model.model_version,
            "dimensions": self.model.dimensions,
            "preprocessing_version": self.model.preprocessing_version,
            "modality": self.modality,
            "version": self.version,
            "n": self.n,
            "mean": self.mean,
            "m2": self.m2,
            "scale_factor": self.scale_factor,
            "bias": self.bias,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> NormalizationStats:
        if not isinstance(payload, Mapping):
            raise InvalidSemanticScoringError("stats payload must be a mapping")
        try:
            model = ModelVersion(
                model_id=payload["model_id"],
                model_version=payload["model_version"],
                dimensions=payload["dimensions"],
                preprocessing_version=payload["preprocessing_version"],
            )
            return cls(
                model=model,
                modality=payload["modality"],
                version=payload["version"],
                n=payload["n"],
                mean=payload["mean"],
                m2=payload["m2"],
                scale_factor=payload.get("scale_factor", 1.0),
                bias=payload.get("bias", 0.0),
            )
        except KeyError as err:
            raise InvalidSemanticScoringError(
                f"missing stats field: {err.args[0]}"
            ) from err


@dataclass(frozen=True)
class FusionWeights:
    """Versioned visual and description fusion weights."""

    version: str = DEFAULT_FUSION_VERSION
    visual_weight: float = DEFAULT_VISUAL_WEIGHT
    description_weight: float = DEFAULT_DESCRIPTION_WEIGHT

    def __post_init__(self) -> None:
        version = _non_empty_text(self.version, "fusion_version")
        visual_weight = _finite_number(self.visual_weight, "visual_weight")
        description_weight = _finite_number(
            self.description_weight, "description_weight"
        )
        if visual_weight < 0 or description_weight < 0:
            raise InvalidSemanticScoringError("fusion weights must be non-negative")
        if abs(visual_weight + description_weight - 1.0) > _WEIGHT_TOLERANCE:
            raise InvalidSemanticScoringError("fusion weights must sum to 1")
        object.__setattr__(self, "version", version)
        object.__setattr__(self, "visual_weight", visual_weight)
        object.__setattr__(self, "description_weight", description_weight)

    def weight_for(self, modality: str) -> float:
        canonical = _canonical_modality(modality)
        if canonical == VISUAL_MODALITY:
            return self.visual_weight
        if canonical == DESCRIPTION_MODALITY:
            return self.description_weight
        raise InvalidSemanticScoringError(f"unsupported modality: {modality}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "visual_weight": self.visual_weight,
            "description_weight": self.description_weight,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> FusionWeights:
        if not isinstance(payload, Mapping):
            raise InvalidSemanticScoringError("fusion payload must be a mapping")
        try:
            return cls(
                version=payload["version"],
                visual_weight=payload["visual_weight"],
                description_weight=payload["description_weight"],
            )
        except KeyError as err:
            raise InvalidSemanticScoringError(
                f"missing fusion field: {err.args[0]}"
            ) from err


def fusion_weights_from_config(
    config: Any,
) -> FusionWeights:
    """Resolve fusion weights from runtime config with safe defaults."""
    version, visual_weight, description_weight = semantic_search_fusion_settings(config)
    return FusionWeights(
        version=version,
        visual_weight=visual_weight,
        description_weight=description_weight,
    )


def semantic_search_model_version(config: Any) -> ModelVersion:
    """Return the stable vector model identity for legacy semantic search."""
    settings = getattr(config, "semantic_search", None)
    raw_model = getattr(settings, "model", None)
    model_value = getattr(raw_model, "value", raw_model)
    if not isinstance(model_value, str) or not model_value.strip():
        model_value = "jinav1"
    return ModelVersion(
        model_id=model_value,
        model_version="1",
        dimensions=768,
        preprocessing_version="semantic-search-v1",
    )


@dataclass(frozen=True)
class FusionResult:
    """Final fused score with explicit source and missing-modality metadata."""

    final_score: float
    fused_distance: float
    sources: tuple[str, ...]
    missing_modalities: tuple[str, ...]
    fusion_version: str
    visual_score: float | None
    description_score: float | None
    visual_distance: float | None
    description_distance: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "final_score": self.final_score,
            "fused_distance": self.fused_distance,
            "sources": list(self.sources),
            "missing_modalities": list(self.missing_modalities),
            "fusion_version": self.fusion_version,
            "visual_score": self.visual_score,
            "description_score": self.description_score,
            "visual_distance": self.visual_distance,
            "description_distance": self.description_distance,
        }


def fuse_modality_results(
    *,
    visual_distance: float | None,
    description_distance: float | None,
    visual_score: float | None,
    description_score: float | None,
    weights: FusionWeights,
    requested_modalities: Iterable[str] | None = None,
) -> FusionResult | None:
    """Fuse available modality scores without penalizing missing modalities.

    Distances are normalized lower-is-better values and scores are [0, 1]
    similarity values. When only one requested modality is available its score
    and distance are returned unchanged and the other requested modality is
    listed in `missing_modalities`. When no requested modality is available,
    None is returned.
    """
    if not isinstance(weights, FusionWeights):
        raise InvalidSemanticScoringError("weights must be FusionWeights")
    requested = _canonical_requested(requested_modalities)
    distances: dict[str, float | None] = {
        VISUAL_MODALITY: visual_distance,
        DESCRIPTION_MODALITY: description_distance,
    }
    scores: dict[str, float | None] = {
        VISUAL_MODALITY: visual_score,
        DESCRIPTION_MODALITY: description_score,
    }
    for modality in FUSION_MODALITIES:
        raw_distance = distances[modality]
        raw_score = scores[modality]
        if raw_distance is not None:
            _finite_number(raw_distance, f"{modality}_distance")
        if raw_score is not None:
            score = _finite_number(raw_score, f"{modality}_score")
            if score < 0 or score > 1:
                raise InvalidSemanticScoringError(
                    f"{modality}_score must be between 0 and 1"
                )
        if (raw_distance is None) != (raw_score is None):
            raise InvalidSemanticScoringError(
                f"{modality} distance and score must both be set or missing"
            )

    available = [
        modality for modality in requested if distances.get(modality) is not None
    ]
    missing = tuple(
        modality for modality in requested if distances.get(modality) is None
    )
    if not available:
        return None
    available_scores: dict[str, float] = {}
    available_distances: dict[str, float] = {}
    for modality in available:
        score_value = scores[modality]
        distance_value = distances[modality]
        if score_value is None or distance_value is None:
            raise InvalidSemanticScoringError(
                f"{modality} distance and score must both be set"
            )
        available_scores[modality] = float(score_value)
        available_distances[modality] = float(distance_value)
    if len(available) == 1:
        modality = available[0]
        final_score = available_scores[modality]
        fused_distance = available_distances[modality]
    else:
        weight_sum = sum(weights.weight_for(modality) for modality in available)
        if weight_sum <= 0:
            raise InvalidSemanticScoringError(
                "available modality weights must sum to a positive value"
            )
        final_score = (
            sum(
                available_scores[modality] * weights.weight_for(modality)
                for modality in available
            )
            / weight_sum
        )
        fused_distance = (
            sum(
                available_distances[modality] * weights.weight_for(modality)
                for modality in available
            )
            / weight_sum
        )
    return FusionResult(
        final_score=final_score,
        fused_distance=fused_distance,
        sources=tuple(available),
        missing_modalities=missing,
        fusion_version=weights.version,
        visual_score=(float(visual_score) if visual_score is not None else None),
        description_score=(
            float(description_score) if description_score is not None else None
        ),
        visual_distance=(
            float(visual_distance) if visual_distance is not None else None
        ),
        description_distance=(
            float(description_distance) if description_distance is not None else None
        ),
    )


@runtime_checkable
class SemanticScoringStore(Protocol):
    """Shared persistence contract for normalization stats and weights."""

    def load_normalization(
        self, model: ModelVersion, modality: str
    ) -> NormalizationStats | None: ...

    def save_normalization(self, stats: NormalizationStats) -> NormalizationStats: ...

    def update_normalization(
        self,
        model: ModelVersion,
        modality: str,
        distances: Iterable[float],
        *,
        scale_factor: float = 1.0,
        bias: float = 0.0,
    ) -> NormalizationStats: ...

    def load_fusion(self, model: ModelVersion) -> FusionWeights | None: ...

    def save_fusion(
        self, model: ModelVersion, weights: FusionWeights
    ) -> FusionWeights: ...


def _stats_key(model: ModelVersion, modality: str) -> tuple[str, str, int, str, str]:
    key = _model_key(model)
    return (*key, _canonical_modality(modality))


class InMemorySemanticScoringStore:
    """Process-local store useful for tests and single-process fallbacks."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stats: dict[tuple[str, str, int, str, str], NormalizationStats] = {}
        self._fusion: dict[tuple[str, str, int, str], FusionWeights] = {}

    def load_normalization(
        self, model: ModelVersion, modality: str
    ) -> NormalizationStats | None:
        with self._lock:
            stats = self._stats.get(_stats_key(model, modality))
        return stats

    def save_normalization(self, stats: NormalizationStats) -> NormalizationStats:
        if not isinstance(stats, NormalizationStats):
            raise InvalidSemanticScoringError("stats must be NormalizationStats")
        key = _stats_key(stats.model, stats.modality)
        with self._lock:
            existing = self._stats.get(key)
            if existing is not None and existing.version > stats.version:
                raise InvalidSemanticScoringError(
                    "cannot overwrite newer normalization stats"
                )
            self._stats[key] = stats
        return stats

    def update_normalization(
        self,
        model: ModelVersion,
        modality: str,
        distances: Iterable[float],
        *,
        scale_factor: float = 1.0,
        bias: float = 0.0,
    ) -> NormalizationStats:
        values = [_finite_number(distance, "distance") for distance in distances]
        canonical = _canonical_modality(modality)
        key = _stats_key(model, canonical)
        with self._lock:
            current = self._stats.get(key)
            if current is None:
                current = NormalizationStats.initial(
                    model,
                    canonical,
                    scale_factor=scale_factor,
                    bias=bias,
                )
            updated = current.update(values)
            self._stats[key] = updated
        return updated

    def load_fusion(self, model: ModelVersion) -> FusionWeights | None:
        with self._lock:
            return self._fusion.get(_model_key(model))

    def save_fusion(self, model: ModelVersion, weights: FusionWeights) -> FusionWeights:
        if not isinstance(weights, FusionWeights):
            raise InvalidSemanticScoringError("weights must be FusionWeights")
        with self._lock:
            self._fusion[_model_key(model)] = weights
        return weights


class SqliteSemanticScoringStore:
    """SQLite-backed shared store readable by multiple control-plane replicas."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if not self.path:
            raise InvalidSemanticScoringError("store path must be non-empty")
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            self.path,
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        try:
            self._connection.execute("PRAGMA busy_timeout = 30000")
            if self.path != ":memory:":
                self._connection.execute("PRAGMA journal_mode = WAL")
            self._connection.execute("PRAGMA synchronous = NORMAL")
            self._initialize()
        except Exception:
            self._connection.close()
            raise

    def _initialize(self) -> None:
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                self._connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS semantic_normalization_stats (
                        model_id TEXT NOT NULL,
                        model_version TEXT NOT NULL,
                        dimensions INTEGER NOT NULL,
                        preprocessing_version TEXT NOT NULL,
                        modality TEXT NOT NULL,
                        version INTEGER NOT NULL,
                        n INTEGER NOT NULL,
                        mean REAL NOT NULL,
                        m2 REAL NOT NULL,
                        scale_factor REAL NOT NULL,
                        bias REAL NOT NULL,
                        PRIMARY KEY (
                            model_id,
                            model_version,
                            dimensions,
                            preprocessing_version,
                            modality
                        )
                    )
                    """
                )
                self._connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS semantic_fusion_weights (
                        model_id TEXT NOT NULL,
                        model_version TEXT NOT NULL,
                        dimensions INTEGER NOT NULL,
                        preprocessing_version TEXT NOT NULL,
                        version TEXT NOT NULL,
                        visual_weight REAL NOT NULL,
                        description_weight REAL NOT NULL,
                        PRIMARY KEY (
                            model_id,
                            model_version,
                            dimensions,
                            preprocessing_version
                        )
                    )
                    """
                )
                self._connection.execute("COMMIT")
            except Exception:
                self._connection.execute("ROLLBACK")
                raise

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def __enter__(self) -> SqliteSemanticScoringStore:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def load_normalization(
        self, model: ModelVersion, modality: str
    ) -> NormalizationStats | None:
        key = _stats_key(model, modality)
        with self._lock:
            row = self._connection.execute(
                """
                SELECT version, n, mean, m2, scale_factor, bias
                FROM semantic_normalization_stats
                WHERE model_id = ? AND model_version = ? AND dimensions = ?
                  AND preprocessing_version = ? AND modality = ?
                """,
                key,
            ).fetchone()
        if row is None:
            return None
        return NormalizationStats(
            model=model,
            modality=key[-1],
            version=row[0],
            n=row[1],
            mean=row[2],
            m2=row[3],
            scale_factor=row[4],
            bias=row[5],
        )

    def save_normalization(self, stats: NormalizationStats) -> NormalizationStats:
        if not isinstance(stats, NormalizationStats):
            raise InvalidSemanticScoringError("stats must be NormalizationStats")
        key = _stats_key(stats.model, stats.modality)
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                existing = self._connection.execute(
                    """
                    SELECT version FROM semantic_normalization_stats
                    WHERE model_id = ? AND model_version = ? AND dimensions = ?
                      AND preprocessing_version = ? AND modality = ?
                    """,
                    key,
                ).fetchone()
                if existing is not None and existing[0] > stats.version:
                    raise InvalidSemanticScoringError(
                        "cannot overwrite newer normalization stats"
                    )
                self._connection.execute(
                    """
                    INSERT INTO semantic_normalization_stats (
                        model_id, model_version, dimensions,
                        preprocessing_version, modality, version, n, mean,
                        m2, scale_factor, bias
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (
                        model_id, model_version, dimensions,
                        preprocessing_version, modality
                    ) DO UPDATE SET
                        version = excluded.version,
                        n = excluded.n,
                        mean = excluded.mean,
                        m2 = excluded.m2,
                        scale_factor = excluded.scale_factor,
                        bias = excluded.bias
                    """,
                    (
                        *key,
                        stats.version,
                        stats.n,
                        stats.mean,
                        stats.m2,
                        stats.scale_factor,
                        stats.bias,
                    ),
                )
                self._connection.execute("COMMIT")
            except Exception:
                self._connection.execute("ROLLBACK")
                raise
        return stats

    def update_normalization(
        self,
        model: ModelVersion,
        modality: str,
        distances: Iterable[float],
        *,
        scale_factor: float = 1.0,
        bias: float = 0.0,
    ) -> NormalizationStats:
        values = [_finite_number(distance, "distance") for distance in distances]
        canonical = _canonical_modality(modality)
        key = _stats_key(model, canonical)
        scale = _finite_number(scale_factor, "scale_factor")
        shift = _finite_number(bias, "bias")
        if scale <= 0:
            raise InvalidSemanticScoringError("scale_factor must be positive")
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._connection.execute(
                    """
                    SELECT version, n, mean, m2, scale_factor, bias
                    FROM semantic_normalization_stats
                    WHERE model_id = ? AND model_version = ? AND dimensions = ?
                      AND preprocessing_version = ? AND modality = ?
                    """,
                    key,
                ).fetchone()
                if row is None:
                    current = NormalizationStats.initial(
                        model,
                        canonical,
                        scale_factor=scale,
                        bias=shift,
                    )
                else:
                    current = NormalizationStats(
                        model=model,
                        modality=canonical,
                        version=row[0],
                        n=row[1],
                        mean=row[2],
                        m2=row[3],
                        scale_factor=row[4],
                        bias=row[5],
                    )
                updated = current.update(values)
                if updated is not current:
                    self._connection.execute(
                        """
                        INSERT INTO semantic_normalization_stats (
                            model_id, model_version, dimensions,
                            preprocessing_version, modality, version, n,
                            mean, m2, scale_factor, bias
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT (
                            model_id, model_version, dimensions,
                            preprocessing_version, modality
                        ) DO UPDATE SET
                            version = excluded.version,
                            n = excluded.n,
                            mean = excluded.mean,
                            m2 = excluded.m2,
                            scale_factor = excluded.scale_factor,
                            bias = excluded.bias
                        """,
                        (
                            *key,
                            updated.version,
                            updated.n,
                            updated.mean,
                            updated.m2,
                            updated.scale_factor,
                            updated.bias,
                        ),
                    )
                self._connection.execute("COMMIT")
            except Exception:
                self._connection.execute("ROLLBACK")
                raise
        return updated

    def load_fusion(self, model: ModelVersion) -> FusionWeights | None:
        key = _model_key(model)
        with self._lock:
            row = self._connection.execute(
                """
                SELECT version, visual_weight, description_weight
                FROM semantic_fusion_weights
                WHERE model_id = ? AND model_version = ? AND dimensions = ?
                  AND preprocessing_version = ?
                """,
                key,
            ).fetchone()
        if row is None:
            return None
        return FusionWeights(
            version=row[0],
            visual_weight=row[1],
            description_weight=row[2],
        )

    def save_fusion(self, model: ModelVersion, weights: FusionWeights) -> FusionWeights:
        if not isinstance(weights, FusionWeights):
            raise InvalidSemanticScoringError("weights must be FusionWeights")
        key = _model_key(model)
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                self._connection.execute(
                    """
                    INSERT INTO semantic_fusion_weights (
                        model_id, model_version, dimensions,
                        preprocessing_version, version, visual_weight,
                        description_weight
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (
                        model_id, model_version, dimensions,
                        preprocessing_version
                    ) DO UPDATE SET
                        version = excluded.version,
                        visual_weight = excluded.visual_weight,
                        description_weight = excluded.description_weight
                    """,
                    (
                        *key,
                        weights.version,
                        weights.visual_weight,
                        weights.description_weight,
                    ),
                )
                self._connection.execute("COMMIT")
            except Exception:
                self._connection.execute("ROLLBACK")
                raise
        return weights


class SemanticSearchScoring:
    """Coordinates shared versioned stats and configured fusion weights."""

    def __init__(
        self,
        model: ModelVersion,
        store: SemanticScoringStore,
        fusion_weights: FusionWeights | None = None,
    ) -> None:
        _model_key(model)
        if not isinstance(store, SemanticScoringStore):
            raise InvalidSemanticScoringError(
                "store must implement SemanticScoringStore"
            )
        self.model = model
        self.store = store
        self._default_fusion = (
            fusion_weights if fusion_weights is not None else FusionWeights()
        )
        if not isinstance(self._default_fusion, FusionWeights):
            raise InvalidSemanticScoringError("fusion_weights must be FusionWeights")
        # Seed the shared store with the initial values only when no replica has
        # configured fusion weights for this model version yet. Existing shared
        # configuration must remain readable consistently across replicas.
        if self.store.load_fusion(self.model) is None:
            self.store.save_fusion(self.model, self._default_fusion)

    def load_stats(self, modality: str) -> NormalizationStats:
        canonical = _canonical_modality(modality)
        stats = self.store.load_normalization(self.model, canonical)
        if stats is not None:
            return stats
        return NormalizationStats.initial(self.model, canonical)

    def normalize_with_stats(
        self,
        modality: str,
        distances: Iterable[float],
        *,
        save_stats: bool = False,
        scale_factor: float = 1.0,
        bias: float = 0.0,
    ) -> tuple[NormalizationStats, list[float]]:
        canonical = _canonical_modality(modality)
        values = [_finite_number(distance, "distance") for distance in distances]
        stats = self.load_stats(canonical)
        if save_stats:
            stats = self.store.update_normalization(
                self.model,
                canonical,
                values,
                scale_factor=scale_factor,
                bias=bias,
            )
        return stats, stats.normalize(values)

    def normalize(
        self,
        modality: str,
        distances: Iterable[float],
        save_stats: bool = False,
    ) -> list[float]:
        _, normalized = self.normalize_with_stats(
            modality, distances, save_stats=save_stats
        )
        return normalized

    def sync_fusion_weights(self, weights: FusionWeights) -> FusionWeights:
        if not isinstance(weights, FusionWeights):
            raise InvalidSemanticScoringError("weights must be FusionWeights")
        existing = self.store.load_fusion(self.model)
        if existing == weights:
            return existing
        return self.store.save_fusion(self.model, weights)

    def fusion_weights(self, configure: FusionWeights | None = None) -> FusionWeights:
        if configure is not None:
            return self.sync_fusion_weights(configure)
        stored = self.store.load_fusion(self.model)
        if stored is not None:
            return stored
        return self.sync_fusion_weights(self._default_fusion)

    def fuse_raw_distances(
        self,
        *,
        visual_distance: float | None,
        description_distance: float | None,
        visual_stats: NormalizationStats | None = None,
        description_stats: NormalizationStats | None = None,
        weights: FusionWeights | None = None,
        requested_modalities: Iterable[str] | None = None,
    ) -> FusionResult | None:
        canonical_weights = weights if weights is not None else self.fusion_weights()
        if not isinstance(canonical_weights, FusionWeights):
            raise InvalidSemanticScoringError("weights must be FusionWeights")
        visual: NormalizationStats | None = None
        description: NormalizationStats | None = None
        normalized_visual: float | None = None
        normalized_description: float | None = None
        visual_score: float | None = None
        description_score: float | None = None
        if visual_distance is not None:
            raw = _finite_number(visual_distance, "visual_distance")
            visual = (
                visual_stats
                if visual_stats is not None
                else self.load_stats(VISUAL_MODALITY)
            )
            if visual.model != self.model or visual.modality != VISUAL_MODALITY:
                raise InvalidSemanticScoringError(
                    "visual stats do not match service model"
                )
            normalized_visual = visual.normalize([raw])[0]
            visual_score = visual.score_from_distance(raw)
        if description_distance is not None:
            raw = _finite_number(description_distance, "description_distance")
            description = (
                description_stats
                if description_stats is not None
                else self.load_stats(DESCRIPTION_MODALITY)
            )
            if (
                description.model != self.model
                or description.modality != DESCRIPTION_MODALITY
            ):
                raise InvalidSemanticScoringError(
                    "description stats do not match service model"
                )
            normalized_description = description.normalize([raw])[0]
            description_score = description.score_from_distance(raw)
        return fuse_modality_results(
            visual_distance=normalized_visual,
            description_distance=normalized_description,
            visual_score=visual_score,
            description_score=description_score,
            weights=canonical_weights,
            requested_modalities=requested_modalities,
        )


class SharedNormalizationStats:
    """Adapter exposing ZScoreNormalization's interface via shared storage."""

    def __init__(self, scoring: SemanticSearchScoring, modality: str) -> None:
        self._scoring = scoring
        self._modality = _canonical_modality(modality)

    def _snapshot(self) -> NormalizationStats:
        return self._scoring.load_stats(self._modality)

    @property
    def n(self) -> int:
        return self._snapshot().n

    @property
    def mean(self) -> float:
        return self._snapshot().mean

    @property
    def m2(self) -> float:
        return self._snapshot().m2

    @property
    def scale_factor(self) -> float:
        return self._snapshot().scale_factor

    @property
    def bias(self) -> float:
        return self._snapshot().bias

    @property
    def variance(self) -> float:
        return self._snapshot().variance

    @property
    def stddev(self) -> float:
        return self._snapshot().stddev

    def normalize(self, distances: list[float], save_stats: bool) -> list[float]:
        return self._scoring.normalize(self._modality, distances, save_stats=save_stats)

    def _update(self, distances: list[float]) -> None:
        self._scoring.normalize(self._modality, distances, save_stats=True)

    def to_dict(self) -> dict[str, Any]:
        return self._snapshot().to_dict()

    def from_dict(self, data: Mapping[str, Any]) -> SharedNormalizationStats:
        payload = dict(data)
        payload.setdefault("model_id", self._scoring.model.model_id)
        payload.setdefault("model_version", self._scoring.model.model_version)
        payload.setdefault("dimensions", self._scoring.model.dimensions)
        payload.setdefault(
            "preprocessing_version",
            self._scoring.model.preprocessing_version,
        )
        payload.setdefault("modality", self._modality)
        payload.setdefault("version", 1)
        stats = NormalizationStats.from_dict(payload)
        self._scoring.store.save_normalization(stats)
        return self


__all__ = [
    "DEFAULT_DESCRIPTION_WEIGHT",
    "DEFAULT_FUSION_VERSION",
    "DEFAULT_VISUAL_WEIGHT",
    "DESCRIPTION_MODALITY",
    "FUSION_MODALITIES",
    "FusionResult",
    "FusionWeights",
    "InMemorySemanticScoringStore",
    "InvalidSemanticScoringError",
    "NormalizationStats",
    "SemanticScoringError",
    "SemanticScoringStore",
    "SemanticSearchScoring",
    "SharedNormalizationStats",
    "SqliteSemanticScoringStore",
    "VISUAL_MODALITY",
    "fuse_modality_results",
    "fusion_weights_from_config",
    "semantic_search_model_version",
]
