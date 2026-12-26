"""Tests for the local detector pool batching, isolation, timeout, and cancellation."""

from __future__ import annotations

import threading
import time
import unittest
from collections.abc import Sequence
from concurrent.futures import CancelledError, wait

from myVision.scale.detector_pool import (
    DetectorDevice,
    DetectorDeviceError,
    DetectorPool,
    DetectorPoolBusyError,
    DetectorPoolClosedError,
    DetectorPoolError,
    DetectorTask,
    DeviceKind,
)
from myVision.test.scale_contract_suite import wait_until


class TestDetectorPool(unittest.TestCase):
    def test_batching_fair_across_cameras_and_device_assignment(self) -> None:
        batches: list[tuple[str, list[tuple[str, int]]]] = []
        lock = threading.Lock()

        def detector(
            device: DetectorDevice, tasks: Sequence[DetectorTask]
        ) -> Sequence[object]:
            with lock:
                batches.append(
                    (
                        device.device_id,
                        [(task.camera_id, task.frame_id) for task in tasks],
                    )
                )
            return [
                f"{device.device_id}:{task.camera_id}:{task.frame_id}" for task in tasks
            ]

        devices = [
            DetectorDevice("gpu-0", DeviceKind.GPU, max_batch_size=4),
            DetectorDevice("cpu-0", DeviceKind.CPU, max_batch_size=2),
        ]
        pool = DetectorPool(devices, detector, batch_window=0.15)
        self.addCleanup(pool.shutdown)

        gpu_futures = []
        for index in range(2):
            gpu_futures.append(
                pool.submit(
                    DetectorTask(
                        camera_id="cam-a",
                        frame_id=index,
                        device_kind=DeviceKind.GPU,
                    )
                )
            )
        for index in range(2):
            gpu_futures.append(
                pool.submit(
                    DetectorTask(
                        camera_id="cam-b",
                        frame_id=index,
                        device_kind=DeviceKind.GPU,
                    )
                )
            )
        cpu_futures = [
            pool.submit(
                DetectorTask(
                    camera_id="cam-a",
                    frame_id=10 + index,
                    device_kind=DeviceKind.CPU,
                )
            )
            for index in range(2)
        ]
        done, pending = wait(gpu_futures + cpu_futures, timeout=5)
        self.assertEqual(pending, set())
        self.assertEqual(len(done), 6)
        self.assertEqual(
            [future.result() for future in gpu_futures],
            [
                "gpu-0:cam-a:0",
                "gpu-0:cam-a:1",
                "gpu-0:cam-b:0",
                "gpu-0:cam-b:1",
            ],
        )
        self.assertEqual(
            [future.result() for future in cpu_futures],
            ["cpu-0:cam-a:10", "cpu-0:cam-a:11"],
        )
        gpu_batch = next(
            (tasks for device_id, tasks in batches if device_id == "gpu-0")
        )
        self.assertEqual(
            gpu_batch,
            [("cam-a", 0), ("cam-b", 0), ("cam-a", 1), ("cam-b", 1)],
        )
        all_task_batches = [
            tasks for device_id, tasks in batches if device_id == "cpu-0"
        ]
        self.assertEqual(
            [task for batch in all_task_batches for task in batch],
            [("cam-a", 10), ("cam-a", 11)],
        )
        stats = pool.stats()
        self.assertEqual(stats.device_count, 2)
        self.assertEqual(stats.worker_count, 2)
        self.assertEqual(stats.completed_tasks, 6)
        self.assertEqual(stats.failed_tasks, 0)
        self.assertEqual(stats.max_batch_size_observed, 4)
        self.assertGreaterEqual(stats.batches_processed, 2)
        self.assertEqual(stats.tasks_batched, 6)
        self.assertEqual(stats.pending_tasks, 0)

    def test_device_queue_isolation_and_cpu_fallback(self) -> None:
        gpu_started = threading.Event()
        gpu_release = threading.Event()
        lock = threading.Lock()
        seen_devices: dict[int, str] = {}

        def detector(
            device: DetectorDevice, tasks: Sequence[DetectorTask]
        ) -> Sequence[object]:
            results: list[object] = []
            for task in tasks:
                if device.kind == DeviceKind.GPU and task.camera_id == "slow":
                    gpu_started.set()
                    if not gpu_release.wait(timeout=5):
                        raise RuntimeError("gpu release timed out")
                with lock:
                    seen_devices[task.frame_id] = device.device_id
                results.append(device.device_id)
            return results

        devices = [
            DetectorDevice("gpu-0", DeviceKind.GPU, max_batch_size=2),
            DetectorDevice("npu-0", DeviceKind.NPU, max_batch_size=2),
            DetectorDevice("cpu-0", DeviceKind.CPU, max_batch_size=1),
        ]
        pool = DetectorPool(devices, detector, batch_window=0.01)
        self.addCleanup(pool.shutdown)
        self.addCleanup(gpu_release.set)

        slow = pool.submit(DetectorTask("slow", 0, device_kind=DeviceKind.GPU))
        self.assertTrue(gpu_started.wait(timeout=2))
        cpu_futures = [
            pool.submit(
                DetectorTask(
                    f"cam-{index}",
                    index + 1,
                    device_kind=DeviceKind.CPU,
                )
            )
            for index in range(4)
        ]
        npu_future = pool.submit(
            DetectorTask("cam-npu", 20, device_kind=DeviceKind.NPU)
        )
        done, pending = wait(cpu_futures + [npu_future], timeout=2)
        self.assertEqual(pending, set())
        self.assertEqual(len(done), 5)
        self.assertFalse(slow.done())
        for future in cpu_futures:
            self.assertEqual(future.result(), "cpu-0")
        self.assertEqual(npu_future.result(), "npu-0")
        self.assertEqual(pool.stats().in_flight_tasks, 1)
        self.assertEqual(pool.stats().busy_devices, 1)
        self.assertEqual(pool.pending_for_device("gpu-0"), 0)

        gpu_release.set()
        self.assertEqual(slow.result(timeout=2), "gpu-0")
        self.assertEqual(seen_devices[0], "gpu-0")

        fallback_pool = DetectorPool(
            [DetectorDevice("cpu-only", DeviceKind.CPU, max_batch_size=1)],
            lambda device, tasks: [device.device_id for _ in tasks],
            batch_window=0,
            cpu_fallback=True,
        )
        self.addCleanup(fallback_pool.shutdown)
        fallback_future = fallback_pool.submit(
            DetectorTask("cam-a", 1, device_kind=DeviceKind.GPU)
        )
        self.assertEqual(fallback_future.result(timeout=2), "cpu-only")
        with self.assertRaises(DetectorDeviceError):
            fallback_pool.submit(DetectorTask("cam-a", 2, device_id="missing"))
        with self.assertRaises(DetectorDeviceError):
            fallback_pool.submit(
                DetectorTask(
                    "cam-a",
                    3,
                    device_id="cpu-only",
                    device_kind=DeviceKind.GPU,
                )
            )

        no_fallback = DetectorPool(
            [DetectorDevice("gpu-only", DeviceKind.GPU)],
            lambda device, tasks: [device.device_id for _ in tasks],
            batch_window=0,
            cpu_fallback=False,
        )
        self.addCleanup(no_fallback.shutdown)
        with self.assertRaises(DetectorDeviceError):
            no_fallback.submit(DetectorTask("cam-a", 1, device_kind=DeviceKind.NPU))
        direct = no_fallback.submit(DetectorTask("cam-a", 2, device_id="gpu-only"))
        self.assertEqual(direct.result(timeout=2), "gpu-only")

    def test_fair_queue_batch_rotation_with_blocked_device(self) -> None:
        blocker_started = threading.Event()
        release = threading.Event()
        schedule: list[str] = []
        lock = threading.Lock()

        def detector(
            device: DetectorDevice, tasks: Sequence[DetectorTask]
        ) -> Sequence[object]:
            for task in tasks:
                if task.camera_id == "blocker":
                    blocker_started.set()
                    if not release.wait(timeout=5):
                        raise RuntimeError("release timed out")
                with lock:
                    schedule.append(task.camera_id)
            return [task.frame_id for task in tasks]

        pool = DetectorPool(
            [DetectorDevice("cpu-0", DeviceKind.CPU, max_batch_size=1)],
            detector,
            batch_window=0,
        )
        self.addCleanup(pool.shutdown)
        self.addCleanup(release.set)
        blocker = pool.submit(DetectorTask("blocker", 0, device_kind=DeviceKind.CPU))
        self.assertTrue(blocker_started.wait(timeout=2))
        futures = []
        for index in range(4):
            futures.append(
                pool.submit(DetectorTask("cam-a", index, device_kind=DeviceKind.CPU))
            )
        for index in range(4):
            futures.append(
                pool.submit(DetectorTask("cam-b", index, device_kind=DeviceKind.CPU))
            )
        release.set()
        done, pending = wait([blocker] + futures, timeout=3)
        self.assertEqual(pending, set())
        self.assertEqual(len(done), 9)
        self.assertEqual(
            schedule,
            [
                "blocker",
                "cam-a",
                "cam-b",
                "cam-a",
                "cam-b",
                "cam-a",
                "cam-b",
                "cam-a",
                "cam-b",
            ],
        )
        self.assertEqual(
            [future.result() for future in futures],
            [0, 1, 2, 3, 0, 1, 2, 3],
        )

    def test_timeout_and_cancellation(self) -> None:
        blocker_started = threading.Event()
        release = threading.Event()
        processed: list[tuple[str, int]] = []
        lock = threading.Lock()

        def detector(
            device: DetectorDevice, tasks: Sequence[DetectorTask]
        ) -> Sequence[object]:
            for task in tasks:
                if task.camera_id == "blocker":
                    blocker_started.set()
                    if not release.wait(timeout=5):
                        raise RuntimeError("release timed out")
                with lock:
                    processed.append((task.camera_id, task.frame_id))
            return [task.frame_id for task in tasks]

        pool = DetectorPool(
            [DetectorDevice("cpu-0", DeviceKind.CPU, max_batch_size=1)],
            detector,
            batch_window=0,
        )
        self.addCleanup(pool.shutdown)
        self.addCleanup(release.set)
        blocker = pool.submit(DetectorTask("blocker", 0))
        self.assertTrue(blocker_started.wait(timeout=2))

        queued_timeout = pool.submit(DetectorTask("cam-timeout", 1, timeout=0.02))
        cancelled_one = pool.submit(DetectorTask("cam-cancel", 2))
        cancelled_two = pool.submit(DetectorTask("cam-cancel", 3))
        self.assertTrue(cancelled_one.cancel())
        self.assertTrue(cancelled_two.cancel())
        wait_until(self, lambda: pool.pending_for_device("cpu-0") == 1)
        time.sleep(0.04)
        release.set()
        self.assertEqual(blocker.result(timeout=2), 0)
        with self.assertRaises(TimeoutError):
            queued_timeout.result(timeout=2)
        self.assertTrue(cancelled_one.cancelled())
        self.assertTrue(cancelled_two.cancelled())
        with self.assertRaises(CancelledError):
            cancelled_one.result()
        stats = pool.stats()
        self.assertEqual(stats.completed_tasks, 1)
        self.assertEqual(stats.timed_out_tasks, 1)
        self.assertEqual(stats.cancelled_tasks, 2)
        self.assertEqual(stats.failed_tasks, 0)
        self.assertEqual(processed, [("blocker", 0)])

        slow_pool = DetectorPool(
            [DetectorDevice("slow-cpu", DeviceKind.CPU, max_batch_size=1)],
            lambda device, tasks: (
                time.sleep(0.04),
                [task.frame_id for task in tasks],
            )[1],
            batch_window=0,
        )
        self.addCleanup(slow_pool.shutdown)
        slow_future = slow_pool.submit(DetectorTask("cam-a", 5, timeout=0.01))
        with self.assertRaises(TimeoutError):
            slow_future.result(timeout=2)
        self.assertEqual(slow_pool.stats().timed_out_tasks, 1)

    def test_backpressure_queue_full_and_cancel_frees_capacity(self) -> None:
        started = threading.Event()
        release = threading.Event()

        def detector(
            device: DetectorDevice, tasks: Sequence[DetectorTask]
        ) -> Sequence[object]:
            if tasks[0].camera_id == "blocker":
                started.set()
                if not release.wait(timeout=5):
                    raise RuntimeError("release timed out")
            return [task.frame_id for task in tasks]

        pool = DetectorPool(
            [DetectorDevice("cpu-0", DeviceKind.CPU, max_batch_size=1)],
            detector,
            max_pending_tasks=2,
            batch_window=0,
        )
        self.addCleanup(pool.shutdown)
        self.addCleanup(release.set)
        blocker = pool.submit(DetectorTask("blocker", 0))
        self.assertTrue(started.wait(timeout=2))
        queued_one = pool.submit(DetectorTask("cam-a", 1))
        queued_two = pool.submit(DetectorTask("cam-a", 2))
        wait_until(self, lambda: pool.stats().pending_tasks == 2)
        with self.assertRaises(DetectorPoolBusyError):
            pool.submit(DetectorTask("cam-a", 3), timeout=0.01)
        self.assertTrue(queued_one.cancel())
        wait_until(self, lambda: pool.stats().pending_tasks == 1)
        queued_three = pool.submit(DetectorTask("cam-a", 3), timeout=0.5)
        release.set()
        self.assertEqual(blocker.result(timeout=2), 0)
        self.assertEqual(queued_three.result(timeout=2), 3)
        self.assertTrue(queued_two.result(timeout=2) == 2)
        self.assertTrue(queued_one.cancelled())
        stats = pool.stats()
        self.assertEqual(stats.completed_tasks, 3)
        self.assertEqual(stats.cancelled_tasks, 1)
        self.assertEqual(stats.peak_pending_tasks, 2)
        self.assertEqual(stats.pending_tasks, 0)

    def test_shutdown_and_device_lookup_errors(self) -> None:
        completed: list[int] = []
        pool = DetectorPool(
            [DetectorDevice("cpu-0", DeviceKind.CPU, max_batch_size=2)],
            lambda device, tasks: (
                completed.extend(task.frame_id for task in tasks),
                [None for _ in tasks],
            )[1],
            batch_window=0,
        )
        futures = [pool.submit(DetectorTask("cam-a", i)) for i in range(10)]
        pool.shutdown(wait=True)
        self.assertEqual(sorted(completed), list(range(10)))
        for future in futures:
            self.assertIsNone(future.result())
        self.assertTrue(pool.closed)
        self.assertEqual(pool.stats().completed_tasks, 10)
        with self.assertRaises(DetectorPoolClosedError):
            pool.submit(DetectorTask("cam-a", 99))
        with self.assertRaises(DetectorDeviceError):
            pool.pending_for_device("missing")
        with self.assertRaises(DetectorPoolError):
            DetectorPool([], lambda device, tasks: [])
        with self.assertRaises(DetectorPoolError):
            DetectorPool(
                [DetectorDevice("dup", DeviceKind.CPU)],
                lambda device, tasks: [None for _ in tasks],
                max_pending_tasks=0,
            )
        with self.assertRaises(DetectorPoolError):
            DetectorPool(
                [DetectorDevice("dup", DeviceKind.CPU)],
                lambda device, tasks: [None for _ in tasks],
                batch_window=-0.1,
            )
        with self.assertRaises(DetectorPoolError):
            DetectorPool(
                [
                    DetectorDevice("dup", DeviceKind.CPU),
                    DetectorDevice("dup", DeviceKind.CPU),
                ],
                lambda device, tasks: [None for _ in tasks],
            )
        with self.assertRaises(DetectorPoolError):
            DetectorPool(
                [DetectorDevice("cpu-error", DeviceKind.CPU)],
                "not-callable",  # type: ignore[arg-type]
            )
        task_pool = DetectorPool(
            [DetectorDevice("cpu-error", DeviceKind.CPU)],
            lambda device, tasks: [None for _ in tasks],
            batch_window=0,
        )
        self.addCleanup(task_pool.shutdown)
        with self.assertRaises(DetectorPoolError):
            task_pool.submit(DetectorTask("", 0))
        with self.assertRaises(DetectorPoolError):
            DetectorDevice("", DeviceKind.CPU)
        with self.assertRaises(DetectorPoolError):
            DetectorDevice("cpu-0", DeviceKind.CPU, max_batch_size=0)
        with self.assertRaises(DetectorPoolError):
            DetectorTask("cam-a", -1)
        with self.assertRaises(DetectorPoolError):
            DetectorTask("cam-a", 0, timeout=-1)
        with self.assertRaises(ValueError):
            task_pool.submit(DetectorTask("cam-a", 0), timeout=-1)


if __name__ == "__main__":
    unittest.main()
