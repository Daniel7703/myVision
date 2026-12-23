"""Tests for detection latency percentiles and governance stats exposure."""

import queue
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from myVision.config.camera.detect import DetectConfig
from myVision.object_detection.base import ObjectDetectProcess
from myVision.object_detection.latency import (
    LATENCY_UNAVAILABLE,
    LATENCY_WINDOW_CAPACITY,
    LatencyReporter,
    LatencyValues,
    LatencyWindow,
    read_percentiles,
)
from myVision.object_detection.lifecycle import (
    ModelLifecycleManager,
    ModelRuntimeStatePersistence,
)
from myVision.stats.util import (
    camera_governance_stats,
    get_detector_stats,
    stats_snapshot,
)


class FakeValue:
    def __init__(self, value: Any = 0) -> None:
        self.value = value


class TestLatencyWindow(unittest.TestCase):
    def test_empty_window_has_no_percentiles(self) -> None:
        self.assertIsNone(LatencyWindow().percentiles())

    def test_capacity_must_be_positive(self) -> None:
        with self.assertRaises(ValueError):
            LatencyWindow(0)

    def test_window_stays_at_its_capacity(self) -> None:
        window = LatencyWindow(8)

        for sample in range(100):
            window.add(float(sample))

        self.assertEqual(len(window), 8)
        self.assertEqual(window.capacity, 8)

    def test_default_capacity_is_fixed(self) -> None:
        window = LatencyWindow()

        for sample in range(LATENCY_WINDOW_CAPACITY * 3):
            window.add(float(sample))

        self.assertEqual(len(window), LATENCY_WINDOW_CAPACITY)
        self.assertEqual(window.capacity, LATENCY_WINDOW_CAPACITY)

    def test_percentiles_are_ordered(self) -> None:
        window = LatencyWindow()

        for sample in range(1, 201):
            window.add(sample / 1000)

        percentiles = window.percentiles()

        self.assertIsNotNone(percentiles)
        p50, p95, p99 = percentiles
        self.assertLessEqual(p50, p95)
        self.assertLessEqual(p95, p99)
        self.assertLessEqual(p50, 0.1005)
        self.assertGreaterEqual(p99, 0.198)

    def test_single_sample_is_every_percentile(self) -> None:
        window = LatencyWindow()
        window.add(0.25)

        self.assertEqual(window.percentiles(), (0.25, 0.25, 0.25))

    def test_samples_outside_the_window_stop_counting(self) -> None:
        window = LatencyWindow(4)

        # the first samples are far slower than everything the window keeps
        for _ in range(4):
            window.add(10.0)

        for _ in range(4):
            window.add(0.01)

        percentiles = window.percentiles()

        self.assertIsNotNone(percentiles)
        self.assertEqual(percentiles, (0.01, 0.01, 0.01))


class TestLatencyReporter(unittest.TestCase):
    def setUp(self) -> None:
        self.values = LatencyValues()

    def test_values_are_unavailable_before_the_first_sample(self) -> None:
        self.assertEqual(
            read_percentiles(self.values), {"p50": None, "p95": None, "p99": None}
        )

    def test_first_sample_is_published_immediately(self) -> None:
        reporter = LatencyReporter(self.values, interval=15.0)

        reporter.record(0.05)

        self.assertEqual(
            read_percentiles(self.values), {"p50": 50.0, "p95": 50.0, "p99": 50.0}
        )

    def test_publishing_is_throttled_to_the_interval(self) -> None:
        reporter = LatencyReporter(self.values, interval=15.0)

        with patch("myVision.object_detection.latency.time.monotonic") as monotonic:
            monotonic.return_value = 100.0
            reporter.record(0.05)
            # still inside the interval, so the snapshot is not recomputed
            monotonic.return_value = 101.0
            reporter.record(0.20)
            self.assertEqual(read_percentiles(self.values)["p50"], 50.0)

            monotonic.return_value = 120.0
            reporter.record(0.20)

        percentiles = read_percentiles(self.values)
        self.assertEqual(percentiles["p50"], 200.0)
        self.assertLessEqual(percentiles["p50"], percentiles["p95"])
        self.assertLessEqual(percentiles["p95"], percentiles["p99"])

    def test_published_percentiles_stay_ordered_under_load(self) -> None:
        reporter = LatencyReporter(self.values, capacity=16, interval=0.0)

        for sample in range(200):
            reporter.record((sample % 17) / 100)

        percentiles = read_percentiles(self.values)
        self.assertIsNotNone(percentiles["p50"])
        self.assertLessEqual(percentiles["p50"], percentiles["p95"])
        self.assertLessEqual(percentiles["p95"], percentiles["p99"])


