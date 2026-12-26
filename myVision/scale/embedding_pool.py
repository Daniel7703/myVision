"""Embedding worker pool with isolated lanes, batching, timeouts, and limits."""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from dataclasses import dataclass
from enum import Enum
from functools import partial

logger = logging.getLogger(__name__)


class EmbeddingPoolError(RuntimeError):
    """Base error for embedding worker pool operations."""


class EmbeddingPoolClosedError(EmbeddingPoolError):
    """Raised when submitting to a closed embedding worker pool."""


class EmbeddingPoolBusyError(EmbeddingPoolError):
    """Raised when backpressure prevents a task from being queued."""


class EmbeddingLane(str, Enum):
    """Execution lane separating interactive searches from background work."""

    INTERACTIVE = "interactive"
    BACKGROUND = "background"


@dataclass(frozen=True, slots=True)
class EmbeddingTask:
    """One embedding inference task routed to a pool lane."""

    operation: str
    payload: object = None
    lane: EmbeddingLane = EmbeddingLane.BACKGROUND
    timeout: float | None = None
    batch_key: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.operation, str) or not self.operation:
            raise EmbeddingPoolError("operation must not be empty")
        if not isinstance(self.lane, EmbeddingLane):
            raise EmbeddingPoolError("lane must be an EmbeddingLane")
        if self.batch_key is not None and (
            not isinstance(self.batch_key, str) or not self.batch_key
        ):
            raise EmbeddingPoolError("batch_key must not be empty")
        if self.timeout is not None:
            if (
                isinstance(self.timeout, bool)
                or not isinstance(self.timeout, (int, float))
                or not math.isfinite(self.timeout)
                or self.timeout < 0
            ):
                raise EmbeddingPoolError("timeout must be a finite non-negative number")


@dataclass(frozen=True, slots=True)
class EmbeddingPoolStats:
    """Point-in-time queue, batching, rate limit, and isolation counters."""

    worker_count: int
    interactive_workers: int
    background_workers: int
    pending_tasks: int
    in_flight_tasks: int
    busy_workers: int
    submitted_tasks: int
    completed_tasks: int
    failed_tasks: int
    timed_out_tasks: int
    cancelled_tasks: int
    batches_processed: int
    tasks_batched: int
    max_batch_size_observed: int
    rate_limited_tasks: int
    backpressure_rejections: int
    peak_pending_tasks: int
    average_latency_ms: float
    max_latency_ms: float
    average_queue_latency_ms: float
    closed: bool


@dataclass(slots=True)
class _QueuedTask:
    task: EmbeddingTask
    future: Future[object]
    deadline: float | None
    state: _LaneState
    submitted_at: float = 0.0
    queued: bool = True
    cancelled: bool = False


@dataclass(slots=True)
class _LaneState:
    lane: EmbeddingLane
    queues: dict[tuple[str, str], deque[_QueuedTask]]
    ready_keys: deque[tuple[str, str]]
    ready_set: set[tuple[str, str]]
    queued_tasks: int = 0


