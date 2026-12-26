"""Node-level runtime layout and shared frame/analysis coordination.

The default node runtime keeps Python process count, worker thread count, and
shared frame memory independent of the number of cameras. The legacy fallback
(one camera tracker process and one capture process per camera plus per-camera
shared memory preallocation) remains selectable through the compatibility
switch while migrations are validated.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from dataclasses import dataclass

from myVision.scale.analysis_pool import (
    AnalysisStage,
    AnalysisTask,
    AnalysisWorkerPool,
)
from myVision.scale.frame_pool import FrameData, FramePool

RUNTIME_COMPATIBILITY_ENV = "MYVISION_RUNTIME_COMPATIBILITY"
_LEGACY_VALUES = frozenset({"legacy", "legacy-per-camera", "per-camera"})
_NODE_VALUES = frozenset({"", "node", "node-pool", "pool", "in-process"})

DEFAULT_ANALYSIS_WORKERS = 2
DEFAULT_DETECTOR_WORKERS = 1
DEFAULT_STREAMS_PER_CAMERA = 1
DEFAULT_MAX_FRAME_SLOTS = 64
DEFAULT_MAX_TOTAL_FRAME_BYTES = 64 * 1024 * 1024
DEFAULT_MAX_FRAME_BYTES = 8 * 1024 * 1024
DEFAULT_LEGACY_SHM_SLOTS = 50
DEFAULT_LEGACY_FRAME_BYTES = 1920 * 1080 * 3 // 2


class NodeRuntimeError(RuntimeError):
    """Base error for node runtime operations."""


class NodeRuntimeClosedError(NodeRuntimeError):
    """Raised when an operation targets a closed node runtime."""


class NodeRuntimeConfigError(NodeRuntimeError, ValueError):
    """Raised when runtime configuration or compatibility settings are invalid."""


@dataclass(frozen=True, slots=True)
class RuntimeResourcePlan:
    """Resource footprint for a node runtime layout and camera count."""

    camera_count: int
    python_processes: int
    camera_python_processes: int
    stream_subprocesses: int
    worker_threads: int
    frame_slots: int
    frame_bytes: int
    per_camera_shm_slots: int
    per_camera_shm_bytes: int
    compatibility_fallback: bool


def resolve_compatibility_fallback(
    explicit: bool | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Resolve the legacy per-camera runtime compatibility switch."""
    if explicit is not None:
        if not isinstance(explicit, bool):
            raise NodeRuntimeConfigError("compatibility_fallback must be a boolean")
        return explicit
    environment = os.environ if environ is None else environ
    raw = environment.get(RUNTIME_COMPATIBILITY_ENV, "")
    normalized = raw.strip().lower()
    if normalized in _LEGACY_VALUES:
        return True
    if normalized in _NODE_VALUES:
        return False
    raise NodeRuntimeConfigError(
        f"invalid {RUNTIME_COMPATIBILITY_ENV} value {raw!r}; "
        "expected node-pool or legacy-per-camera"
    )


def _require_positive_int(name: str, value: int, *, allow_zero: bool = False) -> None:
    minimum = 0 if allow_zero else 1
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        qualifier = "non-negative" if allow_zero else "at least 1"
        raise NodeRuntimeConfigError(f"{name} must be an integer {qualifier}")


