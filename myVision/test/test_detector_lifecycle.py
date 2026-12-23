import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from myVision.object_detection.base import (
    AsyncDetectorRunner,
    DetectorRunner,
    ObjectDetectProcess,
)


def _make_process(
    process: Mock,
    detection_start: Mock | None = None,
    avg_inference_speed: Mock | None = None,
) -> ObjectDetectProcess:
    detector = ObjectDetectProcess.__new__(ObjectDetectProcess)
    detector.name = "test"
    detector.cameras = ["front"]
    detector.detection_queue = Mock()
    detector.avg_inference_speed = avg_inference_speed or Mock()
    detector.detection_start = detection_start or Mock()
    detector.detect_process = process
    detector.config = Mock()
    detector.detector_config = SimpleNamespace(type="onnx")
    detector.stop_event = Mock()
    detector.local_stop_event = Mock()
    detector.ready_event = Mock()
    detector.optimization_status = None
    detector.state = "running"
    return detector


class TestRunnerReadyEvent(unittest.TestCase):
    @patch("myVision.object_detection.base.ObjectDetectorPublisher")
    @patch("myVision.object_detection.base.LocalObjectDetector")
    @patch("myVision.object_detection.base.SharedMemoryFrameManager")
    @patch("myVision.object_detection.base.DetectorRunner.pre_run_setup")
    def test_sync_runner_sets_ready_after_startup(
        self,
        pre_run_setup: Mock,
        frame_manager: Mock,
        local_detector: Mock,
        publisher: Mock,
    ) -> None:
        stop_event = Mock()
        stop_event.is_set.return_value = True
        local_stop_event = Mock()
        local_stop_event.is_set.return_value = False
        ready_event = Mock()
        runner = DetectorRunner(
            "test",
            Mock(),
            ["front"],
            Mock(),
            Mock(),
            Mock(),
            SimpleNamespace(model=Mock()),
            stop_event,
            local_stop_event,
            ready_event,
        )
        runner.create_output_shm = Mock()

        runner.run()

        runner.create_output_shm.assert_called_once_with("front")
        ready_event.set.assert_called_once_with()
        publisher.return_value.stop.assert_called_once_with()

    @patch("myVision.object_detection.base.LocalObjectDetector")
    @patch("myVision.object_detection.base.SharedMemoryFrameManager")
    @patch("myVision.object_detection.base.DetectorRunner.pre_run_setup")
    def test_sync_runner_does_not_set_ready_when_model_fails_to_load(
        self,
        pre_run_setup: Mock,
        frame_manager: Mock,
        local_detector: Mock,
    ) -> None:
        local_detector.side_effect = RuntimeError("model failed")
        ready_event = Mock()
        runner = DetectorRunner(
            "test",
            Mock(),
            ["front"],
            Mock(),
            Mock(),
            Mock(),
            SimpleNamespace(model=Mock()),
            Mock(),
            Mock(),
            ready_event,
        )

        with self.assertRaises(RuntimeError):
            runner.run()

        ready_event.set.assert_not_called()

    @patch("myVision.object_detection.base.ObjectDetectorPublisher")
    @patch("myVision.object_detection.base.AsyncLocalObjectDetector")
    @patch("myVision.object_detection.base.SharedMemoryFrameManager")
    @patch("myVision.object_detection.base.AsyncDetectorRunner.pre_run_setup")
    def test_async_runner_sets_ready_after_startup(
        self,
        pre_run_setup: Mock,
        frame_manager: Mock,
        local_detector: Mock,
        publisher: Mock,
    ) -> None:
        stop_event = Mock()
        stop_event.is_set.return_value = True
        local_stop_event = Mock()
        local_stop_event.is_set.return_value = False
        ready_event = Mock()
        runner = AsyncDetectorRunner(
            "test",
            Mock(),
            ["front"],
            Mock(),
            Mock(),
            Mock(),
            SimpleNamespace(model=Mock()),
            stop_event,
            local_stop_event,
            ready_event,
        )
        runner.create_output_shm = Mock()

        runner.run()

        local_detector.return_value.detect_api.shutdown.assert_called_once_with()
        runner.create_output_shm.assert_called_once_with("front")
        ready_event.set.assert_called_once_with()


class TestDetectorStop(unittest.TestCase):
    def test_stop_sets_local_event_and_force_kills_after_deadline(self) -> None:
        process = Mock(exitcode=None)
        detector = _make_process(process)

        detector.stop(deadline=time.monotonic() - 1)

        detector.local_stop_event.set.assert_called_once_with()
        process.kill.assert_called_once_with()
        process.join.assert_has_calls([call(timeout=0.0), call()])
        self.assertEqual(detector.avg_inference_speed.value, 0.0)
        self.assertEqual(detector.detection_start.value, 0.0)

    def test_stop_returns_when_process_already_exited(self) -> None:
        process = Mock(exitcode=0)
        detector = _make_process(process)

        detector.stop()

        detector.local_stop_event.set.assert_called_once_with()
        process.join.assert_not_called()
        process.kill.assert_not_called()

    @patch("myVision.object_detection.base.DetectorRunner")
    def test_spawn_clears_events_and_resets_stats(self, detector_runner: Mock) -> None:
        detector = _make_process(Mock(), Mock(value=123.0), Mock(value=4.5))

        detector._spawn()

        detector.local_stop_event.clear.assert_called_once_with()
        detector.ready_event.clear.assert_called_once_with()
        self.assertEqual(detector.detection_start.value, 0.0)
        self.assertEqual(detector.avg_inference_speed.value, 0.0)
        detector_runner.return_value.start.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
