"""Tests for persisted detection model runtime state."""

import json
import os
import shutil
import tempfile
import threading
import unittest

from myVision.detectors.detector_config import ModelConfig
from myVision.object_detection.lifecycle import (
    ModelRuntimeStatePersistence,
    model_fingerprint,
)

_LABELMAP_DIRECTORY = ""
_LABELMAP_PATH = ""


def setUpModule() -> None:
    global _LABELMAP_DIRECTORY, _LABELMAP_PATH
    _LABELMAP_DIRECTORY = tempfile.mkdtemp()
    _LABELMAP_PATH = os.path.join(_LABELMAP_DIRECTORY, "labelmap.txt")
    with open(_LABELMAP_PATH, "w") as labelmap:
        labelmap.write("person\ncar\n")


def tearDownModule() -> None:
    shutil.rmtree(_LABELMAP_DIRECTORY, ignore_errors=True)


def make_model(
    scene: str = "default",
    devices: list[str] | None = None,
    path: str = "/models/a.onnx",
) -> ModelConfig:
    return ModelConfig(
        scene=scene,
        devices=devices or ["cpu"],
        path=path,
        labelmap_path=_LABELMAP_PATH,
    )


class TestModelFingerprint(unittest.TestCase):
    def test_fingerprint_ignores_scene_but_tracks_settings(self) -> None:
        model = make_model()

        renamed = make_model(scene="other")
        changed_path = make_model(path="/models/b.onnx")
        changed_devices = make_model(devices=["onnx:0"])

        self.assertEqual(model_fingerprint(model), model_fingerprint(renamed))
        self.assertNotEqual(model_fingerprint(model), model_fingerprint(changed_path))
        self.assertNotEqual(
            model_fingerprint(model), model_fingerprint(changed_devices)
        )


class TestModelRuntimeStatePersistence(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.directory.name, ".model_runtime_state.json")
        self.persistence = ModelRuntimeStatePersistence(self.path)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_save_and_load_stopped_state(self) -> None:
        self.persistence.save_stopped("default", "abc123")

        models = self.persistence.load()
        self.assertEqual(models["default"]["state"], "stopped")
        self.assertEqual(models["default"]["fingerprint"], "abc123")
        self.assertIn("updated_at", models["default"])
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_load_stopped_returns_only_matching_scenes(self) -> None:
        self.persistence.save_stopped("default", "match")
        self.persistence.save_stopped("changed", "old")
        self.persistence.save_stopped("removed", "gone")

        stopped = self.persistence.load_stopped({"default": "match", "changed": "new"})

        self.assertEqual(stopped, {"default"})
        self.assertEqual(set(self.persistence.load()), {"default"})

    def test_clear_removes_only_the_requested_scene(self) -> None:
        self.persistence.save_stopped("default", "one")
        self.persistence.save_stopped("other", "two")

        self.persistence.clear("default")

        self.assertEqual(set(self.persistence.load()), {"other"})

    def test_clear_missing_scene_does_not_write(self) -> None:
        self.persistence.clear("missing")
        self.assertFalse(os.path.exists(self.path))

    def test_corrupt_file_is_treated_as_empty(self) -> None:
        with open(self.path, "w") as state_file:
            state_file.write("{not json")

        self.assertEqual(self.persistence.load(), {})
        self.assertEqual(self.persistence.load_stopped({"default": "abc"}), set())

    def test_non_object_payload_is_treated_as_empty(self) -> None:
        with open(self.path, "w") as state_file:
            json.dump(["not", "an", "object"], state_file)

        self.assertEqual(self.persistence.load(), {})

    def test_invalid_entries_are_ignored(self) -> None:
        with open(self.path, "w") as state_file:
            json.dump(
                {
                    "models": {
                        "valid": {"state": "stopped", "fingerprint": "x"},
                        "bad": 1,
                    }
                },
                state_file,
            )

        self.assertEqual(
            self.persistence.load(),
            {"valid": {"state": "stopped", "fingerprint": "x"}},
        )

    def test_concurrent_writes_keep_every_scene(self) -> None:
        def save_many(prefix: str) -> None:
            for index in range(10):
                self.persistence.save_stopped(f"{prefix}-{index}", prefix)

        threads = [
            threading.Thread(target=save_many, args=(prefix,))
            for prefix in ("one", "two")
        ]

        for thread in threads:
            thread.start()

        for thread in threads:
            thread.join()

        models = self.persistence.load()
        self.assertEqual(len(models), 20)
        self.assertIn("one-0", models)
        self.assertIn("two-9", models)


if __name__ == "__main__":
    unittest.main()