class TestReadPercentiles(unittest.TestCase):
    def test_missing_values_are_unavailable(self) -> None:
        self.assertEqual(
            read_percentiles(None), {"p50": None, "p95": None, "p99": None}
        )

    def test_unavailable_marker_is_not_reported_as_a_number(self) -> None:
        values = LatencyValues()
        values.publish(None)

        self.assertEqual(
            read_percentiles(values), {"p50": None, "p95": None, "p99": None}
        )
        self.assertEqual(values.p50.value, LATENCY_UNAVAILABLE)

    def test_values_are_reported_in_milliseconds(self) -> None:
        values = LatencyValues()
        values.publish((0.01234, 0.05678, 0.09))

        self.assertEqual(
            read_percentiles(values), {"p50": 12.34, "p95": 56.78, "p99": 90.0}
        )


def _detector(state: str = "running", values: LatencyValues | None = None) -> Mock:
    detector = Mock()
    detector.state = state
    detector.detector_config.type = "onnx"
    detector.detector_config.model.scene = "default"
    detector.avg_inference_speed.value = 0.01
    detector.detection_start.value = 0.0
    detector.detect_process.pid = 1
    detector.optimization_status = None
    detector.latency_values = values
    return detector


class TestDetectorPercentileStats(unittest.TestCase):
    def test_running_detector_reports_percentiles(self) -> None:
        values = LatencyValues()
        values.publish((0.01, 0.02, 0.03))

        stats = get_detector_stats({"detectors": {"ov": _detector(values=values)}})

        self.assertEqual(
            stats["ov"]["inference_percentiles"],
            {"p50": 10.0, "p95": 20.0, "p99": 30.0},
        )

    def test_detector_without_samples_reports_unavailable(self) -> None:
        stats = get_detector_stats(
            {"detectors": {"ov": _detector(values=LatencyValues())}}
        )

        self.assertEqual(
            stats["ov"]["inference_percentiles"],
            {"p50": None, "p95": None, "p99": None},
        )

    def test_stopped_detector_reports_unavailable(self) -> None:
        values = LatencyValues()
        values.publish((0.01, 0.02, 0.03))

        stats = get_detector_stats(
            {"detectors": {"ov": _detector(state="stopped", values=values)}}
        )

        self.assertEqual(
            stats["ov"]["inference_percentiles"],
            {"p50": None, "p95": None, "p99": None},
        )

    def test_existing_detector_fields_are_unchanged(self) -> None:
        values = LatencyValues()
        values.publish((0.01, 0.02, 0.03))

        stats = get_detector_stats({"detectors": {"ov": _detector(values=values)}})

        self.assertEqual(stats["ov"]["state"], "running")
        self.assertEqual(stats["ov"]["pid"], 1)
        self.assertEqual(stats["ov"]["inference_speed"], 10.0)
        self.assertEqual(stats["ov"]["detection_start"], 0.0)


class FakeCameraMetrics:
    def __init__(self, dropped: int = 0) -> None:
        self.camera_fps = FakeValue(5.0)
        self.process_fps = FakeValue(5.0)
        self.skipped_fps = FakeValue(0.0)
        self.dropped_fps = FakeValue(0.0)
        self.detection_fps = FakeValue(5.0)
        self.process_pid = FakeValue(0)
        self.ffmpeg_pid = FakeValue(0)
        self.capture_process_pid = FakeValue(0)
        self.audio_rms = FakeValue(0.0)
        self.audio_dBFS = FakeValue(0.0)
        self.reconnects_last_hour = FakeValue(0)
        self.stalls_last_hour = FakeValue(0)
        self.governance_dropped_frames = FakeValue(dropped)


def _camera_config(governance: dict[str, Any] | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        enabled=True,
        detect=DetectConfig(
            enabled=True,
            height=720,
            width=1280,
            fps=5,
            governance=governance or {},
        ),
    )


