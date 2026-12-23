"""Tests for runtime detection model start/stop control."""

import os
import queue
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from myVision.detectors.detector_config import ModelConfig
from myVision.object_detection.lifecycle import (
    ModelLifecycleManager,
    ModelRuntimeStatePersistence,
    ModelStateConflictError,
    UnknownModelError,
    model_fingerprint,
)


class FakeConfig:
    def __init__(self, models: list[ModelConfig], camera_scenes: dict[str, str]):
        self.models = models
        self.cameras = {name: object() for name in camera_scenes}
        self._camera_scenes = camera_scenes
        self._models = {model.scene: model for model in models}

    def model_for_camera(self, camera_name: str) -> ModelConfig:
        return self._models[self._camera_scenes[camera_name]]


class FakeDetector:
    def __init__(self, model: ModelConfig, state: str = "running") -> None:
        self.detector_config = SimpleNamespace(model=model)
        self.state = state
        self.local_stop_event = Mock()
        self.ready_event = Mock()
        self.ready_event.is_set = Mock(return_value=False)
        self.detect_process = None
        self.avg_inference_speed = SimpleNamespace(value=12.0)
        self.detection_start = SimpleNamespace(value=100.0)
        self.stop = Mock(side_effect=self._stop)
        self.start_or_restart = Mock(side_effect=self._start)

    def _stop(self, deadline: float | None = None) -> None:
        self.state = "stopped"
        self.detect_process = None

    def _start(self) -> None:
        self.state = "starting"
        self.detect_process = Mock()
        self.detect_process.is_alive = Mock(return_value=True)
        self.ready_event.is_set = Mock(return_value=True)


def make_model(
    scene: str = "default",
    devices: list[str] | None = None,
    path: str = "/models/a.onnx",
) -> ModelConfig:
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as labelmap:
        labelmap.write("person\ncar\n")
        labelmap_path = labelmap.name

    try:
        return ModelConfig(
            scene=scene,
            devices=devices or ["cpu"],
            path=path,
            labelmap_path=labelmap_path,
        )
    finally:
        os.unlink(labelmap_path)


def make_manager(
    state: str = "running",
    cameras: dict[str, str] | None = None,
) -> tuple[ModelLifecycleManager, FakeDetector, FakeDetector, FakeConfig, Mock]:
    model = make_model()
    detector_one = FakeDetector(model, state)
    detector_two = FakeDetector(model, state)
    config = FakeConfig([model], cameras or {"front": "default", "side": "default"})
    paused: dict[str, bool] = {"default": state == "stopped"}
    detection_queue: queue.Queue = queue.Queue()
    persistence = Mock(spec=ModelRuntimeStatePersistence)
    manager = ModelLifecycleManager(
        config,
        {"detector-one": detector_one, "detector-two": detector_two},
        {"default": detection_queue},
        paused,
        persistence,
    )
    return manager, detector_one, detector_two, config, persistence