def build_resource_plan(
    camera_count: int,
    *,
    compatibility_fallback: bool = False,
    analysis_workers: int = DEFAULT_ANALYSIS_WORKERS,
    detector_workers: int = DEFAULT_DETECTOR_WORKERS,
    streams_per_camera: int = DEFAULT_STREAMS_PER_CAMERA,
    max_frame_slots: int = DEFAULT_MAX_FRAME_SLOTS,
    max_total_frame_bytes: int = DEFAULT_MAX_TOTAL_FRAME_BYTES,
    legacy_shm_slots_per_camera: int = DEFAULT_LEGACY_SHM_SLOTS,
    legacy_frame_bytes: int = DEFAULT_LEGACY_FRAME_BYTES,
) -> RuntimeResourcePlan:
    """Build the resource plan for the default pooled or legacy layout.

    In the default layout, Python process count, worker thread count, frame
    slots, and shared frame bytes are constant for any number of cameras. Only
    external stream subprocesses (ffmpeg/go2rtc) scale with camera streams.
    The compatibility fallback restores the legacy linear per-camera layout.
    """
    _require_positive_int("camera_count", camera_count, allow_zero=True)
    _require_positive_int("analysis_workers", analysis_workers)
    _require_positive_int("detector_workers", detector_workers)
    _require_positive_int("streams_per_camera", streams_per_camera)
    _require_positive_int("max_frame_slots", max_frame_slots)
    _require_positive_int("max_total_frame_bytes", max_total_frame_bytes)
    _require_positive_int("legacy_shm_slots_per_camera", legacy_shm_slots_per_camera)
    _require_positive_int("legacy_frame_bytes", legacy_frame_bytes)
    if not isinstance(compatibility_fallback, bool):
        raise NodeRuntimeConfigError("compatibility_fallback must be a boolean")

    stream_subprocesses = camera_count * streams_per_camera
    worker_threads = analysis_workers + detector_workers
    if compatibility_fallback:
        camera_python_processes = camera_count * 2
        per_camera_shm_bytes = legacy_shm_slots_per_camera * legacy_frame_bytes
        return RuntimeResourcePlan(
            camera_count=camera_count,
            python_processes=1 + camera_python_processes,
            camera_python_processes=camera_python_processes,
            stream_subprocesses=stream_subprocesses,
            worker_threads=0,
            frame_slots=camera_count * legacy_shm_slots_per_camera,
            frame_bytes=camera_count * per_camera_shm_bytes,
            per_camera_shm_slots=legacy_shm_slots_per_camera,
            per_camera_shm_bytes=per_camera_shm_bytes,
            compatibility_fallback=True,
        )
    return RuntimeResourcePlan(
        camera_count=camera_count,
        python_processes=1,
        camera_python_processes=0,
        stream_subprocesses=stream_subprocesses,
        worker_threads=worker_threads,
        frame_slots=max_frame_slots,
        frame_bytes=max_total_frame_bytes,
        per_camera_shm_slots=0,
        per_camera_shm_bytes=0,
        compatibility_fallback=False,
    )


@dataclass(slots=True)
class FrameSubmission:
    """Result of publishing one frame into the node runtime."""

    sequence: int | None
    motion: Future[None]
    tracking: Future[None]