class TestCameraGovernanceStats(unittest.TestCase):
    def test_disabled_governance_applies_no_tier_or_cap(self) -> None:
        stats = camera_governance_stats(
            _camera_config({"enabled": False, "tier": "high"}), 0, True
        )

        self.assertEqual(
            stats,
            {
                "enabled": False,
                "tier": None,
                "max_fps": None,
                "dropped_frames": 0,
            },
        )

    def test_enabled_governance_reports_tier_cap_and_drops(self) -> None:
        stats = camera_governance_stats(
            _camera_config({"enabled": True, "tier": "high", "max_fps": 9}), 12, True
        )

        self.assertEqual(
            stats,
            {
                "enabled": True,
                "tier": "high",
                "max_fps": 9,
                "dropped_frames": 12,
            },
        )

    def test_unavailable_drop_count_is_not_a_number(self) -> None:
        stats = camera_governance_stats(_camera_config({"enabled": True}), None, True)

        self.assertIsNone(stats["dropped_frames"])

    def test_model_that_is_not_running_keeps_no_tier_or_cap(self) -> None:
        for state in ("starting", "stopping", "stopped", "error"):
            with self.subTest(state=state):
                stats = camera_governance_stats(
                    _camera_config({"enabled": True, "tier": "high", "max_fps": 9}),
                    None,
                    False,
                )

                self.assertEqual(
                    stats,
                    {
                        "enabled": True,
                        "tier": None,
                        "max_fps": None,
                        "dropped_frames": None,
                    },
                )


class TestSnapshotGovernance(unittest.TestCase):
    def snapshot(self, state: str, dropped: int) -> dict[str, Any]:
        camera = _camera_config({"enabled": True, "tier": "standard"})
        config = SimpleNamespace(
            cameras={"back": camera},
            model_for_camera=lambda name: SimpleNamespace(scene="default"),
            telemetry=SimpleNamespace(stats=SimpleNamespace(network_bandwidth=False)),
        )
        tracking = {
            "camera_metrics": {"back": FakeCameraMetrics(dropped)},
            "detectors": {"ov": _detector(state=state)},
            "started": 0,
            "latest_frigate_version": "",
            "processes": {},
            "storage_maintainer": None,
        }
        hardware_stats = Mock()
        hardware_stats.update_stats.side_effect = lambda stats: None

        with (
            patch("myVision.stats.util.embeddings_stats", return_value={}),
            patch("myVision.stats.util.calculate_shm_requirements", return_value={}),
        ):
            return stats_snapshot(config, tracking, hardware_stats)

    def test_running_model_exposes_the_drop_count(self) -> None:
        stats = self.snapshot("running", 4)

        self.assertEqual(
            stats["cameras"]["back"]["governance"],
            {
                "enabled": True,
                "tier": "standard",
                "max_fps": 10,
                "dropped_frames": 4,
            },
        )

    def test_reading_the_count_does_not_reset_it(self) -> None:
        metrics = FakeCameraMetrics(4)

        self.assertEqual(metrics.governance_dropped_frames.value, 4)
        self.assertEqual(metrics.governance_dropped_frames.value, 4)

    def test_stopped_model_hides_the_governance_values(self) -> None:
        stats = self.snapshot("stopped", 4)

        self.assertEqual(
            stats["cameras"]["back"]["governance"],
            {
                "enabled": True,
                "tier": None,
                "max_fps": None,
                "dropped_frames": None,
            },
        )

    def test_starting_model_hides_the_governance_values(self) -> None:
        stats = self.snapshot("starting", 4)

        self.assertEqual(
            stats["cameras"]["back"]["governance"],
            {
                "enabled": True,
                "tier": None,
                "max_fps": None,
                "dropped_frames": None,
            },
        )

    def test_error_model_hides_the_governance_values(self) -> None:
        stats = self.snapshot("error", 4)

        self.assertEqual(
            stats["cameras"]["back"]["governance"],
            {
                "enabled": True,
                "tier": None,
                "max_fps": None,
                "dropped_frames": None,
            },
        )


class FakeDetector:
    def __init__(self, state: str = "running") -> None:
        self.detector_config = SimpleNamespace(model=SimpleNamespace(scene="default"))
        self.state = state
        self.local_stop_event = Mock()
        self.ready_event = Mock()
        self.ready_event.is_set = Mock(return_value=False)
        self.detect_process = None
        self.avg_inference_speed = FakeValue(0.0)
        self.detection_start = FakeValue(0.0)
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


