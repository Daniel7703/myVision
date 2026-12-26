"""Tests for the node-level stream supervisor and simulated stream lifecycles."""

from __future__ import annotations

import sys
import time
import unittest
from collections.abc import Sequence
from typing import Any

from myVision.scale.bus import BusMessage
from myVision.scale.memory import InMemoryEventBus
from myVision.scale.stream_supervisor import (
    StreamKind,
    StreamNotFoundError,
    StreamPhase,
    StreamProcess,
    StreamSpec,
    StreamSpecError,
    StreamStatus,
    StreamSupervisor,
    SubprocessStreamProcess,
)
from myVision.test.scale_contract_suite import wait_until


class SimulatedStreamProcess:
    """In-memory stream process with manual disconnect and failure injection."""

    def __init__(
        self,
        factory: SimulatedStreamFactory,
        spec: StreamSpec,
    ) -> None:
        self.factory = factory
        self.spec = spec
        self.alive = False
        self.start_count = 0
        self.stop_count = 0
        self.stop_timeouts: list[float | None] = []

    def start(self) -> None:
        self.start_count += 1
        self.factory.started.append(self)
        if self.spec.stream_id in self.factory.fail_always:
            raise RuntimeError(f"permanent start failure for {self.spec.stream_id}")
        remaining = self.factory.fail_remaining.get(self.spec.stream_id, 0)
        if remaining > 0:
            self.factory.fail_remaining[self.spec.stream_id] = remaining - 1
            raise RuntimeError(f"transient start failure for {self.spec.stream_id}")
        self.alive = True

    def is_alive(self) -> bool:
        return self.alive

    def stop(self, timeout: float | None = None) -> None:
        self.stop_count += 1
        self.stop_timeouts.append(timeout)
        self.factory.stop_log.append((self.spec.stream_id, self))
        self.alive = False

    def disconnect(self) -> None:
        self.alive = False


class SimulatedStreamFactory:
    def __init__(
        self,
        *,
        fail_always: Sequence[str] = (),
        fail_remaining: dict[str, int] | None = None,
    ) -> None:
        self.fail_always = set(fail_always)
        self.fail_remaining = dict(fail_remaining or {})
        self.processes: list[SimulatedStreamProcess] = []
        self.started: list[SimulatedStreamProcess] = []
        self.stop_log: list[tuple[str, SimulatedStreamProcess]] = []

    def create(self, spec: StreamSpec) -> StreamProcess:
        process = SimulatedStreamProcess(self, spec)
        self.processes.append(process)
        return process

    def processes_for(self, stream_id: str) -> list[SimulatedStreamProcess]:
        return [
            process for process in self.processes if process.spec.stream_id == stream_id
        ]

    def latest(self, stream_id: str) -> SimulatedStreamProcess:
        matching = self.processes_for(stream_id)
        if not matching:
            raise AssertionError(f"no process created for {stream_id}")
        return matching[-1]


def _spec(stream_id: str, camera_id: str, kind: StreamKind) -> StreamSpec:
    return StreamSpec(
        stream_id=stream_id,
        camera_id=camera_id,
        kind=kind,
        source=f"rtsp://10.0.0.1:554/{stream_id}",
        roles=("detect",),
    )


