"""Edge autonomous runtime loop, persistent outbox delivery, and status summaries.

The edge agent keeps local capture, analysis, recording, local events, snapshot
storage, and local media access running when the control plane is unreachable.
It persists event and index records in the outbox and delivers them idempotently
over the edge-initiated control connection after recovery.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
import logging
import math
import os
import threading
import time
import urllib.parse
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from myVision.scale.analysis_pool import AnalysisStage, AnalysisTask
from myVision.scale.desired_state import EdgeApplyResult, EdgeDesiredStateApplier
from myVision.scale.edge_connection import EdgeCommand, EdgeControlPlaneClient
from myVision.scale.edge_media_sync import (
    EDGE_MEDIA_SYNC_COMMAND,
    EdgeMediaMaintenance,
)
from myVision.scale.edge_protocol import (
    INGEST_ACK_MESSAGE,
    STATUS_ACK_MESSAGE,
    build_ingest_batch_message,
    build_status_summary_message,
)
from myVision.scale.edge_source import rewrite_desired_state_sources
from myVision.scale.edge_vectors import (
    EdgeVectorGenerator,
    EdgeVectorPublisher,
    InvalidEdgeVectorError,
)
from myVision.scale.local_media import LocalMediaServer, LocalSnapshotStore
from myVision.scale.local_state import LocalStateStore
from myVision.scale.media import MediaAccessPolicy, MediaLocation
from myVision.scale.node_registry import NodeRegistration
from myVision.scale.node_runtime import NodeRuntime
from myVision.scale.outbox import EventOutbox, OutboxError, OutboxOverflowPolicy
from myVision.scale.reconciler import LocalReconciler
from myVision.scale.recording import (
    RecordingSegment,
    RecordingSegmentState,
    RecordingWriter,
)
from myVision.scale.vector import ModelVersion
from myVision.scale.vector_backfill import BackfillEmbedder, BackfillEvent

DetectorCallback = Callable[[str, bytes, int], Any]

logger = logging.getLogger(__name__)


class EdgeAgentError(RuntimeError):
    """Base error for edge agent operation."""


class EdgeAgentClosedError(EdgeAgentError):
    """Raised when an operation uses a closed edge agent."""


class EdgeAgentNotStartedError(EdgeAgentError):
    """Raised when an operation requires a started edge agent."""


class InvalidEdgeAgentError(EdgeAgentError, ValueError):
    """Raised when edge agent configuration or input is invalid."""


@dataclass(frozen=True, slots=True)
class _TrackingOutcome:
    event_id: str | None
    snapshot_id: str | None
    detections: tuple[dict[str, Any], ...]


@dataclass(slots=True)
class EdgeFrameContext:
    """Internal frame context passed to runtime analysis workers."""

    camera_id: str
    frame_id: int
    timestamp: float
    duration: float
    data: bytes
    objects: tuple[dict[str, Any], ...] | None
    event_id: str | None
    recording_segment_id: str | None
    outcome: _TrackingOutcome | None = None


@dataclass(frozen=True, slots=True)
class EdgeFrameResult:
    """Result of processing one frame through the local autonomous pipeline."""

    camera_id: str
    frame_id: int
    timestamp: float
    recording_segment_id: str | None
    sealed_segment_ids: tuple[str, ...] = ()
    event_id: str | None = None
    snapshot_id: str | None = None
    detections: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "camera_id": self.camera_id,
            "frame_id": self.frame_id,
            "timestamp": self.timestamp,
            "recording_segment_id": self.recording_segment_id,
            "sealed_segment_ids": list(self.sealed_segment_ids),
            "event_id": self.event_id,
            "snapshot_id": self.snapshot_id,
            "detections": [dict(item) for item in self.detections],
        }


def _validate_text(value: Any, name: str, *, max_length: int = 256) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidEdgeAgentError(f"{name} must be a non-empty string")
    if len(value) > max_length or any(ch.isspace() for ch in value):
        raise InvalidEdgeAgentError(
            f"{name} must not contain whitespace and must be <= {max_length} chars"
        )
    return value


def _validate_non_empty(value: Any, name: str, *, max_length: int = 4096) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidEdgeAgentError(f"{name} must be a non-empty string")
    if len(value) > max_length:
        raise InvalidEdgeAgentError(f"{name} must be <= {max_length} chars")
    return value


def _validate_positive(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidEdgeAgentError(f"{name} must be a positive finite number")
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise InvalidEdgeAgentError(f"{name} must be a positive finite number")
    return result


def _validate_non_negative(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidEdgeAgentError(f"{name} must be a non-negative finite number")
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise InvalidEdgeAgentError(f"{name} must be a non-negative finite number")
    return result


def _validate_optional_positive_int(value: Any, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise InvalidEdgeAgentError(f"{name} must be a positive integer")
    return value


def _validate_optional_non_negative_int(value: Any, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InvalidEdgeAgentError(f"{name} must be a non-negative integer")
    return value


class EdgeAgent:
    """Local edge autonomy orchestrator.

    The agent owns the local state store, recording writer, snapshot store,
    local media server, persistent outbox, runtime worker pool, reconciler,
    desired-state applier, and optional edge-initiated control connection.
    Local frame processing is synchronous and continues regardless of whether
    the control plane is reachable.
    """

    def __init__(
        self,
        node_id: str,
        site_id: str,
        root_dir: str | Path,
        *,
        registration: NodeRegistration | None = None,
        detector: DetectorCallback | None = None,
        vector_embedder: BackfillEmbedder | None = None,
        vector_model: ModelVersion | None = None,
        clock: Callable[[], float] = time.time,
        epoch: int = 1,
        segment_seconds: float = 10.0,
        segment_bytes: int | None = None,
        snapshot_ttl: float | None = None,
        media_host: str = "127.0.0.1",
        media_port: int = 0,
        media_signing_key: str | bytes | None = None,
        access_policy: MediaAccessPolicy | None = None,
        start_media_server: bool = True,
        analysis_workers: int = 2,
        max_frame_slots: int = 64,
        max_total_frame_bytes: int = 64 * 1024 * 1024,
        max_frame_bytes: int = 8 * 1024 * 1024,
        outbox_max_records: int = 10000,
        outbox_max_bytes: int | None = None,
        outbox_overflow_policy: OutboxOverflowPolicy = OutboxOverflowPolicy.BACKPRESSURE,
        control_plane_url: str | None = None,
        transport: Any = None,
        reconnect_initial_delay: float = 0.5,
        reconnect_max_delay: float = 30.0,
        connect_timeout: float = 10.0,
        heartbeat_interval: float = 15.0,
        status_interval: float = 5.0,
        batch_size: int = 100,
        ack_timeout: float = 5.0,
        headers: Mapping[str, str] | None = None,
        public_base_url: str | None = None,
        capture_manager: Any | None = None,
        detector_pool: Any | None = None,
        semantic_runtime: Any | None = None,
    ) -> None:
        self._node_id = _validate_text(node_id, "node_id", max_length=64)
        self._site_id = _validate_text(site_id, "site_id", max_length=64)
        if registration is not None:
            if not isinstance(registration, NodeRegistration):
                raise InvalidEdgeAgentError("registration must be a NodeRegistration")
            if registration.node_id != node_id:
                raise InvalidEdgeAgentError(
                    "registration node_id must match agent node_id"
                )
            self._registration = registration
        else:
            self._registration = NodeRegistration(node_id=node_id, site_id=site_id)
        if detector is not None and not callable(detector):
            raise InvalidEdgeAgentError("detector must be callable")
        if (vector_embedder is None) != (vector_model is None):
            raise InvalidEdgeAgentError(
                "vector_embedder and vector_model must be provided together"
            )
        self._vector_publisher: EdgeVectorPublisher | None = None
        if vector_embedder is not None and vector_model is not None:
            try:
                self._vector_publisher = EdgeVectorPublisher(
                    EdgeVectorGenerator(vector_embedder, vector_model),
                    node_id=self._node_id,
                )
            except InvalidEdgeVectorError as err:
                raise InvalidEdgeAgentError(str(err)) from err
        if not callable(clock):
            raise InvalidEdgeAgentError("clock must be callable")
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 0:
            raise InvalidEdgeAgentError("epoch must be a non-negative integer")
        if isinstance(segment_bytes, bool) or (
            segment_bytes is not None
            and (not isinstance(segment_bytes, int) or segment_bytes < 1)
        ):
            raise InvalidEdgeAgentError("segment_bytes must be at least 1")
        if media_port is not None and (
            isinstance(media_port, bool)
            or not isinstance(media_port, int)
            or media_port < 0
            or media_port > 65535
        ):
            raise InvalidEdgeAgentError("media_port must be between 0 and 65535")
        if not isinstance(start_media_server, bool):
            raise InvalidEdgeAgentError("start_media_server must be a boolean")
        for name, value in (
            ("analysis_workers", analysis_workers),
            ("max_frame_slots", max_frame_slots),
            ("max_total_frame_bytes", max_total_frame_bytes),
            ("max_frame_bytes", max_frame_bytes),
            ("outbox_max_records", outbox_max_records),
            ("batch_size", batch_size),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise InvalidEdgeAgentError(f"{name} must be a positive integer")
        if outbox_max_bytes is not None:
            if (
                isinstance(outbox_max_bytes, bool)
                or not isinstance(outbox_max_bytes, int)
                or outbox_max_bytes <= 0
            ):
                raise InvalidEdgeAgentError("outbox_max_bytes must be positive")
        if not isinstance(outbox_overflow_policy, OutboxOverflowPolicy):
            raise InvalidEdgeAgentError("outbox_overflow_policy is invalid")
        if control_plane_url is not None:
            _validate_non_empty(control_plane_url, "control_plane_url")
        if headers is not None and not isinstance(headers, Mapping):
            raise InvalidEdgeAgentError("headers must be a mapping")
        self._root_dir = Path(root_dir).expanduser().resolve()
        self._root_dir.mkdir(parents=True, exist_ok=True)
        self._detector = detector
        self._vector_model = vector_model
        self._detector_pool = detector_pool
        self._capture_manager = capture_manager
        self._semantic_runtime = semantic_runtime
        self._clock = clock
        self._segment_seconds = _validate_positive(segment_seconds, "segment_seconds")
        self._segment_bytes = segment_bytes
        self._snapshot_ttl = (
            None
            if snapshot_ttl is None
            else _validate_positive(snapshot_ttl, "snapshot_ttl")
        )
        self._media_host = _validate_non_empty(media_host, "media_host")
        self._media_port = int(media_port)
        self._media_signing_key = media_signing_key
        self._access_policy = access_policy
        self._start_media_server = start_media_server
        self._analysis_workers = analysis_workers
        self._max_frame_slots = max_frame_slots
        self._max_total_frame_bytes = max_total_frame_bytes
        self._max_frame_bytes = max_frame_bytes
        self._outbox_max_records = outbox_max_records
        self._outbox_max_bytes = outbox_max_bytes
        self._outbox_overflow_policy = outbox_overflow_policy
        self._control_plane_url = control_plane_url
        self._transport = transport
        self._reconnect_initial_delay = _validate_non_negative(
            reconnect_initial_delay, "reconnect_initial_delay"
        )
        self._reconnect_max_delay = _validate_positive(
            reconnect_max_delay, "reconnect_max_delay"
        )
        if self._reconnect_max_delay < self._reconnect_initial_delay:
            raise InvalidEdgeAgentError(
                "reconnect_max_delay must be at least reconnect_initial_delay"
            )
        self._connect_timeout = _validate_positive(connect_timeout, "connect_timeout")
        self._heartbeat_interval = _validate_positive(
            heartbeat_interval, "heartbeat_interval"
        )
        self._status_interval = _validate_positive(status_interval, "status_interval")
        self._batch_size = batch_size
        self._ack_timeout = _validate_positive(ack_timeout, "ack_timeout")
        self._headers = None if headers is None else dict(headers)

        self._lock = threading.RLock()
        self._started = False
        self._closed = False
        self._next_frame_ids: dict[str, int] = {}
        self._client: EdgeControlPlaneClient | None = None
        self._delivery_task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None
        self._pending_acks: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._online = False
        self._recovery: dict[str, Any] = {
            "connected_transitions": 0,
            "flushes": 0,
            "batches_sent": 0,
            "records_acknowledged": 0,
            "status_summaries_sent": 0,
            "last_recovery_at": None,
            "last_status_at": None,
            "last_status_ack_at": None,
            "last_batch_id": None,
            "last_error": None,
        }
        self._outbox = EventOutbox(
            self._root_dir / "outbox.sqlite3",
            clock=clock,
            max_records=outbox_max_records,
            max_bytes=outbox_max_bytes,
            overflow_policy=outbox_overflow_policy,
        )
        self._state_store = LocalStateStore(
            self._root_dir / "local-state.sqlite3", clock=clock
        )
        self._writer = RecordingWriter(
            node_id,
            epoch,
            self._root_dir / "recordings",
            segment_seconds=segment_seconds,
            segment_bytes=segment_bytes,
            clock=clock,
        )
        self._snapshots = LocalSnapshotStore(self._root_dir / "snapshots", clock=clock)
        self._media_maintenance = EdgeMediaMaintenance(
            node_id=node_id,
            recordings=self._writer,
            snapshots=self._snapshots,
            state_store=self._state_store,
            outbox=self._outbox,
            clock=clock,
        )
        try:
            self._media = LocalMediaServer(
                node_id,
                segments=self._writer.index,
                recordings_root=self._writer.root_dir,
                snapshots=self._snapshots,
                host=self._media_host,
                port=self._media_port,
                access_policy=access_policy,
                signing_key=media_signing_key,
                public_base_url=public_base_url,
                clock=clock,
            )
            self._runtime = NodeRuntime(
                node_id,
                handler=self._handle_analysis,
                analysis_workers=analysis_workers,
                max_frame_slots=max_frame_slots,
                max_total_frame_bytes=max_total_frame_bytes,
                max_frame_bytes=max_frame_bytes,
                name=f"edge-agent-{node_id}",
            )
            self._reconciler = LocalReconciler(
                node_id,
                state_store=self._state_store,
                add_camera=self._add_camera,
                update_camera=self._update_camera,
                remove_camera=self._remove_camera,
                clock=clock,
            )
            self._applier = EdgeDesiredStateApplier(
                node_id, self._root_dir / "desired-state.sqlite3", clock=clock
            )
        except BaseException:
            self._outbox.close()
            self._state_store.close()
            self._writer.close()
            self._snapshots.close()
            raise

    @property
    def node_id(self) -> str:
        return self._node_id

    @property
    def site_id(self) -> str:
        return self._site_id

    @property
    def root_dir(self) -> Path:
        return self._root_dir

    @property
    def registration(self) -> NodeRegistration:
        return self._registration

    @property
    def started(self) -> bool:
        return self._started

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def state_store(self) -> LocalStateStore:
        return self._state_store

    @property
    def outbox(self) -> EventOutbox:
        return self._outbox

    @property
    def recording_writer(self) -> RecordingWriter:
        return self._writer

    @property
    def snapshots(self) -> LocalSnapshotStore:
        return self._snapshots

    @property
    def media_server(self) -> LocalMediaServer:
        return self._media

    @property
    def media_maintenance(self) -> EdgeMediaMaintenance:
        return self._media_maintenance

    @property
    def runtime(self) -> NodeRuntime:
        return self._runtime

    @property
    def reconciler(self) -> LocalReconciler:
        return self._reconciler

    @property
    def desired_state_applier(self) -> EdgeDesiredStateApplier:
        return self._applier

    @property
    def client(self) -> EdgeControlPlaneClient | None:
        return self._client

    @property
    def vector_publisher(self) -> EdgeVectorPublisher | None:
        return self._vector_publisher

    @property
    def media_base_url(self) -> str | None:
        if not self._media.started:
            return None
        return self._media.base_url

    def _ensure_open(self) -> None:
        if self._closed:
            raise EdgeAgentClosedError("edge agent is closed")

    def _ensure_started(self) -> None:
        self._ensure_open()
        if not self._started:
            raise EdgeAgentNotStartedError("edge agent is not started")

    def start(self) -> EdgeAgent:
        """Start local media and restore the latest persisted camera config."""
        with self._lock:
            self._ensure_open()
            if self._started:
                return self
            if self._start_media_server and not self._media.started:
                self._media.start()
            self._reconciler.restore_persisted()
            self._started = True
            self._recover_sealed_recordings()
            capture_manager = self._capture_manager
            if capture_manager is not None:
                try:
                    capture_manager.start()
                except Exception as err:
                    logger.warning("Failed to start edge capture manager: %s", err)
                    self._safe_record_failure(f"capture start failed: {err}")
        return self

    def _recover_sealed_recordings(self) -> None:
        for segment in self._writer.index.list_segments(
            state=RecordingSegmentState.SEALED
        ):
            self._enqueue_recording(segment)

    def _add_camera(self, spec: Any) -> None:
        self._runtime.add_camera(spec.camera_id)
        self._configure_camera_dependencies(spec.camera_id, spec.config, update=False)

    def _update_camera(self, current: Any, previous: Any) -> None:
        if current.camera_id not in self._runtime.cameras:
            self._runtime.add_camera(current.camera_id)
        if current.config != previous.config:
            self._configure_camera_dependencies(
                current.camera_id, current.config, update=True
            )

    def _configure_camera_dependencies(
        self,
        camera_id: str,
        camera_config: Mapping[str, Any],
        *,
        update: bool,
    ) -> None:
        capture_manager = self._capture_manager
        if capture_manager is not None:
            try:
                if update and hasattr(capture_manager, "update_camera"):
                    capture_manager.update_camera(camera_id, camera_config)
                else:
                    capture_manager.add_camera(camera_id, camera_config)
            except Exception as err:
                logger.warning(
                    "Failed to configure edge capture for %s: %s", camera_id, err
                )
        semantic_runtime = self._semantic_runtime
        if semantic_runtime is not None and hasattr(
            semantic_runtime, "configure_camera"
        ):
            try:
                semantic_runtime.configure_camera(camera_id, camera_config)
            except Exception as err:
                logger.warning(
                    "Failed to configure edge semantic runtime for %s: %s",
                    camera_id,
                    err,
                )

    def _remove_camera(self, previous: Any) -> None:
        camera_id = previous.camera_id
        capture_manager = self._capture_manager
        if capture_manager is not None:
            try:
                capture_manager.remove_camera(camera_id)
            except Exception as err:
                logger.warning(
                    "Failed to remove edge capture for %s: %s", camera_id, err
                )
        semantic_runtime = self._semantic_runtime
        if semantic_runtime is not None:
            remove_semantic_camera = getattr(semantic_runtime, "remove_camera", None)
            if callable(remove_semantic_camera):
                try:
                    remove_semantic_camera(camera_id)
                except Exception as err:
                    logger.warning(
                        "Failed to remove edge semantic config for %s: %s",
                        camera_id,
                        err,
                    )
        try:
            sealed = self._writer.seal_segment(
                camera_id, "main", end_time=self._clock()
            )
        except Exception as err:
            self._safe_record_failure(f"remove camera seal failed: {err}")
            sealed = None
        if sealed is not None:
            self._enqueue_recording(sealed)
        if camera_id in self._runtime.cameras:
            self._runtime.remove_camera(camera_id)

    def apply_desired_state(self, payload: Mapping[str, Any]) -> EdgeApplyResult:
        self._ensure_started()

        def apply_reconciled(desired: dict[str, Any]) -> None:
            self._reconciler.reconcile(desired)

        return self._applier.apply(payload, apply_callback=apply_reconciled)

    def _media_uri(self, path: str) -> str:
        if self._media.started:
            return f"{self._media.base_url}{path}"
        return f"edge://{self._node_id}{path}"

    def _recording_index_payload(self, segment: RecordingSegment) -> dict[str, Any]:
        quoted = urllib.parse.quote(segment.segment_id, safe="")
        state = (
            segment.state.value
            if isinstance(segment.state, RecordingSegmentState)
            else str(segment.state)
        )
        return {
            "segment_id": segment.segment_id,
            "media_id": f"recording:{segment.segment_id}",
            "camera_id": segment.camera_id,
            "stream_type": segment.stream_type,
            "node_id": segment.owner_node_id,
            "owner_node_id": segment.owner_node_id,
            "epoch": segment.epoch,
            "sequence": segment.sequence,
            "path": segment.path,
            "state": state,
            "start_time": segment.start_time,
            "end_time": segment.end_time,
            "duration": segment.duration,
            "size_bytes": segment.size_bytes,
            "frame_count": segment.frame_count,
            "first_frame_id": segment.first_frame_id,
            "last_frame_id": segment.last_frame_id,
            "created_at": segment.created_at,
            "updated_at": segment.updated_at,
            "available": True,
            "uri": self._media_uri(f"/media/recordings/{quoted}"),
        }

    def _snapshot_index_payload(self, snapshot: Any, event_id: str) -> dict[str, Any]:
        quoted = urllib.parse.quote(snapshot.snapshot_id, safe="")
        return {
            "snapshot_id": snapshot.snapshot_id,
            "media_id": f"snapshot:{snapshot.snapshot_id}",
            "event_id": event_id,
            "camera_id": snapshot.camera_id,
            "node_id": self._node_id,
            "kind": "snapshot",
            "path": snapshot.path,
            "content_type": snapshot.content_type,
            "size_bytes": snapshot.size_bytes,
            "created_at": snapshot.created_at,
            "width": snapshot.width,
            "height": snapshot.height,
            "expires_at": snapshot.expires_at,
            "available": True,
            "uri": self._media_uri(f"/media/snapshots/{quoted}"),
        }

    def _safe_record_failure(
        self, message: str, *, sequence: int | None = None
    ) -> None:
        text = " ".join(str(message).split())
        if not text:
            text = "unknown delivery error"
        text = "".join(ch for ch in text if ch.isprintable())[:1024] or "error"
        try:
            self._outbox.record_failure(text, sequence=sequence, now=self._clock())
        except OutboxError:
            return

    def _enqueue_once(
        self,
        kind: str,
        payload: Mapping[str, Any],
        *,
        item_id: str,
        idempotency_key: str,
        priority: int,
    ) -> bool:
        marker = idempotency_key
        try:
            if self._state_store.get_state_entry("outbox_enqueued", marker) is not None:
                return False
        except Exception:
            pass
        try:
            self._outbox.enqueue(
                kind,
                payload,
                item_id=item_id,
                idempotency_key=idempotency_key,
                priority=priority,
                now=self._clock(),
                wait_timeout=0.0,
            )
        except OutboxError as err:
            self._safe_record_failure(f"outbox enqueue failed: {err}")
            return False
        self._state_store.put_state(
            "outbox_enqueued", marker, {"kind": kind, "item_id": item_id}
        )
        return True

    def _enqueue_recording(self, segment: RecordingSegment) -> bool:
        payload = self._recording_index_payload(segment)
        return self._enqueue_once(
            "recording_index",
            payload,
            item_id=segment.segment_id,
            idempotency_key=f"recording_index:{segment.segment_id}",
            priority=5,
        )

    def seal_recordings(
        self, *, end_time: float | None = None
    ) -> tuple[RecordingSegment, ...]:
        """Seal all active recording segments and enqueue their indexes."""
        self._ensure_open()
        sealed = self._writer.seal_all(end_time=end_time)
        for segment in sealed:
            self._enqueue_recording(segment)
        return sealed

    def seal_camera_recordings(
        self,
        camera_id: str,
        *,
        stream_type: str = "main",
        end_time: float | None = None,
    ) -> RecordingSegment | None:
        self._ensure_open()
        sealed = self._writer.seal_segment(camera_id, stream_type, end_time=end_time)
        if sealed is not None:
            self._enqueue_recording(sealed)
        return sealed

    def adopt_recording_segment(
        self,
        camera_id: str,
        source_path: str | os.PathLike[str],
        *,
        start_time: float,
        end_time: float,
        stream_type: str = "main",
        frame_count: int = 0,
        first_frame_id: int | None = None,
        last_frame_id: int | None = None,
    ) -> RecordingSegment:
        """Adopt an externally finalized recording segment into the index."""
        self._ensure_started()
        camera_id = _validate_text(camera_id, "camera_id", max_length=64)
        segment = self._writer.adopt_segment_file(
            camera_id,
            source_path,
            start_time=start_time,
            end_time=end_time,
            stream_type=stream_type,
            frame_count=frame_count,
            first_frame_id=first_frame_id,
            last_frame_id=last_frame_id,
        )
        self._enqueue_recording(segment)
        return segment

    def handle_capture_frame(
        self, camera_id: str, data: bytes, timestamp: float
    ) -> EdgeFrameResult | None:
        """Process a captured JPEG frame without appending it to a recording."""
        if self._closed:
            return None
        try:
            return self.process_frame(
                camera_id,
                data,
                timestamp=timestamp,
                append_recording=False,
            )
        except Exception as err:
            logger.debug("Edge capture frame skipped for %s: %s", camera_id, err)
            raise

    def handle_capture_segment(
        self,
        camera_id: str,
        source_path: str | os.PathLike[str],
        start_time: float,
        end_time: float,
    ) -> RecordingSegment | None:
        """Adopt a finalized ffmpeg segment produced by edge capture."""
        if self._closed:
            return None
        try:
            return self.adopt_recording_segment(
                camera_id,
                source_path,
                start_time=start_time,
                end_time=end_time,
            )
        except Exception as err:
            logger.debug(
                "Edge capture segment adoption skipped for %s: %s", camera_id, err
            )
            raise

    def process_frame(
        self,
        camera_id: str,
        data: bytes,
        *,
        timestamp: float | None = None,
        duration: float = 0.0,
        frame_id: int | None = None,
        objects: Sequence[Mapping[str, Any]] | None = None,
        event_id: str | None = None,
        append_recording: bool = True,
    ) -> EdgeFrameResult:
        """Record a frame and run local detection/event creation.

        Processing continues even when the control plane connection is down.
        Metadata generated by this path is stored persistently in the outbox.
        """
        self._ensure_started()
        camera_id = _validate_text(camera_id, "camera_id", max_length=64)
        if camera_id not in self._reconciler.running_cameras:
            raise EdgeAgentError(f"camera is not assigned to this node: {camera_id}")
        if not isinstance(data, bytes) or not data:
            raise InvalidEdgeAgentError("data must be non-empty bytes")
        resolved_timestamp = float(self._clock()) if timestamp is None else timestamp
        if isinstance(resolved_timestamp, bool) or not isinstance(
            resolved_timestamp, (int, float)
        ):
            raise InvalidEdgeAgentError("timestamp must be a finite number")
        resolved_timestamp = float(resolved_timestamp)
        if not math.isfinite(resolved_timestamp) or resolved_timestamp < 0:
            raise InvalidEdgeAgentError(
                "timestamp must be a non-negative finite number"
            )
        resolved_duration = _validate_non_negative(duration, "duration")
        if frame_id is None:
            resolved_frame_id = self._next_frame_ids.get(camera_id, 1)
            self._next_frame_ids[camera_id] = resolved_frame_id + 1
        else:
            if (
                isinstance(frame_id, bool)
                or not isinstance(frame_id, int)
                or frame_id < 0
            ):
                raise InvalidEdgeAgentError("frame_id must be a non-negative integer")
            resolved_frame_id = frame_id
            current_next = self._next_frame_ids.get(camera_id, 1)
            self._next_frame_ids[camera_id] = max(current_next, frame_id + 1)
        if event_id is not None:
            event_id = _validate_text(event_id, "event_id", max_length=100)
        if not isinstance(append_recording, bool):
            raise InvalidEdgeAgentError("append_recording must be a boolean")
        normalized_objects: tuple[dict[str, Any], ...] | None = None
        if objects is not None:
            normalized_objects = self._normalize_detections(objects)

        sealed_ids: list[str] = []
        recording_segment_id: str | None = None
        if append_recording:
            previous_active = self._writer.active_segment(camera_id, "main")
            segment = self._writer.append_chunk(
                camera_id,
                data,
                timestamp=resolved_timestamp,
                duration=resolved_duration,
                frame_id=resolved_frame_id,
                stream_type="main",
            )
            recording_segment_id = segment.segment_id
            if (
                previous_active is not None
                and previous_active.segment_id != segment.segment_id
            ):
                previous_sealed = self._writer.index.get(previous_active.segment_id)
                if previous_sealed is not None:
                    self._enqueue_recording(previous_sealed)
                    sealed_ids.append(previous_sealed.segment_id)
        context = EdgeFrameContext(
            camera_id=camera_id,
            frame_id=resolved_frame_id,
            timestamp=resolved_timestamp,
            duration=resolved_duration,
            data=bytes(data),
            objects=normalized_objects,
            event_id=event_id,
            recording_segment_id=recording_segment_id,
        )
        submission = self._runtime.submit_frame(
            camera_id,
            data,
            frame_id=resolved_frame_id,
            task_payload=context,
        )
        submission.tracking.result()
        outcome = context.outcome
        if outcome is None:
            raise EdgeAgentError("analysis did not produce an outcome")
        return EdgeFrameResult(
            camera_id=camera_id,
            frame_id=resolved_frame_id,
            timestamp=resolved_timestamp,
            recording_segment_id=recording_segment_id,
            sealed_segment_ids=tuple(sealed_ids),
            event_id=outcome.event_id,
            snapshot_id=outcome.snapshot_id,
            detections=outcome.detections,
        )

    def _normalize_detections(self, value: Any) -> tuple[dict[str, Any], ...]:
        if value is None or value is False:
            return ()
        if value is True:
            value = [{"label": "object"}]
        if isinstance(value, Mapping):
            if "objects" in value or "detections" in value:
                value = value.get("objects", value.get("detections"))
            elif any(k in value for k in ("label", "class", "name")):
                value = [value]
        if isinstance(value, (str, bytes)) or value is None:
            raise EdgeAgentError("detector returned an invalid result")
        if not isinstance(value, Sequence):
            raise EdgeAgentError("detector result must be a sequence of mappings")
        result: list[dict[str, Any]] = []
        for item in value:
            if not isinstance(item, Mapping):
                raise EdgeAgentError("detection entries must be mappings")
            normalized = copy.deepcopy(dict(item))
            try:
                json.dumps(normalized, allow_nan=False)
            except (TypeError, ValueError) as err:
                raise EdgeAgentError(
                    "detection entries must be JSON serializable"
                ) from err
            result.append(normalized)
        return tuple(result)

    def _handle_analysis(self, task: AnalysisTask) -> None:
        if task.stage != AnalysisStage.TRACKING:
            return
        context = task.payload
        if not isinstance(context, EdgeFrameContext):
            raise EdgeAgentError("analysis task is missing edge frame context")
        if context.objects is not None:
            detections = context.objects
        elif self._detector is not None:
            detections = self._normalize_detections(
                self._detector(context.camera_id, context.data, context.frame_id)
            )
        elif self._detector_pool is not None:
            try:
                detections = self._normalize_detections(
                    self._detector_pool.detect(
                        context.camera_id, context.data, context.frame_id
                    )
                )
            except Exception as err:
                logger.warning(
                    "Edge detector pool failed for %s: %s", context.camera_id, err
                )
                self._safe_record_failure(f"edge detector failed: {err}")
                detections = ()
        else:
            detections = ()
        if not detections:
            context.outcome = _TrackingOutcome(
                event_id=None, snapshot_id=None, detections=()
            )
            return
        event_id = context.event_id or f"evt-{uuid.uuid4().hex}"
        snapshot_id = f"snap-{uuid.uuid4().hex}"
        created_at = self._clock()
        label = "object"
        first = detections[0]
        for key in ("label", "class", "name"):
            candidate = first.get(key)
            if isinstance(candidate, str) and candidate.strip():
                label = candidate.strip()
                break
        description = self._event_description(detections)
        event_payload: dict[str, Any] = {
            "event_id": event_id,
            "camera_id": context.camera_id,
            "node_id": self._node_id,
            "site_id": self._site_id,
            "label": label,
            "objects": [dict(item) for item in detections],
            "start_time": context.timestamp,
            "end_time": context.timestamp + context.duration,
            "frame_id": context.frame_id,
            "snapshot_id": snapshot_id,
            "recording_segment_id": context.recording_segment_id,
            "created_at": created_at,
        }
        event_payload.update(
            self._evaluate_event_semantics(context, event_id, description)
        )
        self._state_store.put_state("events", event_id, event_payload)
        snapshot = self._snapshots.save_snapshot(
            context.camera_id,
            context.data,
            snapshot_id=snapshot_id,
            event_id=event_id,
            created_at=context.timestamp,
            expires_at=(
                None
                if self._snapshot_ttl is None
                else context.timestamp + self._snapshot_ttl
            ),
        )
        self._enqueue_once(
            "event",
            event_payload,
            item_id=event_id,
            idempotency_key=f"event:{event_id}",
            priority=10,
        )
        snapshot_payload = self._snapshot_index_payload(snapshot, event_id)
        self._enqueue_once(
            "snapshot_index",
            snapshot_payload,
            item_id=snapshot_id,
            idempotency_key=f"snapshot_index:{snapshot_id}",
            priority=5,
        )
        if self._vector_publisher is not None:
            try:
                vector_event = BackfillEvent(
                    event_id=event_id,
                    camera_id=context.camera_id,
                    site_id=self._site_id,
                    start_time=context.timestamp,
                    label=label,
                    thumbnail=context.data,
                    description=description,
                )
                self._vector_publisher.publish(vector_event, self._enqueue_once)
            except Exception as err:
                self._safe_record_failure(f"edge vector generation failed: {err}")
        context.outcome = _TrackingOutcome(
            event_id=event_id, snapshot_id=snapshot_id, detections=detections
        )

    def _evaluate_event_semantics(
        self,
        context: EdgeFrameContext,
        event_id: str,
        description: str,
    ) -> dict[str, Any]:
        runtime = self._semantic_runtime
        if runtime is None:
            return {}
        metadata: dict[str, Any] = {}
        if hasattr(runtime, "evaluate_event"):
            try:
                matches = runtime.evaluate_event(
                    event_id,
                    context.camera_id,
                    thumbnail=context.data,
                    description=description,
                    model=self._vector_model or getattr(runtime, "model_version", None),
                )
            except Exception as err:
                logger.warning(
                    "Edge semantic trigger evaluation failed for %s: %s",
                    context.camera_id,
                    err,
                )
                matches = ()
            serialized = [
                match.to_dict() if hasattr(match, "to_dict") else dict(match)
                for match in matches or ()
            ]
            if serialized:
                metadata["trigger_matches"] = serialized
        if hasattr(runtime, "match_faces"):
            try:
                face_matches = runtime.match_faces(
                    context.data, camera_id=context.camera_id
                )
            except Exception as err:
                logger.warning(
                    "Edge face matching failed for %s: %s",
                    context.camera_id,
                    err,
                )
                face_matches = ()
            serialized_faces = [
                match.to_dict() if hasattr(match, "to_dict") else dict(match)
                for match in face_matches or ()
            ]
            if serialized_faces:
                metadata["face_matches"] = serialized_faces
        return metadata

    @staticmethod
    def _event_description(
        detections: Sequence[Mapping[str, Any]],
    ) -> str:
        for detection in detections:
            for key in ("description", "summary", "text", "prompt", "caption"):
                candidate = detection.get(key)
                if isinstance(candidate, str) and candidate.strip():
                    return candidate.strip()
        return ""

    def list_local_events(
        self,
        *,
        camera_id: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        self._ensure_open()
        if camera_id is not None:
            camera_id = _validate_text(camera_id, "camera_id", max_length=64)
        limit = _validate_optional_positive_int(limit, "limit")
        events = [
            copy.deepcopy(entry.value)
            for entry in self._state_store.list_state("events")
            if isinstance(entry.value, dict)
        ]
        if camera_id is not None:
            events = [event for event in events if event.get("camera_id") == camera_id]
        events.sort(
            key=lambda item: (
                float(item.get("start_time", 0.0)),
                str(item.get("event_id", "")),
            )
        )
        if limit is not None:
            events = events[:limit]
        return events

    def get_local_event(self, event_id: str) -> dict[str, Any] | None:
        self._ensure_open()
        event_id = _validate_text(event_id, "event_id", max_length=100)
        value = self._state_store.get_state("events", event_id)
        return copy.deepcopy(value) if isinstance(value, dict) else None

    def media_location(
        self, kind: str, media_id: str, *, subject: str | None = None
    ) -> MediaLocation:
        self._ensure_open()
        return self._media.query_location(kind, media_id, subject=subject)

    def _build_status_summary(self) -> dict[str, Any]:
        client = self._client
        online = bool(client is not None and client.connected and client.registered)
        connection_stats = client.stats.to_dict() if client is not None else None
        reconciler_status = self._reconciler.status().to_dict()
        runtime_resources = dataclasses.asdict(self._runtime.resources())
        analysis_stats = dataclasses.asdict(self._runtime.analysis_pool.stats())
        frame_stats = dataclasses.asdict(self._runtime.frame_pool.stats())
        runtime_snapshot = {
            "cameras": list(self._runtime.cameras),
            "resources": runtime_resources,
            "analysis_pool": analysis_stats,
            "frame_pool": frame_stats,
        }
        outbox_metrics = self._outbox.metrics().to_dict()
        capture_status: dict[str, Any] | None = None
        capture_stats: Mapping[str, Any] = {}
        if self._capture_manager is not None:
            try:
                capture_status = self._capture_manager.status()
                raw_capture_stats = capture_status.get("stats", {})
                if isinstance(raw_capture_stats, Mapping):
                    capture_stats = raw_capture_stats
            except Exception as err:
                capture_status = {
                    "error": " ".join(str(err).split())[:512],
                }
        detector_status: dict[str, Any] | None = None
        if self._detector_pool is not None:
            try:
                detector_stats = self._detector_pool.stats()
                detector_status = (
                    dataclasses.asdict(detector_stats)
                    if dataclasses.is_dataclass(detector_stats)
                    else detector_stats
                )
            except Exception as err:
                detector_status = {"error": " ".join(str(err).split())[:512]}
        semantic_status: dict[str, Any] | None = None
        if self._semantic_runtime is not None and hasattr(
            self._semantic_runtime, "stats"
        ):
            try:
                semantic_status = self._semantic_runtime.stats()
            except Exception as err:
                semantic_status = {"error": " ".join(str(err).split())[:512]}
        degraded_reasons: list[str] = []
        outbox_pending = int(outbox_metrics["pending_count"])
        outbox_max = int(outbox_metrics["max_records"])
        if (
            int(outbox_metrics["backpressure_total"]) > 0
            or int(outbox_metrics["dropped_total"]) > 0
            or (outbox_max > 0 and outbox_pending >= outbox_max)
        ):
            degraded_reasons.append("event_outbox_backpressure")
        if int(frame_stats.get("frames_dropped", 0)) > 0:
            degraded_reasons.append("frame_backpressure")
        try:
            if int(capture_stats.get("frames_dropped", 0) or 0) > 0:
                degraded_reasons.append("capture_frame_backpressure")
            capture_errors = int(capture_stats.get("frame_errors", 0) or 0) + int(
                capture_stats.get("segment_errors", 0) or 0
            )
            if capture_errors > 0:
                degraded_reasons.append("capture_errors")
        except (TypeError, ValueError):
            pass
        drop_counters = {
            "outbox_dropped": int(outbox_metrics["dropped_total"]),
            "outbox_failures": int(outbox_metrics["failure_total"]),
            "outbox_backpressure": int(outbox_metrics["backpressure_total"]),
            "frames_dropped": int(frame_stats.get("frames_dropped", 0)),
            "analysis_failures": int(analysis_stats.get("failed_tasks", 0)),
        }
        if capture_stats:
            try:
                drop_counters["capture_frames_dropped"] = int(
                    capture_stats.get("frames_dropped", 0) or 0
                )
            except (TypeError, ValueError):
                pass
        backpressure = {
            "active": bool(degraded_reasons),
            "state": "backpressure" if degraded_reasons else "normal",
            "reasons": list(degraded_reasons),
            "event_outbox": {
                "pending_count": outbox_pending,
                "max_records": outbox_max,
                "backpressure_total": int(outbox_metrics["backpressure_total"]),
                "dropped_total": int(outbox_metrics["dropped_total"]),
            },
            "frame_pool": {
                "frames_dropped": int(frame_stats.get("frames_dropped", 0)),
                "peak_active_slots": int(frame_stats.get("peak_active_slots", 0)),
            },
        }
        segments = self._writer.index.list_segments()
        active_count = sum(
            1 for item in segments if item.state == RecordingSegmentState.ACTIVE
        )
        sealed_count = len(segments) - active_count
        events = list(self._state_store.list_state("events"))
        snapshots = self._snapshots.list_snapshots()
        summary = {
            "node_id": self._node_id,
            "site_id": self._site_id,
            "generated_at": self._clock(),
            "online": online,
            "connection_state": "online" if online else "offline",
            "connection": connection_stats,
            "reconciler": reconciler_status,
            "desired_state": self._applier.status().to_dict(),
            "applied_desired_version": self._applier.applied_version,
            "running_cameras": list(self._reconciler.running_cameras),
            "runtime": runtime_snapshot,
            "recordings": {
                "active": active_count,
                "sealed": sealed_count,
                "total": len(segments),
            },
            "snapshots": {"count": len(snapshots)},
            "local_events": {"count": len(events)},
            "outbox": outbox_metrics,
            "degraded": bool(degraded_reasons),
            "degraded_reasons": degraded_reasons,
            "backpressure": backpressure,
            "drop_counters": drop_counters,
            "recovery": copy.deepcopy(self._recovery),
            "media": {
                "started": self._media.started,
                "base_url": self._media.base_url if self._media.started else None,
                "host": self._media.host,
                "port": self._media.port,
            },
        }
        if capture_status is not None:
            summary["capture"] = capture_status
        if detector_status is not None:
            summary["detector"] = detector_status
        if semantic_status is not None:
            summary["semantic"] = semantic_status
        return summary

    def status_summary(self, *, persist: bool = True) -> dict[str, Any]:
        self._ensure_open()
        summary = self._build_status_summary()
        if persist:
            self._state_store.put_state("status", "summary", summary)
        return summary

    async def connect(
        self, *, control_plane_url: str | None = None
    ) -> EdgeControlPlaneClient:
        """Start the outbound control connection and recovery delivery loop."""
        self._ensure_started()
        url = control_plane_url or self._control_plane_url
        if not url:
            raise InvalidEdgeAgentError("control_plane_url is required")
        if self._client is not None:
            if self._client.running:
                return self._client
            if self._client.closed:
                raise EdgeAgentClosedError("edge control plane client is closed")
        client = EdgeControlPlaneClient(
            url,
            self._registration,
            applier=self._applier,
            reconciler=self._reconciler,
            command_handler=self._handle_edge_command,
            desired_state_transform=lambda payload: rewrite_desired_state_sources(
                payload, url
            ),
            message_handler=self._handle_control_message,
            heartbeat_interval=self._heartbeat_interval,
            reconnect_initial_delay=self._reconnect_initial_delay,
            reconnect_max_delay=self._reconnect_max_delay,
            connect_timeout=self._connect_timeout,
            transport=self._transport,
            headers=self._headers,
            clock=self._clock,
        )
        self._client = client
        self._control_plane_url = url
        self._stop_event = asyncio.Event()
        client.start()
        self._delivery_task = asyncio.create_task(
            self._delivery_loop(), name=f"edge-agent-delivery-{self._node_id}"
        )
        return client

    async def start_connection(
        self, *, control_plane_url: str | None = None
    ) -> EdgeControlPlaneClient:
        return await self.connect(control_plane_url=control_plane_url)

    async def _handle_edge_command(self, command: EdgeCommand) -> Mapping[str, Any]:
        self._ensure_open()
        if command.name != EDGE_MEDIA_SYNC_COMMAND:
            raise ValueError(f"unsupported edge command: {command.name}")
        return await asyncio.to_thread(self._media_maintenance.handle_command, command)

    async def _handle_control_message(self, message: dict[str, Any]) -> None:
        msg_node = message.get("node_id")
        if isinstance(msg_node, str) and msg_node != self._node_id:
            return
        msg_type = message.get("type")
        if msg_type == INGEST_ACK_MESSAGE:
            batch_id = message.get("batch_id")
            if not isinstance(batch_id, str):
                return
            future = self._pending_acks.get(batch_id)
            if future is not None and not future.done():
                future.set_result(copy.deepcopy(dict(message)))
        elif msg_type == STATUS_ACK_MESSAGE:
            self._recovery["last_status_ack_at"] = self._clock()

    async def _delivery_loop(self) -> None:
        try:
            while not self._closed:
                client = self._client
                online = bool(
                    client is not None and client.connected and client.registered
                )
                if online:
                    became_online = not self._online
                    if became_online:
                        self._online = True
                        self._recovery["connected_transitions"] = (
                            int(self._recovery["connected_transitions"]) + 1
                        )
                        self._recovery["last_recovery_at"] = self._clock()
                    try:
                        await self.flush_outbox()
                        last_status = self._recovery["last_status_at"]
                        now = self._clock()
                        if (
                            became_online
                            or last_status is None
                            or now - float(last_status) >= self._status_interval
                        ):
                            await self.send_status_summary()
                    except Exception as err:
                        self._recovery["last_error"] = " ".join(str(err).split())[:512]
                else:
                    self._online = False
                timeout = min(0.1, self._status_interval) if online else 0.02
                stop_event = self._stop_event
                if stop_event is not None:
                    try:
                        await asyncio.wait_for(stop_event.wait(), timeout=timeout)
                        break
                    except TimeoutError:
                        pass
                else:
                    await asyncio.sleep(timeout)
        except asyncio.CancelledError:
            raise

    async def flush_outbox(self, *, max_batches: int | None = None) -> dict[str, Any]:
        """Send pending outbox records in batches and acknowledge after ack."""
        self._ensure_open()
        max_batches = _validate_optional_positive_int(max_batches, "max_batches")
        client = self._client
        summary: dict[str, Any] = {
            "sent_batches": 0,
            "acknowledged_records": 0,
            "pending_count": self._outbox.metrics().pending_count,
            "last_error": None,
        }
        if client is None or not client.connected or not client.registered:
            return summary
        batches = 0
        while max_batches is None or batches < max_batches:
            records = self._outbox.next_batch(limit=self._batch_size)
            if not records:
                break
            batch_id = f"batch-{uuid.uuid4().hex}"
            sent_at = self._clock()
            message = build_ingest_batch_message(
                self._node_id,
                batch_id,
                records,
                sent_at=sent_at,
                clock=self._clock,
            )
            for record in records:
                self._outbox.mark_attempt(record.sequence, now=self._clock())
            loop = asyncio.get_running_loop()
            future: asyncio.Future[dict[str, Any]] = loop.create_future()
            self._pending_acks[batch_id] = future
            try:
                await client.send_message(message)
                ack = await asyncio.wait_for(future, timeout=self._ack_timeout)
            except TimeoutError:
                error = f"ingest ack timeout for batch {batch_id}"
                self._record_batch_failure(error, records)
                summary["last_error"] = error
                self._recovery["last_error"] = error
                break
            except Exception as err:
                error = f"ingest batch send failed: {err}"
                self._record_batch_failure(error, records)
                summary["last_error"] = error
                self._recovery["last_error"] = " ".join(str(err).split())[:512]
                break
            finally:
                self._pending_acks.pop(batch_id, None)
            all_acknowledged = bool(ack.get("acknowledged"))
            accepted_ids = set()
            accepted_keys = set()
            raw_ids = ack.get("acknowledged_item_ids")
            if isinstance(raw_ids, Sequence) and not isinstance(raw_ids, (str, bytes)):
                accepted_ids = {str(item) for item in raw_ids}
            raw_keys = ack.get("acknowledged_idempotency_keys")
            if isinstance(raw_keys, Sequence) and not isinstance(
                raw_keys, (str, bytes)
            ):
                accepted_keys = {str(item) for item in raw_keys}
            prefix = 0
            for record in records:
                if all_acknowledged:
                    accepted = True
                else:
                    accepted = (
                        record.item_id in accepted_ids
                        or record.idempotency_key in accepted_keys
                    )
                if not accepted:
                    break
                prefix += 1
            batches += 1
            summary["sent_batches"] = batches
            self._recovery["last_batch_id"] = batch_id
            if prefix > 0:
                last_sequence = records[prefix - 1].sequence
                self._outbox.acknowledge(last_sequence, now=self._clock())
                summary["acknowledged_records"] += prefix
                self._recovery["batches_sent"] = int(self._recovery["batches_sent"]) + 1
                self._recovery["records_acknowledged"] = (
                    int(self._recovery["records_acknowledged"]) + prefix
                )
            if prefix < len(records):
                failed_record = records[prefix]
                error = f"batch {batch_id} was not fully acknowledged"
                self._outbox.record_failure(
                    error,
                    sequence=failed_record.sequence,
                    now=self._clock(),
                )
                summary["last_error"] = error
                self._recovery["last_error"] = error
                break
        summary["pending_count"] = self._outbox.metrics().pending_count
        self._recovery["flushes"] = int(self._recovery["flushes"]) + 1
        return summary

    def _record_batch_failure(self, error: str, records: Sequence[Any]) -> None:
        for record in records:
            self._safe_record_failure(error, sequence=record.sequence)

    async def send_status_summary(self) -> dict[str, Any]:
        self._ensure_open()
        client = self._client
        if client is None or not client.connected or not client.registered:
            raise EdgeAgentError("control plane connection is not ready")
        summary = self.status_summary()
        message = build_status_summary_message(
            self._node_id,
            summary,
            sent_at=self._clock(),
            clock=self._clock,
        )
        await client.send_message(message)
        self._recovery["status_summaries_sent"] = (
            int(self._recovery["status_summaries_sent"]) + 1
        )
        self._recovery["last_status_at"] = self._clock()
        return summary

    async def stop(self, *, timeout: float = 2.0) -> None:
        """Stop recovery tasks and the outbound client, then close resources."""
        if self._closed:
            return
        stop_event = self._stop_event
        if stop_event is not None:
            stop_event.set()
        task = self._delivery_task
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
            self._delivery_task = None
        client = self._client
        if client is not None and not client.closed:
            try:
                await client.stop(timeout=timeout)
            except Exception:
                client.close()
        self.close()

    def close(self) -> None:
        """Close local resources. Safe to call more than once."""
        with self._lock:
            if self._closed:
                return
            capture_manager = self._capture_manager
            if capture_manager is not None:
                try:
                    capture_manager.close()
                except Exception:
                    pass
                self._capture_manager = None
            self._closed = True
        client = self._client
        if client is not None and not client.closed:
            client.close()
        try:
            self._runtime.close()
        except Exception:
            pass
        detector_pool = self._detector_pool
        if detector_pool is not None and hasattr(detector_pool, "close"):
            try:
                detector_pool.close()
            except Exception:
                pass
        semantic_runtime = self._semantic_runtime
        if semantic_runtime is not None and hasattr(semantic_runtime, "close"):
            try:
                semantic_runtime.close()
            except Exception:
                pass
        try:
            sealed = self._writer.seal_all(end_time=self._clock())
        except Exception:
            sealed = ()
        for segment in sealed:
            try:
                self._enqueue_recording(segment)
            except Exception:
                pass
        try:
            self._media.stop()
        except Exception:
            pass
        try:
            self._writer.close()
        except Exception:
            pass
        try:
            self._snapshots.close()
        except Exception:
            pass
        try:
            self._applier.close()
        except Exception:
            pass
        try:
            self._reconciler.close()
        except Exception:
            pass
        try:
            self._outbox.close()
        except Exception:
            pass
        try:
            self._state_store.close()
        except Exception:
            pass

    def __enter__(self) -> EdgeAgent:
        return self.start()

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    async def __aenter__(self) -> EdgeAgent:
        return self.start()

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        await self.stop()


__all__ = [
    "EdgeAgent",
    "EdgeAgentClosedError",
    "EdgeAgentError",
    "EdgeAgentNotStartedError",
    "EdgeFrameResult",
    "InvalidEdgeAgentError",
]