class FakeModel:
    def __init__(self, scene: str = "default") -> None:
        self.scene = scene

    def model_dump(
        self, mode: str = "json", exclude: set[str] | None = None
    ) -> dict[str, Any]:
        return {"path": "/models/a.onnx"}


UNAVAILABLE = {"p50": None, "p95": None, "p99": None}


def _lifecycle_detector(
    model: FakeModel, state: str, values: LatencyValues
) -> ObjectDetectProcess:
    """A detector the lifecycle manager can stop and start without a process."""
    detector = ObjectDetectProcess.__new__(ObjectDetectProcess)
    detector.detector_config = SimpleNamespace(model=model)
    detector.state = state
    detector.local_stop_event = Mock()
    detector.ready_event = Mock()
    detector.ready_event.is_set = Mock(return_value=False)
    detector.detect_process = None
    detector.avg_inference_speed = FakeValue(0.0)
    detector.detection_start = FakeValue(0.0)
    detector.latency_values = values

    def stop(deadline: float | None = None) -> None:
        detector.state = "stopped"
        detector.detect_process = None

    def start_or_restart() -> None:
        detector.detect_process = Mock()
        detector.detect_process.is_alive = Mock(return_value=True)
        detector.ready_event.is_set = Mock(return_value=True)

    detector.stop = Mock(side_effect=stop)
    detector.start_or_restart = Mock(side_effect=start_or_restart)
    return detector


class TestLifecyclePercentileClearing(unittest.TestCase):
    def make_manager(
        self, state: str = "running"
    ) -> tuple[ModelLifecycleManager, ObjectDetectProcess, LatencyValues]:
        model = FakeModel()
        values = LatencyValues()
        detector = _lifecycle_detector(model, state, values)
        # published after the detector exists, the way a running model does
        values.publish((0.01, 0.02, 0.03))
        config = SimpleNamespace(
            models=[model],
            cameras={"front": object()},
            model_for_camera=lambda name: model,
        )
        manager = ModelLifecycleManager(
            config,
            {"detector-one": detector},
            {"default": queue.Queue()},
            {"default": state == "stopped"},
            Mock(spec=ModelRuntimeStatePersistence),
        )
        return manager, detector, values

    def test_stopping_a_model_clears_the_percentiles_of_its_detectors(self) -> None:
        manager, detector, values = self.make_manager()

        manager.stop_model("default")

        self.assertEqual(detector.state, "stopped")
        self.assertEqual(read_percentiles(values), UNAVAILABLE)

    def test_starting_a_model_clears_the_percentiles_of_its_detectors(self) -> None:
        manager, detector, values = self.make_manager(state="stopped")

        manager.start_model("default")

        self.assertEqual(read_percentiles(values), UNAVAILABLE)

    def test_a_failed_start_clears_the_percentiles_of_its_detectors(self) -> None:
        manager, detector, values = self.make_manager(state="stopped")
        detector.start_or_restart = Mock(side_effect=RuntimeError("no device"))

        result = manager.start_model("default")

        self.assertEqual(result["state"], "error")
        self.assertEqual(detector.state, "error")
        self.assertEqual(read_percentiles(values), UNAVAILABLE)

    def test_a_running_model_keeps_the_percentiles(self) -> None:
        manager, _, values = self.make_manager()

        manager._set_state("default", "running")

        self.assertEqual(
            read_percentiles(values), {"p50": 10.0, "p95": 20.0, "p99": 30.0}
        )