class TestStreamSupervisor(unittest.TestCase):
    def _status(self, supervisor: StreamSupervisor, stream_id: str) -> StreamStatus:
        status = supervisor.status(stream_id)
        if status is None:
            self.fail(f"missing status for {stream_id}")
        return status

    def test_starts_multiple_streams_and_publishes_status(self) -> None:
        factory = SimulatedStreamFactory()
        bus = InMemoryEventBus()
        published: list[BusMessage] = []
        subscription = bus.subscribe("streams/*/*/status", published.append)
        callbacks: list[StreamStatus] = []
        supervisor = StreamSupervisor(
            "node-1",
            factory,
            event_bus=bus,
            on_status=callbacks.append,
            monitor_interval=0.01,
            reconnect_backoff=0.01,
        )
        self.addCleanup(subscription.close)
        self.addCleanup(supervisor.stop)

        specs = [
            _spec("cam-a-main", "cam-a", StreamKind.FFMPEG),
            _spec("cam-b-live", "cam-b", StreamKind.GO2RTC),
        ]
        for spec in specs:
            supervisor.add_stream(spec)
            self.assertEqual(
                self._status(supervisor, spec.stream_id).phase,
                StreamPhase.STOPPED,
            )

        supervisor.start()
        wait_until(
            self,
            lambda: all(
                self._status(supervisor, spec.stream_id).phase == StreamPhase.RUNNING
                for spec in specs
            ),
        )

        for spec in specs:
            status = self._status(supervisor, spec.stream_id)
            self.assertEqual(status.node_id, "node-1")
            self.assertEqual(status.camera_id, spec.camera_id)
            self.assertEqual(status.kind, spec.kind)
            self.assertEqual(status.generation, 1)
            self.assertEqual(status.reconnect_count, 0)
            self.assertEqual(status.last_error, None)
            self.assertTrue(factory.latest(spec.stream_id).alive)
            self.assertEqual(factory.latest(spec.stream_id).start_count, 1)

        self.assertTrue(callbacks)
        messages_by_stream: dict[str, list[dict[str, Any]]] = {}
        for message in published:
            payload = dict(message.payload)
            self.assertEqual(payload["node_id"], "node-1")
            self.assertIn(payload["kind"], {"ffmpeg", "go2rtc"})
            self.assertEqual(message.key, payload["camera_id"])
            messages_by_stream.setdefault(str(payload["stream_id"]), []).append(payload)
        for spec in specs:
            payloads = messages_by_stream[spec.stream_id]
            phases = [payload["phase"] for payload in payloads]
            self.assertIn(StreamPhase.STARTING.value, phases)
            self.assertIn(StreamPhase.RUNNING.value, phases)
            self.assertEqual(payloads[-1]["phase"], StreamPhase.RUNNING.value)
            self.assertEqual(payloads[-1]["camera_id"], spec.camera_id)

    def test_disconnect_reconnects_only_failed_stream(self) -> None:
        factory = SimulatedStreamFactory()
        supervisor = StreamSupervisor(
            "node-1",
            factory,
            monitor_interval=0.01,
            reconnect_backoff=0.01,
            max_reconnect_backoff=0.02,
        )
        self.addCleanup(supervisor.stop)
        supervisor.add_stream(_spec("cam-a", "cam-a", StreamKind.FFMPEG))
        supervisor.add_stream(_spec("cam-b", "cam-b", StreamKind.GO2RTC))
        supervisor.start()
        wait_until(
            self,
            lambda: (
                self._status(supervisor, "cam-a").phase == StreamPhase.RUNNING
                and self._status(supervisor, "cam-b").phase == StreamPhase.RUNNING
            ),
        )

        failed_process = factory.latest("cam-a")
        healthy_process = factory.latest("cam-b")
        failed_process.disconnect()

        wait_until(
            self,
            lambda: (
                self._status(supervisor, "cam-a").phase == StreamPhase.RUNNING
                and self._status(supervisor, "cam-a").generation >= 2
            ),
        )
        reconnected = self._status(supervisor, "cam-a")
        self.assertGreaterEqual(reconnected.reconnect_count, 1)
        self.assertEqual(reconnected.last_error, None)
        self.assertEqual(len(factory.processes_for("cam-a")), 2)
        self.assertTrue(factory.latest("cam-a").alive)
        self.assertEqual(failed_process.stop_count, 1)

        healthy = self._status(supervisor, "cam-b")
        self.assertEqual(healthy.phase, StreamPhase.RUNNING)
        self.assertEqual(healthy.generation, 1)
        self.assertEqual(healthy.reconnect_count, 0)
        self.assertIs(factory.latest("cam-b"), healthy_process)
        self.assertEqual(healthy_process.start_count, 1)
        self.assertEqual(healthy_process.stop_count, 0)
        self.assertTrue(healthy_process.alive)

    def test_transient_failure_recovers_while_other_stream_runs(self) -> None:
        factory = SimulatedStreamFactory(fail_remaining={"cam-a": 1})
        supervisor = StreamSupervisor(
            "node-1",
            factory,
            monitor_interval=0.01,
            reconnect_backoff=0.01,
        )
        self.addCleanup(supervisor.stop)
        supervisor.add_stream(_spec("cam-a", "cam-a", StreamKind.FFMPEG))
        supervisor.add_stream(_spec("cam-b", "cam-b", StreamKind.GO2RTC))
        supervisor.start()

        wait_until(
            self,
            lambda: (
                self._status(supervisor, "cam-a").phase == StreamPhase.RUNNING
                and self._status(supervisor, "cam-a").generation >= 2
            ),
        )
        status = self._status(supervisor, "cam-a")
        self.assertGreaterEqual(status.reconnect_count, 1)
        self.assertEqual(status.consecutive_failures, 0)
        self.assertIsNone(status.last_error)
        self.assertEqual(len(factory.processes_for("cam-a")), 2)
        self.assertTrue(factory.latest("cam-a").alive)

        healthy = self._status(supervisor, "cam-b")
        self.assertEqual(healthy.phase, StreamPhase.RUNNING)
        self.assertEqual(healthy.generation, 1)
        self.assertEqual(len(factory.processes_for("cam-b")), 1)
        self.assertTrue(factory.latest("cam-b").alive)

    def test_permanent_stream_failure_is_isolated(self) -> None:
        factory = SimulatedStreamFactory(fail_always={"cam-a"})
        supervisor = StreamSupervisor(
            "node-1",
            factory,
            monitor_interval=0.01,
            reconnect_backoff=0.01,
            max_consecutive_failures=2,
        )
        self.addCleanup(supervisor.stop)
        supervisor.add_stream(_spec("cam-a", "cam-a", StreamKind.FFMPEG))
        supervisor.add_stream(_spec("cam-b", "cam-b", StreamKind.GO2RTC))
        supervisor.start()

        wait_until(
            self,
            lambda: self._status(supervisor, "cam-a").phase == StreamPhase.FAILED,
        )
        failed = self._status(supervisor, "cam-a")
        self.assertEqual(failed.generation, 2)
        self.assertEqual(failed.reconnect_count, 2)
        self.assertEqual(failed.consecutive_failures, 2)
        self.assertIn("permanent start failure", failed.last_error or "")
        self.assertEqual(len(factory.processes_for("cam-a")), 2)

        healthy = self._status(supervisor, "cam-b")
        self.assertEqual(healthy.phase, StreamPhase.RUNNING)
        self.assertEqual(healthy.generation, 1)
        self.assertEqual(healthy.reconnect_count, 0)
        self.assertTrue(factory.latest("cam-b").alive)

        attempts = len(factory.processes_for("cam-a"))
        time.sleep(0.05)
        self.assertEqual(len(factory.processes_for("cam-a")), attempts)
        self.assertEqual(self._status(supervisor, "cam-b").phase, StreamPhase.RUNNING)

    def test_stop_order_and_cleanup(self) -> None:
        factory = SimulatedStreamFactory()
        supervisor = StreamSupervisor(
            "node-1",
            factory,
            monitor_interval=0.01,
            reconnect_backoff=0.01,
            stop_timeout=2.0,
        )
        for stream_id in ("first", "second", "third"):
            supervisor.add_stream(
                _spec(stream_id, f"cam-{stream_id}", StreamKind.FFMPEG)
            )
        supervisor.start()
        wait_until(
            self,
            lambda: all(
                self._status(supervisor, stream_id).phase == StreamPhase.RUNNING
                for stream_id in ("first", "second", "third")
            ),
        )

        supervisor.stop()
        for stream_id in ("first", "second", "third"):
            self.assertEqual(
                self._status(supervisor, stream_id).phase,
                StreamPhase.STOPPED,
            )
            process = factory.latest(stream_id)
            self.assertFalse(process.alive)
            self.assertEqual(process.stop_count, 1)
            self.assertEqual(process.stop_timeouts, [2.0])
        self.assertEqual(
            [stream_id for stream_id, _ in factory.stop_log],
            ["third", "second", "first"],
        )

        stop_count = len(factory.stop_log)
        supervisor.stop()
        self.assertEqual(len(factory.stop_log), stop_count)

    def test_dynamic_add_remove_and_unknown_stream(self) -> None:
        factory = SimulatedStreamFactory()
        supervisor = StreamSupervisor(
            "node-1",
            factory,
            monitor_interval=0.01,
            reconnect_backoff=0.01,
        )
        self.addCleanup(supervisor.stop)
        supervisor.add_stream(_spec("cam-a", "cam-a", StreamKind.FFMPEG))
        supervisor.start()
        wait_until(
            self,
            lambda: self._status(supervisor, "cam-a").phase == StreamPhase.RUNNING,
        )

        supervisor.add_stream(_spec("cam-b", "cam-b", StreamKind.GO2RTC))
        wait_until(
            self,
            lambda: self._status(supervisor, "cam-b").phase == StreamPhase.RUNNING,
        )

        supervisor.remove_stream("cam-b")
        self.assertIsNone(supervisor.status("cam-b"))
        self.assertFalse(factory.latest("cam-b").alive)
        self.assertEqual(
            self._status(supervisor, "cam-a").phase,
            StreamPhase.RUNNING,
        )
        self.assertTrue(factory.latest("cam-a").alive)

        with self.assertRaises(StreamNotFoundError):
            supervisor.remove_stream("cam-b")
        with self.assertRaises(StreamSpecError):
            supervisor.add_stream(_spec("cam-a", "cam-a", StreamKind.FFMPEG))
        with self.assertRaises(StreamSpecError):
            StreamSpec(stream_id="", camera_id="cam-a")

    def test_subprocess_process_lifecycle(self) -> None:
        process = SubprocessStreamProcess(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stop_timeout=2.0,
        )
        self.assertFalse(process.is_alive())
        process.start()
        self.assertTrue(process.is_alive())
        process.stop()
        self.assertFalse(process.is_alive())
        process.stop()
        self.assertFalse(process.is_alive())


if __name__ == "__main__":
    unittest.main()
