"""Tests for the daemon task executor used by fast triage."""

import subprocess
import sys
import textwrap
import threading
import time
import unittest
from pathlib import Path

from myVision.data_processing.post.task_executor import DaemonTaskExecutor

ROOT = Path(__file__).resolve().parents[2]


def _raise_value_error() -> None:
    raise ValueError("boom")


class TestDaemonTaskExecutor(unittest.TestCase):
    def make_executor(self, max_workers: int = 2) -> DaemonTaskExecutor:
        executor = DaemonTaskExecutor("test_daemon", max_workers=max_workers)
        self.addCleanup(executor.shutdown)
        return executor

    def test_future_returns_result_and_exception(self):
        executor = self.make_executor()

        self.assertEqual(executor.submit(lambda value: value + 1, 1).result(2), 2)

        failed = executor.submit(_raise_value_error)
        with self.assertRaises(ValueError):
            failed.result(2)

    def test_jobs_run_in_fifo_order(self):
        executor = self.make_executor(max_workers=1)
        order: list[int] = []
        finished = threading.Event()

        def run(value: int) -> None:
            order.append(value)
            if value == 3:
                finished.set()

        for value in (1, 2, 3):
            executor.submit(run, value)

        self.assertTrue(finished.wait(2))
        self.assertEqual(order, [1, 2, 3])

    def test_shutdown_cancels_queued_futures(self):
        executor = self.make_executor(max_workers=1)
        started = threading.Event()
        release = threading.Event()

        def block() -> None:
            started.set()
            release.wait(2)

        running = executor.submit(block)
        self.assertTrue(started.wait(2))

        queued = executor.submit(lambda: None)
        executor.shutdown(wait=False)

        self.assertTrue(queued.cancelled())
        release.set()
        self.assertIsNone(running.result(2))

    def test_shutdown_joins_for_at_most_the_timeout(self):
        executor = self.make_executor(max_workers=1)
        started = threading.Event()
        release = threading.Event()

        def block() -> None:
            started.set()
            release.wait(2)

        future = executor.submit(block)
        self.assertTrue(started.wait(2))

        began = time.monotonic()
        executor.shutdown(wait=True, timeout=0.05)
        elapsed = time.monotonic() - began
        release.set()

        self.assertLess(elapsed, 1.0)
        self.assertIsNone(future.result(2))

    def test_submit_after_shutdown_is_rejected(self):
        executor = self.make_executor()
        executor.shutdown()

        future = executor.submit(lambda: None)

        self.assertTrue(future.done())
        with self.assertRaises(RuntimeError):
            future.result()

    def test_daemon_workers_do_not_block_process_exit(self):
        code = textwrap.dedent(
            """
            import time

            from myVision.data_processing.post.task_executor import (
                DaemonTaskExecutor,
            )

            executor = DaemonTaskExecutor("exit_test", max_workers=1)
            executor.submit(time.sleep, 30)
            print("done", flush=True)
            """
        )

        began = time.monotonic()
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=5,
        )
        elapsed = time.monotonic() - began

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("done", result.stdout)
        self.assertLess(elapsed, 5)


if __name__ == "__main__":
    unittest.main()
