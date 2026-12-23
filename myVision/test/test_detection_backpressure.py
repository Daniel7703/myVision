"""Tests for the detection pipeline backpressure gate and its drop counting."""

import queue
import unittest
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import numpy as np

from myVision.config import FrigateConfig
from myVision.util.object import create_empty_regions_grid
from myVision.video.backpressure import DetectionBackpressureGate
from myVision.video.detect import process_frames

DETECTIONS = [("person", 0.9, (0.1, 0.1, 0.9, 0.9))]
MOTION_BOXES = [(100, 100, 500, 500)]


class TestDetectionBackpressureGate(unittest.TestCase):
    def setUp(self):
        self.frame_queue: queue.Queue = queue.Queue(maxsize=2)
        self.gate = DetectionBackpressureGate(self.frame_queue)

    def test_idle_frame_is_submitted_immediately(self) -> None:
        self.frame_queue.put(("back_frame0", 1.0))

        frame = self.gate.next_frame(block=False)

        self.assertEqual(frame, ("back_frame0", 1.0))
        self.assertTrue(self.gate.in_flight)
        self.assertIsNone(self.gate.pending)
        self.assertEqual(self.gate.dropped, 0)

    def test_no_second_request_while_a_frame_is_in_flight(self) -> None:
        self.frame_queue.put(("back_frame0", 1.0))
        self.gate.next_frame(block=False)
        self.frame_queue.put(("back_frame1", 2.0))

        self.assertIsNone(self.gate.next_frame(block=False))
        self.assertIsNone(self.gate.begin())
        self.assertTrue(self.gate.in_flight)
        # the queued frame was not consumed by a second request
        self.assertEqual(self.frame_queue.qsize(), 1)
        self.assertEqual(self.gate.dropped, 0)

        self.gate.complete()

        self.assertFalse(self.gate.in_flight)
        self.assertEqual(self.gate.next_frame(block=False), ("back_frame1", 2.0))

    def test_newest_frame_becomes_pending_while_a_frame_is_in_flight(self) -> None:
        self.frame_queue.put(("back_frame0", 1.0))
        self.gate.next_frame(block=False)

        self.gate.offer(("back_frame1", 2.0))
        self.assertEqual(self.gate.pending, ("back_frame1", 2.0))
        self.assertIsNone(self.gate.begin())

        # a newer frame replaces the frame that has not started processing
        self.gate.offer(("back_frame2", 3.0))
        self.assertEqual(self.gate.pending, ("back_frame2", 3.0))
        self.assertEqual(self.gate.dropped, 1)

        self.gate.complete()
        self.assertEqual(self.gate.begin(), ("back_frame2", 3.0))
        self.assertEqual(self.gate.dropped, 1)

    def test_fetch_keeps_only_the_newest_queued_frame(self) -> None:
        self.frame_queue.put(("back_frame0", 1.0))
        self.frame_queue.put(("back_frame1", 2.0))

        frame = self.gate.next_frame(block=False)

        self.assertEqual(frame, ("back_frame1", 2.0))
        self.assertEqual(self.gate.dropped, 1)
        self.assertTrue(self.frame_queue.empty())
        self.assertIsNone(self.gate.pending)

    def test_empty_queue_raises(self) -> None:
        with self.assertRaises(queue.Empty):
            self.gate.next_frame(block=False)

        self.assertFalse(self.gate.in_flight)
        self.assertEqual(self.gate.dropped, 0)

    def test_sustained_overload_keeps_the_backlog_bounded(self) -> None:
        produced = 0
        last_dropped = 0

        for round_index in range(10):
            # capture keeps producing while the previous frame is in flight
            for frame_index in range(3):
                try:
                    self.frame_queue.put(
                        (f"back_frame{produced}", float(produced)), False
                    )
                except queue.Full:
                    continue

                produced += 1

            frame = self.gate.next_frame(block=False)
            self.assertIsNotNone(frame)
            self.assertLessEqual(self.frame_queue.qsize(), 2)
            self.assertIsNone(self.gate.pending)
            self.assertGreaterEqual(self.gate.dropped, last_dropped)
            last_dropped = self.gate.dropped
            self.gate.complete()

        self.assertGreater(self.gate.dropped, 0)
        self.assertTrue(self.frame_queue.empty())

    def test_reading_the_drop_count_does_not_reset_it(self) -> None:
        self.frame_queue.put(("back_frame0", 1.0))
        self.frame_queue.put(("back_frame1", 2.0))
        self.gate.next_frame(block=False)

        self.assertEqual(self.gate.dropped, 1)
        self.assertEqual(self.gate.dropped, 1)


class FakeValue:
    def __init__(self, value: Any = 0) -> None:
        self.value = value


class FakeCameraMetrics:
    def __init__(self, frame_queue: queue.Queue) -> None:
        self.frame_queue = frame_queue
        self.camera_fps = FakeValue(0.0)
        self.detection_fps = FakeValue(0.0)
        self.detection_frame = FakeValue(0.0)
        self.process_fps = FakeValue(0.0)
        self.skipped_fps = FakeValue(0.0)
        self.dropped_fps = FakeValue(0.0)
        self.governance_dropped_frames = FakeValue(0)


