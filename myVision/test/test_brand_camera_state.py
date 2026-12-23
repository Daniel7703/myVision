"""Tests for the brand camera binding state store."""

import json
import os
import tempfile
import threading
import unittest

from myVision.brand_camera.state import (
    STATE_VERSION,
    BrandCameraBinding,
    BrandCameraStateStore,
)


def _binding(
    camera: str, account: str = "home", device_id: str = "0"
) -> BrandCameraBinding:
    return BrandCameraBinding(
        camera=camera,
        provider="reolink",
        account=account,
        device_id=device_id,
        device_name=f"Camera {device_id}",
        stream_name=camera,
        created_at=1.0,
        updated_at=2.0,
    )


class TestBrandCameraStateStore(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = os.path.join(self.directory.name, "state.json")
        self.store = BrandCameraStateStore(self.path)

    def _write(self, payload) -> None:
        with open(self.path, "w") as handle:
            json.dump(payload, handle)

    def _read(self) -> dict:
        with open(self.path) as handle:
            return json.load(handle)

    def test_missing_file_reads_as_empty(self):
        self.assertEqual(self.store.all(), {})
        self.assertIsNone(self.store.get("front"))
        self.assertEqual(self.store.stream_names(), ())

    def test_round_trip_keeps_every_field(self):
        binding = _binding("front")
        self.store.put(binding)

        loaded = BrandCameraStateStore(self.path).get("front")

        self.assertEqual(loaded, binding)
        self.assertEqual(self._read()["version"], STATE_VERSION)
        self.assertEqual(self._read()["cameras"]["front"]["account"], "home")

    def test_put_replaces_an_existing_entry(self):
        self.store.put(_binding("front", device_id="0"))
        self.store.put(_binding("front", device_id="1"))

        self.assertEqual(self.store.get("front").device_id, "1")
        self.assertEqual(len(self.store.all()), 1)

    def test_delete_removes_only_the_named_entry(self):
        self.store.put(_binding("front"))
        self.store.put(_binding("back"))

        self.assertTrue(self.store.delete("front"))
        self.assertFalse(self.store.delete("front"))
        self.assertEqual(sorted(self.store.all()), ["back"])

    def test_update_transforms_atomically(self):
        self.store.put(_binding("front"))

        updated = self.store.update(
            "front",
            lambda current: current.with_error("network_unreachable", "down", 5.0),
        )

        self.assertEqual(updated.last_error_code, "network_unreachable")
        self.assertEqual(
            BrandCameraStateStore(self.path).get("front").last_error, "down"
        )

        # a mutator that returns None leaves the stored binding untouched
        self.assertIsNone(self.store.update("front", lambda current: None))
        self.assertEqual(self.store.get("front").last_error, "down")

        self.assertIsNone(self.store.update("missing", lambda current: current))

    def test_account_and_stream_queries(self):
        self.store.put(_binding("front", account="home"))
        self.store.put(_binding("back", account="office"))
        self.store.put(_binding("side", account="home"))

        self.assertEqual(self.store.cameras_for_account("home"), ["front", "side"])
        self.assertEqual(self.store.cameras_for_account("office"), ["back"])
        self.assertEqual(self.store.cameras_for_account("none"), [])
        self.assertEqual(
            sorted(self.store.stream_names()),
            ["back", "front", "side"],
        )

    def test_device_occupancy_query(self):
        self.store.put(_binding("front", account="home", device_id="0"))
        self.store.put(_binding("back", account="office", device_id="0"))

        self.assertEqual(self.store.camera_for_device("home", "0"), "front")
        self.assertEqual(self.store.camera_for_device("office", "0"), "back")
        self.assertIsNone(self.store.camera_for_device("home", "1"))
        self.assertIsNone(self.store.camera_for_device("none", "0"))

    def test_corrupted_file_is_ignored_and_rewritten(self):
        with open(self.path, "w") as handle:
            handle.write("{not json")

        self.assertEqual(self.store.all(), {})

        self.store.put(_binding("front"))
        self.assertEqual(
            BrandCameraStateStore(self.path).get("front"), _binding("front")
        )

    def test_file_that_is_not_an_object_is_ignored(self):
        self._write([1, 2, 3])
        self.assertEqual(self.store.all(), {})

        self._write({"version": 1, "cameras": "nope"})
        self.assertEqual(self.store.all(), {})

    def test_old_version_file_still_reads(self):
        self._write(
            {
                "version": 0,
                "cameras": {
                    "front": {
                        "provider": "reolink",
                        "account": "home",
                        "device_id": "0",
                        "stream_name": "front",
                    }
                },
            }
        )

        binding = self.store.get("front")

        self.assertIsNotNone(binding)
        self.assertEqual(binding.device_name, "")
        self.assertEqual(binding.created_at, 0.0)
        self.assertIsNone(binding.last_error)

    def test_orphan_and_invalid_entries_are_ignored(self):
        self._write(
            {
                "version": 1,
                "cameras": {
                    "front": {
                        "provider": "reolink",
                        "account": "home",
                        "device_id": "0",
                        "stream_name": "front",
                    },
                    "missing_stream": {
                        "provider": "reolink",
                        "account": "home",
                        "device_id": "1",
                    },
                    "missing_account": {
                        "provider": "reolink",
                        "device_id": "1",
                        "stream_name": "missing_account",
                    },
                    "not_a_mapping": "orphan",
                    "": {
                        "provider": "reolink",
                        "account": "home",
                        "device_id": "2",
                        "stream_name": "ignored",
                    },
                },
            }
        )

        self.assertEqual(sorted(self.store.all()), ["front"])

    def test_invalid_numbers_do_not_break_reading(self):
        self._write(
            {
                "version": 1,
                "cameras": {
                    "front": {
                        "provider": "reolink",
                        "account": "home",
                        "device_id": "0",
                        "stream_name": "front",
                        "created_at": True,
                        "updated_at": "soon",
                        "last_error_at": "never",
                        "last_error": 12,
                    }
                },
            }
        )

        binding = self.store.get("front")

        self.assertEqual(binding.created_at, 0.0)
        self.assertEqual(binding.updated_at, 0.0)
        self.assertIsNone(binding.last_error_at)
        self.assertIsNone(binding.last_error)

    def test_concurrent_writes_keep_every_entry(self):
        names = [f"camera_{index}" for index in range(12)]
        errors: list[BaseException] = []

        def write(name: str) -> None:
            try:
                for _ in range(5):
                    self.store.put(_binding(name))
            except BaseException as error:  # pragma: no cover - reported below
                errors.append(error)

        threads = [threading.Thread(target=write, args=(name,)) for name in names]

        for thread in threads:
            thread.start()

        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        self.assertEqual(sorted(self.store.all()), sorted(names))
        # the file is always a complete document, never a partial one
        self.assertEqual(self._read()["version"], STATE_VERSION)

    def test_write_leaves_no_temporary_file_behind(self):
        self.store.put(_binding("front"))

        self.assertEqual(
            sorted(os.listdir(self.directory.name)),
            ["state.json"],
        )

    def test_write_creates_the_directory(self):
        store = BrandCameraStateStore(
            os.path.join(self.directory.name, "missing", "state.json")
        )

        store.put(_binding("front"))
        self.assertEqual(store.get("front"), _binding("front"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
