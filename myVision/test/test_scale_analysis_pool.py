"""Tests for the fixed camera-sharded analysis worker pool."""

from __future__ import annotations

import os
import threading
import unittest
from concurrent.futures import CancelledError, wait

from myVision.scale.analysis_pool import (
    AnalysisPoolClosedError,
    AnalysisPoolError,
    AnalysisStage,
    AnalysisTask,
    AnalysisWorkerPool,
)
from myVision.test.scale_contract_suite import wait_until


class TestAnalysisWorkerPool(unittest.TestCase):
    def test_stages_run_in_order_with_fixed_workers(self) -> None:
        lock = threading.Lock()
        records: list[tuple[str, int, AnalysisStage]] = []
        thread_ids: set[int] = set()
        pids: set[int] = set()

        def handler(task: AnalysisTask) -> None:
            with lock:
                records.append((task.camera_id, task.frame_id, task.stage))
                thread_ids.add(threading.get_ident())
                pids.add(os.getpid())

        pool = AnalysisWorkerPool(3, handler, name="test")
        self.addCleanup(pool.shutdown)
        futures = []
        cameras = [f"cam-{index}" for index in range(12)]
        for camera_id in cameras:
            for frame_id in range(5):
                for stage in (AnalysisStage.MOTION, AnalysisStage.TRACKING):
                    futures.append(
                        pool.submit(AnalysisTask(camera_id, frame_id, stage))
                    )

        done, pending = wait(futures, timeout=5)
        self.assertEqual(pending, set())
        self.assertEqual(len(done), len(futures))
        for future in futures:
            self.assertIsNone(future.result())

        stats = pool.stats()
        self.assertEqual(stats.worker_count, 3)
        self.assertEqual(stats.shard_count, 3)
        self.assertEqual(stats.camera_count, len(cameras))
        self.assertEqual(stats.completed_tasks, len(futures))
        self.assertEqual(stats.failed_tasks, 0)
        self.assertFalse(stats.closed)
        self.assertEqual(stats.pending_tasks, 0)
        self.assertEqual(stats.in_flight_tasks, 0)
        self.assertEqual(len(pids), 1)
        self.assertLessEqual(len(thread_ids), 3)
        self.assertGreaterEqual(len(thread_ids), 1)
        for camera_id in cameras:
            self.assertEqual(
                pool.shard_for(camera_id),
                pool.shard_for(camera_id),
            )
            self.assertLess(pool.shard_for(camera_id), 3)
            camera_records = [
                (frame_id, stage)
                for recorded_camera, frame_id, stage in records
                if recorded_camera == camera_id
            ]
            expected = [
                (frame_id, stage)
                for frame_id in range(5)
                for stage in (AnalysisStage.MOTION, AnalysisStage.TRACKING)
            ]
            self.assertEqual(camera_records, expected)

    def test_slow_camera_is_isolated_from_healthy_cameras(self) -> None:
        started = threading.Event()
        release = threading.Event()
        lock = threading.Lock()
        active: dict[str, int] = {}
        max_active: dict[str, int] = {}
        thread_ids: set[int] = set()
        pids: set[int] = set()

        def handler(task: AnalysisTask) -> None:
            with lock:
                active[task.camera_id] = active.get(task.camera_id, 0) + 1
                max_active[task.camera_id] = max(
                    max_active.get(task.camera_id, 0),
                    active[task.camera_id],
                )
                thread_ids.add(threading.get_ident())
                pids.add(os.getpid())
            try:
                if task.camera_id == "slow" and task.frame_id == 0:
                    started.set()
                    if not release.wait(timeout=5):
                        raise RuntimeError("slow task release timed out")
            finally:
                with lock:
                    active[task.camera_id] -= 1

        pool = AnalysisWorkerPool(3, handler, name="isolate")
        self.addCleanup(pool.shutdown)
        self.addCleanup(release.set)

        slow_futures = [
            pool.submit(AnalysisTask("slow", 0, AnalysisStage.MOTION)),
            pool.submit(AnalysisTask("slow", 1, AnalysisStage.TRACKING)),
        ]
        self.assertTrue(started.wait(timeout=2))
        self.assertFalse(slow_futures[0].done())

        healthy_futures = []
        for camera_index in range(6):
            camera_id = f"healthy-{camera_index}"
            for frame_id in range(4):
                for stage in (AnalysisStage.MOTION, AnalysisStage.TRACKING):
                    healthy_futures.append(
                        pool.submit(AnalysisTask(camera_id, frame_id, stage))
                    )

        done, pending = wait(healthy_futures, timeout=3)
        self.assertEqual(pending, set())
        self.assertEqual(len(done), len(healthy_futures))
        for future in healthy_futures:
            self.assertIsNone(future.result())
        self.assertFalse(slow_futures[0].done())
        self.assertFalse(slow_futures[1].done())
        self.assertEqual(pool.pending_for_camera("slow"), 2)
        self.assertEqual(len(pids), 1)
        self.assertLessEqual(len(thread_ids), 3)
        for camera_id in ("slow", "healthy-0", "healthy-1"):
            self.assertLessEqual(max_active.get(camera_id, 0), 1)

        release.set()
        slow_done, slow_pending = wait(slow_futures, timeout=3)
        self.assertEqual(slow_pending, set())
        self.assertEqual(len(slow_done), 2)
        for future in slow_futures:
            self.assertIsNone(future.result())
        self.assertLessEqual(max_active["slow"], 1)
        self.assertEqual(pool.pending_for_camera("slow"), 0)
        stats = pool.stats()
        self.assertEqual(stats.completed_tasks, len(healthy_futures) + 2)
        self.assertEqual(stats.busy_workers, 0)

    def test_round_robin_fairness_between_cameras(self) -> None:
        gate = threading.Event()
        records: list[tuple[str, int]] = []

        def handler(task: AnalysisTask) -> None:
            if task.camera_id == "cam-a" and task.frame_id == 0:
                if not gate.wait(timeout=5):
                    raise RuntimeError("gate timed out")
            records.append((task.camera_id, task.frame_id))

        pool = AnalysisWorkerPool(1, handler, name="fair")
        self.addCleanup(pool.shutdown)
        self.addCleanup(gate.set)

        futures = [
            pool.submit(AnalysisTask("cam-a", frame_id=0)),
            pool.submit(AnalysisTask("cam-a", frame_id=1)),
            pool.submit(AnalysisTask("cam-a", frame_id=2)),
            pool.submit(AnalysisTask("cam-a", frame_id=3)),
        ]
        wait_until(
            self,
            lambda: (
                pool.stats().in_flight_tasks == 1 and pool.stats().busy_workers == 1
            ),
        )
        for frame_id in range(4, 8):
            futures.append(pool.submit(AnalysisTask("cam-a", frame_id=frame_id)))
        for frame_id in range(8):
            futures.append(pool.submit(AnalysisTask("cam-b", frame_id=frame_id)))
        gate.set()

        done, pending = wait(futures, timeout=5)
        self.assertEqual(pending, set())
        self.assertEqual(len(done), len(futures))
        for future in futures:
            self.assertIsNone(future.result())

        self.assertEqual(len(records), 16)
        counts = {"cam-a": 0, "cam-b": 0}
        for camera_id, frame_id in records:
            counts[camera_id] += 1
            self.assertLessEqual(abs(counts["cam-a"] - counts["cam-b"]), 1)
            if camera_id == "cam-b":
                expected_a = counts["cam-b"]
                self.assertEqual(counts["cam-a"], expected_a)
            _ = frame_id
        self.assertEqual(counts, {"cam-a": 8, "cam-b": 8})
        for camera_id in ("cam-a", "cam-b"):
            camera_frames = [
                frame_id
                for recorded_camera, frame_id in records
                if recorded_camera == camera_id
            ]
            self.assertEqual(camera_frames, list(range(8)))

    def test_failure_does_not_stop_pool_and_tasks_continue(self) -> None:
        completed: list[tuple[str, int]] = []
        lock = threading.Lock()

        def handler(task: AnalysisTask) -> None:
            if task.camera_id == "cam-a" and task.frame_id == 1:
                raise ValueError("simulated analysis failure")
            with lock:
                completed.append((task.camera_id, task.frame_id))

        pool = AnalysisWorkerPool(2, handler, shard_count=4, name="errors")
        self.addCleanup(pool.shutdown)
        futures = [
            pool.submit(AnalysisTask("cam-a", 0)),
            pool.submit(AnalysisTask("cam-a", 1)),
            pool.submit(AnalysisTask("cam-a", 2)),
            pool.submit(AnalysisTask("cam-b", 0)),
            pool.submit(AnalysisTask("cam-b", 1)),
        ]
        done, pending = wait(futures, timeout=5)
        self.assertEqual(pending, set())
        self.assertEqual(len(done), len(futures))
        self.assertIsNone(futures[0].result())
        with self.assertRaises(ValueError):
            futures[1].result()
        self.assertIsNone(futures[2].result())
        self.assertIsNone(futures[3].result())
        self.assertIsNone(futures[4].result())
        self.assertEqual(len(completed), 4)
        stats = pool.stats()
        self.assertEqual(stats.failed_tasks, 1)
        self.assertEqual(stats.completed_tasks, 4)
        self.assertEqual(stats.shard_count, 4)
        self.assertLess(pool.shard_for("cam-a"), 4)

        follow_up = pool.submit(AnalysisTask("cam-a", 3))
        self.assertIsNone(follow_up.result(timeout=2))
        self.assertEqual(pool.stats().completed_tasks, 5)

    def test_shutdown_drains_or_cancels_and_rejects_new_tasks(self) -> None:
        completed: list[int] = []

        def handler(task: AnalysisTask) -> None:
            if task.camera_id == "block":
                started.set()
                if not release.wait(timeout=5):
                    raise RuntimeError("release timed out")
            completed.append(task.frame_id)

        started = threading.Event()
        release = threading.Event()
        pool = AnalysisWorkerPool(1, handler, name="cancel")
        self.addCleanup(release.set)
        first = pool.submit(AnalysisTask("block", 0))
        self.assertTrue(started.wait(timeout=2))
        cancelled = [
            pool.submit(AnalysisTask("block", frame_id)) for frame_id in (1, 2)
        ]
        pool.shutdown(wait=False, cancel_pending=True)
        for future in cancelled:
            self.assertTrue(future.cancelled())
            with self.assertRaises(CancelledError):
                future.result()
        self.assertEqual(pool.stats().pending_tasks, 0)
        self.assertTrue(pool.closed)
        with self.assertRaises(AnalysisPoolClosedError):
            pool.submit(AnalysisTask("block", 3))
        release.set()
        self.assertIsNone(first.result(timeout=2))
        pool.shutdown(wait=True)
        self.assertEqual(completed, [0])
        self.assertEqual(pool.stats().in_flight_tasks, 0)

        drain_completed: list[int] = []
        drain_pool = AnalysisWorkerPool(
            2,
            lambda task: drain_completed.append(task.frame_id),
            name="drain",
        )
        drain_futures = [
            drain_pool.submit(AnalysisTask("cam-a", frame_id)) for frame_id in range(20)
        ]
        drain_pool.shutdown(wait=True)
        self.assertEqual(drain_pool.stats().completed_tasks, 20)
        self.assertEqual(sorted(drain_completed), list(range(20)))
        for future in drain_futures:
            self.assertIsNone(future.result())
        with self.assertRaises(AnalysisPoolClosedError):
            drain_pool.submit(AnalysisTask("cam-a", 100))

    def test_invalid_configuration_and_tasks(self) -> None:
        def handler(task: AnalysisTask) -> None:
            _ = task

        with self.assertRaises(AnalysisPoolError):
            AnalysisWorkerPool(0, handler)
        with self.assertRaises(AnalysisPoolError):
            AnalysisWorkerPool(1, handler, shard_count=0)
        with self.assertRaises(AnalysisPoolError):
            AnalysisWorkerPool(1, "not-callable")  # type: ignore[arg-type]
        with self.assertRaises(AnalysisPoolError):
            AnalysisTask(camera_id="", frame_id=0)
        with self.assertRaises(AnalysisPoolError):
            AnalysisTask(camera_id="cam-a", frame_id=-1)


if __name__ == "__main__":
    unittest.main()
