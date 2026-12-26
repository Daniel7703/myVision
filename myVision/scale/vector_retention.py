"""Partition-aware retention cleanup for semantic search vectors."""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from myVision.scale.config_policy import DEFAULT_RETENTION_DAYS
from myVision.scale.policy import InheritancePolicyResolver, PolicyResolver
from myVision.scale.vector import (
    ModelVersion,
    VectorStoreError,
)
from myVision.scale.vector_backfill import DEFAULT_SITE_ID


class VectorRetentionError(RuntimeError):
    """Base error for vector retention cleanup operations."""


class InvalidVectorRetentionError(VectorRetentionError, ValueError):
    """Raised when retention cleanup input or configuration is invalid."""


def _validate_nonempty_string(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidVectorRetentionError(f"{name} must be a non-empty string")
    return value


def _validate_finite_number(name: str, value: Any) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
    ):
        raise InvalidVectorRetentionError(f"{name} must be a finite number")
    return float(value)


def time_partition_bounds(partition: str) -> tuple[float, float]:
    """Return the inclusive start and exclusive end epoch of a UTC day partition."""
    partition = _validate_nonempty_string("partition", partition)
    try:
        if len(partition) != 10:
            raise ValueError
        start = datetime.strptime(partition, "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError as exc:
        raise InvalidVectorRetentionError(
            f"Invalid UTC time partition: {partition!r}"
        ) from exc
    if start.strftime("%Y-%m-%d") != partition:
        raise InvalidVectorRetentionError(f"Invalid UTC time partition: {partition!r}")
    start_time = start.timestamp()
    return start_time, start_time + 86400.0


def partition_cutoff(now: float, retention_days: int) -> float:
    """Return the earliest event timestamp retained for a camera policy."""
    current_time = _validate_finite_number("now", now)
    if (
        isinstance(retention_days, bool)
        or not isinstance(retention_days, int)
        or retention_days < 1
    ):
        raise InvalidVectorRetentionError("retention_days must be a positive integer")
    return current_time - retention_days * 86400.0


@dataclass(frozen=True, slots=True)
class VectorRetentionTarget:
    """Camera retention policy applied to vector cleanup."""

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
            raise InvalidVectorRetentionError(
                "retention_days must be a positive integer"
            )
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
        raise InvalidVectorRetentionError("Retention days must be positive")
    return value


def resolve_retention_targets(
    config: Any,
    resolver: PolicyResolver | None = None,
) -> tuple[VectorRetentionTarget, ...]:
    """Resolve per-camera retention targets regardless of semantic search state."""
    cameras = getattr(config, "cameras", None)
    if not isinstance(cameras, Mapping):
        return ()
    policy_resolver = resolver or InheritancePolicyResolver()
    sites = getattr(config, "sites", None)
    global_days = _retention_policy_days(getattr(config, "retention_policy", None))
    targets: list[VectorRetentionTarget] = []
    for camera_id in sorted(
        key for key in cameras.keys() if isinstance(key, str) and key.strip()
    ):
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
            VectorRetentionTarget(
                camera_id=camera_id,
                site_id=site_id,
                retention_days=resolved.value,
            )
        )
    return tuple(targets)


class PartitionPrunableVectorStore(Protocol):
    """Vector store operations required for partition-aware cleanup."""

    def list_time_partitions(
        self, *, model: ModelVersion | None = None
    ) -> tuple[str, ...]: ...

    def delete_time_partitions(
        self,
        partitions: Iterable[str],
        *,
        model: ModelVersion | None = None,
    ) -> int: ...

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
    ) -> int: ...


