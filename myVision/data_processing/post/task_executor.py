"""Bounded executors for background description work."""

import logging
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

PRESSURE_RATIO = 0.75
SUMMARY_INTERVAL_SECONDS = 60.0


@dataclass
class _DaemonTask:
    future: Future
    fn: Callable[..., Any]
    args: tuple[Any, ...]
    kwargs: dict[str, Any]


class BoundedDescriptionExecutor:
    """Run description jobs on a fixed pool with a bounded pending queue.

    Jobs are keyed by event or review id. A key has at most one pending job and
    one running job. Submitting a key that is already pending replaces the
    pending job so the latest state wins. When the pending queue is full, the
    oldest pending key is dropped.
    """

    def __init__(
        self,
        name: str,
        max_workers: int,
        max_pending: int,
    ) -> None:
        if max_workers < 1:
            raise ValueError("max_workers must be at least 1")
        if max_pending < 1:
            raise ValueError("max_pending must be at least 1")

        self.name = name
        self.max_workers = max_workers
        self.max_pending = max_pending

        self._condition = threading.Condition()
        self._pending: OrderedDict[str, Callable[[], None]] = OrderedDict()
        self._in_flight: set[str] = set()
        self._closed = False
        self._active = 0

        self._submitted = 0
        self._coalesced = 0
        self._dropped = 0
        self._completed = 0
        self._failed = 0
        self._timeouts = 0

        self._pressure_warned = False
        self._last_summary_log = time.monotonic()

        self._workers = [
            threading.Thread(
                target=self._worker,
                name=f"{name}_worker_{index}",
                daemon=True,
            )
            for index in range(max_workers)
        ]
        for worker in self._workers:
            worker.start()

    def submit(self, key: str, job: Callable[[], None]) -> bool:
        """Submit a job for a key.

        Returns False when the executor is closed. Returns True when the job was
        accepted, including when it replaced a pending job or caused the oldest
        pending key to be dropped.
        """
        with self._condition:
            if self._closed:
                return False

            self._submitted += 1

            if key in self._pending:
                self._pending[key] = job
                self._coalesced += 1
                logger.info(
                    "Coalesced pending description job: key_type=%s "
                    "reason=pending_merge pending=%d active=%d",
                    type(key).__name__,
                    len(self._pending),
                    self._active,
                )
                self._maybe_log_summary_locked()
                return True

            if key in self._in_flight:
                if len(self._pending) >= self.max_pending:
                    self._drop_oldest_locked()

                self._pending[key] = job
                logger.info(
                    "Queued rerun for in-flight description job: key_type=%s "
                    "reason=inflight_rerun pending=%d active=%d",
                    type(key).__name__,
                    len(self._pending),
                    self._active,
                )
                self._check_pressure_locked()
                self._maybe_log_summary_locked()
                self._condition.notify()
                return True

            if len(self._pending) >= self.max_pending:
                self._drop_oldest_locked()

            self._pending[key] = job
            logger.debug(
                "Queued description job: key_type=%s reason=new_job "
                "pending=%d active=%d",
                type(key).__name__,
                len(self._pending),
                self._active,
            )
            self._check_pressure_locked()
            self._maybe_log_summary_locked()
            self._condition.notify()
            return True

    def stats(self) -> dict[str, Any]:
        """Return a snapshot of executor counters and queue depth."""
        with self._condition:
            return {
                "submitted": self._submitted,
                "coalesced": self._coalesced,
                "dropped": self._dropped,
                "completed": self._completed,
                "failed": self._failed,
                "timeouts": self._timeouts,
                "pending": len(self._pending),
                "active": self._active,
                "capacity": self.max_pending,
                "workers": self.max_workers,
                "closed": self._closed,
            }

    def shutdown(self, wait: bool = True, timeout: float = 5.0) -> None:
        """Stop accepting jobs, discard pending work, and optionally join workers."""
        with self._condition:
            if not self._closed:
                self._closed = True
                self._dropped += len(self._pending)
                self._pending.clear()
                self._pressure_warned = False
                self._condition.notify_all()

        if not wait:
            return

        deadline = time.monotonic() + max(timeout, 0)
        for worker in self._workers:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            worker.join(remaining)

    def _drop_oldest_locked(self) -> None:
        dropped_key, _ = self._pending.popitem(last=False)
        self._dropped += 1
        logger.warning(
            "Dropped pending description job: key_type=%s reason=queue_full "
            "pending=%d capacity=%d dropped=%d",
            type(dropped_key).__name__,
            len(self._pending),
            self.max_pending,
            self._dropped,
        )

    def _check_pressure_locked(self) -> None:
        threshold = max(1, int(self.max_pending * PRESSURE_RATIO + 0.999))
        if len(self._pending) < threshold:
            self._pressure_warned = False
            return

        if self._pressure_warned:
            return

        self._pressure_warned = True
        logger.warning(
            "Description executor queue pressure: pending=%d capacity=%d "
            "active=%d dropped=%d",
            len(self._pending),
            self.max_pending,
            self._active,
            self._dropped,
        )

    def _maybe_log_summary_locked(self) -> None:
        if not self._pending:
            return

        now = time.monotonic()
        if now - self._last_summary_log < SUMMARY_INTERVAL_SECONDS:
            return

        self._last_summary_log = now
        logger.debug(
            "Description executor summary: submitted=%d coalesced=%d "
            "dropped=%d completed=%d failed=%d pending=%d active=%d",
            self._submitted,
            self._coalesced,
            self._dropped,
            self._completed,
            self._failed,
            len(self._pending),
            self._active,
        )

    def _worker(self) -> None:
        while True:
            with self._condition:
                while not self._pending and not self._closed:
                    self._condition.wait()

                if not self._pending:
                    return

                key, job = self._pending.popitem(last=False)
                self._in_flight.add(key)
                self._active += 1

            succeeded = False
            try:
                job()
                succeeded = True
            except Exception:
                logger.exception(
                    "Description job failed: key_type=%s",
                    type(key).__name__,
                )
            finally:
                with self._condition:
                    self._active -= 1
                    self._in_flight.discard(key)
                    if succeeded:
                        self._completed += 1
                    else:
                        self._failed += 1
                    self._check_pressure_locked()
                    self._maybe_log_summary_locked()
                    self._condition.notify_all()


