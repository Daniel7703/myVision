"""Tests for the detection model auto-start policy."""

import os
import queue
import tempfile
import time
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from pydantic import ValidationError

from myVision.app import FrigateApp
from myVision.config import FrigateConfig
from myVision.config.holder import ConfigHolder
from myVision.config.model_auto_start import ModelAutoStartEnum
from myVision.object_detection.lifecycle import (
    ModelRuntimeStatePersistence,
    model_fingerprint,
    scenes_to_start_stopped,
)
from myVision.video.detect import detection_enabled


def camera_config(scene: str | None = None) -> dict[str, Any]:
    """Return a minimal camera config, optionally bound to a scene."""
    detect: dict[str, Any] = {"enabled": True, "height": 720, "width": 1280}

    if scene is not None:
        detect["scene"] = scene

    return {
        "ffmpeg": {
            "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
        },
        # fixed dimensions keep validation from probing the stream
        "detect": detect,
    }


def raw_config(policy: Any = None) -> dict[str, Any]:
    """Return a minimal config with the given auto-start policy."""
    raw: dict[str, Any] = {
        "mqtt": {"host": "mqtt"},
        "cameras": {"front": camera_config()},
    }

    if policy is not None:
        raw["model_auto_start"] = policy

    return raw


def two_model_config(policy: ModelAutoStartEnum | None = None) -> FrigateConfig:
    """Return a config with two models, each bound to one camera."""
    raw: dict[str, Any] = {
        "mqtt": {"host": "mqtt"},
        "models": [
            {"scene": "default", "devices": ["cpu"]},
            {
                "scene": "plates",
                "devices": ["cpu"],
                "path": "/models/plates.onnx",
                "labelmap_path": "/models/plates.txt",
            },
        ],
        "cameras": {
            "front": camera_config(),
            "driveway": camera_config("plates"),
        },
    }

    if policy is not None:
        raw["model_auto_start"] = policy

    return FrigateConfig(**raw)


class LabelMapPatchMixin:
    def setUp(self) -> None:
        super().setUp()
        # the default model label map lives outside the repo, so stub it
        labels = patch(
            "myVision.detectors.detector_config.load_labels",
            return_value={0: "person", 1: "car"},
        )
        labels.start()
        self.addCleanup(labels.stop)


class TestModelAutoStartConfig(LabelMapPatchMixin, unittest.TestCase):
    def test_policy_defaults_to_restoring_persisted_state(self) -> None:
        config = FrigateConfig(**raw_config())

        self.assertIs(config.model_auto_start, ModelAutoStartEnum.restore)

    def test_both_defined_policies_are_accepted(self) -> None:
        for policy in ("restore", "never"):
            with self.subTest(policy=policy):
                config = FrigateConfig(**raw_config(policy))

                self.assertEqual(config.model_auto_start, ModelAutoStartEnum(policy))

    def test_undefined_policy_is_rejected(self) -> None:
        for policy in ("sometimes", "", "Restore", 1, True):
            with self.subTest(policy=policy):
                with self.assertRaises(ValidationError) as raised:
                    FrigateConfig(**raw_config(policy))

                errors = raised.exception.errors()
                self.assertEqual(errors[0]["loc"], ("model_auto_start",))
                message = errors[0]["msg"]
                self.assertIn("model_auto_start", message)
                self.assertIn("restore", message)
                self.assertIn("never", message)