@dataclass(frozen=True, slots=True)
class VectorCleanupResult:
    """Summary of a retained or explicit vector cleanup operation."""

    kind: Literal["expired", "explicit"]
    checked_at: float
    deleted_vectors: int
    partitions_checked: int = 0
    released_partitions: tuple[str, ...] = ()
    partial_partitions: tuple[str, ...] = ()
    remaining_partitions: int = 0
    targets: tuple[VectorRetentionTarget, ...] = ()
    model: ModelVersion | None = None

    @property
    def has_more(self) -> bool:
        """Whether additional partitions remain for a subsequent cleanup shard."""
        return self.remaining_partitions > 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "checked_at": self.checked_at,
            "deleted_vectors": self.deleted_vectors,
            "partitions_checked": self.partitions_checked,
            "released_partitions": list(self.released_partitions),
            "partial_partitions": list(self.partial_partitions),
            "remaining_partitions": self.remaining_partitions,
            "has_more": self.has_more,
            "targets": [
                {
                    "camera_id": target.camera_id,
                    "site_id": target.site_id,
                    "retention_days": target.retention_days,
                }
                for target in self.targets
            ],
            "model": {
                "model_id": self.model.model_id,
                "model_version": self.model.model_version,
                "dimensions": self.model.dimensions,
                "preprocessing_version": self.model.preprocessing_version,
            }
            if self.model is not None
            else None,
        }


