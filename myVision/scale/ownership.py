"""Ownership coordination for cordon, drain, migration, and lease reallocation."""

from __future__ import annotations

import copy
import json
import math
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from typing import TYPE_CHECKING, Any, cast

from myVision.scale.desired_state import EdgeApplyOutcome
from myVision.scale.leases import (
    CameraLease,
    CameraLeaseManager,
    FormalWriteRejectedError,
    LeaseClosedError,
    LeaseError,
    LeaseExpiredError,
    LeaseNotFoundError,
    LeaseState,
    StaleOwnerError,
)
from myVision.scale.node_registry import NodeRecord, NodeRegistry
from myVision.scale.recording import (
    RecordingError,
    RecordingSegment,
    RecordingSegmentState,
    RecordingWriter,
)
from myVision.scale.scheduler import (
    UNLIMITED_MAX_CAMERAS,
    CameraDemand,
    CapacityAwareScheduler,
    NodeCandidate,
    NodeScheduler,
    NodeUsage,
    PlacementDecision,
    PlacementReason,
    budget_to_node_capacity,
    build_node_candidates,
    resolve_camera_demand,
)

if TYPE_CHECKING:
    from myVision.config.config import FrigateConfig
    from myVision.scale.config_state import ConfigState
    from myVision.scale.desired_state import (
        DesiredStateManager,
        EdgeDesiredStateApplier,
    )
    from myVision.scale.reconciler import LocalReconciler


class OwnershipError(RuntimeError):
    """Base error for ownership migration operations."""


class OwnershipClosedError(OwnershipError):
    """Raised when using a closed ownership coordinator."""


class InvalidOwnershipError(OwnershipError, ValueError):
    """Raised when ownership identifiers, demands, or time inputs are invalid."""


class NodeInUseError(OwnershipError):
    """Raised when unregistering a draining or leased runtime node."""

    def __init__(
        self,
        node_id: str,
        *,
        draining: bool,
        active_cameras: Sequence[str],
    ) -> None:
        self.node_id = node_id
        self.draining = bool(draining)
        self.active_cameras = tuple(sorted(active_cameras))
        reasons: list[str] = []
        if self.draining:
            reasons.append("is draining")
        if self.active_cameras:
            reasons.append(
                "owns active camera leases: " + ", ".join(self.active_cameras)
            )
        detail = " and ".join(reasons) if reasons else "is in use"
        super().__init__(f"edge node {node_id} {detail}")


class MigrationOutcome(str, Enum):
    MIGRATED = "migrated"
    FAILED = "failed"
    REJECTED = "rejected"


class PlacementError(OwnershipError):
    code = "placement_error"
    status_code = 409

    def __init__(
        self,
        message: str,
        *,
        camera_id: str | None = None,
        node_id: str | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.camera_id = camera_id
        self.node_id = node_id
        self.extra = dict(extra or {})

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
        }
        if self.camera_id is not None:
            payload["camera_id"] = self.camera_id
        if self.node_id is not None:
            payload["node_id"] = self.node_id
        payload.update(self.extra)
        return payload


class PlacementConflictError(PlacementError):
    code = "placement_conflict"


class PlacementUnavailableError(PlacementError):
    code = "placement_unavailable"


class PlacementApplyError(PlacementError):
    code = "placement_apply_failed"


class PlacementLeaseConflictError(PlacementError):
    code = "lease_conflict"


_TARGET_PREPARE = Callable[[str, str, dict[str, Any] | None], None]
_ADVISORIES = ("duplicate_recording_risk", "replay_or_backfill_risk")


def _validate_identifier(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise InvalidOwnershipError(f"{name} must be a string")
    if not value or value != value.strip():
        raise InvalidOwnershipError(
            f"{name} must be non-empty without surrounding whitespace"
        )
    if len(value) > 128:
        raise InvalidOwnershipError(f"{name} is too long")
    if any(character.isspace() or character in "/\\" for character in value):
        raise InvalidOwnershipError(f"{name} contains invalid characters")
    return value


def _segment_dict(segment: RecordingSegment) -> dict[str, Any]:
    return {
        "segment_id": segment.segment_id,
        "camera_id": segment.camera_id,
        "stream_type": segment.stream_type,
        "owner_node_id": segment.owner_node_id,
        "epoch": segment.epoch,
        "sequence": segment.sequence,
        "path": segment.path,
        "state": segment.state.value,
        "start_time": segment.start_time,
        "end_time": segment.end_time,
        "duration": segment.duration,
        "size_bytes": segment.size_bytes,
        "frame_count": segment.frame_count,
        "first_frame_id": segment.first_frame_id,
        "last_frame_id": segment.last_frame_id,
        "created_at": segment.created_at,
        "updated_at": segment.updated_at,
    }


def _segment_from_dict(data: Mapping[str, Any]) -> RecordingSegment:
    return RecordingSegment(
        segment_id=str(data["segment_id"]),
        camera_id=str(data["camera_id"]),
        stream_type=str(data["stream_type"]),
        owner_node_id=str(data["owner_node_id"]),
        epoch=int(data["epoch"]),
        sequence=int(data["sequence"]),
        path=str(data["path"]),
        state=RecordingSegmentState(str(data["state"])),
        start_time=float(data["start_time"]),
        end_time=float(data["end_time"]),
        duration=float(data["duration"]),
        size_bytes=int(data["size_bytes"]),
        frame_count=int(data["frame_count"]),
        first_frame_id=(
            None if data.get("first_frame_id") is None else int(data["first_frame_id"])
        ),
        last_frame_id=(
            None if data.get("last_frame_id") is None else int(data["last_frame_id"])
        ),
        created_at=float(data["created_at"]),
        updated_at=float(data["updated_at"]),
    )


def _payload_contains_camera(payload: Mapping[str, Any] | None, camera_id: str) -> bool:
    if not isinstance(payload, Mapping):
        return False
    cameras = payload.get("cameras")
    if not isinstance(cameras, Sequence) or isinstance(cameras, (str, bytes)):
        return False
    for camera in cameras:
        if isinstance(camera, Mapping) and camera.get("camera_id") == camera_id:
            return True
    return False


class PlacementNotFoundError(PlacementError):
    """Raised when a placement resource does not exist."""

    code = "not_found"
    status_code = 404


class PlacementServiceUnavailableError(PlacementError):
    """Raised when placement backing services are unavailable."""

    code = "placement_unavailable_service"
    status_code = 503


@dataclass(frozen=True, slots=True)
class CameraPlacementResult:
    camera_id: str
    site_id: str
    node_id: str
    epoch: int
    fencing_token: str
    granted_at: float
    expires_at: float
    grace_until: float
    created: bool
    degraded: bool = False
    degraded_reasons: tuple[str, ...] = ()
    required_node_id: str | None = None
    preferred_node_id: str | None = None
    preferred_node_honored: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "camera_id": self.camera_id,
            "site_id": self.site_id,
            "node_id": self.node_id,
            "epoch": self.epoch,
            "fencing_token": self.fencing_token,
            "granted_at": self.granted_at,
            "expires_at": self.expires_at,
            "grace_until": self.grace_until,
            "created": self.created,
            "degraded": self.degraded,
            "degraded_reasons": list(self.degraded_reasons),
            "required_node_id": self.required_node_id,
            "preferred_node_id": self.preferred_node_id,
            "preferred_node_honored": self.preferred_node_honored,
        }


@dataclass(frozen=True, slots=True)
class CameraMigrationResult:
    """Outcome of one camera ownership transfer attempt."""

    camera_id: str
    from_node_id: str
    to_node_id: str | None
    from_epoch: int
    to_epoch: int | None
    outcome: MigrationOutcome
    reason: str | None = None
    blocked_dimensions: tuple[str, ...] = ()
    degraded: bool = False
    degraded_reasons: tuple[str, ...] = ()
    sealed_segments: tuple[RecordingSegment, ...] = ()
    attempted_at: float = 0.0
    completed_at: float = 0.0

    @property
    def migrated(self) -> bool:
        return self.outcome is MigrationOutcome.MIGRATED

    def to_dict(self) -> dict[str, Any]:
        return {
            "camera_id": self.camera_id,
            "from_node_id": self.from_node_id,
            "to_node_id": self.to_node_id,
            "from_epoch": self.from_epoch,
            "to_epoch": self.to_epoch,
            "outcome": self.outcome.value,
            "migrated": self.migrated,
            "reason": self.reason,
            "blocked_dimensions": list(self.blocked_dimensions),
            "degraded": self.degraded,
            "degraded_reasons": list(self.degraded_reasons),
            "sealed_segments": [
                _segment_dict(segment) for segment in self.sealed_segments
            ],
            "attempted_at": self.attempted_at,
            "completed_at": self.completed_at,
        }


@dataclass(frozen=True, slots=True)
class DrainStatus:
    """Observable drain progress including remaining cameras and failures."""

    node_id: str
    draining: bool
    completed: bool
    unmigrated_cameras: tuple[str, ...]
    migrated_cameras: tuple[str, ...]
    in_progress_segments: tuple[RecordingSegment, ...]
    failure_reasons: dict[str, str]
    last_attempt_at: float | None
    completed_at: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "draining": self.draining,
            "completed": self.completed,
            "unmigrated_cameras": list(self.unmigrated_cameras),
            "remaining_cameras": list(self.unmigrated_cameras),
            "migrated_cameras": list(self.migrated_cameras),
            "in_progress_segments": [
                _segment_dict(segment) for segment in self.in_progress_segments
            ],
            "failure_reasons": dict(self.failure_reasons),
            "last_attempt_at": self.last_attempt_at,
            "completed_at": self.completed_at,
        }