class TestScenesToStartStopped(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.state_path = os.path.join(self.temp_dir.name, ".model_runtime_state.json")
        self.persistence = ModelRuntimeStatePersistence(path=self.state_path)
        self.models = [
            SimpleNamespace(scene="default"),
            SimpleNamespace(scene="plates"),
        ]
        self.fingerprints = {"default": "fp-default", "plates": "fp-plates"}

    def resolve(self, policy: ModelAutoStartEnum) -> set[str]:
        return scenes_to_start_stopped(
            self.models, self.fingerprints, self.persistence, policy
        )

    def test_restore_starts_every_model_without_a_persisted_stop(self) -> None:
        self.assertEqual(self.resolve(ModelAutoStartEnum.restore), set())

    def test_restore_keeps_an_administrator_stop_stopped(self) -> None:
        self.persistence.save_stopped("plates", "fp-plates")

        self.assertEqual(self.resolve(ModelAutoStartEnum.restore), {"plates"})

    def test_never_starts_every_model_stopped(self) -> None:
        self.assertEqual(self.resolve(ModelAutoStartEnum.never), {"default", "plates"})

    def test_never_keeps_an_administrator_stop_stopped(self) -> None:
        self.persistence.save_stopped("plates", "fp-plates")

        self.assertEqual(self.resolve(ModelAutoStartEnum.never), {"default", "plates"})

    def test_never_does_not_persist_the_policy_stop(self) -> None:
        self.resolve(ModelAutoStartEnum.never)

        self.assertFalse(os.path.exists(self.state_path))
        self.assertEqual(self.persistence.load(), {})

    def test_restore_ignores_a_stale_fingerprint(self) -> None:
        self.persistence.save_stopped("plates", "fp-old")

        self.assertEqual(self.resolve(ModelAutoStartEnum.restore), set())
        self.assertEqual(self.persistence.load(), {})

    def test_never_stops_a_model_with_a_stale_fingerprint(self) -> None:
        self.persistence.save_stopped("plates", "fp-old")

        self.assertEqual(self.resolve(ModelAutoStartEnum.never), {"default", "plates"})

    def test_restore_ignores_an_entry_for_a_removed_model(self) -> None:
        self.persistence.save_stopped("thermal", "fp-thermal")

        self.assertEqual(self.resolve(ModelAutoStartEnum.restore), set())

    def test_restore_treats_a_corrupt_state_file_as_not_stopped(self) -> None:
        with open(self.state_path, "w") as state_file:
            state_file.write("{not json")

        with self.assertLogs("myVision.object_detection.lifecycle", level="ERROR"):
            stopped = self.resolve(ModelAutoStartEnum.restore)

        self.assertEqual(stopped, set())

        with open(self.state_path) as state_file:
            self.assertEqual(state_file.read(), "{not json")

    def test_never_stops_every_model_with_a_corrupt_state_file(self) -> None:
        with open(self.state_path, "w") as state_file:
            state_file.write("{not json")

        with self.assertLogs("myVision.object_detection.lifecycle", level="ERROR"):
            stopped = self.resolve(ModelAutoStartEnum.never)

        self.assertEqual(stopped, {"default", "plates"})


class FakeDetector:
    """A detector double that never starts a process."""

    def __init__(self, model: Any, start: bool) -> None:
        self.detector_config = SimpleNamespace(model=model)
        self.state = "running" if start else "stopped"
        self.local_stop_event = Mock()
        self.ready_event = Mock()
        self.ready_event.is_set = Mock(return_value=start)
        self.detect_process: Any = Mock() if start else None

        if start:
            self.detect_process.is_alive = Mock(return_value=True)

        self.stop = Mock(side_effect=self._stop)
        self.start_or_restart = Mock(side_effect=self._start)

    def _stop(self, deadline: float | None = None) -> None:
        self.state = "stopped"
        self.detect_process = None
        self.ready_event.is_set = Mock(return_value=False)

    def _start(self) -> None:
        self.state = "starting"
        self.detect_process = Mock()
        self.detect_process.is_alive = Mock(return_value=True)
        self.ready_event.is_set = Mock(return_value=True)


class StartupHarness:
    """Run FrigateApp.start_detectors without processes or shared memory."""

    def __init__(
        self, config: FrigateConfig, persistence: ModelRuntimeStatePersistence
    ) -> None:
        self.app = FrigateApp.__new__(FrigateApp)
        self.app.config_holder = ConfigHolder(config)
        self.app.detection_shms: list[Any] = []
        self.app.detection_queues = {
            model.scene: queue.Queue() for model in config.models
        }
        self.app.model_paused: dict[str, bool] = {}
        self.app.detectors: dict[str, Any] = {}
        self.app.camera_metrics: dict[str, Any] = {}
        self.app.stop_event = Mock()
        self.created: list[FakeDetector] = []
        self.persistence = persistence

    def start(self) -> None:
        def create_detector(
            name: str,
            detection_queue: Any,
            cameras: Any,
            config: Any,
            detector_config: Any,
            stop_event: Any,
            start: bool = True,
        ) -> FakeDetector:
            detector = FakeDetector(detector_config.model, start)
            self.created.append(detector)
            return detector

        with (
            patch(
                "myVision.app.ModelRuntimeStatePersistence",
                side_effect=lambda: self.persistence,
            ),
            patch("myVision.app.create_detection_input_shm", return_value=Mock()),
            patch("myVision.app.UntrackedSharedMemory", return_value=Mock()),
            patch(
                "myVision.app.build_detector_config",
                side_effect=lambda device, model: SimpleNamespace(model=model),
            ),
            patch("myVision.app.ObjectDetectProcess", side_effect=create_detector),
        ):
            self.app.start_detectors()

    def detectors_for(self, scene: str) -> list[FakeDetector]:
        return [
            detector
            for detector in self.created
            if detector.detector_config.model.scene == scene
        ]

    def camera_detects(self, camera_name: str) -> bool:
        model = self.app.config.model_for_camera(camera_name)
        return detection_enabled(
            self.app.config.cameras[camera_name], model, self.app.model_paused
        )

    def wait_for_state(self, scene: str, state: str, timeout: float = 3.0) -> None:
        deadline = time.monotonic() + timeout

        while time.monotonic() < deadline:
            if self.app.model_lifecycle.get_state(scene) == state:
                return
            time.sleep(0.02)

        raise AssertionError(f"Model {scene} did not reach {state}")


class TestStartupPolicy(LabelMapPatchMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.state_path = os.path.join(self.temp_dir.name, ".model_runtime_state.json")
        self.persistence = ModelRuntimeStatePersistence(path=self.state_path)

    def start(
        self, policy: ModelAutoStartEnum | None = None
    ) -> tuple[StartupHarness, FrigateConfig]:
        config = two_model_config(policy)
        harness = StartupHarness(config, self.persistence)
        harness.start()
        return harness, config

    def persist_stop(self, config: FrigateConfig, scene: str) -> None:
        model = next(model for model in config.models if model.scene == scene)
        self.persistence.save_stopped(scene, model_fingerprint(model))

    def assert_started(self, harness: StartupHarness, scene: str) -> None:
        detectors = harness.detectors_for(scene)
        self.assertEqual(len(detectors), 1)
        self.assertIsNotNone(detectors[0].detect_process)
        self.assertEqual(harness.app.model_lifecycle.get_state(scene), "running")
        self.assertFalse(harness.app.model_paused.get(scene, False))

    def assert_stopped(self, harness: StartupHarness, scene: str) -> None:
        detectors = harness.detectors_for(scene)
        self.assertEqual(len(detectors), 1)
        self.assertIsNone(detectors[0].detect_process)
        self.assertEqual(harness.app.model_lifecycle.get_state(scene), "stopped")
        self.assertTrue(harness.app.model_paused[scene])

    def test_restore_starts_every_model_without_a_persisted_stop(self) -> None:
        harness, _ = self.start()

        self.assert_started(harness, "default")
        self.assert_started(harness, "plates")
        self.assertTrue(harness.camera_detects("front"))
        self.assertTrue(harness.camera_detects("driveway"))

    def test_restore_keeps_an_administrator_stop_stopped(self) -> None:
        config = two_model_config()
        self.persist_stop(config, "plates")
        harness = StartupHarness(config, self.persistence)
        harness.start()

        self.assert_started(harness, "default")
        self.assert_stopped(harness, "plates")
        self.assertTrue(harness.camera_detects("front"))
        self.assertFalse(harness.camera_detects("driveway"))

    def test_restore_starts_a_model_whose_fingerprint_changed(self) -> None:
        config = two_model_config()
        self.persistence.save_stopped("plates", "fingerprint-of-the-old-model")
        harness = StartupHarness(config, self.persistence)
        harness.start()

        self.assert_started(harness, "default")
        self.assert_started(harness, "plates")

    def test_never_starts_every_model_stopped(self) -> None:
        harness, _ = self.start(ModelAutoStartEnum.never)

        self.assert_stopped(harness, "default")
        self.assert_stopped(harness, "plates")
        self.assertFalse(harness.camera_detects("front"))
        self.assertFalse(harness.camera_detects("driveway"))

    def test_never_does_not_persist_the_policy_stop(self) -> None:
        self.start(ModelAutoStartEnum.never)

        self.assertFalse(os.path.exists(self.state_path))
        self.assertEqual(self.persistence.load(), {})

    def test_never_keeps_an_administrator_stop_stopped(self) -> None:
        config = two_model_config(ModelAutoStartEnum.never)
        self.persist_stop(config, "plates")
        harness = StartupHarness(config, self.persistence)
        harness.start()

        self.assert_stopped(harness, "default")
        self.assert_stopped(harness, "plates")

    def test_manual_start_under_never_reaches_running_and_resumes_cameras(
        self,
    ) -> None:
        harness, _ = self.start(ModelAutoStartEnum.never)

        result = harness.app.model_lifecycle.start_model("plates")

        self.assertEqual(result["state"], "starting")
        harness.wait_for_state("plates", "running")
        self.assertFalse(harness.app.model_paused["plates"])
        self.assertTrue(harness.camera_detects("driveway"))
        # the model that was not started stays stopped
        self.assert_stopped(harness, "default")
        # a manual start clears the persisted stop entry
        self.assertEqual(self.persistence.load(), {})

    def test_manual_stop_under_never_persists_and_survives_a_restart(self) -> None:
        harness, config = self.start(ModelAutoStartEnum.never)
        harness.app.model_lifecycle.start_model("default")
        harness.wait_for_state("default", "running")

        result = harness.app.model_lifecycle.stop_model("default")

        self.assertEqual(result["state"], "stopped")
        self.assertTrue(result["persisted"])
        self.assert_stopped(harness, "default")
        self.assertFalse(harness.camera_detects("front"))
        self.assertEqual(set(self.persistence.load()), {"default"})

        for policy in (ModelAutoStartEnum.never, ModelAutoStartEnum.restore):
            with self.subTest(policy=policy):
                restarted = StartupHarness(two_model_config(policy), self.persistence)
                restarted.start()

                self.assert_stopped(restarted, "default")
                self.assertFalse(restarted.camera_detects("front"))

    def test_changing_the_policy_at_runtime_keeps_running_models_running(
        self,
    ) -> None:
        harness, _ = self.start()
        created = len(harness.created)

        # a save installs a freshly parsed config, the way /config/set does
        harness.app.config_holder.set(two_model_config(ModelAutoStartEnum.never))
        time.sleep(0.2)

        self.assert_started(harness, "default")
        self.assert_started(harness, "plates")
        self.assertTrue(harness.camera_detects("front"))
        self.assertTrue(harness.camera_detects("driveway"))
        self.assertEqual(len(harness.created), created)
        for detector in harness.created:
            detector.stop.assert_not_called()

        # the new policy only applies once Frigate starts again
        restarted = StartupHarness(harness.app.config, self.persistence)
        restarted.start()

        self.assert_stopped(restarted, "default")
        self.assert_stopped(restarted, "plates")


if __name__ == "__main__":
    unittest.main()
