"""Shared task leases, checkpoints, and lease-based background task execution."""

from __future__ import annotations

import json
import logging
import math
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from myVision.scale.leases import CameraLease, CameraLeaseManager

logger = logging.getLogger(__name__)


class BackgroundTaskError(RuntimeError):
    """Base error for shared background task coordination."""


class InvalidBackgroundTaskError(BackgroundTaskError, ValueError):
    """Raised when task coordination input is invalid."""


class TaskLeaseLostError(BackgroundTaskError):
    """Raised when a task write uses a stale owner or fencing epoch."""


class BackgroundTaskClosedError(BackgroundTaskError):
    """Raised when operating on a closed task coordinator."""


@dataclass(frozen=True, slots=True)
class TaskLease:
    """Current shared lease state for a background task."""

    task_name: str
    owner_id: str | None
    epoch: int
    state: str
    acquired_at: float | None
    expires_at: float | None
    updated_at: float
    checkpoint_sequence: int

    def is_active_at(self, now: float) -> bool:
        return (
            self.state == "active"
            and self.expires_at is not None
            and now < self.expires_at
        )


@dataclass(frozen=True, slots=True)
class TaskCheckpoint:
    """Persisted checkpoint payload for a background task."""

    task_name: str
    payload: Any
    sequence: int
    updated_at: float


@dataclass(frozen=True, slots=True)
class TaskRunResult:
    """Result of one lease-based task execution attempt."""

    task_name: str
    executed: bool
    lease: TaskLease | None
    result: Any = None


_TASK_SCHEMA = """
CREATE TABLE IF NOT EXISTS scale_background_tasks (
    task_name TEXT PRIMARY KEY,
    owner_id TEXT,
    epoch INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'idle',
    acquired_at REAL,
    expires_at REAL,
    updated_at REAL NOT NULL,
    checkpoint_json TEXT,
    checkpoint_sequence INTEGER NOT NULL DEFAULT 0
);
"""

_VALID_TASK_STATES = frozenset({"idle", "active", "released", "completed", "expired"})


