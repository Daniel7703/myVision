"""Fixed node-level analysis worker pool with camera-sharded serialization."""

from __future__ import annotations

import hashlib
import logging
import threading
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from enum import Enum

logger = logging.getLogger(__name__)


class AnalysisPoolError(RuntimeError):
    """Base error for analysis worker pool operations."""


class AnalysisPoolClosedError(AnalysisPoolError):
    """Raised when submitting an analysis task to a closed pool."""


class AnalysisStage(str, Enum):
    MOTION = "motion"
    TRACKING = "tracking"


@dataclass(frozen=True, slots=True)
class AnalysisTask:
    """One motion or tracking task for a single camera frame."""

    camera_id: str
    frame_id: int
    stage: AnalysisStage = AnalysisStage.MOTION
    payload: object = None

    def __post_init__(self) -> None:
        if not self.camera_id:
            raise AnalysisPoolError("camera_id must not be empty")
        if self.frame_id < 0:
            raise AnalysisPoolError("frame_id must be non-negative")


@dataclass(frozen=True, slots=True)
class AnalysisPoolStats:
    """Point-in-time queue and worker counters for an analysis pool."""

    worker_count: int
    shard_count: int
    camera_count: int
    busy_workers: int
    pending_tasks: int
    in_flight_tasks: int
    completed_tasks: int
    failed_tasks: int
    peak_pending_tasks: int
    closed: bool


@dataclass(slots=True)
class _PendingTask:
    task: AnalysisTask
    future: Future[None]


@dataclass(slots=True)
class _CameraState:
    camera_id: str
    shard_id: int
    pending: deque[_PendingTask]
    in_flight: bool = False
    ready_queued: bool = False


class AnalysisWorkerPool:
    """Fixed-size worker pool executing per-camera motion and tracking tasks.

    Cameras are mapped to deterministic shards and each camera's tasks are
    serialized in submission order. A camera can have at most one in-flight
    task, so a slow camera occupies at most one worker and cannot starve other
    cameras. Ready cameras are dispatched round-robin for fairness.

    The pool uses a fixed number of threads in the current process and never
    creates processes per camera as cameras are added.
    """

    def __init__(
        self,
        worker_count: int,
        handler: Callable[[AnalysisTask], object],
        *,
        shard_count: int | None = None,
        name: str = "analysis",
    ) -> None:
        if worker_count < 1:
            raise AnalysisPoolError("worker_count must be at least 1")
        if not callable(handler):
            raise AnalysisPoolError("handler must be callable")
        resolved_shards = worker_count if shard_count is None else shard_count
        if resolved_shards < 1:
            raise AnalysisPoolError("shard_count must be at least 1")

        self._worker_count = worker_count
        self._shard_count = resolved_shards
        self._handler = handler
        self._name = name
        self._condition = threading.Condition(threading.RLock())
        self._closed = False
        self._cameras: dict[str, _CameraState] = {}
        self._ready_cameras: deque[str] = deque()
        self._pending_tasks = 0
        self._in_flight_tasks = 0
        self._busy_workers = 0
        self._completed_tasks = 0
        self._failed_tasks = 0
        self._peak_pending_tasks = 0

        self._threads = [
            threading.Thread(
                target=self._worker_loop,
                name=f"{name}-worker-{index}",
                daemon=True,
            )
            for index in range(worker_count)
        ]
        for thread in self._threads:
            thread.start()

    @property
    def worker_count(self) -> int:
        return self._worker_count

    @property
    def shard_count(self) -> int:
        return self._shard_count

    @property
    def closed(self) -> bool:
        return self._closed

    def shard_for(self, camera_id: str) -> int:
        """Return the stable shard index for a camera identifier."""
        digest = hashlib.blake2b(camera_id.encode("utf-8"), digest_size=8).digest()
        return int.from_bytes(digest, "big") % self._shard_count

    def submit(self, task: AnalysisTask) -> Future[None]:
        """Queue a task for its camera and return a completion future."""
        with self._condition:
            if self._closed:
                raise AnalysisPoolClosedError("analysis worker pool is closed")
            state = self._cameras.get(task.camera_id)
            if state is None:
                state = _CameraState(
                    camera_id=task.camera_id,
                    shard_id=self.shard_for(task.camera_id),
                    pending=deque(),
                )
                self._cameras[task.camera_id] = state
            future: Future[None] = Future()
            state.pending.append(_PendingTask(task=task, future=future))
            self._pending_tasks += 1
            if self._pending_tasks > self._peak_pending_tasks:
                self._peak_pending_tasks = self._pending_tasks
            if not state.in_flight and not state.ready_queued:
                state.ready_queued = True
                self._ready_cameras.append(task.camera_id)
            self._condition.notify()
            return future

    def stats(self) -> AnalysisPoolStats:
        with self._condition:
            return AnalysisPoolStats(
                worker_count=self._worker_count,
                shard_count=self._shard_count,
                camera_count=len(self._cameras),
                busy_workers=self._busy_workers,
                pending_tasks=self._pending_tasks,
                in_flight_tasks=self._in_flight_tasks,
                completed_tasks=self._completed_tasks,
                failed_tasks=self._failed_tasks,
                peak_pending_tasks=self._peak_pending_tasks,
                closed=self._closed,
            )

    def pending_for_camera(self, camera_id: str) -> int:
        with self._condition:
            state = self._cameras.get(camera_id)
            if state is None:
                return 0
            count = len(state.pending)
            return count + (1 if state.in_flight else 0)

    def shutdown(self, *, wait: bool = True, cancel_pending: bool = False) -> None:
        """Stop accepting tasks and drain or cancel queued tasks."""
        with self._condition:
            if not self._closed:
                self._closed = True
                if cancel_pending:
                    self._ready_cameras.clear()
                    for state in self._cameras.values():
                        state.ready_queued = False
                        while state.pending:
                            entry = state.pending.popleft()
                            self._pending_tasks -= 1
                            entry.future.cancel()
            self._condition.notify_all()
            threads = list(self._threads)
        if wait:
            current = threading.current_thread()
            for thread in threads:
                if thread is not current:
                    thread.join()
            with self._condition:
                self._threads = [thread for thread in threads if thread.is_alive()]

    def close(self) -> None:
        self.shutdown(wait=True)

    def __enter__(self) -> AnalysisWorkerPool:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.shutdown(wait=True)

    def _worker_loop(self) -> None:
        while True:
            with self._condition:
                while not self._ready_cameras:
                    if self._closed and self._pending_tasks == 0:
                        return
                    self._condition.wait()
                camera_id = self._ready_cameras.popleft()
                state = self._cameras[camera_id]
                state.ready_queued = False
                if not state.pending:
                    continue
                entry = state.pending.popleft()
                self._pending_tasks -= 1
                state.in_flight = True
                self._in_flight_tasks += 1
                self._busy_workers += 1

            error: Exception | None = None
            try:
                self._handler(entry.task)
            except Exception as err:
                error = err
                logger.warning(
                    "Analysis task failed for camera %s frame %s: %s",
                    entry.task.camera_id,
                    entry.task.frame_id,
                    err,
                )

            with self._condition:
                self._busy_workers -= 1
                self._in_flight_tasks -= 1
                state.in_flight = False
                if error is None:
                    self._completed_tasks += 1
                    entry.future.set_result(None)
                else:
                    self._failed_tasks += 1
                    entry.future.set_exception(error)
                if state.pending:
                    state.ready_queued = True
                    self._ready_cameras.append(camera_id)
                self._condition.notify_all()