class TestLifecycleGovernanceClearing(unittest.TestCase):
    def make_manager(
        self, state: str = "running", dropped: int = 5
    ) -> tuple[ModelLifecycleManager, dict[str, FakeCameraMetrics]]:
        model = FakeModel()
        config = SimpleNamespace(
            models=[model],
            cameras={"front": object(), "side": object()},
            model_for_camera=lambda name: model,
        )
        metrics = {
            "front": FakeCameraMetrics(dropped),
            "side": FakeCameraMetrics(dropped),
        }

        manager = ModelLifecycleManager(
            config,
            {"detector-one": FakeDetector(state)},
            {"default": queue.Queue()},
            {"default": state == "stopped"},
            Mock(spec=ModelRuntimeStatePersistence),
            camera_metrics=metrics,
        )
        return manager, metrics

    def test_stopping_a_model_clears_the_drop_counts_of_its_cameras(self) -> None:
        manager, metrics = self.make_manager()

        manager.stop_model("default")

        self.assertEqual(metrics["front"].governance_dropped_frames.value, 0)
        self.assertEqual(metrics["side"].governance_dropped_frames.value, 0)

    def test_starting_a_model_clears_the_drop_counts_of_its_cameras(self) -> None:
        manager, metrics = self.make_manager(state="stopped")

        manager.start_model("default")

        self.assertEqual(metrics["front"].governance_dropped_frames.value, 0)
        self.assertEqual(metrics["side"].governance_dropped_frames.value, 0)

    def test_a_running_model_keeps_the_drop_counts(self) -> None:
        manager, metrics = self.make_manager()

        manager._set_state("default", "running")

        self.assertEqual(metrics["front"].governance_dropped_frames.value, 5)

    def test_a_manager_without_camera_metrics_still_works(self) -> None:
        model = FakeModel()
        config = SimpleNamespace(
            models=[model],
            cameras={"front": object()},
            model_for_camera=lambda name: model,
        )
        manager = ModelLifecycleManager(
            config,
            {"detector-one": FakeDetector()},
            {"default": queue.Queue()},
            {"default": False},
            Mock(spec=ModelRuntimeStatePersistence),
        )

        self.assertEqual(manager.stop_model("default")["state"], "stopped")


def _process(values: LatencyValues | None) -> ObjectDetectProcess:
    detector = ObjectDetectProcess.__new__(ObjectDetectProcess)
    detector.name = "test"
    detector.cameras = ["front"]
    detector.detection_queue = Mock()
    detector.avg_inference_speed = FakeValue(1.0)
    detector.detection_start = FakeValue(1.0)
    detector.detect_process = Mock(exitcode=0)
    detector.config = Mock()
    detector.detector_config = SimpleNamespace(type="onnx")
    detector.stop_event = Mock()
    detector.local_stop_event = Mock()
    detector.ready_event = Mock()
    detector.optimization_status = None

    if values is not None:
        detector.latency_values = values

    return detector


class TestDetectorProcessPercentileReset(unittest.TestCase):
    def test_stopping_clears_the_published_percentiles(self) -> None:
        values = LatencyValues()
        values.publish((0.01, 0.02, 0.03))
        detector = _process(values)

        detector.stop()

        self.assertEqual(read_percentiles(values), UNAVAILABLE)

    def test_leaving_the_running_state_clears_the_published_percentiles(self) -> None:
        values = LatencyValues()
        values.publish((0.01, 0.02, 0.03))
        detector = _process(values)

        for state in ("starting", "stopping", "stopped", "error"):
            values.publish((0.01, 0.02, 0.03))
            detector.state = state

            self.assertEqual(detector.state, state)
            self.assertEqual(read_percentiles(values), UNAVAILABLE)

    def test_the_running_state_keeps_the_published_percentiles(self) -> None:
        values = LatencyValues()
        values.publish((0.01, 0.02, 0.03))
        detector = _process(values)

        detector.state = "running"

        self.assertEqual(
            read_percentiles(values), {"p50": 10.0, "p95": 20.0, "p99": 30.0}
        )

    def test_a_process_without_shared_values_still_stops(self) -> None:
        detector = _process(None)

        detector.stop()

        self.assertEqual(detector.avg_inference_speed.value, 0.0)

    def test_a_process_without_shared_values_can_change_state(self) -> None:
        detector = _process(None)

        detector.state = "stopped"

        self.assertEqual(detector.state, "stopped")

    @patch("myVision.object_detection.base.DetectorRunner")
    def test_a_restarted_process_starts_from_an_empty_window(
        self, detector_runner: Mock
    ) -> None:
        values = LatencyValues()
        values.publish((0.01, 0.02, 0.03))
        detector = _process(values)

        detector._spawn()

        self.assertEqual(read_percentiles(values), UNAVAILABLE)
        # the runner inherits the shared values without changing its arguments
        self.assertIs(detector_runner.return_value.latency_values, values)
        detector_runner.return_value.start.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