class DaemonTaskExecutor:
    """Run FIFO background tasks on a fixed pool of daemon workers.

    Unlike ``BoundedDescriptionExecutor``, this executor does not coalesce or
    drop jobs. It is used for work whose pending amount is already bounded by a
    caller-side single-flight rule. Shutdown cancels queued futures and joins
    workers for a bounded time; daemon workers never keep the process alive.
    """

    def __init__(self, name: str, max_workers: int = 2) -> None:
        if max_workers < 1:
            raise ValueError("max_workers must be at least 1")

        self.name = name
        self.max_workers = max_workers
        self._condition = threading.Condition()
        self._queue: deque[_DaemonTask] = deque()
        self._closed = False
        self._workers = [
            threading.Thread(
                target=self._worker,
                name=f"{name}_worker_{index}",
                daemon=True,
            )
            for index in range(max_workers)
        ]
        for worker in self._workers:
            worker.start()

    def submit(
        self,
        fn: Callable[..., Any],
        /,
        *args: Any,
        **kwargs: Any,
    ) -> Future:
        """Submit one FIFO task and return its future."""
        future: Future = Future()
        with self._condition:
            if self._closed:
                future.set_exception(RuntimeError("executor is shut down"))
                return future

            self._queue.append(_DaemonTask(future, fn, args, kwargs))
            self._condition.notify()

        return future

    def shutdown(self, wait: bool = True, timeout: float = 5.0) -> None:
        """Cancel queued tasks, stop workers, and optionally join them."""
        with self._condition:
            queued: list[_DaemonTask] = []
            if not self._closed:
                self._closed = True
                queued = list(self._queue)
                self._queue.clear()
                self._condition.notify_all()

        # Cancel outside the lock: Future callbacks may take other locks.
        for task in queued:
            task.future.cancel()

        if not wait:
            return

        deadline = time.monotonic() + max(timeout, 0)
        for worker in self._workers:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            worker.join(remaining)

    def _worker(self) -> None:
        while True:
            with self._condition:
                while not self._queue and not self._closed:
                    self._condition.wait()

                if not self._queue:
                    return

                task = self._queue.popleft()

            if not task.future.set_running_or_notify_cancel():
                continue

            try:
                result = task.fn(*task.args, **task.kwargs)
            except Exception as exc:
                task.future.set_exception(exc)
            else:
                task.future.set_result(result)