@dataclass(frozen=True, slots=True)
class CameraInterruption:
    """Recorded camera interruption and duplicate/replay risk advisory."""

    interruption_id: int
    camera_id: str
    site_id: str
    previous_node_id: str
    previous_epoch: int
    reason: str
    detected_at: float
    lease_expires_at: float
    grace_until: float
    reassignable_at: float
    advisories: tuple[str, ...] = _ADVISORIES
    resolved_at: float | None = None
    assigned_node_id: str | None = None
    assigned_epoch: int | None = None
    reassignment_error: str | None = None

    @property
    def available(self) -> bool:
        return self.resolved_at is not None and self.assigned_node_id is not None

    @property
    def resolved(self) -> bool:
        return self.resolved_at is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "interruption_id": self.interruption_id,
            "camera_id": self.camera_id,
            "site_id": self.site_id,
            "previous_node_id": self.previous_node_id,
            "previous_epoch": self.previous_epoch,
            "reason": self.reason,
            "detected_at": self.detected_at,
            "lease_expires_at": self.lease_expires_at,
            "grace_until": self.grace_until,
            "reassignable_at": self.reassignable_at,
            "advisories": list(self.advisories),
            "available": self.available,
            "resolved": self.resolved,
            "resolved_at": self.resolved_at,
            "assigned_node_id": self.assigned_node_id,
            "assigned_epoch": self.assigned_epoch,
            "reassignment_error": self.reassignment_error,
        }


@dataclass(frozen=True, slots=True)
class NodeRecoveryResult:
    """Result of a recovered node reconnecting and converging desired state."""

    node_id: str
    recovered_at: float
    desired_version: int | None
    applied_version: int | None
    converged: bool
    rejected_stale_cameras: tuple[str, ...]
    apply_outcome: str | None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "recovered_at": self.recovered_at,
            "desired_version": self.desired_version,
            "applied_version": self.applied_version,
            "converged": self.converged,
            "rejected_stale_cameras": list(self.rejected_stale_cameras),
            "apply_outcome": self.apply_outcome,
            "error": self.error,
        }


_SCHEMA = """
CREATE TABLE IF NOT EXISTS scale_camera_migrations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id TEXT NOT NULL,
    from_node_id TEXT NOT NULL,
    to_node_id TEXT,
    from_epoch INTEGER NOT NULL,
    to_epoch INTEGER,
    outcome TEXT NOT NULL,
    reason TEXT,
    blocked_dimensions_json TEXT NOT NULL,
    degraded INTEGER NOT NULL,
    degraded_reasons_json TEXT NOT NULL,
    sealed_segments_json TEXT NOT NULL,
    attempted_at REAL NOT NULL,
    completed_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scale_migration_camera
    ON scale_camera_migrations(camera_id, id);

CREATE TABLE IF NOT EXISTS scale_camera_interruptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id TEXT NOT NULL,
    site_id TEXT NOT NULL,
    previous_node_id TEXT NOT NULL,
    previous_epoch INTEGER NOT NULL,
    reason TEXT NOT NULL,
    detected_at REAL NOT NULL,
    lease_expires_at REAL NOT NULL,
    grace_until REAL NOT NULL,
    reassignable_at REAL NOT NULL,
    advisories_json TEXT NOT NULL,
    resolved_at REAL,
    assigned_node_id TEXT,
    assigned_epoch INTEGER,
    reassignment_error TEXT
);
CREATE INDEX IF NOT EXISTS idx_scale_interruption_camera
    ON scale_camera_interruptions(camera_id, id);
"""