class TestModelLifecycleManager(unittest.TestCase):
    def test_groups_detectors_by_scene(self) -> None:
        manager, _, _, _, _ = make_manager()

        self.assertEqual(manager.states, {"default": "running"})
        self.assertEqual(manager.affected_cameras("default"), ["front", "side"])

    def test_stop_stops_all_detectors_and_drains_queue(self) -> None:
        manager, first, second, _, persistence = make_manager()
        manager.detection_queues["default"].put("stale")

        result = manager.stop_model("default")

        self.assertEqual(result["state"], "stopped")
        self.assertTrue(result["persisted"])
        self.assertEqual(result["affected_cameras"], ["front", "side"])
        self.assertTrue(manager.is_paused("default"))
        self.assertEqual(manager.get_state("default"), "stopped")
        self.assertTrue(first.local_stop_event.set.called)
        self.assertTrue(second.local_stop_event.set.called)
        self.assertEqual(first.stop.call_count, 1)
        self.assertEqual(second.stop.call_count, 1)
        self.assertTrue(first.stop.call_args.args[0] > time.monotonic())
        self.assertTrue(manager.detection_queues["default"].empty())
        self.assertEqual(first.state, "stopped")
        persistence.save_stopped.assert_called_once()
        scene, fingerprint = persistence.save_stopped.call_args.args
        self.assertEqual(scene, "default")
        self.assertEqual(fingerprint, model_fingerprint(manager._models["default"]))

    def test_stop_is_idempotent(self) -> None:
        manager, first, _, _, persistence = make_manager()
        manager.stop_model("default")

        result = manager.stop_model("default")

        self.assertEqual(result["state"], "stopped")
        self.assertEqual(first.stop.call_count, 1)
        self.assertEqual(persistence.save_stopped.call_count, 1)

    def test_conflicting_transition_is_rejected(self) -> None:
        manager, _, _, _, _ = make_manager()
        manager._states["default"] = "starting"

        with self.assertRaises(ModelStateConflictError):
            manager.stop_model("default")

        with self.assertRaises(ModelStateConflictError):
            manager.start_model("default")

    def test_unknown_scene_is_rejected(self) -> None:
        manager, _, _, _, _ = make_manager()

        with self.assertRaises(UnknownModelError):
            manager.stop_model("missing")

    def test_start_waits_for_every_detector(self) -> None:
        manager, first, second, _, persistence = make_manager(state="stopped")
        manager.detection_queues["default"].put("stale")

        result = manager.start_model("default")

        self.assertEqual(result["state"], "starting")
        self.assertTrue(manager.is_paused("default"))
        self.assertEqual(first.start_or_restart.call_count, 1)
        self.assertEqual(second.start_or_restart.call_count, 1)
        self.assertTrue(manager.detection_queues["default"].empty())
        persistence.clear.assert_called_once_with("default")

        self._wait_for_state(manager, "running")
        self.assertFalse(manager.is_paused("default"))
        self.assertEqual(manager.get_state("default"), "running")

    def test_start_rolls_back_when_a_detector_exits(self) -> None:
        manager, first, second, _, _ = make_manager(state="stopped")

        def exit_immediately() -> None:
            first.state = "starting"
            first.detect_process = Mock()
            first.detect_process.is_alive = Mock(return_value=False)

        second.start_or_restart.side_effect = exit_immediately

        manager.start_model("default")
        self._wait_for_state(manager, "error")

        self.assertTrue(manager.is_paused("default"))
        self.assertEqual(first.stop.call_count, 1)
        self.assertGreaterEqual(second.stop.call_count, 1)
        self.assertEqual(manager.get_state("default"), "error")

    def test_start_spawn_error_enters_error(self) -> None:
        manager, first, second, _, _ = make_manager(state="stopped")
        second.start_or_restart.side_effect = RuntimeError("device busy")

        result = manager.start_model("default")

        self.assertEqual(result["state"], "error")
        self.assertTrue(manager.is_paused("default"))
        self.assertEqual(manager.get_state("default"), "error")
        self.assertEqual(first.stop.call_count, 1)
        self.assertEqual(second.stop.call_count, 1)

    def test_failed_start_can_be_retried(self) -> None:
        manager, first, second, _, _ = make_manager(state="stopped")
        second.start_or_restart.side_effect = RuntimeError("device busy")
        manager.start_model("default")

        second.start_or_restart.side_effect = None
        second.start_or_restart.reset_mock()
        second.start_or_restart.side_effect = second._start

        result = manager.start_model("default")

        self.assertEqual(result["state"], "starting")
        self._wait_for_state(manager, "running")

    def test_stop_reports_persistence_failure(self) -> None:
        manager, _, _, _, persistence = make_manager()
        persistence.save_stopped.side_effect = OSError("read-only config")

        result = manager.stop_model("default")

        self.assertEqual(result["state"], "stopped")
        self.assertFalse(result["persisted"])
        self.assertTrue(manager.is_paused("default"))

    def test_start_times_out_when_detectors_never_become_ready(self) -> None:
        manager, first, second, _, _ = make_manager(state="stopped")

        def start_without_ready() -> None:
            self.state = "starting"
            self.detect_process = Mock()
            self.detect_process.is_alive = Mock(return_value=True)

        first.start_or_restart.side_effect = start_without_ready
        second.start_or_restart.side_effect = start_without_ready

        with patch("myVision.object_detection.lifecycle.START_TIMEOUT_SECONDS", 0.05):
            manager.start_model("default")
            self._wait_for_state(manager, "error")

        self.assertTrue(manager.is_paused("default"))
        self.assertEqual(first.stop.call_count, 1)
        self.assertEqual(second.stop.call_count, 1)

    def _wait_for_state(self, manager: ModelLifecycleManager, expected: str) -> None:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if manager.get_state("default") == expected:
                return
            time.sleep(0.01)
        self.fail(f"model did not reach {expected}: {manager.get_state('default')}")


if __name__ == "__main__":
    unittest.main()
