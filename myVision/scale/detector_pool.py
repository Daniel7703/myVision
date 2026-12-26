"""Node-level detector pool with batching, fair queues, and device isolation."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from dataclasses import dataclass
from enum import Enum
from functools import partial

logger = logging.getLogger(__name__)


class DetectorPoolError(RuntimeError):
    """Base error for detector pool operations."""


class DetectorPoolClosedError(DetectorPoolError):
    """Raised when submitting to a closed detector pool."""


class DetectorPoolBusyError(DetectorPoolError):
    """Raised when backpressure prevents a task from being queued."""


class DetectorDeviceError(DetectorPoolError):
    """Raised when no compatible local detector device is available."""


class DeviceKind(str, Enum):
    GPU = "gpu"
    NPU = "npu"
    CPU = "cpu"


@dataclass(frozen=True, slots=True)
class DetectorDevice:
    """One local inference device with a maximum batch size."""

    device_id: str
    kind: DeviceKind
    max_batch_size: int = 8

    def __post_init__(self) -> None:
        if not self.device_id:
            raise DetectorPoolError("device_id must not be empty")
        if self.max_batch_size < 1:
            raise DetectorPoolError("max_batch_size must be at least 1")


@dataclass(frozen=True, slots=True)
class DetectorTask:
    """Detection request for one camera frame."""

    camera_id: str
    frame_id: int
    payload: object = None
    device_kind: DeviceKind | None = None
    device_id: str | None = None
    timeout: float | None = None

    def __post_init__(self) -> None:
        if not self.camera_id:
            raise DetectorPoolError("camera_id must not be empty")
        if self.frame_id < 0:
            raise DetectorPoolError("frame_id must be non-negative")
        if self.timeout is not None and self.timeout < 0:
            raise DetectorPoolError("timeout must not be negative")


@dataclass(frozen=True, slots=True)
class DetectorPoolStats:
    """Point-in-time queue, batching, and isolation counters."""

    device_count: int
    worker_count: int
    pending_tasks: int
    in_flight_tasks: int
    busy_devices: int
    submitted_tasks: int
    completed_tasks: int
    failed_tasks: int
    timed_out_tasks: int
    cancelled_tasks: int
    batches_processed: int
    tasks_batched: int
    max_batch_size_observed: int
    peak_pending_tasks: int
    closed: bool


@dataclass(slots=True)
class _QueuedTask:
    task: DetectorTask
    future: Future[object]
    deadline: float | None
    device_state: _DeviceState
    queued: bool = True
    cancelled: bool = False


@dataclass(slots=True)
class _DeviceState:
    device: DetectorDevice
    cameras: dict[str, deque[_QueuedTask]]
    ready_cameras: deque[str]
    ready_set: set[str]
    queued_tasks: int = 0
    busy: bool = False
    thread: threading.Thread | None = None


class DetectorPool:
    """Fixed per-device workers processing fair batched detection tasks.

    Each local device (GPU, NPU, or CPU) owns an isolated fair queue and one
    fixed worker thread. Batching is round-robin across cameras within a
    device queue so a camera with a deep backlog cannot starve other cameras.
    Queue capacity applies backpressure, and queued tasks support cancellation
    and deadlines. Process count depends only on registered devices, not on
    the number of cameras.
    """

    def __init__(
        self,
        devices: Sequence[DetectorDevice],
        detector: Callable[[DetectorDevice, Sequence[DetectorTask]], Sequence[object]],
        *,
        max_pending_tasks: int | None = None,
        batch_window: float = 0.005,
        cpu_fallback: bool = True,
        name: str = "detector",
    ) -> None:
        if not devices:
            raise DetectorPoolError("at least one detector device is required")
        if max_pending_tasks is not None and max_pending_tasks < 1:
            raise DetectorPoolError("max_pending_tasks must be at least 1")
        if batch_window < 0:
            raise DetectorPoolError("batch_window must not be negative")
        if not callable(detector):
            raise DetectorPoolError("detector must be callable")

        self._detector = detector
        self._max_pending_tasks = max_pending_tasks
        self._batch_window = batch_window
        self._cpu_fallback = cpu_fallback
        self._name = name
        self._condition = threading.Condition(threading.RLock())
        self._closed = False

        self._devices: dict[str, _DeviceState] = {}
        self._devices_by_kind: dict[DeviceKind, list[_DeviceState]] = {
            kind: [] for kind in DeviceKind
        }
        self._round_robin: dict[DeviceKind, int] = {}
        for device in devices:
            if device.device_id in self._devices:
                raise DetectorPoolError(
                    f"duplicate detector device {device.device_id!r}"
                )
            state = _DeviceState(
                device=device,
                cameras={},
                ready_cameras=deque(),
                ready_set=set(),
            )
            self._devices[device.device_id] = state
            self._devices_by_kind[device.kind].append(state)

        self._pending_tasks = 0
        self._in_flight_tasks = 0
        self._busy_devices = 0
        self._submitted_tasks = 0
        self._completed_tasks = 0
        self._failed_tasks = 0
        self._timed_out_tasks = 0
        self._cancelled_tasks = 0
        self._batches_processed = 0
        self._tasks_batched = 0
        self._max_batch_size_observed = 0
        self._peak_pending_tasks = 0

        for state in self._devices.values():
            thread = threading.Thread(
                target=self._device_worker,
                args=(state,),
                name=f"{name}-{state.device.device_id}",
                daemon=True,
            )
            state.thread = thread
            thread.start()

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def device_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._devices))

    def submit(
        self,
        task: DetectorTask,
        *,
        timeout: float | None = None,
    ) -> Future[object]:
        """Submit a task with optional backpressure wait timeout."""
        if timeout is not None and timeout < 0:
            raise ValueError("timeout must not be negative")
        wait_deadline = None if timeout is None else time.monotonic() + timeout
        with self._condition:
            while (
                not self._closed
                and self._max_pending_tasks is not None
                and self._pending_tasks >= self._max_pending_tasks
            ):
                if wait_deadline is None:
                    self._condition.wait()
                    continue
                remaining = wait_deadline - time.monotonic()
                if remaining <= 0:
                    raise DetectorPoolBusyError("detector queue is full")
                self._condition.wait(remaining)
            if self._closed:
                raise DetectorPoolClosedError("detector pool is closed")

            device_state = self._select_device_locked(task)
            future: Future[object] = Future()
            deadline = None if task.timeout is None else time.monotonic() + task.timeout
            entry = _QueuedTask(
                task=task,
                future=future,
                deadline=deadline,
                device_state=device_state,
            )
            queue = device_state.cameras.get(task.camera_id)
            if queue is None:
                queue = deque()
                device_state.cameras[task.camera_id] = queue
            queue.append(entry)
            if task.camera_id not in device_state.ready_set:
                device_state.ready_set.add(task.camera_id)
                device_state.ready_cameras.append(task.camera_id)
            device_state.queued_tasks += 1
            self._pending_tasks += 1
            self._submitted_tasks += 1
            if self._pending_tasks > self._peak_pending_tasks:
                self._peak_pending_tasks = self._pending_tasks
            future.add_done_callback(partial(self._on_future_done, entry))
            self._condition.notify_all()
            return future

    def stats(self) -> DetectorPoolStats:
        with self._condition:
            return DetectorPoolStats(
                device_count=len(self._devices),
                worker_count=len(self._devices),
                pending_tasks=self._pending_tasks,
                in_flight_tasks=self._in_flight_tasks,
                busy_devices=self._busy_devices,
                submitted_tasks=self._submitted_tasks,
                completed_tasks=self._completed_tasks,
                failed_tasks=self._failed_tasks,
                timed_out_tasks=self._timed_out_tasks,
                cancelled_tasks=self._cancelled_tasks,
                batches_processed=self._batches_processed,
                tasks_batched=self._tasks_batched,
                max_batch_size_observed=self._max_batch_size_observed,
                peak_pending_tasks=self._peak_pending_tasks,
                closed=self._closed,
            )

    def pending_for_device(self, device_id: str) -> int:
        with self._condition:
            state = self._devices.get(device_id)
            if state is None:
                raise DetectorDeviceError(f"unknown detector device {device_id!r}")
            return state.queued_tasks

    def shutdown(self, *, wait: bool = True, cancel_pending: bool = False) -> None:
        """Stop accepting tasks and drain or cancel queued tasks."""
        to_cancel: list[Future[object]] = []
        with self._condition:
            if not self._closed:
                self._closed = True
                if cancel_pending:
                    for state in self._devices.values():
                        while state.ready_cameras:
                            camera_id = state.ready_cameras.popleft()
                            queue = state.cameras.pop(camera_id, None)
                            if queue is None:
                                continue
                            while queue:
                                entry = queue.popleft()
                                if entry.queued:
                                    entry.queued = False
                                    self._pending_tasks -= 1
                                    state.queued_tasks -= 1
                                    to_cancel.append(entry.future)
                        state.ready_set.clear()
            self._condition.notify_all()
            threads = [
                state.thread
                for state in self._devices.values()
                if state.thread is not None
            ]
        for future in to_cancel:
            future.cancel()
        if wait:
            current = threading.current_thread()
            for thread in threads:
                if thread is not current:
                    thread.join()

    def close(self) -> None:
        self.shutdown(wait=True)

    def __enter__(self) -> DetectorPool:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.shutdown(wait=True)

    def _select_device_locked(self, task: DetectorTask) -> _DeviceState:
        if task.device_id is not None:
            state = self._devices.get(task.device_id)
            if state is None:
                raise DetectorDeviceError(f"unknown detector device {task.device_id!r}")
            if task.device_kind is not None and state.device.kind != task.device_kind:
                raise DetectorDeviceError(
                    f"device {task.device_id!r} is not of kind {task.device_kind.value}"
                )
            return state

        if task.device_kind is not None:
            candidates = self._devices_by_kind.get(task.device_kind, [])
            if not candidates:
                if task.device_kind != DeviceKind.CPU and self._cpu_fallback:
                    candidates = self._devices_by_kind.get(DeviceKind.CPU, [])
                if not candidates:
                    raise DetectorDeviceError(
                        f"no detector device available for {task.device_kind.value}"
                    )
            return self._pick_device_locked(candidates)

        for kind in (DeviceKind.GPU, DeviceKind.NPU, DeviceKind.CPU):
            candidates = self._devices_by_kind.get(kind, [])
            if candidates:
                return self._pick_device_locked(candidates)
        raise DetectorDeviceError("no detector devices registered")

    def _pick_device_locked(self, candidates: list[_DeviceState]) -> _DeviceState:
        ordered = sorted(candidates, key=lambda state: state.device.device_id)
        minimum = min(state.queued_tasks for state in ordered)
        least_loaded = [state for state in ordered if state.queued_tasks == minimum]
        kind = least_loaded[0].device.kind
        index = self._round_robin.get(kind, 0)
        selected = least_loaded[index % len(least_loaded)]
        self._round_robin[kind] = index + 1
        return selected

    def _device_worker(self, state: _DeviceState) -> None:
        while True:
            with self._condition:
                while state.queued_tasks == 0:
                    if self._closed:
                        return
                    self._condition.wait()
                if (
                    state.device.max_batch_size > 1
                    and self._batch_window > 0
                    and state.queued_tasks < state.device.max_batch_size
                    and not self._closed
                ):
                    deadline = time.monotonic() + self._batch_window
                    while (
                        state.queued_tasks > 0
                        and state.queued_tasks < state.device.max_batch_size
                        and not self._closed
                    ):
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        self._condition.wait(remaining)
                batch = self._take_batch_locked(state)
            if not batch:
                continue

            valid: list[_QueuedTask] = []
            for entry in batch:
                if not entry.future.set_running_or_notify_cancel():
                    continue
                if entry.deadline is not None and time.monotonic() >= entry.deadline:
                    with self._condition:
                        self._timed_out_tasks += 1
                    entry.future.set_exception(TimeoutError("detector task timed out"))
                    continue
                valid.append(entry)
            if not valid:
                continue

            with self._condition:
                state.busy = True
                self._busy_devices += 1
                self._in_flight_tasks += len(valid)
                self._batches_processed += 1
                self._tasks_batched += len(valid)
                self._max_batch_size_observed = max(
                    self._max_batch_size_observed, len(valid)
                )

            tasks = [entry.task for entry in valid]
            results: Sequence[object] | None = None
            error: Exception | None = None
            try:
                raw = self._detector(state.device, tasks)
                if (
                    isinstance(raw, Sequence)
                    and not isinstance(raw, (str, bytes))
                    and len(raw) == len(valid)
                ):
                    results = raw
                else:
                    error = DetectorPoolError(
                        "detector must return one result per task"
                    )
            except Exception as err:
                error = err
                logger.warning(
                    "Detector device %s failed a batch of %s tasks: %s",
                    state.device.device_id,
                    len(valid),
                    err,
                )

            finished_at = time.monotonic()
            outcomes: list[tuple[_QueuedTask, object, BaseException | None]] = []
            completed_count = 0
            failed_count = 0
            timed_out_count = 0
            for index, entry in enumerate(valid):
                if entry.deadline is not None and finished_at >= entry.deadline:
                    timed_out_count += 1
                    outcomes.append(
                        (
                            entry,
                            None,
                            TimeoutError("detector task timed out"),
                        )
                    )
                elif error is not None:
                    failed_count += 1
                    outcomes.append((entry, None, error))
                else:
                    assert results is not None
                    completed_count += 1
                    outcomes.append((entry, results[index], None))

            with self._condition:
                state.busy = False
                self._busy_devices -= 1
                self._in_flight_tasks -= len(valid)
                self._completed_tasks += completed_count
                self._failed_tasks += failed_count
                self._timed_out_tasks += timed_out_count

            for entry, result, outcome_error in outcomes:
                if outcome_error is None:
                    entry.future.set_result(result)
                else:
                    entry.future.set_exception(outcome_error)

    def _take_batch_locked(self, state: _DeviceState) -> list[_QueuedTask]:
        batch: list[_QueuedTask] = []
        while len(batch) < state.device.max_batch_size and state.ready_cameras:
            camera_id = state.ready_cameras.popleft()
            queue = state.cameras.get(camera_id)
            if not queue:
                state.ready_set.discard(camera_id)
                continue
            entry = queue.popleft()
            if entry.queued:
                entry.queued = False
                self._pending_tasks -= 1
                state.queued_tasks -= 1
            if entry.cancelled:
                if queue:
                    state.ready_cameras.append(camera_id)
                else:
                    state.cameras.pop(camera_id, None)
                    state.ready_set.discard(camera_id)
                continue
            batch.append(entry)
            if queue:
                state.ready_cameras.append(camera_id)
            else:
                state.cameras.pop(camera_id, None)
                state.ready_set.discard(camera_id)
        return batch

    def _on_future_done(self, entry: _QueuedTask, future: Future[object]) -> None:
        if not future.cancelled():
            return
        with self._condition:
            self._cancelled_tasks += 1
            entry.cancelled = True
            if entry.queued:
                entry.queued = False
                self._pending_tasks -= 1
                entry.device_state.queued_tasks -= 1
                self._condition.notify_all()
