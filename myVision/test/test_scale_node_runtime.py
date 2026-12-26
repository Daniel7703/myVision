"""Tests for node runtime process/SHM layout and camera scaling."""

from __future__ import annotations

import os
import threading
import unittest
from concurrent.futures import wait
from unittest.mock import patch

from myVision.scale.analysis_pool import AnalysisTask
from myVision.scale.node_runtime import (
    DEFAULT_MAX_FRAME_SLOTS,
    DEFAULT_MAX_TOTAL_FRAME_BYTES,
    RUNTIME_COMPATIBILITY_ENV,
    NodeRuntime,
    NodeRuntimeClosedError,
    NodeRuntimeConfigError,
    NodeRuntimeError,
    build_resource_plan,
    resolve_compatibility_fallback,
)


class TestNodeRuntime(unittest.TestCase):
    def test_default_plan_is_constant_for_any_camera_count(self) -> None:
        plans = [build_resource_plan(count) for count in (0, 1, 10, 100)]
        for count, plan in zip((0, 1, 10, 100), plans):
            with self.subTest(camera_count=count):
                self.assertEqual(plan.camera_count, count)
                self.assertEqual(plan.python_processes, 1)
                self.assertEqual(plan.camera_python_processes, 0)
                self.assertEqual(plan.worker_threads, 3)
                self.assertEqual(plan.frame_slots, DEFAULT_MAX_FRAME_SLOTS)
                self.assertEqual(plan.frame_bytes, DEFAULT_MAX_TOTAL_FRAME_BYTES)
                self.assertEqual(plan.per_camera_shm_slots, 0)
                self.assertEqual(plan.per_camera_shm_bytes, 0)
                self.assertEqual(plan.stream_subprocesses, count)
                self.assertFalse(plan.compatibility_fallback)

        custom = build_resource_plan(
            20,
            analysis_workers=4,
            detector_workers=2,
            streams_per_camera=2,
            max_frame_slots=12,
            max_total_frame_bytes=1024,
        )
        self.assertEqual(custom.python_processes, 1)
        self.assertEqual(custom.camera_python_processes, 0)
        self.assertEqual(custom.worker_threads, 6)
        self.assertEqual(custom.frame_slots, 12)
        self.assertEqual(custom.frame_bytes, 1024)
        self.assertEqual(custom.stream_subprocesses, 40)
        self.assertEqual(custom.per_camera_shm_slots, 0)
        self.assertEqual(custom.per_camera_shm_bytes, 0)

    def test_compatibility_fallback_restores_legacy_linear_layout(self) -> None:
        small = build_resource_plan(
            2,
            compatibility_fallback=True,
            legacy_shm_slots_per_camera=5,
            legacy_frame_bytes=100,
        )
        large = build_resource_plan(
            8,
            compatibility_fallback=True,
            legacy_shm_slots_per_camera=5,
            legacy_frame_bytes=100,
        )
        self.assertEqual(small.python_processes, 5)
        self.assertEqual(small.camera_python_processes, 4)
        self.assertEqual(small.worker_threads, 0)
        self.assertEqual(small.frame_slots, 10)
        self.assertEqual(small.frame_bytes, 1000)
        self.assertEqual(small.per_camera_shm_slots, 5)
        self.assertEqual(small.per_camera_shm_bytes, 500)
        self.assertEqual(small.stream_subprocesses, 2)
        self.assertTrue(small.compatibility_fallback)

        self.assertEqual(large.python_processes, 17)
        self.assertEqual(large.camera_python_processes, 16)
        self.assertEqual(large.frame_slots, 40)
        self.assertEqual(large.frame_bytes, 4000)
        self.assertEqual(large.stream_subprocesses, 8)
        self.assertGreater(large.python_processes, small.python_processes)
        self.assertGreater(large.frame_bytes, small.frame_bytes)

    def test_compatibility_switch_resolution(self) -> None:
        self.assertFalse(resolve_compatibility_fallback(environ={}))
        self.assertTrue(
            resolve_compatibility_fallback(
                environ={RUNTIME_COMPATIBILITY_ENV: "legacy-per-camera"}
            )
        )
        self.assertTrue(
            resolve_compatibility_fallback(
                environ={RUNTIME_COMPATIBILITY_ENV: " LEGACY "}
            )
        )
        self.assertFalse(
            resolve_compatibility_fallback(
                environ={RUNTIME_COMPATIBILITY_ENV: "node-pool"}
            )
        )
        self.assertFalse(
            resolve_compatibility_fallback(
                explicit=False, environ={RUNTIME_COMPATIBILITY_ENV: "legacy"}
            )
        )
        self.assertTrue(
            resolve_compatibility_fallback(
                explicit=True, environ={RUNTIME_COMPATIBILITY_ENV: "node-pool"}
            )
        )
        with self.assertRaises(NodeRuntimeConfigError):
            resolve_compatibility_fallback(
                environ={RUNTIME_COMPATIBILITY_ENV: "unsupported"}
            )
        with self.assertRaises(NodeRuntimeConfigError):
            resolve_compatibility_fallback("yes")  # type: ignore[arg-type]

        for kwargs in (
            {"camera_count": -1},
            {"camera_count": True},
            {"camera_count": 1, "analysis_workers": 0},
            {"camera_count": 1, "detector_workers": 0},
            {"camera_count": 1, "streams_per_camera": 0},
            {"camera_count": 1, "max_frame_slots": 0},
            {"camera_count": 1, "max_total_frame_bytes": 0},
            {"camera_count": 1, "legacy_shm_slots_per_camera": 0},
            {"camera_count": 1, "legacy_frame_bytes": 0},
            {"camera_count": 1, "compatibility_fallback": "yes"},
        ):
            with self.subTest(kwargs=kwargs):
                count = kwargs.pop("camera_count")
                with self.assertRaises(NodeRuntimeConfigError):
                    build_resource_plan(count, **kwargs)  # type: ignore[arg-type]

    def test_runtime_scales_cameras_with_fixed_workers_and_memory(self) -> None:
        recorded: list[tuple[str, int, str]] = []
        lock = threading.Lock()
        thread_ids: set[int] = set()
        pids: set[int] = set()

        def handler(task: AnalysisTask) -> None:
            with lock:
                recorded.append((task.camera_id, task.frame_id, task.stage.value))
                thread_ids.add(threading.get_ident())
                pids.add(os.getpid())

        runtime = NodeRuntime(
            "edge-a",
            handler=handler,
            analysis_workers=2,
            max_frame_slots=4,
            max_total_frame_bytes=64,
            max_frame_bytes=16,
            streams_per_camera=2,
            name="scale-test",
        )
        self.addCleanup(runtime.close)
        cameras = [f"cam-{index}" for index in range(12)]
        futures = []
        for camera_index, camera_id in enumerate(cameras):
            runtime.add_camera(camera_id)
            plan = runtime.resources()
            self.assertEqual(plan.camera_count, camera_index + 1)
            self.assertEqual(plan.python_processes, 1)
            self.assertEqual(plan.camera_python_processes, 0)
            self.assertEqual(plan.worker_threads, 3)
            self.assertEqual(plan.frame_slots, 4)
            self.assertEqual(plan.frame_bytes, 64)
            self.assertEqual(plan.per_camera_shm_slots, 0)
            self.assertEqual(plan.per_camera_shm_bytes, 0)
            self.assertEqual(plan.stream_subprocesses, (camera_index + 1) * 2)
            for frame_id in range(3):
                submission = runtime.submit_frame(
                    camera_id,
                    f"{camera_id}:{frame_id}".encode(),
                )
                self.assertEqual(submission.sequence, frame_id + 1)
                futures.extend((submission.motion, submission.tracking))

        done, pending = wait(futures, timeout=5)
        self.assertEqual(pending, set())
        self.assertEqual(len(done), len(futures))
        for future in futures:
            self.assertIsNone(future.result())
        self.assertEqual(len(recorded), len(futures))
        self.assertEqual(pids, {os.getpid()})
        self.assertLessEqual(len(thread_ids), 2)
        self.assertGreaterEqual(len(thread_ids), 1)

        frame_stats = runtime.frame_pool.stats()
        self.assertEqual(frame_stats.frames_published, 36)
        self.assertLessEqual(frame_stats.peak_active_slots, 4)
        self.assertLessEqual(frame_stats.peak_live_bytes, 64)
        self.assertLessEqual(frame_stats.active_slots, 4)
        analysis_stats = runtime.analysis_pool.stats()
        self.assertEqual(analysis_stats.worker_count, 2)
        self.assertEqual(analysis_stats.shard_count, 2)
        self.assertEqual(analysis_stats.camera_count, 12)
        self.assertEqual(analysis_stats.completed_tasks, len(futures))
        self.assertEqual(analysis_stats.failed_tasks, 0)
        self.assertEqual(analysis_stats.pending_tasks, 0)
        self.assertEqual(analysis_stats.in_flight_tasks, 0)
        resources = runtime.resources()
        self.assertEqual(resources.camera_count, 12)
        self.assertEqual(resources.python_processes, 1)
        self.assertEqual(resources.camera_python_processes, 0)
        self.assertEqual(resources.worker_threads, 3)
        self.assertEqual(resources.stream_subprocesses, 24)

        runtime.add_camera("cam-0")
        self.assertEqual(len(runtime.cameras), 12)
        runtime.remove_camera("cam-0")
        self.assertNotIn("cam-0", runtime.cameras)
        self.assertEqual(runtime.resources().camera_count, 11)
        with self.assertRaises(NodeRuntimeError):
            runtime.submit_frame("cam-0", b"missing")
        runtime.add_camera("cam-0")
        runtime.add_camera("cam-0")
        self.assertEqual(runtime.resources().camera_count, 12)
        runtime.close()
        runtime.close()
        self.assertTrue(runtime.closed)
        self.assertTrue(runtime.analysis_pool.closed)
        self.assertTrue(runtime.frame_pool.closed)
        closed_frame_stats = runtime.frame_pool.stats()
        self.assertEqual(closed_frame_stats.active_slots, 0)
        self.assertEqual(closed_frame_stats.live_bytes, 0)
        with self.assertRaises(NodeRuntimeClosedError):
            runtime.add_camera("late")
        with self.assertRaises(NodeRuntimeClosedError):
            runtime.remove_camera("cam-0")
        with self.assertRaises(NodeRuntimeClosedError):
            runtime.submit_frame("cam-0", b"late")

    def test_environment_fallback_switch_and_validation(self) -> None:
        with patch.dict(
            os.environ,
            {RUNTIME_COMPATIBILITY_ENV: "legacy-per-camera"},
        ):
            runtime = NodeRuntime("edge-legacy")
            self.addCleanup(runtime.close)
            self.assertTrue(runtime.compatibility_fallback)
            runtime.add_camera("cam-a")
            runtime.add_camera("cam-b")
            plan = runtime.resources()
            self.assertEqual(plan.python_processes, 5)
            self.assertEqual(plan.camera_python_processes, 4)
            self.assertTrue(plan.compatibility_fallback)
            with self.assertRaises(NodeRuntimeConfigError):
                runtime.submit_frame("", b"x")
            with self.assertRaises(NodeRuntimeConfigError):
                runtime.submit_frame("cam-a", b"x", frame_id=-1)
            with self.assertRaises(NodeRuntimeConfigError):
                runtime.submit_frame("cam-a", b"x", frame_id=True)

        with patch.dict(
            os.environ,
            {RUNTIME_COMPATIBILITY_ENV: "legacy"},
        ):
            explicit = NodeRuntime("edge-default", compatibility_fallback=False)
            self.addCleanup(explicit.close)
            self.assertFalse(explicit.compatibility_fallback)
            explicit.add_camera("cam-a")
            self.assertEqual(explicit.resources().python_processes, 1)

        for kwargs in (
            {"node_id": ""},
            {"node_id": "edge", "analysis_workers": 0},
            {"node_id": "edge", "max_frame_slots": 0},
            {"node_id": "edge", "max_total_frame_bytes": 0},
            {"node_id": "edge", "max_frame_bytes": 0},
            {"node_id": "edge", "streams_per_camera": 0},
            {"node_id": "edge", "detector_workers": 0},
        ):
            with self.subTest(kwargs=kwargs):
                node_id = kwargs.pop("node_id")
                with self.assertRaises(NodeRuntimeConfigError):
                    NodeRuntime(node_id, **kwargs)  # type: ignore[arg-type]
        with self.assertRaises(NodeRuntimeConfigError):
            NodeRuntime("edge", compatibility_fallback="legacy")  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
