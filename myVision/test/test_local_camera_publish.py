"""Tests for the local camera publish tokens and owned state."""

import os
import tempfile
import unittest

from joserfc.jwk import OctKey

from myVision.local_camera.state import LocalCameraState, LocalCameraStateStore
from myVision.local_camera.tokens import (
    LOCAL_CAMERA_PUBLISH_SCOPE,
    create_publish_token,
    validate_publish_token,
)

SECRET = OctKey.import_key(b"0" * 32)


class TestLocalCameraTokens(unittest.TestCase):
    def test_a_token_is_scoped_to_its_camera(self):
        token = create_publish_token(SECRET, "desk", 3)

        claims = validate_publish_token(token, SECRET, camera="desk", version=3)
        self.assertIsNotNone(claims)
        self.assertEqual(claims.camera, "desk")
        self.assertEqual(claims.kind, "browser")
        self.assertEqual(claims.version, 3)

    def test_a_token_has_a_short_lifetime(self):
        token = create_publish_token(SECRET, "desk", 1, now=1000)
        claims = validate_publish_token(token, SECRET, now=1000)

        self.assertEqual(claims.expires_at, 1000 + 10 * 60)
        self.assertIsNone(validate_publish_token(token, SECRET, now=1600))

    def test_a_token_rejects_another_camera_or_version(self):
        token = create_publish_token(SECRET, "desk", 1)

        self.assertIsNone(validate_publish_token(token, SECRET, camera="door"))
        self.assertIsNone(validate_publish_token(token, SECRET, version=2))

    def test_a_phone_token_is_not_a_local_camera_token(self):
        from myVision.phone_camera.tokens import create_device_token

        token = create_device_token(SECRET, "desk", 1)

        self.assertIsNone(validate_publish_token(token, SECRET))
        self.assertEqual(LOCAL_CAMERA_PUBLISH_SCOPE, "local_camera_publish")

    def test_invalid_versions_are_rejected(self):
        for version in (0, -1, True, "1"):
            with self.subTest(version=version):
                with self.assertRaises(ValueError):
                    create_publish_token(SECRET, "desk", version)  # type: ignore[arg-type]


class TestLocalCameraState(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = os.path.join(self.directory.name, "state.json")
        self.store = LocalCameraStateStore(self.path)

    def test_state_round_trips(self):
        state = LocalCameraState(kind="device", device="/dev/video0", created_at=100.0)
        self.store.put("desk", state)

        self.assertEqual(self.store.get("desk"), state)
        self.assertEqual(self.store.owned_device("/dev/video0"), "desk")

    def test_a_browser_camera_does_not_own_a_device(self):
        self.store.put("desk", LocalCameraState(kind="browser"))

        self.assertIsNone(self.store.owned_device("/dev/video0"))

    def test_delete_removes_only_one_camera(self):
        self.store.put("desk", LocalCameraState(kind="browser"))
        self.store.put("door", LocalCameraState(kind="device", device="/dev/video1"))

        self.assertTrue(self.store.delete("desk"))
        self.assertFalse(self.store.delete("desk"))
        self.assertEqual(list(self.store.all()), ["door"])

    def test_a_corrupt_file_is_treated_as_empty(self):
        with open(self.path, "w") as handle:
            handle.write("{not json")

        self.assertEqual(self.store.all(), {})

        self.store.put("desk", LocalCameraState(kind="browser"))
        self.assertIsNotNone(self.store.get("desk"))

    def test_invalid_entries_are_ignored(self):
        with open(self.path, "w") as handle:
            handle.write('{"cameras": {"bad": {"kind": "unknown"}}}')

        self.assertEqual(self.store.all(), {})

    def test_increment_version_revokes_older_tokens(self):
        self.store.put("desk", LocalCameraState(kind="browser"))

        self.assertEqual(self.store.increment_version("desk"), 2)
        self.assertIsNone(self.store.increment_version("missing"))

    def test_update_is_atomic_and_can_leave_state_unchanged(self):
        self.store.put("desk", LocalCameraState(kind="browser", version=2))

        updated = self.store.update(
            "desk",
            lambda current: None if current.version == 2 else current,
        )

        self.assertIsNone(updated)
        self.assertEqual(self.store.get("desk").version, 2)

    def test_concurrent_writes_keep_every_camera(self):
        import threading

        def worker(index: int) -> None:
            self.store.put(f"cam{index}", LocalCameraState(kind="browser"))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(len(self.store.all()), 20)
        self.assertEqual(self.store.get("cam19").kind, "browser")

    def test_entries_without_a_version_default_to_one(self):
        with open(self.path, "w") as handle:
            handle.write('{"cameras": {"desk": {"kind": "browser"}}}')

        self.assertEqual(self.store.get("desk").version, 1)

    def test_entries_with_an_invalid_version_are_ignored(self):
        import json

        for version in (0, -1, True, "1"):
            with self.subTest(version=version):
                with open(self.path, "w") as handle:
                    json.dump(
                        {"cameras": {"desk": {"kind": "browser", "version": version}}},
                        handle,
                    )

                self.assertIsNone(self.store.get("desk"))


if __name__ == "__main__":
    unittest.main()