class EmbeddingWorkerPool:
    """Fixed workers per lane processing batched embedding tasks.

    Interactive workers only consume interactive tasks, such as search query
    embeddings, while background workers handle event thumbnails, event
    descriptions, triggers, and reindexing. A slow background task cannot
    occupy an interactive worker. Queue capacity applies backpressure
    independently per lane so a background backlog cannot block interactive
    search submission. The pool supports per-task deadlines, queued
    cancellation, homogeneous batching, and optional global or background-only
    rate limiting.
    """

    def __init__(
        self,
        handler: Callable[[Sequence[EmbeddingTask]], Sequence[object]],
        *,
        background_workers: int = 2,
        interactive_workers: int = 1,
        max_pending_tasks: int | None = None,
        batch_window: float = 0.005,
        interactive_batch_window: float = 0.0,
        max_batch_size: int = 8,
        max_rate: float | None = None,
        max_background_rate: float | None = None,
        name: str = "embedding",
    ) -> None:
        if not callable(handler):
            raise EmbeddingPoolError("handler must be callable")
        if (
            isinstance(background_workers, bool)
            or not isinstance(background_workers, int)
            or background_workers < 1
        ):
            raise EmbeddingPoolError("background_workers must be at least 1")
        if (
            isinstance(interactive_workers, bool)
            or not isinstance(interactive_workers, int)
            or interactive_workers < 1
        ):
            raise EmbeddingPoolError("interactive_workers must be at least 1")
        if (
            isinstance(max_batch_size, bool)
            or not isinstance(max_batch_size, int)
            or max_batch_size < 1
        ):
            raise EmbeddingPoolError("max_batch_size must be at least 1")
        for field_name, window_value in (
            ("batch_window", batch_window),
            ("interactive_batch_window", interactive_batch_window),
        ):
            if (
                isinstance(window_value, bool)
                or not isinstance(window_value, (int, float))
                or not math.isfinite(window_value)
                or window_value < 0
            ):
                raise EmbeddingPoolError(
                    f"{field_name} must be a finite non-negative number"
                )
        if max_pending_tasks is not None and (
            isinstance(max_pending_tasks, bool)
            or not isinstance(max_pending_tasks, int)
            or max_pending_tasks < 1
        ):
            raise EmbeddingPoolError("max_pending_tasks must be at least 1")
        for field_name, rate_value in (
            ("max_rate", max_rate),
            ("max_background_rate", max_background_rate),
        ):
            if rate_value is not None and (
                isinstance(rate_value, bool)
                or not isinstance(rate_value, (int, float))
                or not math.isfinite(rate_value)
                or rate_value <= 0
            ):
                raise EmbeddingPoolError(
                    f"{field_name} must be a finite positive number"
                )

        self._handler = handler
        self._background_workers = background_workers
        self._interactive_workers = interactive_workers
        self._max_pending_tasks = max_pending_tasks
        self._batch_window = float(batch_window)
        self._interactive_batch_window = float(interactive_batch_window)
        self._max_batch_size = max_batch_size
        self._max_rate = float(max_rate) if max_rate is not None else None
        self._max_background_rate = (
            float(max_background_rate) if max_background_rate is not None else None
        )
        self._name = name
        self._condition = threading.Condition(threading.RLock())
        self._closed = False

        self._lanes: dict[EmbeddingLane, _LaneState] = {
            lane: _LaneState(lane=lane, queues={}, ready_keys=deque(), ready_set=set())
            for lane in EmbeddingLane
        }

        self._pending_tasks = 0
        self._in_flight_tasks = 0
        self._busy_workers = 0
        self._submitted_tasks = 0
        self._completed_tasks = 0
        self._failed_tasks = 0
        self._timed_out_tasks = 0
        self._cancelled_tasks = 0
        self._batches_processed = 0
        self._tasks_batched = 0
        self._max_batch_size_observed = 0
        self._rate_limited_tasks = 0
        self._backpressure_rejections = 0
        self._peak_pending_tasks = 0
        self._latency_samples = 0
        self._latency_ms_total = 0.0
        self._queue_latency_ms_total = 0.0
        self._max_latency_ms = 0.0
        self._next_global_slot = 0.0
        self._next_background_slot = 0.0

        self._threads: list[threading.Thread] = []
        for lane, count in (
            (EmbeddingLane.INTERACTIVE, interactive_workers),
            (EmbeddingLane.BACKGROUND, background_workers),
        ):
            for index in range(count):
                thread = threading.Thread(
                    target=self._worker,
                    args=(self._lanes[lane],),
                    name=f"{name}-{lane.value}-{index}",
                    daemon=True,
                )
                self._threads.append(thread)
                thread.start()

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def worker_count(self) -> int:
        return self._background_workers + self._interactive_workers

    def submit(
        self,
        task: EmbeddingTask,
        *,
        timeout: float | None = None,
    ) -> Future[object]:
        """Submit a task with optional backpressure wait timeout."""
        if timeout is not None and (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout < 0
        ):
            raise ValueError("timeout must be a finite non-negative number")
        wait_deadline = None if timeout is None else time.monotonic() + timeout
        state = self._lanes[task.lane]
        with self._condition:
            while (
                not self._closed
                and self._max_pending_tasks is not None
                and state.queued_tasks >= self._max_pending_tasks
            ):
                if wait_deadline is None:
                    self._condition.wait()
                    continue
                remaining = wait_deadline - time.monotonic()
                if remaining <= 0:
                    self._backpressure_rejections += 1
                    raise EmbeddingPoolBusyError(
                        f"embedding queue is full for lane {task.lane.value}"
                    )
                self._condition.wait(remaining)
            if self._closed:
                raise EmbeddingPoolClosedError("embedding pool is closed")

            future: Future[object] = Future()
            submitted_at = time.monotonic()
            deadline = None if task.timeout is None else submitted_at + task.timeout
            entry = _QueuedTask(
                task=task,
                future=future,
                deadline=deadline,
                state=state,
                submitted_at=submitted_at,
            )
            key = (task.operation, task.batch_key or "")
            queue = state.queues.get(key)
            if queue is None:
                queue = deque()
                state.queues[key] = queue
            queue.append(entry)
            if key not in state.ready_set:
                state.ready_set.add(key)
                state.ready_keys.append(key)
            state.queued_tasks += 1
            self._pending_tasks += 1
            self._submitted_tasks += 1
            if self._pending_tasks > self._peak_pending_tasks:
                self._peak_pending_tasks = self._pending_tasks
            future.add_done_callback(partial(self._on_future_done, entry))
            self._condition.notify_all()
            return future

    def stats(self) -> EmbeddingPoolStats:
        with self._condition:
            return EmbeddingPoolStats(
                worker_count=self.worker_count,
                interactive_workers=self._interactive_workers,
                background_workers=self._background_workers,
                pending_tasks=self._pending_tasks,
                in_flight_tasks=self._in_flight_tasks,
                busy_workers=self._busy_workers,
                submitted_tasks=self._submitted_tasks,
                completed_tasks=self._completed_tasks,
                failed_tasks=self._failed_tasks,
                timed_out_tasks=self._timed_out_tasks,
                cancelled_tasks=self._cancelled_tasks,
                batches_processed=self._batches_processed,
                tasks_batched=self._tasks_batched,
                max_batch_size_observed=self._max_batch_size_observed,
                rate_limited_tasks=self._rate_limited_tasks,
                backpressure_rejections=self._backpressure_rejections,
                peak_pending_tasks=self._peak_pending_tasks,
                average_latency_ms=self._average_latency_ms(),
                max_latency_ms=self._max_latency_ms,
                average_queue_latency_ms=(
                    0.0
                    if self._latency_samples == 0
                    else self._queue_latency_ms_total / self._latency_samples
                ),
                closed=self._closed,
            )

    def _average_latency_ms(self) -> float:
        if self._latency_samples == 0:
            return 0.0
        return self._latency_ms_total / self._latency_samples

    def capacity_status(self) -> dict[str, object]:
        """Return observable embedding backlog and drop counters."""
        with self._condition:
            pending = self._pending_tasks
            max_pending = self._max_pending_tasks
            congested = bool(max_pending is not None and pending >= max_pending)
            return {
                "state": "backpressure" if congested else "normal",
                "pending_tasks": pending,
                "in_flight_tasks": self._in_flight_tasks,
                "max_pending_tasks": max_pending,
                "peak_pending_tasks": self._peak_pending_tasks,
                "pending_by_lane": {
                    lane.value: self._lanes[lane].queued_tasks for lane in EmbeddingLane
                },
                "backpressure_rejections": self._backpressure_rejections,
                "timed_out_tasks": self._timed_out_tasks,
                "cancelled_tasks": self._cancelled_tasks,
                "failed_tasks": self._failed_tasks,
                "latency_ms": self._average_latency_ms(),
                "queue_latency_ms": (
                    0.0
                    if self._latency_samples == 0
                    else self._queue_latency_ms_total / self._latency_samples
                ),
                "max_latency_ms": self._max_latency_ms,
            }

    def pending_for_lane(self, lane: EmbeddingLane) -> int:
        with self._condition:
            return self._lanes[lane].queued_tasks

    def shutdown(self, *, wait: bool = True, cancel_pending: bool = False) -> None:
        """Stop accepting tasks and drain or cancel queued tasks."""
        to_cancel: list[Future[object]] = []
        with self._condition:
            if not self._closed:
                self._closed = True
                if cancel_pending:
                    for state in self._lanes.values():
                        while state.ready_keys:
                            key = state.ready_keys.popleft()
                            queue = state.queues.pop(key, None)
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
            threads = list(self._threads)
        for future in to_cancel:
            future.cancel()
        if wait:
            current = threading.current_thread()
            for thread in threads:
                if thread is not current:
                    thread.join()

    def close(self) -> None:
        self.shutdown(wait=True)

    def __enter__(self) -> EmbeddingWorkerPool:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.shutdown(wait=True)

    def _reserve_rate_slots_locked(
        self, lane: EmbeddingLane, count: int, now: float
    ) -> float:
        wait_until = now
        if self._max_rate is not None:
            wait_until = max(wait_until, self._next_global_slot)
        if lane is EmbeddingLane.BACKGROUND and self._max_background_rate is not None:
            wait_until = max(wait_until, self._next_background_slot)
        if self._max_rate is not None:
            self._next_global_slot = wait_until + count / self._max_rate
        if lane is EmbeddingLane.BACKGROUND and self._max_background_rate is not None:
            self._next_background_slot = wait_until + count / self._max_background_rate
        return wait_until

    def _worker(self, state: _LaneState) -> None:
        window = (
            self._interactive_batch_window
            if state.lane is EmbeddingLane.INTERACTIVE
            else self._batch_window
        )
        while True:
            with self._condition:
                while state.queued_tasks == 0:
                    if self._closed:
                        return
                    self._condition.wait()
                if (
                    self._max_batch_size > 1
                    and window > 0
                    and state.queued_tasks < self._max_batch_size
                    and not self._closed
                ):
                    deadline = time.monotonic() + window
                    while (
                        state.queued_tasks > 0
                        and state.queued_tasks < self._max_batch_size
                        and not self._closed
                    ):
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        self._condition.wait(remaining)
                batch = self._take_batch_locked(state)
                if not batch:
                    continue
                if self._max_pending_tasks is not None:
                    self._condition.notify_all()
                now = time.monotonic()
                wait_until = self._reserve_rate_slots_locked(
                    state.lane, len(batch), now
                )
                if wait_until > now:
                    self._rate_limited_tasks += len(batch)
                while not self._closed:
                    remaining = wait_until - time.monotonic()
                    if remaining <= 0:
                        break
                    self._condition.wait(remaining)

            valid: list[_QueuedTask] = []
            for entry in batch:
                if not entry.future.set_running_or_notify_cancel():
                    continue
                if entry.deadline is not None and time.monotonic() >= entry.deadline:
                    with self._condition:
                        self._timed_out_tasks += 1
                    entry.future.set_exception(TimeoutError("embedding task timed out"))
                    continue
                valid.append(entry)
            if not valid:
                continue

            with self._condition:
                self._busy_workers += 1
                self._in_flight_tasks += len(valid)
                self._batches_processed += 1
                self._tasks_batched += len(valid)
                self._max_batch_size_observed = max(
                    self._max_batch_size_observed, len(valid)
                )

            started_at = time.monotonic()
            tasks = [entry.task for entry in valid]
            results: Sequence[object] | None = None
            error: Exception | None = None
            try:
                raw = self._handler(tasks)
                if (
                    isinstance(raw, Sequence)
                    and not isinstance(raw, (str, bytes))
                    and len(raw) == len(valid)
                ):
                    results = raw
                else:
                    error = EmbeddingPoolError(
                        "embedding handler must return one result per task"
                    )
            except Exception as err:
                error = err
                logger.warning(
                    "Embedding handler failed a batch of %s tasks: %s",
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
                            TimeoutError("embedding task timed out"),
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
                self._busy_workers -= 1
                self._in_flight_tasks -= len(valid)
                self._completed_tasks += completed_count
                self._failed_tasks += failed_count
                self._timed_out_tasks += timed_out_count
                for entry in valid:
                    queue_ms = max(0.0, (started_at - entry.submitted_at) * 1000.0)
                    total_ms = max(0.0, (finished_at - entry.submitted_at) * 1000.0)
                    self._latency_samples += 1
                    self._queue_latency_ms_total += queue_ms
                    self._latency_ms_total += total_ms
                    if total_ms > self._max_latency_ms:
                        self._max_latency_ms = total_ms

            for entry, result, outcome_error in outcomes:
                if outcome_error is None:
                    entry.future.set_result(result)
                else:
                    entry.future.set_exception(outcome_error)

    def _take_batch_locked(self, state: _LaneState) -> list[_QueuedTask]:
        if not state.ready_keys:
            return []
        key = state.ready_keys.popleft()
        state.ready_set.discard(key)
        queue = state.queues.get(key)
        if not queue:
            state.queues.pop(key, None)
            return []
        batch: list[_QueuedTask] = []
        while queue and len(batch) < self._max_batch_size:
            entry = queue.popleft()
            if entry.queued:
                entry.queued = False
                self._pending_tasks -= 1
                state.queued_tasks -= 1
            if entry.cancelled:
                continue
            batch.append(entry)
        if queue:
            state.ready_keys.append(key)
            state.ready_set.add(key)
        else:
            state.queues.pop(key, None)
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
                entry.state.queued_tasks -= 1
                self._condition.notify_all()