class FakeCapture:
    """Enqueues frames without blocking, the way the capture thread does."""

    def __init__(self, frame_queue: queue.Queue, frames: list[tuple[str, float]]):
        self.frame_queue = frame_queue
        self.frames = list(frames)
        self.skipped = 0

    def produce(self, count: int = 1) -> None:
        for _ in range(count):
            if not self.frames:
                return

            frame = self.frames.pop(0)

            try:
                self.frame_queue.put(frame, False)
            except queue.Full:
                self.skipped += 1


class FakeFrameManager:
    """Maps every frame name to one shared array with a per frame marker."""

    def __init__(
        self,
        shape: tuple[int, int],
        on_get: Callable[[str], None] | None = None,
    ) -> None:
        self.frame = np.zeros(shape, dtype=np.uint8)
        self.requested: list[str] = []
        self.on_get = on_get

    def get(
        self, name: str, shape: tuple[int, ...], frame_time: float | None = None
    ) -> np.ndarray:
        self.requested.append(name)
        self.frame[0, 0] = len(self.requested)

        if self.on_get is not None:
            self.on_get(name)

        return self.frame


class FakeMotionDetector:
    def __init__(self, boxes: list[tuple[int, int, int, int]]) -> None:
        self.boxes = boxes
        self.config: Any = None
        self.autotracking_enabled = False
        self.seen: list[int] = []

    def detect(self, frame: np.ndarray) -> list[tuple[int, int, int, int]]:
        self.seen.append(int(frame[0, 0]))
        return list(self.boxes)

    def is_calibrating(self) -> bool:
        return False

    def update_mask(self) -> None:
        pass

    def stop(self) -> None:
        pass


class FakeObjectDetector:
    def __init__(self, detections: list[tuple[str, float, tuple[float, ...]]]) -> None:
        self.detections = detections
        self.requests: list[tuple[int, ...]] = []
        self.fps = SimpleNamespace(eps=lambda: 0.0)

    def detect(self, tensor_input: np.ndarray, threshold: float = 0.4) -> list:
        self.requests.append(tuple(tensor_input.shape))
        return list(self.detections)


class FakeObjectTracker:
    def __init__(self) -> None:
        self.tracked_objects: dict[str, Any] = {}
        self.untracked_object_boxes: list[Any] = []
        self.disappeared: dict[str, int] = {}
        self.updates: list[tuple[str, float, list]] = []
        self.frame_time_updates: list[tuple[str, float]] = []

    def match_and_update(
        self, frame_name: str, frame_time: float, detections: list
    ) -> None:
        self.updates.append((frame_name, frame_time, list(detections)))

    def update_frame_times(self, frame_name: str, frame_time: float) -> None:
        self.frame_time_updates.append((frame_name, frame_time))

    def sync_trackers(self) -> None:
        pass


class FakeConfigSubscriber:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def check_for_updates(self) -> dict[str, list[str]]:
        return {}

    def stop(self) -> None:
        pass


class DetectionRun:
    """What one run of the detection loop observed."""

    def __init__(self) -> None:
        self.processed: list[str] = []
        self.motion_frames: list[int] = []
        self.detector_requests: list[tuple[int, ...]] = []
        self.tracker_updates: list[tuple[str, float, list]] = []
        self.published: list[tuple[str, str, float, dict, list, list]] = []
        self.metrics: FakeCameraMetrics
        self.capture_skipped = 0