class VectorRetentionManager:
    """Deletes expired vectors by partition and supports explicit admin cleanup."""

    def __init__(
        self,
        store: PartitionPrunableVectorStore,
        *,
        config: Any | None = None,
        targets: Iterable[VectorRetentionTarget] | None = None,
        resolver: PolicyResolver | None = None,
        model: ModelVersion | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        for method_name in (
            "list_time_partitions",
            "delete_time_partitions",
            "delete_vectors",
        ):
            if not callable(getattr(store, method_name, None)):
                raise InvalidVectorRetentionError(
                    f"Vector store does not support {method_name}"
                )
        if model is not None and not isinstance(model, ModelVersion):
            raise InvalidVectorRetentionError("model must be a ModelVersion")
        if config is not None and targets is not None:
            raise InvalidVectorRetentionError(
                "Provide either config or targets, not both"
            )
        if not callable(clock):
            raise InvalidVectorRetentionError("clock must be callable")
        self._store = store
        self._config = config
        self._targets = (
            self._normalize_targets(targets) if targets is not None else None
        )
        self._resolver = resolver
        self._model = model
        self._clock = clock

    @staticmethod
    def _normalize_targets(
        targets: Iterable[VectorRetentionTarget],
    ) -> tuple[VectorRetentionTarget, ...]:
        normalized = tuple(targets)
        seen: set[str] = set()
        for target in normalized:
            if not isinstance(target, VectorRetentionTarget):
                raise InvalidVectorRetentionError(
                    "targets must contain VectorRetentionTarget values"
                )
            if target.camera_id in seen:
                raise InvalidVectorRetentionError(
                    f"Duplicate retention target for camera '{target.camera_id}'"
                )
            seen.add(target.camera_id)
        return normalized

    def _resolve_targets(
        self,
        *,
        config: Any | None,
        targets: Iterable[VectorRetentionTarget] | None,
    ) -> tuple[VectorRetentionTarget, ...]:
        if config is not None and targets is not None:
            raise InvalidVectorRetentionError(
                "Provide either config or targets, not both"
            )
        if config is not None:
            return resolve_retention_targets(config, self._resolver)
        if targets is not None:
            return self._normalize_targets(targets)
        if self._targets is not None:
            return self._targets
        if self._config is not None:
            return resolve_retention_targets(self._config, self._resolver)
        return ()

    def cleanup_expired(
        self,
        *,
        now: float | None = None,
        config: Any | None = None,
        targets: Iterable[VectorRetentionTarget] | None = None,
        max_partitions: int | None = None,
    ) -> VectorCleanupResult:
        """Delete expired vectors in oldest-first partition shards."""
        current_time = (
            _validate_finite_number("clock", self._clock())
            if now is None
            else _validate_finite_number("now", now)
        )
        if max_partitions is not None and (
            isinstance(max_partitions, bool)
            or not isinstance(max_partitions, int)
            or max_partitions < 1
        ):
            raise InvalidVectorRetentionError(
                "max_partitions must be a positive integer"
            )
        resolved_targets = self._resolve_targets(config=config, targets=targets)
        if not resolved_targets:
            return VectorCleanupResult(
                kind="expired",
                checked_at=current_time,
                deleted_vectors=0,
                model=self._model,
            )
        cutoffs = {
            target.camera_id: partition_cutoff(current_time, target.retention_days)
            for target in resolved_targets
        }
        max_cutoff = max(cutoffs.values())
        min_cutoff = min(cutoffs.values())
        if max_cutoff <= 0:
            candidate_partitions: list[str] = []
        else:
            listed_partitions = self._store.list_time_partitions(model=self._model)
            candidate_partitions = sorted(
                partition
                for partition in listed_partitions
                if time_partition_bounds(partition)[0] < max_cutoff
            )
            if max_cutoff <= 0:
                candidate_partitions = []
        remaining = 0
        if max_partitions is not None:
            selected_partitions = candidate_partitions[:max_partitions]
            remaining = max(0, len(candidate_partitions) - len(selected_partitions))
        else:
            selected_partitions = candidate_partitions

        deleted_total = 0
        checked = 0
        released: list[str] = []
        partial: list[str] = []
        targets_by_camera = sorted(
            resolved_targets, key=lambda target: target.camera_id
        )
        for partition in selected_partitions:
            partition_start, partition_end = time_partition_bounds(partition)
            checked += 1
            if partition_end <= min_cutoff:
                deleted_total += self._store.delete_time_partitions(
                    (partition,), model=self._model
                )
                released.append(partition)
                continue
            did_delete = False
            for target in targets_by_camera:
                cutoff = cutoffs[target.camera_id]
                if cutoff <= partition_start:
                    continue
                deleted_total += self._store.delete_vectors(
                    partitions=(partition,),
                    camera_id=target.camera_id,
                    model=self._model,
                    before=cutoff,
                )
                did_delete = True
            if did_delete:
                partial.append(partition)

        return VectorCleanupResult(
            kind="expired",
            checked_at=current_time,
            deleted_vectors=deleted_total,
            partitions_checked=checked,
            released_partitions=tuple(released),
            partial_partitions=tuple(partial),
            remaining_partitions=remaining,
            targets=resolved_targets,
            model=self._model,
        )

    def cleanup_explicit(
        self,
        *,
        partitions: Iterable[str] | None = None,
        event_ids: Iterable[str] | None = None,
        model: ModelVersion | None = None,
        camera_id: str | None = None,
        site_id: str | None = None,
        modality: str | None = None,
        before: float | None = None,
        now: float | None = None,
    ) -> VectorCleanupResult:
        """Delete vectors on explicit administrator request regardless of switch policy."""
        checked_at = (
            _validate_finite_number("clock", self._clock())
            if now is None
            else _validate_finite_number("now", now)
        )
        for name, value in (
            ("camera_id", camera_id),
            ("site_id", site_id),
            ("modality", modality),
        ):
            if value is not None:
                _validate_nonempty_string(name, value)
        if model is not None and not isinstance(model, ModelVersion):
            raise InvalidVectorRetentionError("model must be a ModelVersion")
        if before is not None:
            _validate_finite_number("before", before)
        effective_model = model if model is not None else self._model
        if (
            partitions is None
            and event_ids is None
            and effective_model is None
            and camera_id is None
            and site_id is None
            and modality is None
            and before is None
        ):
            raise InvalidVectorRetentionError(
                "Explicit cleanup requires at least one filter"
            )
        partition_release = (
            partitions is not None
            and event_ids is None
            and camera_id is None
            and site_id is None
            and modality is None
            and before is None
        )
        if partition_release:
            assert partitions is not None
            normalized_partitions: set[str] = set()
            for partition in partitions:
                _validate_nonempty_string("partition", partition)
                time_partition_bounds(partition)
                normalized_partitions.add(partition)
            released = tuple(sorted(normalized_partitions))
            deleted = (
                self._store.delete_time_partitions(released, model=effective_model)
                if released
                else 0
            )
            return VectorCleanupResult(
                kind="explicit",
                checked_at=checked_at,
                deleted_vectors=deleted,
                partitions_checked=len(released),
                released_partitions=released,
                model=effective_model,
            )
        try:
            deleted = self._store.delete_vectors(
                partitions=partitions,
                event_ids=event_ids,
                model=effective_model,
                camera_id=camera_id,
                site_id=site_id,
                modality=modality,
                before=before,
            )
        except VectorStoreError as exc:
            raise InvalidVectorRetentionError(str(exc)) from exc
        return VectorCleanupResult(
            kind="explicit",
            checked_at=checked_at,
            deleted_vectors=deleted,
            model=effective_model,
        )
