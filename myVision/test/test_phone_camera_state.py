"""Tests for phone camera state persistence."""

import json
import os
import tempfile
import threading
import unittest

from myVision.phone_camera.state import PhoneCameraState, PhoneCameraStateStore


class TestPhoneCameraStateStore(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.path = os.path.join(self.temp_dir.name, ".phone_camera_state.json")
        self.store = PhoneCameraStateStore(self.path)

    def test_missing_file_loads_as_empty_state(self):
        self.assertEqual(self.store.all(), {})
        self.assertIsNone(self.store.get("front_door"))
        self.assertFalse(self.store.delete("front_door"))

    def test_corrupt_file_loads_as_empty_state_and_is_replaced(self):
        with open(self.path, "w") as f:
            f.write("{not valid json")

        self.assertEqual(self.store.all(), {})

        self.store.put("front_door", PhoneCameraState(version=2))

        reloaded = PhoneCameraStateStore(self.path)
        self.assertEqual(reloaded.get("front_door"), PhoneCameraState(version=2))

    def test_invalid_entries_are_ignored(self):
        with open(self.path, "w") as f:
            json.dump(
                {
                    "cameras": {
                        "good": {"version": 3},
                        "bad_version": {"version": 0},
                        "bad_hash": {"pairing_code_hash": 42},
                        "bad_expiry": {"pairing_expires_at": -1},
                        "bad_used": {"pairing_used": "yes"},
                    }
                },
                f,
            )

        self.assertEqual(
            self.store.all(),
            {"good": PhoneCameraState(version=3)},
        )

    def test_round_trip_preserves_every_field(self):
        state = PhoneCameraState(
            version=4,
            pairing_code_hash="abc123",
            pairing_expires_at=1_700_000_000.5,
            pairing_used=True,
            last_publish_at=1_700_000_100.25,
        )

        self.store.put("front_door", state)

        reloaded = PhoneCameraStateStore(self.path)
        self.assertEqual(reloaded.get("front_door"), state)

    def test_put_replaces_existing_entry(self):
        self.store.put("front_door", PhoneCameraState(version=1))
        self.store.put("front_door", PhoneCameraState(version=2, pairing_used=True))

        self.assertEqual(
            self.store.all(),
            {"front_door": PhoneCameraState(version=2, pairing_used=True)},
        )

    def test_delete_removes_only_the_named_camera(self):
        self.store.put("front_door", PhoneCameraState())
        self.store.put("back_yard", PhoneCameraState())

        self.assertTrue(self.store.delete("front_door"))
        self.assertEqual(self.store.all(), {"back_yard": PhoneCameraState()})
        self.assertFalse(self.store.delete("front_door"))

    def test_increment_version_persists(self):
        self.store.put("front_door", PhoneCameraState(version=7))

        self.assertEqual(self.store.increment_version("front_door"), 8)
        self.assertEqual(
            PhoneCameraStateStore(self.path).get("front_door"),
            PhoneCameraState(version=8),
        )

    def test_increment_version_returns_none_for_unknown_camera(self):
        self.assertIsNone(self.store.increment_version("missing"))
        self.assertEqual(self.store.all(), {})

    def test_concurrent_increments_do_not_lose_updates(self):
        self.store.put("front_door", PhoneCameraState(version=1))
        thread_count = 8
        increments_per_thread = 50
        barrier = threading.Barrier(thread_count)
        errors: list[BaseException] = []

        def increment() -> None:
            try:
                barrier.wait()
                for _ in range(increments_per_thread):
                    self.store.increment_version("front_door")
            except BaseException as err:
                errors.append(err)

        threads = [threading.Thread(target=increment) for _ in range(thread_count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        self.assertEqual(
            self.store.get("front_door"),
            PhoneCameraState(version=1 + thread_count * increments_per_thread),
        )


if __name__ == "__main__":
    unittest.main()