class TestDetectionProcessGovernance(unittest.TestCase):
    def setUp(self):
        # the default model label map lives outside the repo, so stub it
        labels = patch(
            "myVision.detectors.detector_config.load_labels",
            return_value={0: "person", 1: "car"},
        )
        labels.start()
        self.addCleanup(labels.stop)

        subscriber = patch(
            "myVision.video.detect.CameraConfigUpdateSubscriber",
            FakeConfigSubscriber,
        )
        subscriber.start()
        self.addCleanup(subscriber.stop)

    def build_config(self, governance: bool) -> FrigateConfig:
        raw: dict[str, Any] = {
            "mqtt": {"host": "mqtt"},
            "cameras": {
                "back": {
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://10.0.0.1:554/video",
                                "roles": ["detect"],
                            }
                        ]
                    },
                    "detect": {
                        "height": 720,
                        "width": 1280,
                        "fps": 5,
                        "governance": {"enabled": governance},
                    },
                }
            },
        }

        return FrigateConfig(**raw)

    def run_detection(
        self,
        governance: bool,
        frames: list[tuple[str, float]],
        initial: int = 2,
        per_frame: int = 0,
        metrics: FakeCameraMetrics | None = None,
    ) -> DetectionRun:
        config = self.build_config(governance)
        camera_config = config.cameras["back"]
        frame_queue: queue.Queue = queue.Queue(maxsize=2)
        capture = FakeCapture(frame_queue, frames)
        capture.produce(initial)

        run = DetectionRun()
        frame_manager = FakeFrameManager(
            camera_config.frame_shape_yuv,
            on_get=lambda name: capture.produce(per_frame),
        )
        motion_detector = FakeMotionDetector(MOTION_BOXES)
        object_detector = FakeObjectDetector(DETECTIONS)
        object_tracker = FakeObjectTracker()
        detected_objects_queue: queue.Queue = queue.Queue()
        run.metrics = metrics or FakeCameraMetrics(frame_queue)

        process_frames(
            SimpleNamespace(send_data=lambda *args: None, stop=lambda: None),
            frame_queue,
            camera_config.frame_shape,
            config.models[0],
            camera_config,
            frame_manager,
            motion_detector,
            object_detector,
            object_tracker,
            detected_objects_queue,
            run.metrics,
            SimpleNamespace(is_set=lambda: False),
            SimpleNamespace(
                frame_time=FakeValue(0.0),
                start_time=FakeValue(0.0),
                stop_time=FakeValue(0.0),
            ),
            create_empty_regions_grid(),
            {},
            exit_on_empty=True,
        )

        run.processed = frame_manager.requested
        run.motion_frames = motion_detector.seen
        run.detector_requests = object_detector.requests
        run.tracker_updates = object_tracker.updates
        run.published = list(detected_objects_queue.queue)
        run.capture_skipped = capture.skipped
        return run

    def frames(self, count: int) -> list[tuple[str, float]]:
        return [(f"back_frame{index}", float(index)) for index in range(count)]

    def test_governance_off_processes_every_frame_in_order(self) -> None:
        run = self.run_detection(False, self.frames(6), initial=2, per_frame=1)

        self.assertEqual(run.processed, [name for name, _ in self.frames(6)])
        self.assertEqual(run.metrics.governance_dropped_frames.value, 0)
        self.assertEqual(run.capture_skipped, 0)
        # every fetched frame still went through motion detection
        self.assertEqual(len(run.motion_frames), len(run.processed))

    def test_governance_on_keeps_only_the_newest_frame(self) -> None:
        run = self.run_detection(True, self.frames(6), initial=2, per_frame=2)

        self.assertLess(len(run.processed), 6)
        self.assertEqual(run.processed[-1], "back_frame5")
        self.assertGreater(run.metrics.governance_dropped_frames.value, 0)
        # every frame is either processed, dropped by governance or skipped by
        # the capture side, so nothing queues up without a bound
        self.assertEqual(
            len(run.processed)
            + run.metrics.governance_dropped_frames.value
            + run.capture_skipped,
            6,
        )
        self.assertEqual(run.metrics.skipped_fps.value, 0.0)
        self.assertEqual(len(run.motion_frames), len(run.processed))

    def test_sustained_overload_keeps_the_drop_count_increasing(self) -> None:
        run = self.run_detection(True, self.frames(20), initial=2, per_frame=2)

        dropped = run.metrics.governance_dropped_frames.value
        self.assertGreater(dropped, 0)
        # reading the counter does not reset it
        self.assertEqual(run.metrics.governance_dropped_frames.value, dropped)
        self.assertEqual(
            len(run.processed) + dropped + run.capture_skipped,
            20,
        )

    def test_drop_count_starts_from_zero_after_a_restart(self) -> None:
        metrics = FakeCameraMetrics(queue.Queue(maxsize=2))
        overloaded = self.run_detection(
            True, self.frames(8), initial=2, per_frame=2, metrics=metrics
        )
        self.assertGreater(overloaded.metrics.governance_dropped_frames.value, 0)

        restarted = self.run_detection(True, self.frames(1), initial=1, metrics=metrics)

        self.assertEqual(restarted.metrics.governance_dropped_frames.value, 0)
        self.assertEqual(restarted.processed, ["back_frame0"])

    def test_detection_results_are_identical_with_and_without_governance(self) -> None:
        without = self.run_detection(False, self.frames(1), initial=1)
        with_governance = self.run_detection(True, self.frames(1), initial=1)

        self.assertEqual(without.processed, with_governance.processed)
        self.assertEqual(without.tracker_updates, with_governance.tracker_updates)
        self.assertEqual(without.detector_requests, with_governance.detector_requests)
        self.assertEqual(without.published, with_governance.published)
        self.assertEqual(without.motion_frames, with_governance.motion_frames)
        self.assertEqual(with_governance.metrics.governance_dropped_frames.value, 0)
        self.assertTrue(without.tracker_updates)

    def test_governance_does_not_change_the_capture_side(self) -> None:
        run = self.run_detection(True, self.frames(6), initial=2, per_frame=2)

        # the gate never writes the capture side skipped fps metric
        self.assertEqual(run.metrics.skipped_fps.value, 0.0)
        self.assertEqual(run.metrics.dropped_fps.value, 0.0)


if __name__ == "__main__":
    unittest.main()
