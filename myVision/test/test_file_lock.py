"""Tests for the cross-process file lock."""

import tempfile
import threading
import time
import unittest
from pathlib import Path

from myVision.util.file import FileLock


class TestFileLock(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "resource.lock"

    def test_a_free_lock_is_acquired_and_removed_on_release(self) -> None:
        lock = FileLock(self.path, timeout=1, poll_interval=0.05)

        self.assertTrue(lock.acquire())
        self.assertTrue(self.path.exists())

        lock.release()
        self.assertFalse(self.path.exists())

    def test_a_held_lock_is_not_granted_to_a_second_holder(self) -> None:
        holder = FileLock(self.path, timeout=1, poll_interval=0.05)
        self.assertTrue(holder.acquire())
        self.addCleanup(holder.release)

        other = FileLock(self.path, timeout=0, poll_interval=0.05)

        self.assertFalse(other.acquire())

    def test_a_zero_timeout_still_takes_a_free_lock(self) -> None:
        lock = FileLock(self.path, timeout=0)

        self.assertTrue(lock.acquire())
        lock.release()

    def test_a_waiter_holds_the_lock_alone_after_the_holder_releases(self) -> None:
        holder = FileLock(self.path, timeout=1, poll_interval=0.05)
        self.assertTrue(holder.acquire())

        granted = threading.Event()
        waiter_locks: list[FileLock] = []

        def wait_for_lock() -> None:
            lock = FileLock(self.path, timeout=30, poll_interval=0.05)

            if lock.acquire():
                waiter_locks.append(lock)
                granted.set()

        thread = threading.Thread(target=wait_for_lock, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 30)
        # the waiter has to be polling while the holder still holds the lock,
        # which is the state a second process is in while it waits
        time.sleep(0.5)

        holder.release()
        self.assertTrue(granted.wait(30), "the waiter never got the lock")
        thread.join(30)
        self.addCleanup(waiter_locks[0].release)

        # the waiter holds the lock now, and the removed lock file must not let
        # a third holder in while it is still held
        third = FileLock(self.path, timeout=0, poll_interval=0.05)

        self.assertFalse(third.acquire(), "the lock was granted twice")

    def test_release_keeps_a_lock_file_another_holder_created(self) -> None:
        holder = FileLock(self.path, timeout=1, poll_interval=0.05)
        self.assertTrue(holder.acquire())

        # another process removed the file this lock was taken on and created
        # its own lock file at the same path
        self.path.unlink()
        self.path.write_text("other")

        holder.release()

        self.assertTrue(self.path.exists())
        self.assertEqual(self.path.read_text(), "other")

    def test_the_context_manager_releases_the_lock(self) -> None:
        with FileLock(self.path, timeout=1, poll_interval=0.05):
            self.assertTrue(self.path.exists())

        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