def _validate_name(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidBackgroundTaskError(f"{field} must be a non-empty string")
    resolved = value.strip()
    if len(resolved) > 128:
        raise InvalidBackgroundTaskError(f"{field} must be at most 128 characters")
    return resolved


def _validate_ttl(value: float, field: str = "ttl") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidBackgroundTaskError(f"{field} must be a number")
    resolved = float(value)
    if not math.isfinite(resolved) or resolved <= 0:
        raise InvalidBackgroundTaskError(f"{field} must be finite and positive")
    return resolved


def _resolve_timestamp(clock: Callable[[], float], now: float | None) -> float:
    if now is None:
        return float(clock())
    if isinstance(now, bool) or not isinstance(now, (int, float)):
        raise InvalidBackgroundTaskError("now must be a number")
    resolved = float(now)
    if not math.isfinite(resolved):
        raise InvalidBackgroundTaskError("now must be finite")
    return resolved


def _lease_from_row(row: sqlite3.Row) -> TaskLease:
    state = str(row["state"])
    if state not in _VALID_TASK_STATES:
        state = "idle"
    return TaskLease(
        task_name=str(row["task_name"]),
        owner_id=cast(str | None, row["owner_id"]),
        epoch=int(row["epoch"]),
        state=state,
        acquired_at=cast(float | None, row["acquired_at"]),
        expires_at=cast(float | None, row["expires_at"]),
        updated_at=float(row["updated_at"]),
        checkpoint_sequence=int(row["checkpoint_sequence"]),
    )


class BackgroundTaskCoordinator:
    """SQLite-backed task lease and checkpoint coordinator for replicas."""

    def __init__(
        self,
        path: str | Path = ":memory:",
        *,
        clock: Callable[[], float] = time.time,
        default_ttl: float = 30.0,
    ) -> None:
        if not callable(clock):
            raise InvalidBackgroundTaskError("clock must be callable")
        self._clock = clock
        self._default_ttl = _validate_ttl(default_ttl, "default_ttl")
        resolved = str(path)
        if resolved != ":memory:" and not resolved.startswith("file:"):
            Path(resolved).expanduser().resolve().parent.mkdir(
                parents=True, exist_ok=True
            )
        self._path = resolved
        self._lock = threading.RLock()
        self._closed = False
        self._connection = sqlite3.connect(
            resolved, check_same_thread=False, timeout=5.0, isolation_level=None
        )
        self._connection.row_factory = sqlite3.Row
        with self._lock:
            self._connection.execute("PRAGMA busy_timeout = 5000")
            self._connection.execute("PRAGMA journal_mode = WAL")
            self._connection.execute("PRAGMA synchronous = NORMAL")
            self._connection.executescript(_TASK_SCHEMA)

    @property
    def default_ttl(self) -> float:
        return self._default_ttl

    @property
    def closed(self) -> bool:
        return self._closed

    def _ensure_open_locked(self) -> None:
        if self._closed:
            raise BackgroundTaskClosedError("background task coordinator is closed")

    def _resolve_now(self, now: float | None) -> float:
        return _resolve_timestamp(self._clock, now)

    def _fetch_locked(self, task_name: str) -> sqlite3.Row | None:
        return cast(
            sqlite3.Row | None,
            self._connection.execute(
                "SELECT * FROM scale_background_tasks WHERE task_name = ?",
                (task_name,),
            ).fetchone(),
        )

    def acquire(
        self,
        task_name: str,
        owner_id: str,
        *,
        ttl: float | None = None,
        now: float | None = None,
    ) -> TaskLease | None:
        """Atomically acquire a task lease or take over an expired lease."""
        resolved_task = _validate_name(task_name, "task_name")
        resolved_owner = _validate_name(owner_id, "owner_id")
        resolved_ttl = self._default_ttl if ttl is None else _validate_ttl(ttl)
        with self._lock:
            self._ensure_open_locked()
            timestamp = self._resolve_now(now)
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._fetch_locked(resolved_task)
                if row is None:
                    self._connection.execute(
                        """
                        INSERT INTO scale_background_tasks (
                            task_name, owner_id, epoch, state, acquired_at,
                            expires_at, updated_at, checkpoint_json,
                            checkpoint_sequence
                        ) VALUES (?, NULL, 0, 'idle', NULL, NULL, ?, NULL, 0)
                        """,
                        (resolved_task, timestamp),
                    )
                    row = self._fetch_locked(resolved_task)
                    assert row is not None

                state = str(row["state"])
                expires_at = cast(float | None, row["expires_at"])
                same_owner = row["owner_id"] == resolved_owner
                active = (
                    state == "active"
                    and expires_at is not None
                    and expires_at > timestamp
                )
                if active and not same_owner:
                    self._connection.execute("COMMIT")
                    return None

                epoch = int(row["epoch"])
                acquired_at = cast(float | None, row["acquired_at"])
                if not active or not same_owner:
                    epoch += 1
                    acquired_at = timestamp
                new_expires = timestamp + resolved_ttl
                self._connection.execute(
                    """
                    UPDATE scale_background_tasks
                    SET owner_id = ?, epoch = ?, state = 'active',
                        acquired_at = ?, expires_at = ?, updated_at = ?
                    WHERE task_name = ?
                    """,
                    (
                        resolved_owner,
                        epoch,
                        acquired_at,
                        new_expires,
                        timestamp,
                        resolved_task,
                    ),
                )
                updated = self._fetch_locked(resolved_task)
                assert updated is not None
                self._connection.execute("COMMIT")
                return _lease_from_row(updated)
            except BaseException:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise

    def _require_active_locked(
        self,
        task_name: str,
        owner_id: str,
        epoch: int,
        timestamp: float,
    ) -> sqlite3.Row:
        row = self._fetch_locked(task_name)
        if row is None:
            raise TaskLeaseLostError(f"task '{task_name}' has no lease")
        if (
            str(row["state"]) != "active"
            or row["owner_id"] != owner_id
            or int(row["epoch"]) != int(epoch)
        ):
            raise TaskLeaseLostError(
                f"task '{task_name}' lease is held by another owner or epoch"
            )
        expires_at = cast(float | None, row["expires_at"])
        if expires_at is None or expires_at <= timestamp:
            self._connection.execute(
                """
                UPDATE scale_background_tasks
                SET state = 'expired', updated_at = ?
                WHERE task_name = ? AND owner_id = ? AND epoch = ?
                """,
                (timestamp, task_name, owner_id, int(epoch)),
            )
            raise TaskLeaseLostError(f"task '{task_name}' lease has expired")
        return row

    def renew(
        self,
        task_name: str,
        owner_id: str,
        epoch: int,
        *,
        ttl: float | None = None,
        now: float | None = None,
    ) -> TaskLease:
        """Extend an active task lease held by ``owner_id`` and ``epoch``."""
        resolved_task = _validate_name(task_name, "task_name")
        resolved_owner = _validate_name(owner_id, "owner_id")
        resolved_ttl = self._default_ttl if ttl is None else _validate_ttl(ttl)
        with self._lock:
            self._ensure_open_locked()
            timestamp = self._resolve_now(now)
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_active_locked(
                    resolved_task, resolved_owner, int(epoch), timestamp
                )
                self._connection.execute(
                    """
                    UPDATE scale_background_tasks
                    SET expires_at = ?, updated_at = ?
                    WHERE task_name = ?
                    """,
                    (timestamp + resolved_ttl, timestamp, resolved_task),
                )
                updated = self._fetch_locked(resolved_task)
                assert updated is not None
                self._connection.execute("COMMIT")
                return _lease_from_row(updated)
            except BaseException:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise

    def save_checkpoint(
        self,
        task_name: str,
        owner_id: str,
        epoch: int,
        payload: Any,
        *,
        sequence: int | None = None,
        now: float | None = None,
    ) -> TaskLease:
        """Persist a resumable checkpoint using the active fencing epoch."""
        resolved_task = _validate_name(task_name, "task_name")
        resolved_owner = _validate_name(owner_id, "owner_id")
        if isinstance(sequence, bool) or (
            sequence is not None and not isinstance(sequence, int)
        ):
            raise InvalidBackgroundTaskError("sequence must be an integer")
        try:
            payload_json = json.dumps(
                payload, separators=(",", ":"), sort_keys=True, allow_nan=False
            )
        except (TypeError, ValueError) as err:
            raise InvalidBackgroundTaskError(
                "checkpoint payload must be JSON serializable"
            ) from err
        with self._lock:
            self._ensure_open_locked()
            timestamp = self._resolve_now(now)
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._require_active_locked(
                    resolved_task, resolved_owner, int(epoch), timestamp
                )
                current_sequence = int(row["checkpoint_sequence"])
                next_sequence = (
                    current_sequence + 1 if sequence is None else int(sequence)
                )
                if next_sequence <= current_sequence:
                    raise InvalidBackgroundTaskError(
                        "checkpoint sequence must increase monotonically"
                    )
                self._connection.execute(
                    """
                    UPDATE scale_background_tasks
                    SET checkpoint_json = ?, checkpoint_sequence = ?, updated_at = ?
                    WHERE task_name = ?
                    """,
                    (payload_json, next_sequence, timestamp, resolved_task),
                )
                updated = self._fetch_locked(resolved_task)
                assert updated is not None
                self._connection.execute("COMMIT")
                return _lease_from_row(updated)
            except BaseException:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise

    def load_checkpoint(self, task_name: str) -> TaskCheckpoint | None:
        """Load the latest persisted checkpoint for ``task_name``."""
        resolved_task = _validate_name(task_name, "task_name")
        with self._lock:
            self._ensure_open_locked()
            row = self._fetch_locked(resolved_task)
            if row is None or row["checkpoint_json"] is None:
                return None
            raw_payload = str(row["checkpoint_json"])
            return TaskCheckpoint(
                task_name=resolved_task,
                payload=json.loads(raw_payload),
                sequence=int(row["checkpoint_sequence"]),
                updated_at=float(row["updated_at"]),
            )

    def release(
        self,
        task_name: str,
        owner_id: str,
        epoch: int,
        *,
        completed: bool = False,
        now: float | None = None,
    ) -> TaskLease:
        """Release a task lease after completion or an interrupted run."""
        resolved_task = _validate_name(task_name, "task_name")
        resolved_owner = _validate_name(owner_id, "owner_id")
        with self._lock:
            self._ensure_open_locked()
            timestamp = self._resolve_now(now)
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_active_locked(
                    resolved_task, resolved_owner, int(epoch), timestamp
                )
                state = "completed" if completed else "released"
                self._connection.execute(
                    """
                    UPDATE scale_background_tasks
                    SET state = ?, expires_at = ?, updated_at = ?
                    WHERE task_name = ?
                    """,
                    (state, timestamp, timestamp, resolved_task),
                )
                updated = self._fetch_locked(resolved_task)
                assert updated is not None
                self._connection.execute("COMMIT")
                return _lease_from_row(updated)
            except BaseException:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise

    def expire_leases(self, *, now: float | None = None) -> list[TaskLease]:
        """Mark active task leases whose TTL elapsed as expired."""
        with self._lock:
            self._ensure_open_locked()
            timestamp = self._resolve_now(now)
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                rows = cast(
                    list[sqlite3.Row],
                    self._connection.execute(
                        """
                        SELECT * FROM scale_background_tasks
                        WHERE state = 'active' AND expires_at IS NOT NULL
                          AND expires_at <= ?
                        ORDER BY task_name
                        """,
                        (timestamp,),
                    ).fetchall(),
                )
                self._connection.execute(
                    """
                    UPDATE scale_background_tasks
                    SET state = 'expired', updated_at = ?
                    WHERE state = 'active' AND expires_at IS NOT NULL
                      AND expires_at <= ?
                    """,
                    (timestamp, timestamp),
                )
                expired_rows: list[sqlite3.Row] = []
                for row in rows:
                    refreshed = self._fetch_locked(str(row["task_name"]))
                    if refreshed is not None:
                        expired_rows.append(refreshed)
                self._connection.execute("COMMIT")
                return [_lease_from_row(row) for row in expired_rows]
            except BaseException:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise

    def get(self, task_name: str) -> TaskLease | None:
        """Return the latest shared lease state for one task."""
        resolved_task = _validate_name(task_name, "task_name")
        with self._lock:
            self._ensure_open_locked()
            row = self._fetch_locked(resolved_task)
            return _lease_from_row(row) if row is not None else None

    def list_tasks(self) -> list[TaskLease]:
        """Return shared lease states for all registered tasks."""
        with self._lock:
            self._ensure_open_locked()
            rows = cast(
                list[sqlite3.Row],
                self._connection.execute(
                    "SELECT * FROM scale_background_tasks ORDER BY task_name"
                ).fetchall(),
            )
            return [_lease_from_row(row) for row in rows]

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._connection.close()


class TaskContext:
    """Execution context exposing the task checkpoint and lease operations."""

    def __init__(
        self,
        coordinator: BackgroundTaskCoordinator,
        task_name: str,
        owner_id: str,
        epoch: int,
        ttl: float,
        checkpoint: TaskCheckpoint | None,
    ) -> None:
        self._coordinator = coordinator
        self.task_name = task_name
        self.owner_id = owner_id
        self.epoch = epoch
        self.ttl = ttl
        self.checkpoint = checkpoint

    @property
    def checkpoint_payload(self) -> Any:
        return self.checkpoint.payload if self.checkpoint is not None else None

    def renew(self, *, now: float | None = None) -> TaskLease:
        return self._coordinator.renew(
            self.task_name,
            self.owner_id,
            self.epoch,
            ttl=self.ttl,
            now=now,
        )

    def save_checkpoint(
        self,
        payload: Any,
        *,
        sequence: int | None = None,
        now: float | None = None,
    ) -> TaskCheckpoint:
        lease = self._coordinator.save_checkpoint(
            self.task_name,
            self.owner_id,
            self.epoch,
            payload,
            sequence=sequence,
            now=now,
        )
        self.checkpoint = TaskCheckpoint(
            task_name=self.task_name,
            payload=payload,
            sequence=lease.checkpoint_sequence,
            updated_at=lease.updated_at,
        )
        return self.checkpoint


TaskHandler = Callable[[TaskContext], Any]


class BackgroundTaskRunner:
    """Runs registered background tasks under shared leases and checkpoints."""

    def __init__(
        self,
        coordinator: BackgroundTaskCoordinator,
        owner_id: str,
        tasks: Mapping[str, TaskHandler] | None = None,
        *,
        ttl: float | None = None,
    ) -> None:
        self.coordinator = coordinator
        self.owner_id = _validate_name(owner_id, "owner_id")
        self._tasks: dict[str, TaskHandler] = {}
        for name, handler in (tasks or {}).items():
            self.register(name, handler)
        self.ttl = coordinator.default_ttl if ttl is None else _validate_ttl(ttl, "ttl")

    def register(self, task_name: str, handler: TaskHandler) -> None:
        resolved = _validate_name(task_name, "task_name")
        if not callable(handler):
            raise InvalidBackgroundTaskError("handler must be callable")
        self._tasks[resolved] = handler

    def task_names(self) -> list[str]:
        return sorted(self._tasks)

    def run_task(
        self,
        task_name: str,
        *,
        ttl: float | None = None,
        now: float | None = None,
    ) -> TaskRunResult:
        resolved_task = _validate_name(task_name, "task_name")
        handler = self._tasks.get(resolved_task)
        if handler is None:
            raise InvalidBackgroundTaskError(f"unknown background task '{task_name}'")
        resolved_ttl = self.ttl if ttl is None else _validate_ttl(ttl)
        lease = self.coordinator.acquire(
            resolved_task,
            self.owner_id,
            ttl=resolved_ttl,
            now=now,
        )
        if lease is None:
            return TaskRunResult(
                task_name=resolved_task,
                executed=False,
                lease=self.coordinator.get(resolved_task),
            )
        checkpoint = self.coordinator.load_checkpoint(resolved_task)
        context = TaskContext(
            coordinator=self.coordinator,
            task_name=resolved_task,
            owner_id=self.owner_id,
            epoch=lease.epoch,
            ttl=resolved_ttl,
            checkpoint=checkpoint,
        )
        try:
            result = handler(context)
        except BaseException:
            try:
                self.coordinator.release(
                    resolved_task,
                    self.owner_id,
                    lease.epoch,
                    completed=False,
                    now=now,
                )
            except TaskLeaseLostError:
                logger.warning(
                    "Background task %s lost its lease before failure release",
                    resolved_task,
                )
            raise
        final_lease = self.coordinator.release(
            resolved_task,
            self.owner_id,
            lease.epoch,
            completed=True,
            now=now,
        )
        return TaskRunResult(
            task_name=resolved_task,
            executed=True,
            lease=final_lease,
            result=result,
        )

    def run_available(
        self,
        *,
        task_names: list[str] | None = None,
        ttl: float | None = None,
        now: float | None = None,
    ) -> list[TaskRunResult]:
        names = sorted(task_names) if task_names is not None else self.task_names()
        results: list[TaskRunResult] = []
        for task_name in names:
            try:
                results.append(self.run_task(task_name, ttl=ttl, now=now))
            except Exception:
                logger.exception("Background task %s failed", task_name)
        return results


class BackgroundTaskService:
    """Periodic thread that runs leased background tasks on each replica."""

    def __init__(
        self,
        runner: BackgroundTaskRunner,
        *,
        interval_seconds: float = 30.0,
        initial_delay_seconds: float | None = None,
        task_names: list[str] | None = None,
    ) -> None:
        self.runner = runner
        if interval_seconds <= 0:
            raise InvalidBackgroundTaskError("interval_seconds must be positive")
        self.interval_seconds = float(interval_seconds)
        self.initial_delay_seconds = (
            self.interval_seconds
            if initial_delay_seconds is None
            else max(0.0, float(initial_delay_seconds))
        )
        self.task_names = list(task_names) if task_names is not None else None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def run_once(self) -> list[TaskRunResult]:
        return self.runner.run_available(task_names=self.task_names)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="scale-background-tasks", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        delay = self.initial_delay_seconds
        while not self._stop_event.wait(delay):
            try:
                self.run_once()
            except Exception:
                logger.exception("Leased background task pass failed")
            delay = self.interval_seconds

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None


def lease_expiry_task(
    lease_manager: CameraLeaseManager,
) -> TaskHandler:
    """Build the leased task that expires due control-plane camera leases."""

    def handler(context: TaskContext) -> dict[str, Any]:
        previous_total = 0
        previous = context.checkpoint_payload
        if isinstance(previous, Mapping):
            raw_total = previous.get("total_expired", 0)
            if isinstance(raw_total, int) and raw_total >= 0:
                previous_total = raw_total
        expired: list[CameraLease] = lease_manager.expire_leases()
        expired_ids = [lease.camera_id for lease in expired]
        context.save_checkpoint(
            {
                "total_expired": previous_total + len(expired),
                "last_expired_camera_ids": expired_ids,
            }
        )
        return {"expired": len(expired), "total_expired": previous_total + len(expired)}

    return handler