class OwnershipCoordinator:
    """Coordinates cordon/drain migration, recording handoff, and failover.

    The coordinator is the integration layer between the node registry, camera
    lease manager, capacity-aware scheduler, desired state delivery, and
    recording writers. Hard safety rules are enforced here:

    * target configuration is prepared before ownership changes;
    * the old owner seals active segments before the fenced lease transfer;
    * a failed migration leaves the source lease untouched;
    * expired leases are only reallocated after the lease grace period;
    * stale-epoch formal writes are rejected by the lease manager.
    """

    def __init__(
        self,
        *,
        node_registry: NodeRegistry,
        lease_manager: CameraLeaseManager,
        scheduler: NodeScheduler | None = None,
        config: FrigateConfig | None = None,
        candidates_provider: Callable[[], Sequence[NodeCandidate]] | None = None,
        writers: Mapping[str, RecordingWriter] | None = None,
        demands: Mapping[str, CameraDemand]
        | Callable[[str], CameraDemand]
        | None = None,
        desired_state_manager: DesiredStateManager | None = None,
        config_state: ConfigState | None = None,
        target_prepare: _TARGET_PREPARE | None = None,
        target_appliers: Mapping[str, EdgeDesiredStateApplier] | None = None,
        target_reconcilers: Mapping[str, LocalReconciler] | None = None,
        path: str | os.PathLike[str] = ":memory:",
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not callable(clock):
            raise InvalidOwnershipError("clock must be callable")
        if candidates_provider is not None and not callable(candidates_provider):
            raise InvalidOwnershipError("candidates_provider must be callable")
        if target_prepare is not None and not callable(target_prepare):
            raise InvalidOwnershipError("target_prepare must be callable")
        if target_appliers is not None and not isinstance(target_appliers, Mapping):
            raise InvalidOwnershipError("target_appliers must be a mapping")
        if target_reconcilers is not None and not isinstance(
            target_reconcilers, Mapping
        ):
            raise InvalidOwnershipError("target_reconcilers must be a mapping")
        self._node_registry = node_registry
        self._lease_manager = lease_manager
        self._scheduler: NodeScheduler = (
            CapacityAwareScheduler() if scheduler is None else scheduler
        )
        self._config = config
        self._candidates_provider = candidates_provider
        self._writers: dict[str, RecordingWriter] = (
            {} if writers is None else dict(writers)
        )
        self._demands = demands
        self._desired_state_manager = desired_state_manager
        self._config_state = config_state
        self._target_prepare = target_prepare
        self._target_appliers: dict[str, EdgeDesiredStateApplier] = (
            {} if target_appliers is None else dict(target_appliers)
        )
        self._target_reconcilers: dict[str, LocalReconciler] = (
            {} if target_reconcilers is None else dict(target_reconcilers)
        )
        self._clock = clock
        self._lock = threading.RLock()
        self._closed = False
        self._drain_statuses: dict[str, DrainStatus] = {}
        self._drain_migrated: dict[str, set[str]] = {}
        self._drain_failures: dict[str, dict[str, str]] = {}
        self._path = os.fspath(path)
        if self._path != ":memory:" and not self._path.startswith("file:"):
            parent = os.path.dirname(os.path.abspath(self._path))
            os.makedirs(parent, exist_ok=True)
        self._connection = sqlite3.connect(
            self._path,
            check_same_thread=False,
            timeout=5.0,
        )
        self._connection.row_factory = sqlite3.Row
        try:
            with self._lock:
                self._connection.execute("PRAGMA busy_timeout = 5000")
                if self._path != ":memory:":
                    self._connection.execute("PRAGMA journal_mode = WAL")
                self._connection.execute("PRAGMA synchronous = NORMAL")
                self._connection.executescript(_SCHEMA)
        except BaseException:
            self._connection.close()
            self._closed = True
            raise

    @property
    def path(self) -> str:
        return self._path

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    @property
    def node_registry(self) -> NodeRegistry:
        return self._node_registry

    @property
    def lease_manager(self) -> CameraLeaseManager:
        return self._lease_manager

    @property
    def scheduler(self) -> NodeScheduler:
        return self._scheduler

    def update_config(
        self,
        config: FrigateConfig | None,
        config_state: ConfigState | None = None,
    ) -> None:
        """Refresh config references after a live configuration write."""
        with self._lock:
            self._ensure_open_locked()
            self._config = config
            self._config_state = config_state

    def register_writer(self, node_id: str, writer: RecordingWriter) -> None:
        node_id = _validate_identifier(node_id, "node_id")
        if not isinstance(writer, RecordingWriter):
            raise InvalidOwnershipError("writer must be a RecordingWriter")
        with self._lock:
            self._ensure_open_locked()
            self._writers[node_id] = writer

    def get_writer(self, node_id: str) -> RecordingWriter | None:
        node_id = _validate_identifier(node_id, "node_id")
        with self._lock:
            self._ensure_open_locked()
            return self._writers.get(node_id)

    def validate_formal_write(
        self,
        camera_id: str,
        node_id: str,
        epoch: int,
        *,
        write_kind: str = "formal_write",
        now: float | None = None,
    ) -> CameraLease:
        """Delegate formal segment/metadata validation with fencing checks."""
        with self._lock:
            self._ensure_open_locked()
            return self._lease_manager.validate_formal_write(
                camera_id,
                node_id,
                epoch,
                write_kind=write_kind,
                now=self._timestamp(now),
            )

    def node_usages(self, *, now: float | None = None) -> dict[str, NodeUsage]:
        """Return per-node usage derived from active camera leases."""
        with self._lock:
            self._ensure_open_locked()
            timestamp = self._timestamp(now)
            return self._usage_map(timestamp)

    def migrate_camera(
        self,
        camera_id: str,
        *,
        target_node_id: str | None = None,
        desired_state: Mapping[str, Any] | None = None,
        prepare_target: _TARGET_PREPARE | None = None,
        demand: CameraDemand | None = None,
        candidates: Sequence[NodeCandidate] | None = None,
        now: float | None = None,
    ) -> CameraMigrationResult:
        """Smoothly migrate one camera through a fenced lease handoff."""
        camera_id = _validate_identifier(camera_id, "camera_id")
        if target_node_id is not None:
            target_node_id = _validate_identifier(target_node_id, "target_node_id")
        with self._lock:
            self._ensure_open_locked()
            timestamp = self._timestamp(now)
            lease = self._lease_manager.get_lease(camera_id, now=timestamp)
            if lease is None:
                return self._failed_migration(
                    camera_id,
                    from_node_id="",
                    from_epoch=0,
                    reason="camera_not_found",
                    timestamp=timestamp,
                )
            if lease.state is not LeaseState.ACTIVE or timestamp >= lease.expires_at:
                return self._failed_migration(
                    camera_id,
                    from_node_id=lease.node_id,
                    from_epoch=lease.epoch,
                    reason="lease_not_active",
                    timestamp=timestamp,
                )
            resolved_demand = (
                self._resolve_demand(camera_id, lease.site_id)
                if demand is None
                else demand
            )
            decision = self._select_target(
                resolved_demand,
                source_node_id=lease.node_id,
                target_node_id=target_node_id,
                candidates=candidates,
                timestamp=timestamp,
            )
            if not decision.accepted or decision.node_id is None:
                return self._failed_migration(
                    camera_id,
                    from_node_id=lease.node_id,
                    from_epoch=lease.epoch,
                    reason=decision.reason.value,
                    timestamp=timestamp,
                    outcome=MigrationOutcome.REJECTED,
                    blocked_dimensions=decision.blocked_dimensions,
                    degraded_reasons=decision.degraded_reasons,
                )
            target_node = decision.node_id
            try:
                self._lease_manager.validate_formal_write(
                    camera_id,
                    lease.node_id,
                    lease.epoch,
                    write_kind="recording_segment",
                    now=timestamp,
                )
            except FormalWriteRejectedError as err:
                return self._failed_migration(
                    camera_id,
                    from_node_id=lease.node_id,
                    from_epoch=lease.epoch,
                    to_node_id=target_node,
                    reason=str(err),
                    timestamp=timestamp,
                    degraded=decision.degraded,
                    degraded_reasons=decision.degraded_reasons,
                )
            try:
                self._prepare_target_state_locked(
                    target_node,
                    camera_id,
                    desired_state,
                    prepare_target,
                    timestamp,
                )
            except Exception as err:  # noqa: BLE001 - target callbacks are user code
                return self._failed_migration(
                    camera_id,
                    from_node_id=lease.node_id,
                    from_epoch=lease.epoch,
                    to_node_id=target_node,
                    reason=self._target_failure_reason(err),
                    timestamp=timestamp,
                    degraded=decision.degraded,
                    degraded_reasons=decision.degraded_reasons,
                )
            new_epoch = lease.epoch + 1
            target_writer = self._writers.get(target_node)
            target_previous_epoch: int | None = None
            target_previous_owner: str | None = None
            if target_writer is not None:
                try:
                    target_previous_epoch = target_writer.camera_epoch(camera_id)
                    target_previous_owner = target_writer.node_id
                    target_writer.set_camera_epoch(
                        camera_id, new_epoch, owner_node_id=target_node
                    )
                except (RecordingError, ValueError) as err:
                    return self._failed_migration(
                        camera_id,
                        from_node_id=lease.node_id,
                        from_epoch=lease.epoch,
                        to_node_id=target_node,
                        reason=f"target_writer_failed: {err}",
                        timestamp=timestamp,
                        degraded=decision.degraded,
                        degraded_reasons=decision.degraded_reasons,
                    )
            sealed: tuple[RecordingSegment, ...] = ()
            source_writer = self._writers.get(lease.node_id)
            if source_writer is not None:
                try:
                    sealed = self._seal_camera_segments(source_writer, camera_id)
                except RecordingError as err:
                    self._restore_target_writer_epoch(
                        target_writer,
                        camera_id,
                        target_previous_epoch,
                        target_previous_owner,
                    )
                    return self._failed_migration(
                        camera_id,
                        from_node_id=lease.node_id,
                        from_epoch=lease.epoch,
                        to_node_id=target_node,
                        reason=f"source_seal_failed: {err}",
                        timestamp=timestamp,
                        degraded=decision.degraded,
                        degraded_reasons=decision.degraded_reasons,
                    )
            try:
                transferred = self._lease_manager.transfer_lease(
                    camera_id,
                    target_node,
                    expected_epoch=lease.epoch,
                    now=timestamp,
                )
            except LeaseError as err:
                self._restore_target_writer_epoch(
                    target_writer,
                    camera_id,
                    target_previous_epoch,
                    target_previous_owner,
                )
                return self._failed_migration(
                    camera_id,
                    from_node_id=lease.node_id,
                    from_epoch=lease.epoch,
                    to_node_id=target_node,
                    reason=str(err),
                    timestamp=timestamp,
                    degraded=decision.degraded,
                    degraded_reasons=decision.degraded_reasons,
                    sealed_segments=sealed,
                )
            try:
                self._prepare_target_state_locked(
                    lease.node_id,
                    camera_id,
                    None,
                    None,
                    timestamp,
                    remove_camera=True,
                )
            except Exception as err:
                restored_source: CameraLease | None = None
                try:
                    restored_source = self._lease_manager.transfer_lease(
                        camera_id,
                        lease.node_id,
                        expected_epoch=transferred.epoch,
                        now=timestamp,
                    )
                except LeaseError:
                    restored_source = None
                if restored_source is not None:
                    self._restore_target_writer_epoch(
                        target_writer,
                        camera_id,
                        target_previous_epoch,
                        target_previous_owner,
                    )
                    if source_writer is not None:
                        try:
                            source_writer.set_camera_epoch(
                                camera_id,
                                restored_source.epoch,
                                owner_node_id=lease.node_id,
                            )
                        except (RecordingError, ValueError):
                            pass
                    try:
                        self._prepare_target_state_locked(
                            target_node,
                            camera_id,
                            None,
                            None,
                            timestamp,
                            remove_camera=True,
                        )
                    except Exception:
                        pass
                    try:
                        self._prepare_target_state_locked(
                            lease.node_id,
                            camera_id,
                            None,
                            None,
                            timestamp,
                        )
                    except Exception:
                        pass
                return self._failed_migration(
                    camera_id,
                    from_node_id=lease.node_id,
                    from_epoch=lease.epoch,
                    to_node_id=target_node,
                    reason=(
                        "source_desired_state_failed: "
                        f"{self._target_failure_reason(err)}"
                    ),
                    timestamp=timestamp,
                    degraded=decision.degraded,
                    degraded_reasons=decision.degraded_reasons,
                    sealed_segments=sealed,
                )
            result = CameraMigrationResult(
                camera_id=camera_id,
                from_node_id=lease.node_id,
                to_node_id=target_node,
                from_epoch=lease.epoch,
                to_epoch=transferred.epoch,
                outcome=MigrationOutcome.MIGRATED,
                degraded=decision.degraded,
                degraded_reasons=decision.degraded_reasons,
                sealed_segments=sealed,
                attempted_at=timestamp,
                completed_at=timestamp,
            )
            self._record_migration_locked(result)
            return result

    def assign_camera(
        self,
        camera_id: str,
        *,
        target_node_id: str | None = None,
        allow_degraded: bool = False,
        desired_state: Mapping[str, Any] | None = None,
        prepare_target: _TARGET_PREPARE | None = None,
        demand: CameraDemand | None = None,
        candidates: Sequence[NodeCandidate] | None = None,
        now: float | None = None,
    ) -> CameraPlacementResult:
        """Assign an unleased camera to a node through a fenced lease."""
        camera_id = _validate_identifier(camera_id, "camera_id")
        if target_node_id is not None:
            target_node_id = _validate_identifier(target_node_id, "target_node_id")
        with self._lock:
            self._ensure_open_locked()
            timestamp = self._timestamp(now)
            if self._config is None or camera_id not in self._config.cameras:
                raise PlacementNotFoundError(
                    f"Unknown camera: {camera_id}", camera_id=camera_id
                )
            camera_config = self._config.cameras[camera_id]
            site_id = camera_config.site
            if not isinstance(site_id, str) or not site_id.strip():
                raise InvalidOwnershipError(
                    f"Camera '{camera_id}' must configure a site before placement"
                )
            if (
                target_node_id is not None
                and target_node_id not in self._config.edge_nodes
            ):
                raise PlacementNotFoundError(
                    f"Unknown edge node: {target_node_id}",
                    camera_id=camera_id,
                    node_id=target_node_id,
                )
            resolved_demand = (
                self._resolve_demand(camera_id, site_id) if demand is None else demand
            )
            if (
                target_node_id is not None
                and resolved_demand.required_node_id is not None
                and target_node_id != resolved_demand.required_node_id
            ):
                raise InvalidOwnershipError(
                    "target_node_id conflicts with camera placement.required_node_id"
                )

            existing = self._lease_manager.get_lease(camera_id, now=timestamp)
            if (
                existing is not None
                and existing.state is LeaseState.ACTIVE
                and timestamp < existing.expires_at
            ):
                if target_node_id is not None and existing.node_id != target_node_id:
                    raise PlacementConflictError(
                        f"Camera '{camera_id}' is already assigned to "
                        f"'{existing.node_id}'",
                        camera_id=camera_id,
                        node_id=existing.node_id,
                        extra={"current_node_id": existing.node_id},
                    )
                honored = (
                    resolved_demand.preferred_node_id is None
                    or existing.node_id == resolved_demand.preferred_node_id
                )
                return CameraPlacementResult(
                    camera_id=existing.camera_id,
                    site_id=existing.site_id,
                    node_id=existing.node_id,
                    epoch=existing.epoch,
                    fencing_token=existing.fencing_token,
                    granted_at=existing.granted_at,
                    expires_at=existing.expires_at,
                    grace_until=existing.grace_until,
                    created=False,
                    preferred_node_honored=honored,
                    required_node_id=resolved_demand.required_node_id,
                    preferred_node_id=resolved_demand.preferred_node_id,
                )

            scheduler = (
                CapacityAwareScheduler(allow_degraded=True)
                if allow_degraded
                else self._scheduler
            )
            decision = self._select_target(
                resolved_demand,
                source_node_id="",
                target_node_id=target_node_id,
                candidates=candidates,
                timestamp=timestamp,
                scheduler=scheduler,
            )
            if not decision.accepted or decision.node_id is None:
                extra: dict[str, Any] = {
                    "reason": decision.reason.value,
                    "blocked_dimensions": list(decision.blocked_dimensions),
                    "required_node_id": decision.required_node_id,
                    "preferred_node_id": decision.preferred_node_id,
                    "preferred_node_honored": decision.preferred_node_honored,
                }
                raise PlacementUnavailableError(
                    f"No eligible node available for camera '{camera_id}': "
                    f"{decision.reason.value}",
                    camera_id=camera_id,
                    extra=extra,
                )
            target_node = decision.node_id
            try:
                self._prepare_target_state_locked(
                    target_node,
                    camera_id,
                    desired_state,
                    prepare_target,
                    timestamp,
                )
            except Exception as err:
                try:
                    self._prepare_target_state_locked(
                        target_node,
                        camera_id,
                        None,
                        prepare_target,
                        timestamp,
                        remove_camera=True,
                    )
                except Exception:
                    pass
                raise PlacementApplyError(
                    f"Failed to apply desired state for '{target_node}': {err}",
                    camera_id=camera_id,
                    node_id=target_node,
                    extra={
                        "stage": "prepare_target",
                        "reason": self._target_failure_reason(err),
                    },
                ) from err

            new_epoch = 1 if existing is None else existing.epoch + 1
            target_writer = self._writers.get(target_node)
            target_previous_epoch: int | None = None
            target_previous_owner: str | None = None
            if target_writer is not None:
                try:
                    target_previous_epoch = target_writer.camera_epoch(camera_id)
                    target_previous_owner = target_writer.node_id
                    target_writer.set_camera_epoch(
                        camera_id, new_epoch, owner_node_id=target_node
                    )
                except (RecordingError, ValueError) as err:
                    raise PlacementApplyError(
                        f"Failed to update writer epoch: {err}",
                        camera_id=camera_id,
                        node_id=target_node,
                        extra={"stage": "writer_epoch", "reason": str(err)},
                    ) from err

            try:
                acquired = self._lease_manager.acquire_lease(
                    camera_id,
                    resolved_demand.site_id,
                    target_node,
                    now=timestamp,
                    expected_epoch=None if existing is None else existing.epoch,
                )
            except (LeaseError, ValueError) as err:
                self._restore_target_writer_epoch(
                    target_writer,
                    camera_id,
                    target_previous_epoch,
                    target_previous_owner,
                )
                try:
                    self._prepare_target_state_locked(
                        target_node,
                        camera_id,
                        None,
                        prepare_target,
                        timestamp,
                        remove_camera=True,
                    )
                except Exception:
                    pass
                if isinstance(err, LeaseClosedError):
                    raise PlacementServiceUnavailableError(
                        f"Lease service is unavailable for '{camera_id}': {err}",
                        camera_id=camera_id,
                        node_id=target_node,
                        extra={"stage": "acquire_lease", "reason": str(err)},
                    ) from err
                raise PlacementApplyError(
                    f"Failed to acquire lease for '{camera_id}': {err}",
                    camera_id=camera_id,
                    node_id=target_node,
                    extra={"stage": "acquire_lease", "reason": str(err)},
                ) from err

            return CameraPlacementResult(
                camera_id=acquired.camera_id,
                site_id=acquired.site_id,
                node_id=acquired.node_id,
                epoch=acquired.epoch,
                fencing_token=acquired.fencing_token,
                granted_at=acquired.granted_at,
                expires_at=acquired.expires_at,
                grace_until=acquired.grace_until,
                created=True,
                degraded=decision.degraded,
                degraded_reasons=decision.degraded_reasons,
                required_node_id=decision.required_node_id,
                preferred_node_id=decision.preferred_node_id,
                preferred_node_honored=decision.preferred_node_honored,
            )

    def release_camera(
        self,
        camera_id: str,
        *,
        expected_epoch: int | None = None,
        now: float | None = None,
    ) -> CameraLease:
        """Release an active camera lease and remove it from desired state."""
        camera_id = _validate_identifier(camera_id, "camera_id")
        if expected_epoch is not None and (
            isinstance(expected_epoch, bool)
            or not isinstance(expected_epoch, int)
            or expected_epoch <= 0
        ):
            raise InvalidOwnershipError("expected_epoch must be a positive integer")
        with self._lock:
            self._ensure_open_locked()
            timestamp = self._timestamp(now)
            lease = self._lease_manager.get_lease(camera_id, now=timestamp)
            if (
                lease is None
                or lease.state is not LeaseState.ACTIVE
                or timestamp >= lease.expires_at
            ):
                raise PlacementNotFoundError(
                    f"Camera has no active lease: {camera_id}",
                    camera_id=camera_id,
                )
            if expected_epoch is not None and lease.epoch != expected_epoch:
                raise PlacementLeaseConflictError(
                    f"Lease epoch conflict for camera '{camera_id}'",
                    camera_id=camera_id,
                    node_id=lease.node_id,
                    extra={"current_epoch": lease.epoch},
                )
            try:
                self._prepare_target_state_locked(
                    lease.node_id,
                    camera_id,
                    None,
                    None,
                    timestamp,
                    remove_camera=True,
                )
            except Exception as err:
                try:
                    self._prepare_target_state_locked(
                        lease.node_id,
                        camera_id,
                        None,
                        None,
                        timestamp,
                    )
                except Exception:
                    pass
                raise PlacementApplyError(
                    f"Failed to update desired state for '{lease.node_id}': {err}",
                    camera_id=camera_id,
                    node_id=lease.node_id,
                    extra={
                        "stage": "release_desired_state",
                        "reason": self._target_failure_reason(err),
                    },
                ) from err
            try:
                return self._lease_manager.release_lease(
                    camera_id,
                    lease.node_id,
                    lease.epoch,
                    now=timestamp,
                )
            except LeaseError as err:
                try:
                    self._prepare_target_state_locked(
                        lease.node_id,
                        camera_id,
                        None,
                        None,
                        timestamp,
                    )
                except Exception:
                    pass
                if isinstance(err, LeaseClosedError):
                    raise PlacementServiceUnavailableError(
                        f"Lease service is unavailable for '{camera_id}': {err}",
                        camera_id=camera_id,
                        node_id=lease.node_id,
                        extra={"stage": "release_lease", "reason": str(err)},
                    ) from err
                raise PlacementApplyError(
                    f"Failed to release lease for '{camera_id}': {err}",
                    camera_id=camera_id,
                    node_id=lease.node_id,
                    extra={"stage": "release_lease", "reason": str(err)},
                ) from err

    def drain_node(
        self,
        node_id: str,
        *,
        target_node_id: str | None = None,
        desired_state: Mapping[str, Any] | None = None,
        prepare_target: _TARGET_PREPARE | None = None,
        candidates: Sequence[NodeCandidate] | None = None,
        now: float | None = None,
    ) -> DrainStatus:
        """Mark a node draining and migrate all cameras currently owned by it."""
        node_id = _validate_identifier(node_id, "node_id")
        with self._lock:
            self._ensure_open_locked()
            timestamp = self._timestamp(now)
            self._node_registry.require(node_id)
            if node_id not in self._drain_migrated:
                self._drain_migrated[node_id] = self._load_migrated_cameras_locked(
                    node_id
                )
            if node_id not in self._drain_failures:
                self._drain_failures[node_id] = {}
            self._node_registry.set_draining(node_id, True, now=timestamp)
            migrated = self._drain_migrated[node_id]
            failures = self._drain_failures[node_id]
            owned_leases = self._active_node_leases(node_id, timestamp)
            for lease in owned_leases:
                result = self.migrate_camera(
                    lease.camera_id,
                    target_node_id=target_node_id,
                    desired_state=desired_state,
                    prepare_target=prepare_target,
                    candidates=candidates,
                    now=timestamp,
                )
                if result.migrated:
                    migrated.add(result.camera_id)
                    failures.pop(result.camera_id, None)
                else:
                    failures[result.camera_id] = result.reason or result.outcome.value
            remaining = tuple(
                lease.camera_id
                for lease in self._active_node_leases(node_id, timestamp)
            )
            remaining_set = set(remaining)
            cleaned_failures = {
                camera_id: reason
                for camera_id, reason in failures.items()
                if camera_id in remaining_set
            }
            self._drain_failures[node_id] = cleaned_failures
            source_writer = self._writers.get(node_id)
            active_segments: tuple[RecordingSegment, ...] = ()
            if source_writer is not None:
                active_segments = tuple(
                    sorted(
                        source_writer.active_segments(),
                        key=lambda item: (
                            item.camera_id,
                            item.stream_type,
                            item.segment_id,
                        ),
                    )
                )
            completed = not remaining
            if completed:
                self._node_registry.set_draining(node_id, False, now=timestamp)
                completed_at: float | None = timestamp
                moved = tuple(sorted(migrated))
            else:
                completed_at = None
                moved = tuple(sorted(migrated - remaining_set))
            status = DrainStatus(
                node_id=node_id,
                draining=not completed,
                completed=completed,
                unmigrated_cameras=remaining,
                migrated_cameras=moved,
                in_progress_segments=active_segments,
                failure_reasons=dict(cleaned_failures),
                last_attempt_at=timestamp,
                completed_at=completed_at,
            )
            self._drain_statuses[node_id] = status
            return status

    def unregister_node(
        self,
        node_id: str,
        *,
        now: float | None = None,
    ) -> NodeRecord:
        """Remove a runtime node registration when it is idle and not draining."""
        node_id = _validate_identifier(node_id, "node_id")
        with self._lock:
            self._ensure_open_locked()
            timestamp = self._timestamp(now)
            record = self._node_registry.require(node_id)
            active_cameras = tuple(
                lease.camera_id
                for lease in self._active_node_leases(node_id, timestamp)
            )
            if record.draining or active_cameras:
                raise NodeInUseError(
                    node_id,
                    draining=record.draining,
                    active_cameras=active_cameras,
                )
            unregistered = self._node_registry.unregister(node_id)
            self._drain_statuses.pop(node_id, None)
            self._drain_migrated.pop(node_id, None)
            self._drain_failures.pop(node_id, None)
            return unregistered

    def get_drain_status(
        self,
        node_id: str,
        *,
        now: float | None = None,
    ) -> DrainStatus:
        node_id = _validate_identifier(node_id, "node_id")
        with self._lock:
            self._ensure_open_locked()
            timestamp = self._timestamp(now)
            record = self._node_registry.require(node_id)
            remaining = tuple(
                lease.camera_id
                for lease in self._active_node_leases(node_id, timestamp)
            )
            remaining_set = set(remaining)
            migrated_candidates = self._drain_migrated.get(node_id)
            if migrated_candidates is None:
                migrated_candidates = self._load_migrated_cameras_locked(node_id)
            migrated = tuple(sorted(migrated_candidates - remaining_set))
            failures = {
                camera_id: reason
                for camera_id, reason in self._drain_failures.get(node_id, {}).items()
                if camera_id in remaining_set
            }
            source_writer = self._writers.get(node_id)
            active_segments: tuple[RecordingSegment, ...] = ()
            if source_writer is not None:
                active_segments = tuple(
                    sorted(
                        source_writer.active_segments(),
                        key=lambda item: (
                            item.camera_id,
                            item.stream_type,
                            item.segment_id,
                        ),
                    )
                )
            completed = not remaining
            previous = self._drain_statuses.get(node_id)
            return DrainStatus(
                node_id=node_id,
                draining=record.draining and not completed,
                completed=completed,
                unmigrated_cameras=remaining,
                migrated_cameras=migrated,
                in_progress_segments=active_segments,
                failure_reasons=failures,
                last_attempt_at=None if previous is None else previous.last_attempt_at,
                completed_at=(
                    timestamp
                    if completed and record.draining is False
                    else None
                    if previous is None
                    else previous.completed_at
                ),
            )

    def check_node_failures(
        self,
        *,
        now: float | None = None,
    ) -> list[CameraInterruption]:
        """Record interruptions for cameras owned by unhealthy or expired nodes."""
        with self._lock:
            self._ensure_open_locked()
            timestamp = self._timestamp(now)
            statuses = {
                status.node_id: status
                for status in self._node_registry.list_statuses(now=timestamp)
            }
            leases = self._lease_manager.list_leases(now=timestamp)
            interruptions: list[CameraInterruption] = []
            for lease in sorted(leases, key=lambda item: item.camera_id):
                if lease.state in (LeaseState.RELEASED, LeaseState.REVOKED):
                    self._resolve_interruption_if_current_locked(lease, timestamp)
                    continue
                node_status = statuses.get(lease.node_id)
                unhealthy = node_status is None or not node_status.healthy
                expired = (
                    lease.state is not LeaseState.ACTIVE
                    or timestamp >= lease.expires_at
                )
                if not unhealthy and not expired:
                    self._resolve_interruption_if_current_locked(lease, timestamp)
                    continue
                if expired:
                    if (
                        lease.state is LeaseState.EXPIRED
                        or timestamp >= lease.expires_at
                    ):
                        reason = "lease_expired"
                    else:
                        reason = f"lease_{lease.state.value}"
                    reassignable_at = (
                        timestamp
                        if lease.state in (LeaseState.RELEASED, LeaseState.REVOKED)
                        else lease.grace_until
                    )
                elif node_status is not None and node_status.heartbeat_timed_out:
                    reason = "node_heartbeat_timeout"
                    reassignable_at = lease.grace_until
                else:
                    reason = "node_unhealthy"
                    reassignable_at = lease.grace_until
                interruption = self._upsert_interruption_locked(
                    lease,
                    reason=reason,
                    reassignable_at=reassignable_at,
                    timestamp=timestamp,
                )
                interruptions.append(interruption)
            return interruptions

    def list_interruptions(
        self,
        camera_id: str | None = None,
        *,
        unresolved_only: bool = False,
    ) -> list[CameraInterruption]:
        if camera_id is not None:
            camera_id = _validate_identifier(camera_id, "camera_id")
        with self._lock:
            self._ensure_open_locked()
            query = "SELECT * FROM scale_camera_interruptions"
            clauses: list[str] = []
            params: list[Any] = []
            if camera_id is not None:
                clauses.append("camera_id = ?")
                params.append(camera_id)
            if unresolved_only:
                clauses.append("resolved_at IS NULL")
            if clauses:
                query += " WHERE " + " AND ".join(clauses)
            query += " ORDER BY id"
            rows = cast(
                list[sqlite3.Row],
                self._connection.execute(query, params).fetchall(),
            )
            return [self._interruption_from_row(row) for row in rows]

    def reassign_expired_cameras(
        self,
        *,
        target_node_id: str | None = None,
        desired_state: Mapping[str, Any] | None = None,
        prepare_target: _TARGET_PREPARE | None = None,
        candidates: Sequence[NodeCandidate] | None = None,
        now: float | None = None,
    ) -> list[CameraMigrationResult]:
        """Reassign interrupted cameras after lease expiry and grace period."""
        if target_node_id is not None:
            target_node_id = _validate_identifier(target_node_id, "target_node_id")
        with self._lock:
            self._ensure_open_locked()
            timestamp = self._timestamp(now)
            self.check_node_failures(now=timestamp)
            unresolved = self.list_interruptions(unresolved_only=True)
            results: list[CameraMigrationResult] = []
            seen_cameras: set[str] = set()
            for interruption in unresolved:
                if interruption.camera_id in seen_cameras:
                    continue
                seen_cameras.add(interruption.camera_id)
                if timestamp < interruption.reassignable_at:
                    continue
                lease = self._lease_manager.get_lease(
                    interruption.camera_id, now=timestamp
                )
                if lease is None or lease.state in (
                    LeaseState.RELEASED,
                    LeaseState.REVOKED,
                ):
                    continue
                if lease.state is LeaseState.ACTIVE and timestamp < lease.expires_at:
                    continue
                if lease.state is LeaseState.EXPIRED and timestamp < lease.grace_until:
                    continue
                if (
                    lease.node_id == interruption.previous_node_id
                    and lease.epoch == interruption.previous_epoch
                    and lease.state is not LeaseState.EXPIRED
                ):
                    continue
                decision = self._select_target(
                    self._resolve_demand(interruption.camera_id, lease.site_id),
                    source_node_id=lease.node_id,
                    target_node_id=target_node_id,
                    candidates=candidates,
                    timestamp=timestamp,
                )
                if not decision.accepted or decision.node_id is None:
                    result = self._failed_migration(
                        interruption.camera_id,
                        from_node_id=lease.node_id,
                        from_epoch=lease.epoch,
                        reason=decision.reason.value,
                        timestamp=timestamp,
                        outcome=MigrationOutcome.REJECTED,
                        blocked_dimensions=decision.blocked_dimensions,
                        degraded_reasons=decision.degraded_reasons,
                    )
                    self._set_interruption_error_locked(
                        interruption.interruption_id, result.reason
                    )
                    results.append(result)
                    continue
                target_node = decision.node_id
                try:
                    self._prepare_target_state_locked(
                        target_node,
                        interruption.camera_id,
                        desired_state,
                        prepare_target,
                        timestamp,
                    )
                except Exception as err:  # noqa: BLE001 - target callbacks are user code
                    reason = self._target_failure_reason(err)
                    result = self._failed_migration(
                        interruption.camera_id,
                        from_node_id=lease.node_id,
                        from_epoch=lease.epoch,
                        to_node_id=target_node,
                        reason=reason,
                        timestamp=timestamp,
                        degraded=decision.degraded,
                        degraded_reasons=decision.degraded_reasons,
                    )
                    self._set_interruption_error_locked(
                        interruption.interruption_id, reason
                    )
                    results.append(result)
                    continue
                next_epoch = lease.epoch + 1
                target_writer = self._writers.get(target_node)
                previous_epoch: int | None = None
                previous_owner: str | None = None
                if target_writer is not None:
                    try:
                        previous_epoch = target_writer.camera_epoch(
                            interruption.camera_id
                        )
                        previous_owner = target_writer.node_id
                        target_writer.set_camera_epoch(
                            interruption.camera_id,
                            next_epoch,
                            owner_node_id=target_node,
                        )
                    except (RecordingError, ValueError) as err:
                        reason = f"target_writer_failed: {err}"
                        result = self._failed_migration(
                            interruption.camera_id,
                            from_node_id=lease.node_id,
                            from_epoch=lease.epoch,
                            to_node_id=target_node,
                            reason=reason,
                            timestamp=timestamp,
                            degraded=decision.degraded,
                            degraded_reasons=decision.degraded_reasons,
                        )
                        self._set_interruption_error_locked(
                            interruption.interruption_id, reason
                        )
                        results.append(result)
                        continue
                try:
                    self._prepare_target_state_locked(
                        lease.node_id,
                        interruption.camera_id,
                        None,
                        None,
                        timestamp,
                        remove_camera=True,
                    )
                except Exception as err:
                    self._restore_target_writer_epoch(
                        target_writer,
                        interruption.camera_id,
                        previous_epoch,
                        previous_owner,
                    )
                    try:
                        self._prepare_target_state_locked(
                            target_node,
                            interruption.camera_id,
                            None,
                            None,
                            timestamp,
                            remove_camera=True,
                        )
                    except Exception:
                        pass
                    reason = (
                        "source_desired_state_failed: "
                        f"{self._target_failure_reason(err)}"
                    )
                    result = self._failed_migration(
                        interruption.camera_id,
                        from_node_id=lease.node_id,
                        from_epoch=lease.epoch,
                        to_node_id=target_node,
                        reason=reason,
                        timestamp=timestamp,
                        degraded=decision.degraded,
                        degraded_reasons=decision.degraded_reasons,
                    )
                    self._set_interruption_error_locked(
                        interruption.interruption_id, reason
                    )
                    results.append(result)
                    continue
                try:
                    acquired = self._lease_manager.acquire_lease(
                        interruption.camera_id,
                        lease.site_id,
                        target_node,
                        expected_epoch=lease.epoch,
                        now=timestamp,
                    )
                except LeaseError as err:
                    self._restore_target_writer_epoch(
                        target_writer,
                        interruption.camera_id,
                        previous_epoch,
                        previous_owner,
                    )
                    try:
                        self._prepare_target_state_locked(
                            target_node,
                            interruption.camera_id,
                            None,
                            None,
                            timestamp,
                            remove_camera=True,
                        )
                    except Exception:
                        pass
                    reason = str(err)
                    result = self._failed_migration(
                        interruption.camera_id,
                        from_node_id=lease.node_id,
                        from_epoch=lease.epoch,
                        to_node_id=target_node,
                        reason=reason,
                        timestamp=timestamp,
                        degraded=decision.degraded,
                        degraded_reasons=decision.degraded_reasons,
                    )
                    self._set_interruption_error_locked(
                        interruption.interruption_id, reason
                    )
                    results.append(result)
                    continue
                self._mark_interruption_resolved_locked(
                    interruption.interruption_id,
                    node_id=target_node,
                    epoch=acquired.epoch,
                    timestamp=timestamp,
                )
                result = CameraMigrationResult(
                    camera_id=interruption.camera_id,
                    from_node_id=lease.node_id,
                    to_node_id=target_node,
                    from_epoch=lease.epoch,
                    to_epoch=acquired.epoch,
                    outcome=MigrationOutcome.MIGRATED,
                    degraded=decision.degraded,
                    degraded_reasons=decision.degraded_reasons,
                    attempted_at=timestamp,
                    completed_at=timestamp,
                )
                self._record_migration_locked(result)
                results.append(result)
            return results

    # Common spelling alias for callers.
    reallocate_expired_cameras = reassign_expired_cameras

    def renew_node_leases(
        self,
        node_id: str,
        *,
        now: float | None = None,
    ) -> list[CameraLease]:
        """Renew active unexpired leases held by a node on heartbeat."""
        node_id = _validate_identifier(node_id, "node_id")
        with self._lock:
            self._ensure_open_locked()
            timestamp = self._timestamp(now)
            renewed: list[CameraLease] = []
            for active_lease in self._active_node_leases(node_id, timestamp):
                try:
                    renewed.append(
                        self._lease_manager.renew_lease(
                            active_lease.camera_id,
                            node_id,
                            active_lease.epoch,
                            now=timestamp,
                        )
                    )
                except (LeaseExpiredError, LeaseNotFoundError, StaleOwnerError):
                    continue
            return renewed

    def reacquire_expired_node_leases(
        self,
        node_id: str,
        *,
        now: float | None = None,
    ) -> list[CameraPlacementResult]:
        """Reacquire expired leases held by a reconnecting node."""
        node_id = _validate_identifier(node_id, "node_id")
        with self._lock:
            self._ensure_open_locked()
            timestamp = self._timestamp(now)
            record = self._node_registry.get(node_id)
            if record is None or record.cordoned or record.draining:
                return []
            expired = sorted(
                (
                    lease
                    for lease in self._lease_manager.list_leases(now=timestamp)
                    if lease.node_id == node_id and lease.state is LeaseState.EXPIRED
                ),
                key=lambda item: item.camera_id,
            )
            results: list[CameraPlacementResult] = []
            for lease in expired:
                try:
                    results.append(
                        self.assign_camera(
                            lease.camera_id,
                            target_node_id=node_id,
                            now=timestamp,
                        )
                    )
                except (LeaseError, OwnershipError):
                    continue
            return results

    def recover_node(
        self,
        node_id: str,
        *,
        desired_state: Mapping[str, Any] | None = None,
        applier: EdgeDesiredStateApplier | None = None,
        reconciler: LocalReconciler | None = None,
        stale_writes: Sequence[tuple[str, int]] | None = None,
        now: float | None = None,
    ) -> NodeRecoveryResult:
        """Record recovery, reject stale epochs, and converge latest state."""
        node_id = _validate_identifier(node_id, "node_id")
        with self._lock:
            self._ensure_open_locked()
            timestamp = self._timestamp(now)
            self._node_registry.heartbeat(node_id, reported_healthy=True, now=timestamp)
            for active_lease in self._active_node_leases(node_id, timestamp):
                self._resolve_interruption_if_current_locked(active_lease, timestamp)
            rejected: list[str] = []
            if stale_writes:
                for camera_id, epoch in stale_writes:
                    try:
                        self._lease_manager.validate_formal_write(
                            camera_id,
                            node_id,
                            epoch,
                            write_kind="recording_segment",
                            now=timestamp,
                        )
                    except FormalWriteRejectedError as err:
                        if camera_id not in rejected:
                            rejected.append(camera_id)
                        del err
            payload: dict[str, Any] | None
            if desired_state is not None:
                payload = copy.deepcopy(dict(desired_state))
            else:
                payload = self._resolve_target_payload(
                    node_id, None, timestamp=timestamp
                )
            desired_version = (
                None
                if payload is None
                else _optional_positive_int(payload.get("desired_version"))
            )
            applied_version: int | None = None
            converged = False
            apply_outcome: str | None = None
            error: str | None = None
            if applier is not None and payload is not None:
                callback = None
                if reconciler is not None:

                    def _apply_reconcile(state: dict[str, Any]) -> None:
                        reconciler.reconcile(state)

                    callback = _apply_reconcile
                apply_result = applier.apply(payload, apply_callback=callback)
                apply_outcome = str(apply_result.outcome.value)
                applied_version = int(apply_result.applied_version)
                error = apply_result.error
                converged = (
                    desired_version is not None
                    and applied_version >= desired_version
                    and apply_outcome in ("applied", "stale_rejected")
                )
            elif reconciler is not None and payload is not None:
                reconciliation = reconciler.reconcile(payload)
                applied_version = int(reconciliation.applied_version)
                apply_outcome = str(reconciliation.outcome.value)
                converged = (
                    desired_version is not None and applied_version >= desired_version
                )
            return NodeRecoveryResult(
                node_id=node_id,
                recovered_at=timestamp,
                desired_version=desired_version,
                applied_version=applied_version,
                converged=converged,
                rejected_stale_cameras=tuple(rejected),
                apply_outcome=apply_outcome,
                error=error,
            )

    def list_migrations(
        self,
        camera_id: str | None = None,
        *,
        limit: int | None = None,
    ) -> list[CameraMigrationResult]:
        if camera_id is not None:
            camera_id = _validate_identifier(camera_id, "camera_id")
        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or limit < 1
        ):
            raise InvalidOwnershipError("limit must be a positive integer")
        with self._lock:
            self._ensure_open_locked()
            query = "SELECT * FROM scale_camera_migrations"
            params: list[Any] = []
            if camera_id is not None:
                query += " WHERE camera_id = ?"
                params.append(camera_id)
            query += " ORDER BY id DESC"
            if limit is not None:
                query += " LIMIT ?"
                params.append(limit)
            rows = cast(
                list[sqlite3.Row],
                self._connection.execute(query, params).fetchall(),
            )
            return [self._migration_from_row(row) for row in rows]

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._connection.close()

    def __enter__(self) -> OwnershipCoordinator:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _ensure_open_locked(self) -> None:
        if self._closed:
            raise OwnershipClosedError("ownership coordinator is closed")

    def _timestamp(self, now: float | None) -> float:
        value = self._clock() if now is None else now
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise InvalidOwnershipError("timestamp must be a number")
        timestamp = float(value)
        if not math.isfinite(timestamp) or timestamp < 0.0:
            raise InvalidOwnershipError("timestamp must be finite and non-negative")
        return timestamp

    def _resolve_demand(self, camera_id: str, site_id: str) -> CameraDemand:
        raw = self._demands
        demand: CameraDemand | None = None
        if callable(raw):
            demand = raw(camera_id)
        elif isinstance(raw, Mapping):
            demand = raw.get(camera_id)
        if demand is None:
            camera_config = None
            if self._config is not None:
                cameras = getattr(self._config, "cameras", {}) or {}
                camera_config = cameras.get(camera_id)
                if camera_config is not None:
                    try:
                        return resolve_camera_demand(
                            camera_id,
                            camera_config,
                            site_id=site_id or None,
                        )
                    except ValueError as err:
                        raise InvalidOwnershipError(str(err)) from err
            return CameraDemand(camera_id=camera_id, site_id=site_id)
        if not isinstance(demand, CameraDemand):
            raise InvalidOwnershipError("camera demand must be a CameraDemand")
        if demand.camera_id != camera_id or demand.site_id != site_id:
            demand = replace(demand, camera_id=camera_id, site_id=site_id)
        return demand

    def active_owned_cameras(
        self,
        node_id: str,
        *,
        now: float | None = None,
    ) -> list[str]:
        """Return camera identifiers currently holding active leases on a node."""
        node_id = _validate_identifier(node_id, "node_id")
        with self._lock:
            self._ensure_open_locked()
            timestamp = self._timestamp(now)
            return [
                lease.camera_id
                for lease in self._active_node_leases(node_id, timestamp)
            ]

    def _active_node_leases(self, node_id: str, timestamp: float) -> list[CameraLease]:
        leases = self._lease_manager.list_leases(now=timestamp)
        return sorted(
            (
                lease
                for lease in leases
                if lease.node_id == node_id
                and lease.state is LeaseState.ACTIVE
                and timestamp < lease.expires_at
            ),
            key=lambda item: item.camera_id,
        )

    def _usage_map(self, timestamp: float) -> dict[str, NodeUsage]:
        accumulated: dict[str, list[float]] = {}
        for lease in self._lease_manager.list_leases(now=timestamp):
            if lease.state is not LeaseState.ACTIVE or timestamp >= lease.expires_at:
                continue
            demand = self._resolve_demand(lease.camera_id, lease.site_id)
            values = accumulated.setdefault(lease.node_id, [0, 0.0, 0.0, 0, 0])
            values[0] += demand.camera_slots
            values[1] += demand.event_rate
            values[2] += demand.embedding_rate
            values[3] += demand.storage_bytes
            values[4] += demand.accelerator_slots
        return {
            node_id: NodeUsage(
                cameras=int(values[0]),
                event_rate=float(values[1]),
                embedding_rate=float(values[2]),
                storage_bytes=int(values[3]),
                accelerator_slots=int(values[4]),
            )
            for node_id, values in accumulated.items()
        }

    def _build_candidates(self, timestamp: float) -> list[NodeCandidate]:
        if self._candidates_provider is not None:
            return list(self._candidates_provider())
        usages = self._usage_map(timestamp)
        if self._config is not None:
            return build_node_candidates(
                self._config,
                usages=usages,
                node_registry=self._node_registry,
            )
        candidates: list[NodeCandidate] = []
        for record in self._node_registry.list_records():
            status = self._node_registry.get_status(record.node_id, now=timestamp)
            capabilities = record.capabilities
            if capabilities.stream_capacity > 0:
                capacity = budget_to_node_capacity(
                    {"max_cameras": capabilities.stream_capacity}
                )
            else:
                capacity = budget_to_node_capacity(
                    {"max_cameras": UNLIMITED_MAX_CAMERAS}
                )
            candidates.append(
                NodeCandidate(
                    node_id=record.node_id,
                    site_id=record.site_id,
                    capabilities=capabilities.labels(),
                    capacity=capacity,
                    usage=usages.get(record.node_id, NodeUsage()),
                    healthy=status is not None and status.healthy,
                    cordoned=record.cordoned,
                    draining=record.draining,
                )
            )
        return candidates

    def _select_target(
        self,
        demand: CameraDemand,
        *,
        source_node_id: str,
        target_node_id: str | None,
        candidates: Sequence[NodeCandidate] | None,
        timestamp: float,
        scheduler: NodeScheduler | None = None,
    ) -> PlacementDecision:
        raw_pool = (
            self._build_candidates(timestamp)
            if candidates is None
            else list(candidates)
        )
        usage_map = self._usage_map(timestamp)
        pool = [
            replace(
                candidate,
                usage=usage_map.get(candidate.node_id, candidate.usage),
            )
            for candidate in raw_pool
        ]
        filtered = [
            candidate for candidate in pool if candidate.node_id != source_node_id
        ]
        if target_node_id is not None:
            if target_node_id == source_node_id:
                return PlacementDecision(False, None, PlacementReason.NO_ELIGIBLE_NODE)
            filtered = [
                candidate
                for candidate in filtered
                if candidate.node_id == target_node_id
            ]
        return (scheduler or self._scheduler).select_node(demand, filtered)

    def _resolve_target_payload(
        self,
        target_node_id: str,
        desired_state: Mapping[str, Any] | None,
        *,
        include_camera_id: str | None = None,
        exclude_camera_id: str | None = None,
        timestamp: float | None = None,
    ) -> dict[str, Any] | None:
        if desired_state is not None:
            return copy.deepcopy(dict(desired_state))
        manager = self._desired_state_manager
        if manager is None:
            return None
        if self._config_state is not None:
            when = self._timestamp(timestamp)
            owned_cameras = {
                lease.camera_id
                for lease in self._active_node_leases(target_node_id, when)
            }
            if include_camera_id is not None:
                owned_cameras.add(include_camera_id)
            if exclude_camera_id is not None:
                owned_cameras.discard(exclude_camera_id)
            generated = manager.get_or_generate(
                target_node_id,
                self._config_state,
                owned_cameras=sorted(owned_cameras),
            )
            return copy.deepcopy(dict(cast(Mapping[str, Any], generated)))
        existing = manager.get_desired_state(target_node_id)
        return None if existing is None else copy.deepcopy(dict(existing))

    def _prepare_target_state_locked(
        self,
        target_node_id: str,
        camera_id: str,
        desired_state: Mapping[str, Any] | None,
        prepare_target: _TARGET_PREPARE | None,
        timestamp: float,
        *,
        remove_camera: bool = False,
    ) -> dict[str, Any] | None:
        payload = self._resolve_target_payload(
            target_node_id,
            desired_state,
            include_camera_id=None if remove_camera else camera_id,
            exclude_camera_id=camera_id if remove_camera else None,
            timestamp=timestamp,
        )
        applier = self._target_appliers.get(target_node_id)
        reconciler = self._target_reconcilers.get(target_node_id)
        prepare = self._target_prepare if prepare_target is None else prepare_target
        if applier is not None:
            if payload is None:
                raise InvalidOwnershipError(
                    "target desired state is required when an applier is configured"
                )

            def _apply_callback(state: dict[str, Any]) -> None:
                if reconciler is not None:
                    reconciler.reconcile(state)
                if prepare is not None:
                    prepare(
                        target_node_id,
                        camera_id,
                        copy.deepcopy(dict(state)),
                    )

            result = applier.apply(
                payload,
                apply_callback=_apply_callback,
                now=timestamp,
            )
            if result.outcome is EdgeApplyOutcome.APPLIED:
                return payload
            desired_version = _optional_positive_int(payload.get("desired_version"))
            if (
                result.outcome is EdgeApplyOutcome.STALE_REJECTED
                and desired_version is not None
                and result.applied_version >= desired_version
                and (
                    _payload_contains_camera(applier.applied_state, camera_id)
                    != remove_camera
                )
            ):
                return payload
            detail = result.error or result.outcome.value
            raise OwnershipError(f"target_apply_failed: {detail}")
        if reconciler is not None:
            if payload is None:
                raise InvalidOwnershipError(
                    "target desired state is required when a reconciler is configured"
                )
            try:
                reconciler.reconcile(payload)
            except Exception as err:  # noqa: BLE001 - reconciler errors are outcomes
                raise OwnershipError(f"target_reconcile_failed: {err}") from err
            if prepare is not None:
                prepare(
                    target_node_id,
                    camera_id,
                    copy.deepcopy(payload),
                )
            return payload
        if prepare is not None:
            prepare(
                target_node_id,
                camera_id,
                None if payload is None else copy.deepcopy(payload),
            )
        return payload

    @staticmethod
    def _target_failure_reason(err: Exception) -> str:
        message = str(err)
        for prefix in (
            "target_apply_failed:",
            "target_reconcile_failed:",
            "target_prepare_failed:",
        ):
            if message.startswith(prefix):
                return message
        return f"target_prepare_failed: {message}"

    @staticmethod
    def _restore_target_writer_epoch(
        writer: RecordingWriter | None,
        camera_id: str,
        epoch: int | None,
        owner_node_id: str | None,
    ) -> None:
        if writer is None or epoch is None:
            return
        try:
            writer.set_camera_epoch(
                camera_id,
                epoch,
                owner_node_id=owner_node_id,
            )
        except (RecordingError, ValueError):
            return

    @staticmethod
    def _seal_camera_segments(
        writer: RecordingWriter,
        camera_id: str,
    ) -> tuple[RecordingSegment, ...]:
        sealed: list[RecordingSegment] = []
        for active in sorted(
            writer.active_segments(),
            key=lambda item: (item.camera_id, item.stream_type),
        ):
            if active.camera_id != camera_id:
                continue
            result = writer.seal_segment(camera_id, active.stream_type)
            if result is not None:
                sealed.append(result)
        return tuple(sealed)

    def _failed_migration(
        self,
        camera_id: str,
        *,
        from_node_id: str,
        from_epoch: int,
        reason: str | None,
        timestamp: float,
        to_node_id: str | None = None,
        outcome: MigrationOutcome = MigrationOutcome.FAILED,
        blocked_dimensions: tuple[str, ...] = (),
        degraded_reasons: tuple[str, ...] = (),
        degraded: bool = False,
        sealed_segments: tuple[RecordingSegment, ...] = (),
    ) -> CameraMigrationResult:
        result = CameraMigrationResult(
            camera_id=camera_id,
            from_node_id=from_node_id,
            to_node_id=to_node_id,
            from_epoch=from_epoch,
            to_epoch=None,
            outcome=outcome,
            reason=reason,
            blocked_dimensions=blocked_dimensions,
            degraded=degraded,
            degraded_reasons=degraded_reasons,
            sealed_segments=sealed_segments,
            attempted_at=timestamp,
            completed_at=timestamp,
        )
        self._record_migration_locked(result)
        return result

    def _record_migration_locked(self, result: CameraMigrationResult) -> None:
        self._connection.execute(
            """
            INSERT INTO scale_camera_migrations (
                camera_id, from_node_id, to_node_id, from_epoch, to_epoch,
                outcome, reason, blocked_dimensions_json, degraded,
                degraded_reasons_json, sealed_segments_json,
                attempted_at, completed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                result.camera_id,
                result.from_node_id,
                result.to_node_id,
                result.from_epoch,
                result.to_epoch,
                result.outcome.value,
                result.reason,
                json.dumps(list(result.blocked_dimensions)),
                int(result.degraded),
                json.dumps(list(result.degraded_reasons)),
                json.dumps(
                    [_segment_dict(segment) for segment in result.sealed_segments]
                ),
                result.attempted_at,
                result.completed_at,
            ),
        )
        self._connection.commit()

    def _migration_from_row(self, row: sqlite3.Row) -> CameraMigrationResult:
        raw_segments = json.loads(str(row["sealed_segments_json"]))
        sealed_segments = tuple(
            _segment_from_dict(cast(Mapping[str, Any], item))
            for item in raw_segments
            if isinstance(item, Mapping)
        )
        return CameraMigrationResult(
            camera_id=str(row["camera_id"]),
            from_node_id=str(row["from_node_id"]),
            to_node_id=None if row["to_node_id"] is None else str(row["to_node_id"]),
            from_epoch=int(row["from_epoch"]),
            to_epoch=None if row["to_epoch"] is None else int(row["to_epoch"]),
            outcome=MigrationOutcome(str(row["outcome"])),
            reason=None if row["reason"] is None else str(row["reason"]),
            blocked_dimensions=tuple(
                str(item) for item in json.loads(str(row["blocked_dimensions_json"]))
            ),
            degraded=bool(row["degraded"]),
            degraded_reasons=tuple(
                str(item) for item in json.loads(str(row["degraded_reasons_json"]))
            ),
            sealed_segments=sealed_segments,
            attempted_at=float(row["attempted_at"]),
            completed_at=float(row["completed_at"]),
        )

    def _upsert_interruption_locked(
        self,
        lease: CameraLease,
        *,
        reason: str,
        reassignable_at: float,
        timestamp: float,
    ) -> CameraInterruption:
        row = self._connection.execute(
            """
            SELECT * FROM scale_camera_interruptions
            WHERE camera_id = ? AND resolved_at IS NULL
            ORDER BY id DESC LIMIT 1
            """,
            (lease.camera_id,),
        ).fetchone()
        if row is not None:
            existing = self._interruption_from_row(row)
            if (
                existing.previous_node_id == lease.node_id
                and existing.previous_epoch == lease.epoch
            ):
                return existing
            self._connection.execute(
                """
                UPDATE scale_camera_interruptions
                SET resolved_at = ?
                WHERE id = ?
                """,
                (timestamp, existing.interruption_id),
            )
        cursor = self._connection.execute(
            """
            INSERT INTO scale_camera_interruptions (
                camera_id, site_id, previous_node_id, previous_epoch,
                reason, detected_at, lease_expires_at, grace_until,
                reassignable_at, advisories_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                lease.camera_id,
                lease.site_id,
                lease.node_id,
                lease.epoch,
                reason,
                timestamp,
                lease.expires_at,
                lease.grace_until,
                reassignable_at,
                json.dumps(list(_ADVISORIES)),
            ),
        )
        self._connection.commit()
        inserted = self._connection.execute(
            "SELECT * FROM scale_camera_interruptions WHERE id = ?",
            (cursor.lastrowid,),
        ).fetchone()
        if inserted is None:
            raise OwnershipError("failed to persist camera interruption")
        return self._interruption_from_row(cast(sqlite3.Row, inserted))

    def _interruption_from_row(self, row: sqlite3.Row) -> CameraInterruption:
        return CameraInterruption(
            interruption_id=int(row["id"]),
            camera_id=str(row["camera_id"]),
            site_id=str(row["site_id"]),
            previous_node_id=str(row["previous_node_id"]),
            previous_epoch=int(row["previous_epoch"]),
            reason=str(row["reason"]),
            detected_at=float(row["detected_at"]),
            lease_expires_at=float(row["lease_expires_at"]),
            grace_until=float(row["grace_until"]),
            reassignable_at=float(row["reassignable_at"]),
            advisories=tuple(
                str(item) for item in json.loads(str(row["advisories_json"]))
            ),
            resolved_at=(
                None if row["resolved_at"] is None else float(row["resolved_at"])
            ),
            assigned_node_id=(
                None
                if row["assigned_node_id"] is None
                else str(row["assigned_node_id"])
            ),
            assigned_epoch=(
                None if row["assigned_epoch"] is None else int(row["assigned_epoch"])
            ),
            reassignment_error=(
                None
                if row["reassignment_error"] is None
                else str(row["reassignment_error"])
            ),
        )

    def _load_migrated_cameras_locked(self, node_id: str) -> set[str]:
        rows = cast(
            list[sqlite3.Row],
            self._connection.execute(
                """
                SELECT DISTINCT camera_id FROM scale_camera_migrations
                WHERE from_node_id = ? AND outcome = ?
                """,
                (node_id, MigrationOutcome.MIGRATED.value),
            ).fetchall(),
        )
        return {str(row["camera_id"]) for row in rows}

    def _resolve_interruption_if_current_locked(
        self,
        lease: CameraLease,
        timestamp: float,
    ) -> None:
        rows = cast(
            list[sqlite3.Row],
            self._connection.execute(
                """
                SELECT * FROM scale_camera_interruptions
                WHERE camera_id = ? AND resolved_at IS NULL
                ORDER BY id DESC
                """,
                (lease.camera_id,),
            ).fetchall(),
        )
        for row in rows:
            existing = self._interruption_from_row(row)
            if (
                existing.previous_node_id == lease.node_id
                and existing.previous_epoch == lease.epoch
            ):
                self._mark_interruption_resolved_locked(
                    existing.interruption_id,
                    node_id=lease.node_id,
                    epoch=lease.epoch,
                    timestamp=timestamp,
                )

    def _mark_interruption_resolved_locked(
        self,
        interruption_id: int,
        *,
        node_id: str,
        epoch: int,
        timestamp: float,
    ) -> None:
        self._connection.execute(
            """
            UPDATE scale_camera_interruptions
            SET resolved_at = ?, assigned_node_id = ?, assigned_epoch = ?,
                reassignment_error = NULL
            WHERE id = ?
            """,
            (timestamp, node_id, epoch, interruption_id),
        )
        self._connection.commit()

    def _set_interruption_error_locked(
        self,
        interruption_id: int,
        error: str | None,
    ) -> None:
        self._connection.execute(
            """
            UPDATE scale_camera_interruptions
            SET reassignment_error = ?
            WHERE id = ?
            """,
            (error, interruption_id),
        )
        self._connection.commit()


def _optional_positive_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value