class NodeRuntime:
    """Coordinates shared frames and fixed analysis workers for many cameras."""

    def __init__(
        self,
        node_id: str,
        *,
        handler: Callable[[AnalysisTask], object] | None = None,
        analysis_workers: int = DEFAULT_ANALYSIS_WORKERS,
        max_frame_slots: int = DEFAULT_MAX_FRAME_SLOTS,
        max_total_frame_bytes: int = DEFAULT_MAX_TOTAL_FRAME_BYTES,
        max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES,
        streams_per_camera: int = DEFAULT_STREAMS_PER_CAMERA,
        detector_workers: int = DEFAULT_DETECTOR_WORKERS,
        compatibility_fallback: bool | None = None,
        name: str = "node-runtime",
    ) -> None:
        if not isinstance(node_id, str) or not node_id.strip():
            raise NodeRuntimeConfigError("node_id must not be empty")
        _require_positive_int("analysis_workers", analysis_workers)
        _require_positive_int("max_frame_slots", max_frame_slots)
        _require_positive_int("max_total_frame_bytes", max_total_frame_bytes)
        _require_positive_int("max_frame_bytes", max_frame_bytes)
        _require_positive_int("streams_per_camera", streams_per_camera)
        _require_positive_int("detector_workers", detector_workers)
        fallback = resolve_compatibility_fallback(compatibility_fallback)

        self._node_id = node_id
        self._compatibility_fallback = fallback
        self._analysis_workers = analysis_workers
        self._detector_workers = detector_workers
        self._streams_per_camera = streams_per_camera
        self._max_frame_slots = max_frame_slots
        self._max_total_frame_bytes = max_total_frame_bytes
        self._max_frame_bytes = max_frame_bytes
        self._name = name
        self._lock = threading.RLock()
        self._cameras: set[str] = set()
        self._next_frame_ids: dict[str, int] = {}
        self._closed = False
        self._handler = handler if handler is not None else _noop_handler
        self._frame_pool = FramePool(
            max_frame_slots,
            max_total_bytes=max_total_frame_bytes,
            max_frame_bytes=max_frame_bytes,
        )
        self._analysis_pool = AnalysisWorkerPool(
            analysis_workers,
            self._handler,
            shard_count=analysis_workers,
            name=f"{name}-analysis",
        )

    @property
    def node_id(self) -> str:
        return self._node_id

    @property
    def compatibility_fallback(self) -> bool:
        return self._compatibility_fallback

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def frame_pool(self) -> FramePool:
        return self._frame_pool

    @property
    def analysis_pool(self) -> AnalysisWorkerPool:
        return self._analysis_pool

    @property
    def cameras(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._cameras))

    def add_camera(self, camera_id: str) -> None:
        """Register a camera for shared frame processing."""
        if not isinstance(camera_id, str) or not camera_id.strip():
            raise NodeRuntimeConfigError("camera_id must not be empty")
        with self._lock:
            if self._closed:
                raise NodeRuntimeClosedError("node runtime is closed")
            if camera_id in self._cameras:
                return
            self._cameras.add(camera_id)
            self._next_frame_ids[camera_id] = 0

    def remove_camera(self, camera_id: str) -> None:
        """Unregister a camera; frames already queued continue to drain."""
        with self._lock:
            if self._closed:
                raise NodeRuntimeClosedError("node runtime is closed")
            self._cameras.discard(camera_id)
            self._next_frame_ids.pop(camera_id, None)

    def resources(self) -> RuntimeResourcePlan:
        """Return the current node resource plan for registered cameras."""
        with self._lock:
            camera_count = len(self._cameras)
        return build_resource_plan(
            camera_count,
            compatibility_fallback=self._compatibility_fallback,
            analysis_workers=self._analysis_workers,
            detector_workers=self._detector_workers,
            streams_per_camera=self._streams_per_camera,
            max_frame_slots=self._max_frame_slots,
            max_total_frame_bytes=self._max_total_frame_bytes,
        )

    def submit_frame(
        self,
        camera_id: str,
        payload: FrameData,
        *,
        frame_id: int | None = None,
        task_payload: object = None,
    ) -> FrameSubmission:
        """Publish a frame and enqueue motion and tracking tasks."""
        if not isinstance(camera_id, str) or not camera_id.strip():
            raise NodeRuntimeConfigError("camera_id must not be empty")
        with self._lock:
            if self._closed:
                raise NodeRuntimeClosedError("node runtime is closed")
            if camera_id not in self._cameras:
                raise NodeRuntimeError(f"camera {camera_id!r} is not registered")
            if frame_id is None:
                resolved_frame_id = self._next_frame_ids[camera_id]
            else:
                if (
                    not isinstance(frame_id, int)
                    or isinstance(frame_id, bool)
                    or frame_id < 0
                ):
                    raise NodeRuntimeConfigError(
                        "frame_id must be a non-negative integer"
                    )
                resolved_frame_id = frame_id
            self._next_frame_ids[camera_id] = max(
                self._next_frame_ids[camera_id],
                resolved_frame_id + 1,
            )
            sequence = self._frame_pool.publish(camera_id, payload)
            motion = self._analysis_pool.submit(
                AnalysisTask(
                    camera_id=camera_id,
                    frame_id=resolved_frame_id,
                    stage=AnalysisStage.MOTION,
                    payload=task_payload,
                )
            )
            tracking = self._analysis_pool.submit(
                AnalysisTask(
                    camera_id=camera_id,
                    frame_id=resolved_frame_id,
                    stage=AnalysisStage.TRACKING,
                    payload=task_payload,
                )
            )
            return FrameSubmission(
                sequence=sequence,
                motion=motion,
                tracking=tracking,
            )

    def close(self) -> None:
        """Stop accepting frames and terminate the fixed analysis workers."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._analysis_pool.shutdown(wait=True)
        self._frame_pool.close()

    def __enter__(self) -> NodeRuntime:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()


def _noop_handler(task: AnalysisTask) -> None:
    _ = task
