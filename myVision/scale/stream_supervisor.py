"""Node-level supervisor for camera capture processes and their lifecycles."""

from __future__ import annotations

import logging
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol

from myVision.scale.bus import EventBus, EventBusError

logger = logging.getLogger(__name__)


class StreamSupervisorError(RuntimeError):
    """Base error for stream supervisor operations."""


class StreamSpecError(StreamSupervisorError, ValueError):
    """Raised when a stream specification is invalid or duplicated."""


class StreamNotFoundError(StreamSupervisorError):
    """Raised when a stream identifier is unknown to the supervisor."""


class StreamProcessError(StreamSupervisorError):
    """Raised when a stream process cannot be started or stopped cleanly."""


class StreamKind(str, Enum):
    FFMPEG = "ffmpeg"
    GO2RTC = "go2rtc"


class StreamPhase(str, Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    RECONNECTING = "reconnecting"
    STOPPING = "stopping"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class StreamSpec:
    """Desired capture stream managed by a node supervisor."""

    stream_id: str
    camera_id: str
    kind: StreamKind = StreamKind.FFMPEG
    source: str = ""
    roles: tuple[str, ...] = ()
    command: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.stream_id:
            raise StreamSpecError("stream_id must not be empty")
        if not self.camera_id:
            raise StreamSpecError("camera_id must not be empty")


@dataclass(frozen=True, slots=True)
class StreamStatus:
    """Observable state snapshot for one supervised stream."""

    node_id: str
    stream_id: str
    camera_id: str
    kind: StreamKind
    phase: StreamPhase
    generation: int
    reconnect_count: int
    consecutive_failures: int
    last_error: str | None
    updated_at: float


class StreamProcess(Protocol):
    """Process-like object implementing a single capture backend lifecycle."""

    def start(self) -> None: ...

    def is_alive(self) -> bool: ...

    def stop(self, timeout: float | None = None) -> None: ...


class StreamProcessFactory(Protocol):
    """Create a fresh process object for each supervised start attempt."""

    def create(self, spec: StreamSpec) -> StreamProcess: ...


class SubprocessStreamProcess:
    """Manage one external command process such as ffmpeg or go2rtc."""

    def __init__(
        self,
        command: Sequence[str],
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        stop_timeout: float = 5.0,
    ) -> None:
        if not command:
            raise StreamProcessError("command must not be empty")
        self._command = tuple(command)
        self._cwd = cwd
        self._env = dict(env) if env is not None else None
        self._stop_timeout = stop_timeout
        self._process: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        if self.is_alive():
            raise StreamProcessError("process is already running")
        try:
            self._process = subprocess.Popen(
                self._command,
                cwd=self._cwd,
                env=self._env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as err:
            self._process = None
            raise StreamProcessError(str(err)) from err

    def is_alive(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def stop(self, timeout: float | None = None) -> None:
        process = self._process
        self._process = None
        if process is None:
            return
        if process.poll() is not None:
            return
        process.terminate()
        wait_timeout = self._stop_timeout if timeout is None else timeout
        try:
            process.wait(timeout=wait_timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=wait_timeout)


class CommandStreamFactory:
    """Build subprocess-backed stream processes from a command resolver."""

    def __init__(
        self,
        command_builder: Callable[[StreamSpec], Sequence[str]],
        *,
        stop_timeout: float = 5.0,
    ) -> None:
        self._command_builder = command_builder
        self._stop_timeout = stop_timeout

    def create(self, spec: StreamSpec) -> StreamProcess:
        return SubprocessStreamProcess(
            self._command_builder(spec),
            stop_timeout=self._stop_timeout,
        )


@dataclass(slots=True)
class _StreamRuntime:
    spec: StreamSpec
    process: StreamProcess | None = None
    phase: StreamPhase = StreamPhase.STOPPED
    generation: int = 0
    reconnect_count: int = 0
    consecutive_failures: int = 0
    next_attempt_at: float = 0.0
    last_error: str | None = None
    updated_at: float = 0.0


class StreamSupervisor:
    """Supervise all capture streams on one edge node.

    Streams are isolated from each other: a failed start, crash, or reconnect
    on one stream never changes the lifecycle of another stream. Reconnects use
    capped exponential backoff and stop requests always run in reverse start
    order after the monitor thread has been stopped.
    """

    def __init__(
        self,
        node_id: str,
        factory: StreamProcessFactory,
        *,
        event_bus: EventBus | None = None,
        on_status: Callable[[StreamStatus], None] | None = None,
        status_topic_prefix: str = "streams",
        monitor_interval: float = 0.05,
        reconnect_backoff: float = 0.1,
        max_reconnect_backoff: float = 5.0,
        stop_timeout: float = 5.0,
        max_consecutive_failures: int | None = None,
    ) -> None:
        if not node_id:
            raise StreamSupervisorError("node_id must not be empty")
        if monitor_interval <= 0:
            raise StreamSupervisorError("monitor_interval must be positive")
        if reconnect_backoff < 0 or max_reconnect_backoff < reconnect_backoff:
            raise StreamSupervisorError("invalid reconnect backoff range")
        if stop_timeout <= 0:
            raise StreamSupervisorError("stop_timeout must be positive")
        if max_consecutive_failures is not None and max_consecutive_failures < 1:
            raise StreamSupervisorError("max_consecutive_failures must be positive")

        self.node_id = node_id
        self._factory = factory
        self._event_bus = event_bus
        self._on_status = on_status
        self._status_topic_prefix = status_topic_prefix
        self._monitor_interval = monitor_interval
        self._reconnect_backoff = reconnect_backoff
        self._max_reconnect_backoff = max_reconnect_backoff
        self._stop_timeout = stop_timeout
        self._max_consecutive_failures = max_consecutive_failures

        self._lock = threading.RLock()
        self._runtimes: dict[str, _StreamRuntime] = {}
        self._start_order: list[str] = []
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._active = False

    def add_stream(self, spec: StreamSpec) -> None:
        """Register a stream and start it immediately when the node is active."""
        with self._lock:
            if spec.stream_id in self._runtimes:
                raise StreamSpecError(f"duplicate stream {spec.stream_id!r}")
            runtime = _StreamRuntime(spec=spec, updated_at=time.monotonic())
            self._runtimes[spec.stream_id] = runtime
            self._start_order.append(spec.stream_id)
            if self._active:
                self._start_attempt(runtime)

    def remove_stream(self, stream_id: str) -> None:
        """Stop and unregister a single stream without touching other streams."""
        with self._lock:
            runtime = self._runtimes.pop(stream_id, None)
            if runtime is None:
                raise StreamNotFoundError(stream_id)
            if stream_id in self._start_order:
                self._start_order.remove(stream_id)
            if runtime.process is not None:
                self._transition(runtime, StreamPhase.STOPPING)
                self._stop_runtime(runtime)

    def start(self) -> None:
        """Start the monitor thread and all registered streams."""
        with self._lock:
            if self._active:
                return
            self._active = True
            self._stop_event = threading.Event()
            for runtime in self._runtimes.values():
                if runtime.phase == StreamPhase.FAILED:
                    runtime.phase = StreamPhase.STOPPED
            thread = threading.Thread(
                target=self._run_monitor,
                name=f"stream-supervisor-{self.node_id}",
                daemon=True,
            )
            self._thread = thread
            thread.start()
            for runtime in self._runtimes.values():
                if runtime.process is None and runtime.phase in (
                    StreamPhase.STOPPED,
                    StreamPhase.RECONNECTING,
                ):
                    self._start_attempt(runtime)

    def stop(self) -> None:
        """Stop every stream in reverse start order and clear live handles."""
        with self._lock:
            thread = self._thread
            was_active = self._active
            self._active = False
            self._stop_event.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=self._stop_timeout)
            if thread.is_alive():
                logger.warning(
                    "Stream supervisor %s monitor thread did not stop", self.node_id
                )
        with self._lock:
            self._thread = None
            has_live_runtime = any(
                runtime.process is not None
                or runtime.phase not in (StreamPhase.STOPPED, StreamPhase.FAILED)
                for runtime in self._runtimes.values()
            )
            if not was_active and not has_live_runtime:
                return
            for runtime in self._runtimes.values():
                if runtime.phase != StreamPhase.STOPPED:
                    self._transition(runtime, StreamPhase.STOPPING)
            for stream_id in reversed(self._start_order):
                selected = self._runtimes.get(stream_id)
                if selected is not None:
                    self._stop_runtime(selected)

    def status(self, stream_id: str) -> StreamStatus | None:
        with self._lock:
            runtime = self._runtimes.get(stream_id)
            if runtime is None:
                return None
            return self._snapshot(runtime)

    def statuses(self) -> dict[str, StreamStatus]:
        with self._lock:
            return {
                stream_id: self._snapshot(runtime)
                for stream_id, runtime in self._runtimes.items()
            }

    def __enter__(self) -> StreamSupervisor:
        self.start()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.stop()

    def _run_monitor(self) -> None:
        while not self._stop_event.wait(self._monitor_interval):
            with self._lock:
                if not self._active:
                    return
                now = time.monotonic()
                runtimes = list(self._runtimes.values())
                for runtime in runtimes:
                    if self._stop_event.is_set() or not self._active:
                        return
                    try:
                        self._check_runtime(runtime, now)
                    except Exception:
                        logger.exception(
                            "Stream supervisor %s failed to check stream %s",
                            self.node_id,
                            runtime.spec.stream_id,
                        )

    def _check_runtime(self, runtime: _StreamRuntime, now: float) -> None:
        if runtime.phase == StreamPhase.RUNNING:
            process = runtime.process
            if process is not None and not process.is_alive():
                runtime.process = None
                self._stop_process(process)
                runtime.reconnect_count += 1
                runtime.consecutive_failures += 1
                runtime.last_error = "stream disconnected"
                runtime.next_attempt_at = now + self._backoff(
                    runtime.consecutive_failures
                )
                self._transition(runtime, StreamPhase.RECONNECTING)
            return

        if runtime.phase == StreamPhase.RECONNECTING and now >= runtime.next_attempt_at:
            self._start_attempt(runtime)

    def _start_attempt(self, runtime: _StreamRuntime) -> None:
        runtime.generation += 1
        runtime.updated_at = time.monotonic()
        self._transition(runtime, StreamPhase.STARTING)
        process: StreamProcess | None = None
        try:
            process = self._factory.create(runtime.spec)
            process.start()
            if not process.is_alive():
                raise StreamProcessError("stream process exited immediately")
        except Exception as err:
            if process is not None:
                self._stop_process(process)
            runtime.process = None
            runtime.reconnect_count += 1
            runtime.consecutive_failures += 1
            runtime.last_error = str(err)
            if (
                self._max_consecutive_failures is not None
                and runtime.consecutive_failures >= self._max_consecutive_failures
            ):
                self._transition(runtime, StreamPhase.FAILED)
            else:
                runtime.next_attempt_at = time.monotonic() + self._backoff(
                    runtime.consecutive_failures
                )
                self._transition(runtime, StreamPhase.RECONNECTING)
            logger.warning(
                "Stream %s on node %s failed to start: %s",
                runtime.spec.stream_id,
                self.node_id,
                err,
            )
            return

        runtime.process = process
        runtime.consecutive_failures = 0
        runtime.last_error = None
        self._transition(runtime, StreamPhase.RUNNING)

    def _stop_runtime(self, runtime: _StreamRuntime) -> None:
        process = runtime.process
        runtime.process = None
        if process is not None:
            self._stop_process(process)
        self._transition(runtime, StreamPhase.STOPPED)

    def _stop_process(self, process: StreamProcess) -> None:
        try:
            process.stop(timeout=self._stop_timeout)
        except Exception as err:
            logger.warning(
                "Failed to stop stream process on node %s: %s", self.node_id, err
            )

    def _backoff(self, failures: int) -> float:
        exponent = max(0, failures - 1)
        delay: float = min(
            self._reconnect_backoff * float(2**exponent),
            self._max_reconnect_backoff,
        )
        return delay

    def _snapshot(self, runtime: _StreamRuntime) -> StreamStatus:
        return StreamStatus(
            node_id=self.node_id,
            stream_id=runtime.spec.stream_id,
            camera_id=runtime.spec.camera_id,
            kind=runtime.spec.kind,
            phase=runtime.phase,
            generation=runtime.generation,
            reconnect_count=runtime.reconnect_count,
            consecutive_failures=runtime.consecutive_failures,
            last_error=runtime.last_error,
            updated_at=runtime.updated_at,
        )

    def _transition(self, runtime: _StreamRuntime, phase: StreamPhase) -> None:
        runtime.phase = phase
        runtime.updated_at = time.monotonic()
        status = self._snapshot(runtime)
        self._publish(status)

    def _publish(self, status: StreamStatus) -> None:
        payload: dict[str, Any] = {
            "node_id": status.node_id,
            "stream_id": status.stream_id,
            "camera_id": status.camera_id,
            "kind": status.kind.value,
            "phase": status.phase.value,
            "generation": status.generation,
            "reconnect_count": status.reconnect_count,
            "consecutive_failures": status.consecutive_failures,
            "last_error": status.last_error,
            "updated_at": status.updated_at,
        }
        if self._on_status is not None:
            try:
                self._on_status(status)
            except Exception:
                logger.exception(
                    "Stream status callback failed for %s on node %s",
                    status.stream_id,
                    self.node_id,
                )
        if self._event_bus is not None:
            topic = (
                f"{self._status_topic_prefix}/{self.node_id}/{status.stream_id}/status"
            )
            try:
                self._event_bus.publish(
                    topic,
                    payload,
                    key=status.camera_id,
                )
            except EventBusError as err:
                logger.warning(
                    "Failed to publish status for stream %s on node %s: %s",
                    status.stream_id,
                    self.node_id,
                    err,
                )
