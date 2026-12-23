"""Tests for bounded description executors."""

import threading
import time
import unittest

from myVision.data_processing.post.task_executor import BoundedDescriptionExecutor


def wait_until(predicate, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition was not met before timeout")


class TestBoundedDescriptionExecutor(unittest.TestCase):
    def _executor(
        self,
        max_workers: int = 1,
        max_pending: int = 4,
    ) -> BoundedDescriptionExecutor:
        executor = BoundedDescriptionExecutor(
            "test_description",
            max_workers=max_workers,
            max_pending=max_pending,
        )
        self.addCleanup(executor.shutdown, True, 1.0)
        return executor

    def test_coalesces_pending_jobs_for_same_key(self) -> None:
        executor = self._executor(max_workers=1, max_pending=4)
        release = threading.Event()
        started = threading.Event()
        runs: list[str] = []

        def blocking_job() -> None:
            started.set()
            release.wait(2)

        self.assertTrue(executor.submit("a", blocking_job))
        self.assertTrue(started.wait(2))

        self.assertTrue(executor.submit("b", lambda: runs.append("old")))
        self.assertTrue(executor.submit("b", lambda: runs.append("new")))

        release.set()
        wait_until(lambda: executor.stats()["completed"] == 2)

        self.assertEqual(runs, ["new"])
        stats = executor.stats()
        self.assertEqual(stats["coalesced"], 1)
        self.assertEqual(stats["pending"], 0)
        self.assertEqual(stats["active"], 0)

    def test_drops_oldest_pending_when_full(self) -> None:
        executor = self._executor(max_workers=1, max_pending=2)
        release = threading.Event()
        started = threading.Event()
        runs: list[str] = []

        def blocking_job() -> None:
            started.set()
            release.wait(2)

        self.assertTrue(executor.submit("a", blocking_job))
        self.assertTrue(started.wait(2))
        self.assertTrue(executor.submit("b", lambda: runs.append("b")))
        self.assertTrue(executor.submit("c", lambda: runs.append("c")))
        self.assertTrue(executor.submit("d", lambda: runs.append("d")))

        self.assertEqual(executor.stats()["pending"], 2)

        release.set()
        wait_until(lambda: executor.stats()["completed"] == 3)

        self.assertEqual(runs, ["c", "d"])
        stats = executor.stats()
        self.assertEqual(stats["dropped"], 1)
        self.assertEqual(stats["pending"], 0)

    def test_inflight_key_gets_one_pending_rerun(self) -> None:
        executor = self._executor(max_workers=1, max_pending=4)
        release = threading.Event()
        started = threading.Event()
        runs: list[str] = []

        def blocking_job() -> None:
            runs.append("initial")
            started.set()
            release.wait(2)

        self.assertTrue(executor.submit("a", blocking_job))
        self.assertTrue(started.wait(2))
        self.assertTrue(executor.submit("a", lambda: runs.append("rerun")))
        self.assertTrue(executor.submit("a", lambda: runs.append("newer")))

        release.set()
        wait_until(lambda: executor.stats()["completed"] == 2)

        self.assertEqual(runs, ["initial", "newer"])
        self.assertEqual(executor.stats()["coalesced"], 1)

    def test_capacity_is_enforced_when_inflight_key_resubmits(self) -> None:
        executor = self._executor(max_workers=1, max_pending=1)
        release = threading.Event()
        started = threading.Event()
        runs: list[str] = []

        def blocking_job() -> None:
            runs.append("a")
            started.set()
            release.wait(2)

        self.assertTrue(executor.submit("a", blocking_job))
        self.assertTrue(started.wait(2))
        self.assertTrue(executor.submit("b", lambda: runs.append("b")))
        self.assertTrue(executor.submit("a", lambda: runs.append("a_rerun")))

        self.assertEqual(executor.stats()["pending"], 1)
        self.assertEqual(executor.stats()["dropped"], 1)

        release.set()
        wait_until(lambda: executor.stats()["completed"] == 2)

        self.assertEqual(runs, ["a", "a_rerun"])

    def test_uses_fixed_workers_and_reports_stats(self) -> None:
        executor = self._executor(max_workers=2, max_pending=8)
        release = threading.Event()
        started = threading.Barrier(3)

        def blocking_job() -> None:
            started.wait(2)
            release.wait(2)

        self.assertTrue(executor.submit("a", blocking_job))
        self.assertTrue(executor.submit("b", blocking_job))
        started.wait(2)
        wait_until(lambda: executor.stats()["active"] == 2)

        self.assertTrue(executor.submit("c", lambda: None))
        self.assertEqual(executor.stats()["pending"], 1)

        release.set()
        wait_until(lambda: executor.stats()["completed"] == 3)

        stats = executor.stats()
        self.assertEqual(stats["workers"], 2)
        self.assertEqual(stats["submitted"], 3)
        self.assertEqual(stats["completed"], 3)
        self.assertEqual(stats["failed"], 0)
        self.assertFalse(stats["closed"])

    def test_rejects_invalid_capacity(self) -> None:
        with self.assertRaises(ValueError):
            BoundedDescriptionExecutor("test", max_workers=0, max_pending=1)
        with self.assertRaises(ValueError):
            BoundedDescriptionExecutor("test", max_workers=1, max_pending=0)

    def test_shutdown_rejects_new_submissions(self) -> None:
        executor = BoundedDescriptionExecutor("test", max_workers=1, max_pending=2)
        executor.shutdown()

        self.assertFalse(executor.submit("a", lambda: None))
        self.assertTrue(executor.stats()["closed"])

    def test_shutdown_clears_pending_jobs(self) -> None:
        executor = BoundedDescriptionExecutor("test", max_workers=1, max_pending=4)
        release = threading.Event()
        started = threading.Event()
        runs: list[str] = []

        def blocking_job() -> None:
            runs.append("active")
            started.set()
            release.wait(2)

        self.assertTrue(executor.submit("a", blocking_job))
        self.assertTrue(started.wait(2))
        self.assertTrue(executor.submit("b", lambda: runs.append("b")))
        self.assertTrue(executor.submit("c", lambda: runs.append("c")))

        executor.shutdown(wait=False)
        release.set()

        wait_until(lambda: executor.stats()["completed"] == 1)
        self.assertEqual(runs, ["active"])
        self.assertEqual(executor.stats()["pending"], 0)
        self.assertEqual(executor.stats()["dropped"], 2)

    def test_shutdown_wait_is_bounded(self) -> None:
        executor = BoundedDescriptionExecutor("test", max_workers=1, max_pending=2)
        release = threading.Event()
        started = threading.Event()

        def blocking_job() -> None:
            started.set()
            release.wait(2)

        self.assertTrue(executor.submit("a", blocking_job))
        self.assertTrue(started.wait(2))

        started_at = time.monotonic()
        executor.shutdown(wait=True, timeout=0.1)
        elapsed = time.monotonic() - started_at

        self.assertLess(elapsed, 1.0)
        self.assertEqual(executor.stats()["active"], 1)

        release.set()
        wait_until(lambda: executor.stats()["completed"] == 1)

    def test_shutdown_is_idempotent(self) -> None:
        executor = BoundedDescriptionExecutor("test", max_workers=2, max_pending=2)
        executor.shutdown()
        executor.shutdown()
        executor.shutdown(wait=False)

    def test_logs_pressure_coalesce_and_drop_without_sensitive_data(self) -> None:
        executor = self._executor(max_workers=1, max_pending=3)
        release = threading.Event()
        started = threading.Event()

        def blocking_job() -> None:
            started.set()
            release.wait(2)

        self.assertTrue(executor.submit("credential-secret-active", blocking_job))
        self.assertTrue(started.wait(2))

        with self.assertLogs(
            "myVision.data_processing.post.task_executor",
            level="DEBUG",
        ) as captured:
            self.assertTrue(executor.submit("credential-secret-a", lambda: None))
            self.assertTrue(executor.submit("credential-secret-a", lambda: None))
            self.assertTrue(executor.submit("b", lambda: None))
            self.assertTrue(executor.submit("c", lambda: None))
            self.assertTrue(executor.submit("d", lambda: None))

        output = "\n".join(captured.output)
        self.assertIn("queue pressure", output)
        self.assertIn("Coalesced pending description job", output)
        self.assertIn("Dropped pending description job", output)
        self.assertIn("key_type=str", output)
        self.assertNotIn("credential-secret", output)
        self.assertNotIn("prompt", output)
        self.assertNotIn("thumbnail", output)
        self.assertNotIn("image", output)

        release.set()
        wait_until(lambda: executor.stats()["completed"] == 4)

    def test_periodic_summary_is_rate_limited(self) -> None:
        executor = self._executor(max_workers=1, max_pending=4)
        release = threading.Event()
        started = threading.Event()

        def blocking_job() -> None:
            started.set()
            release.wait(2)

        self.assertTrue(executor.submit("a", blocking_job))
        self.assertTrue(started.wait(2))
        executor._last_summary_log = 0.0

        with self.assertLogs(
            "myVision.data_processing.post.task_executor",
            level="DEBUG",
        ) as captured:
            self.assertTrue(executor.submit("b", lambda: None))
            self.assertTrue(executor.submit("c", lambda: None))

        output = "\n".join(captured.output)
        self.assertEqual(output.count("Description executor summary"), 1)

        release.set()
        wait_until(lambda: executor.stats()["completed"] == 3)

    def test_failed_job_log_does_not_include_key(self) -> None:
        executor = self._executor(max_workers=1, max_pending=2)

        def failing_job() -> None:
            raise RuntimeError("boom")

        with self.assertLogs(
            "myVision.data_processing.post.task_executor",
            level="ERROR",
        ) as captured:
            self.assertTrue(executor.submit("credential-secret", failing_job))
            wait_until(lambda: executor.stats()["failed"] == 1)

        output = "\n".join(captured.output)
        self.assertIn("Description job failed", output)
        self.assertIn("key_type=str", output)
        self.assertNotIn("credential-secret", output)


if __name__ == "__main__":
    unittest.main()
