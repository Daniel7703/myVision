import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from myVision.object_detection.base import ObjectDetectProcess


def _make_detector(
    detection_start: SimpleNamespace,
    process: Mock,
    stop_event: Mock,
) -> ObjectDetectProcess:
    detector = ObjectDetectProcess.__new__(ObjectDetectProcess)
    detector.name = "test"
    detector.cameras = ["front"]
    detector.detection_queue = Mock()
    detector.avg_inference_speed = Mock()
    detector.detection_start = detection_start
    detector.detect_process = process
    detector.config = Mock()
    detector.detector_config = SimpleNamespace(type="onnx")
    detector.stop_event = stop_event
    detector.local_stop_event = Mock()
    detector.ready_event = Mock()
    detector.optimization_status = None
    return detector


class TestDetectorRestart(unittest.TestCase):
    @patch("myVision.object_detection.base.DetectorRunner")
    def test_restart_is_abandoned_when_inference_recovers(
        self, detector_runner: Mock
    ) -> None:
        detection_start = SimpleNamespace(value=123.0)
        process = Mock(exitcode=None)
        process.is_alive.return_value = True
        process.join.side_effect = lambda timeout=None: setattr(
            detection_start, "value", 0.0
        )
        detector = _make_detector(detection_start, process, Mock())

        detector.start_or_restart()

        process.join.assert_called_once_with(timeout=30)
        process.kill.assert_not_called()
        self.assertIs(detector.detect_process, process)
        detector_runner.assert_not_called()

    @patch("myVision.object_detection.base.DetectorRunner")
    def test_restart_force_kills_detector_that_remains_stuck(
        self, detector_runner: Mock
    ) -> None:
        detection_start = SimpleNamespace(value=123.0)
        process = Mock(exitcode=None)
        process.is_alive.return_value = True
        process.kill.side_effect = lambda: setattr(process, "exitcode", -9)
        stop_event = Mock()
        detector = _make_detector(detection_start, process, stop_event)

        detector.start_or_restart()

        process.join.assert_has_calls([call(timeout=30), call()])
        process.kill.assert_called_once_with()
        self.assertEqual(detection_start.value, 0.0)
        detector_runner.assert_called_once_with(
            "myVision.detector:test",
            detector.detection_queue,
            detector.cameras,
            detector.avg_inference_speed,
            detection_start,
            detector.config,
            detector.detector_config,
            stop_event,
            detector.local_stop_event,
            detector.ready_event,
            status_buffer=None,
        )
        detector_runner.return_value.start.assert_called_once_with()


class TestDetectorInitialState(unittest.TestCase):
    @patch("myVision.object_detection.base.ObjectDetectProcess.start_or_restart")
    def test_stopped_detector_is_not_started(self, start_or_restart: Mock) -> None:
        detector = ObjectDetectProcess(
            "test",
            Mock(),
            ["front"],
            Mock(),
            SimpleNamespace(type="onnx"),
            Mock(),
            start=False,
        )

        start_or_restart.assert_not_called()
        self.assertEqual(detector.state, "stopped")
        self.assertIsNone(detector.detect_process)
        self.assertFalse(detector.local_stop_event.is_set())
        self.assertFalse(detector.ready_event.is_set())

    @patch("myVision.object_detection.base.ObjectDetectProcess.start_or_restart")
    def test_default_detector_starts(self, start_or_restart: Mock) -> None:
        detector = ObjectDetectProcess(
            "test",
            Mock(),
            ["front"],
            Mock(),
            SimpleNamespace(type="onnx"),
            Mock(),
        )

        start_or_restart.assert_called_once_with()
        self.assertEqual(detector.state, "running")


if __name__ == "__main__":
    unittest.main()
