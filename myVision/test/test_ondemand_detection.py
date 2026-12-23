"""Tests for on-demand object detection through existing detector processes."""

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

from myVision.api.media import (
    HostEventQueryResult,
    OnDemandHostResult,
    RecordingFrame,
    _apply_host_frame_metadata,
    _detect_ondemand_hosts,
)
from myVision.data_processing.common.target_candidates import (
    FACE_KIND,
    HOST_SOURCE_ONDEMAND,
    PERSON_HOST_KIND,
    PLATE_KIND,
    TargetHost,
)
from myVision.detectors.detector_config import ModelConfig, PixelFormatEnum
from myVision.object_detection.ondemand import (
    OnDemandDetection,
    OnDemandDetectionError,
    OnDemandDetectionTimeout,
    cleanup_ondemand_detection,
    collect_host_detections,
    detect_hosts_on_demand,
    detect_on_demand,
    detection_tile_regions,
    map_tile_output,
    new_connection_id,
    prepare_detection_tiles,
)
from myVision.object_detection.util import ONDEMAND_CONNECTION_PREFIX
from myVision.util.image import SharedMemoryFrameManager, UntrackedSharedMemory

OUTPUT_SHAPE = (20, 6)
LABELMAP_PATH = str(Path(__file__).resolve().parents[2] / "labelmap.txt")


class FakeSubscriber:
    def __init__(self, topic: str, result: object) -> None:
        self.topic = topic
        self.result = result
        self.calls = 0
        self.stopped = False

    def check_for_update(self, timeout: float = 5) -> str | None:
        self.calls += 1

        if isinstance(self.result, Exception):
            raise self.result

        if self.result is False:
            return None

        return f"object_detector/{self.topic}/"

    def stop(self) -> None:
        self.stopped = True


class FakeQueue:
    def __init__(
        self,
        model: ModelConfig,
        detections: np.ndarray | None = None,
        error: Exception | None = None,
    ) -> None:
        self.model = model
        self.detections = detections
        self.error = error
        self.connection_ids: list[str] = []
        self.inputs: list[np.ndarray] = []

    def put(self, connection_id: str) -> None:
        self.connection_ids.append(connection_id)

        if self.error is not None:
            raise self.error

        input_shm = UntrackedSharedMemory(name=connection_id, create=False)
        self.inputs.append(
            np.array(
                np.ndarray(
                    (1, self.model.height, self.model.width, 3),
                    dtype=np.uint8,
                    buffer=input_shm.buf,
                ),
                copy=True,
            )
        )
        input_shm.close()

        if self.detections is not None:
            output_shm = UntrackedSharedMemory(
                name=f"out-{connection_id}", create=False
            )
            np.ndarray(OUTPUT_SHAPE, dtype=np.float32, buffer=output_shm.buf)[:] = (
                self.detections
            )
            output_shm.close()


class TestOnDemandDetection(unittest.TestCase):
    def setUp(self) -> None:
        self.model = ModelConfig(width=8, height=6, labelmap_path=LABELMAP_PATH)
        self.tensor = np.arange(6 * 8 * 3, dtype=np.uint8).reshape(1, 6, 8, 3)
        self.detections = np.zeros(OUTPUT_SHAPE, dtype=np.float32)
        self.detections[0] = [1, 0.92, 0.1, 0.2, 0.3, 0.4]
        self.subscribers: list[FakeSubscriber] = []

    def _subscriber_factory(self, result: object):
        def factory(topic: str) -> FakeSubscriber:
            subscriber = FakeSubscriber(topic, result)
            self.subscribers.append(subscriber)
            return subscriber

        return factory

    def assert_shared_memory_released(self, connection_id: str) -> None:
        for name in (connection_id, f"out-{connection_id}"):
            with self.assertRaises(FileNotFoundError):
                UntrackedSharedMemory(name=name)

    def test_submits_request_and_reads_result(self) -> None:
        queue = FakeQueue(self.model, self.detections)
        result = detect_on_demand(
            queue,
            self.model,
            self.tensor,
            timeout=1.0,
            subscriber_factory=self._subscriber_factory(True),
        )

        self.assertEqual(len(queue.connection_ids), 1)
        connection_id = queue.connection_ids[0]
        self.assertTrue(connection_id.startswith(ONDEMAND_CONNECTION_PREFIX))
        self.assertTrue(self.subscribers[0].stopped)
        np.testing.assert_array_equal(result, self.detections)
        np.testing.assert_array_equal(queue.inputs[0], self.tensor)
        self.assert_shared_memory_released(connection_id)

    def test_requests_use_different_connection_ids(self) -> None:
        queue = FakeQueue(self.model, self.detections)
        factory = self._subscriber_factory(True)

        detect_on_demand(
            queue, self.model, self.tensor, timeout=1.0, subscriber_factory=factory
        )
        detect_on_demand(
            queue, self.model, self.tensor, timeout=1.0, subscriber_factory=factory
        )

        self.assertEqual(len(queue.connection_ids), 2)
        self.assertNotEqual(queue.connection_ids[0], queue.connection_ids[1])

        for connection_id in queue.connection_ids:
            self.assert_shared_memory_released(connection_id)

    def test_timeout_raises_and_releases_memory(self) -> None:
        queue = FakeQueue(self.model, self.detections)

        with self.assertRaises(OnDemandDetectionTimeout):
            detect_on_demand(
                queue,
                self.model,
                self.tensor,
                timeout=0.01,
                subscriber_factory=self._subscriber_factory(False),
            )

        self.assertTrue(self.subscribers[0].stopped)
        self.assertGreaterEqual(self.subscribers[0].calls, 1)
        self.assert_shared_memory_released(queue.connection_ids[0])

    def test_subscriber_error_is_wrapped_and_releases_memory(self) -> None:
        queue = FakeQueue(self.model, self.detections)

        with self.assertRaises(OnDemandDetectionError) as raised:
            detect_on_demand(
                queue,
                self.model,
                self.tensor,
                timeout=1.0,
                subscriber_factory=self._subscriber_factory(
                    RuntimeError("subscriber failed")
                ),
            )

        self.assertIsInstance(raised.exception.__cause__, RuntimeError)
        self.assertTrue(self.subscribers[0].stopped)
        self.assert_shared_memory_released(queue.connection_ids[0])

    def test_queue_error_is_wrapped_and_releases_memory(self) -> None:
        queue = FakeQueue(self.model, self.detections, error=RuntimeError("queue full"))

        with self.assertRaises(OnDemandDetectionError) as raised:
            detect_on_demand(
                queue,
                self.model,
                self.tensor,
                timeout=1.0,
                subscriber_factory=self._subscriber_factory(True),
            )

        self.assertIsInstance(raised.exception.__cause__, RuntimeError)
        self.assertTrue(self.subscribers[0].stopped)
        self.assert_shared_memory_released(queue.connection_ids[0])

    def test_invalid_tensor_shape_does_not_submit(self) -> None:
        queue = FakeQueue(self.model, self.detections)

        with self.assertRaises(ValueError):
            detect_on_demand(
                queue,
                self.model,
                np.zeros((1, 5, 8, 3), dtype=np.uint8),
                subscriber_factory=self._subscriber_factory(True),
            )

        self.assertEqual(queue.connection_ids, [])

    def test_new_connection_id_has_prefix(self) -> None:
        first = new_connection_id()
        second = new_connection_id()

        self.assertTrue(first.startswith(ONDEMAND_CONNECTION_PREFIX))
        self.assertNotEqual(first, second)


class TestCleanupOnDemandDetection(unittest.TestCase):
    def test_cleanup_closes_input_mapping_and_unlinks_output(self) -> None:
        frame_manager = SharedMemoryFrameManager()
        connection_id = new_connection_id()
        input_shm = UntrackedSharedMemory(
            name=connection_id, create=True, size=8 * 6 * 3
        )
        input_shm.close()

        output_shm = UntrackedSharedMemory(
            name=f"out-{connection_id}", create=True, size=20 * 6 * 4
        )
        outputs = {
            connection_id: {
                "shm": output_shm,
                "np": np.ndarray(OUTPUT_SHAPE, dtype=np.float32, buffer=output_shm.buf),
            }
        }

        self.assertIsNotNone(frame_manager.write(connection_id))
        cleanup_ondemand_detection(frame_manager, outputs, connection_id)

        self.assertNotIn(connection_id, frame_manager.shm_store)
        self.assertNotIn(connection_id, outputs)
        with self.assertRaises(FileNotFoundError):
            UntrackedSharedMemory(name=f"out-{connection_id}")

        frame_manager.delete(connection_id)

    def test_cleanup_ignores_camera_connections(self) -> None:
        frame_manager = SharedMemoryFrameManager()
        output_shm = UntrackedSharedMemory(
            name="out-camera", create=True, size=20 * 6 * 4
        )
        outputs = {
            "camera": {
                "shm": output_shm,
                "np": np.ndarray(OUTPUT_SHAPE, dtype=np.float32, buffer=output_shm.buf),
            }
        }

        cleanup_ondemand_detection(frame_manager, outputs, "camera")

        self.assertIn("camera", outputs)
        output_shm.close()
        output_shm.unlink()


class TestOnDemandTiles(unittest.TestCase):
    def setUp(self) -> None:
        self.small_model = ModelConfig(width=8, height=6, labelmap_path=LABELMAP_PATH)
        self.large_model = ModelConfig(
            width=640, height=640, labelmap_path=LABELMAP_PATH
        )

    def test_small_frame_uses_one_tile(self) -> None:
        regions = detection_tile_regions(320, 240, 640, 640)

        self.assertEqual(regions, [(0, 0, 320, 240)])

    def test_landscape_frame_uses_four_overlapping_columns(self) -> None:
        regions = detection_tile_regions(1920, 1080, 640, 640)

        self.assertEqual(len(regions), 4)
        self.assertEqual([region[0] for region in regions], [0, 280, 560, 840])

        for region in regions:
            self.assertEqual(region[1], 0)
            self.assertEqual(region[3], 1080)
            self.assertEqual(region[2] - region[0], 1080)

        self.assertGreater(regions[0][2], regions[1][0])

    def test_portrait_frame_uses_four_overlapping_rows(self) -> None:
        regions = detection_tile_regions(1080, 1920, 640, 640)

        self.assertEqual(len(regions), 4)
        self.assertEqual([region[1] for region in regions], [0, 280, 560, 840])

        for region in regions:
            self.assertEqual(region[0], 0)
            self.assertEqual(region[2], 1080)
            self.assertEqual(region[3] - region[1], 1080)

        self.assertGreater(regions[0][3], regions[1][1])

    def test_square_frame_uses_two_by_two_overlapping_tiles(self) -> None:
        regions = detection_tile_regions(2000, 2000, 640, 640)

        self.assertEqual(len(regions), 4)
        self.assertEqual(
            regions,
            [
                (0, 0, 1100, 1100),
                (900, 0, 2000, 1100),
                (0, 900, 1100, 2000),
                (900, 900, 2000, 2000),
            ],
        )

    def test_prepare_tiles_resizes_to_model_input(self) -> None:
        frame = np.zeros((6, 8, 3), dtype=np.uint8)
        tiles = prepare_detection_tiles(frame, self.small_model)

        self.assertEqual(len(tiles), 1)
        self.assertEqual(tiles[0].region, (0, 0, 8, 6))
        self.assertEqual(tiles[0].tensor.shape, (1, 6, 8, 3))
        self.assertEqual(tiles[0].tensor.dtype, np.uint8)

    def test_prepare_tiles_converts_pixel_format(self) -> None:
        frame = np.full((6, 8, 3), (10, 20, 30), dtype=np.uint8)

        cases = [
            (PixelFormatEnum.bgr, (10, 20, 30)),
            (PixelFormatEnum.rgb, (30, 20, 10)),
            (PixelFormatEnum.yuv, None),
        ]

        for pixel_format, expected in cases:
            with self.subTest(pixel_format=pixel_format):
                model = ModelConfig(
                    width=8,
                    height=6,
                    labelmap_path=LABELMAP_PATH,
                    input_pixel_format=pixel_format,
                )
                tile = prepare_detection_tiles(frame, model)[0]

                self.assertEqual(tile.tensor.shape, (1, 6, 8, 3))
                self.assertEqual(tile.tensor.dtype, np.uint8)

                if expected is not None:
                    np.testing.assert_array_equal(tile.tensor[0, 0, 0], expected)

    def test_prepare_tiles_rejects_non_bgr_images(self) -> None:
        with self.assertRaises(ValueError):
            prepare_detection_tiles(np.zeros((6, 8), dtype=np.uint8), self.small_model)


class TestOnDemandDetectionMapping(unittest.TestCase):
    def setUp(self) -> None:
        self.model = ModelConfig(width=8, height=6, labelmap_path=LABELMAP_PATH)

    def _output(self, *rows: list[float]) -> np.ndarray:
        output = np.zeros(OUTPUT_SHAPE, dtype=np.float32)

        for index, row in enumerate(rows):
            output[index] = row

        return output

    def test_maps_normalized_box_to_source(self) -> None:
        output = self._output([0, 0.9, 0.1, 0.2, 0.5, 0.6])

        detections = map_tile_output(
            output,
            self.model,
            (100, 50, 500, 250),
            1000,
            500,
        )

        self.assertEqual(len(detections), 1)
        self.assertEqual(detections[0][0], "person")
        self.assertEqual(detections[0][2], (180, 70, 340, 150))
        self.assertAlmostEqual(detections[0][1], 0.9, places=5)

    def test_stops_at_first_row_below_threshold(self) -> None:
        output = self._output(
            [0, 0.9, 0.1, 0.1, 0.5, 0.5],
            [2, 0.3, 0.1, 0.1, 0.5, 0.5],
            [0, 0.8, 0.6, 0.6, 0.9, 0.9],
        )

        detections = map_tile_output(
            output,
            self.model,
            (0, 0, 100, 100),
            100,
            100,
        )

        self.assertEqual(len(detections), 1)
        self.assertEqual(detections[0][0], "person")

    def test_skips_unknown_class_ids(self) -> None:
        output = self._output(
            [99, 0.9, 0.1, 0.1, 0.5, 0.5],
            [0, 0.8, 0.6, 0.6, 0.9, 0.9],
        )

        detections = map_tile_output(
            output,
            self.model,
            (0, 0, 100, 100),
            100,
            100,
        )

        self.assertEqual(len(detections), 1)
        self.assertEqual(detections[0][0], "person")
        self.assertEqual(detections[0][2], (60, 60, 90, 90))
        self.assertAlmostEqual(detections[0][1], 0.8, places=5)

    def test_skips_boxes_smaller_than_two_pixels(self) -> None:
        output = self._output([0, 0.9, 0.0, 0.0, 0.1, 0.1])

        detections = map_tile_output(
            output,
            self.model,
            (0, 0, 10, 10),
            100,
            100,
        )

        self.assertEqual(detections, [])

    def test_clamps_boxes_to_source_bounds(self) -> None:
        output = self._output([0, 0.9, 0.0, 0.0, 1.0, 1.0])

        detections = map_tile_output(
            output,
            self.model,
            (-10, -10, 10, 10),
            100,
            100,
        )

        self.assertEqual(len(detections), 1)
        self.assertEqual(detections[0][0], "person")
        self.assertEqual(detections[0][2], (0, 0, 10, 10))
        self.assertAlmostEqual(detections[0][1], 0.9, places=5)


class TestCollectHostDetections(unittest.TestCase):
    def setUp(self) -> None:
        self.model = ModelConfig(width=8, height=6, labelmap_path=LABELMAP_PATH)

    def _output(self, *rows: list[float]) -> np.ndarray:
        output = np.zeros(OUTPUT_SHAPE, dtype=np.float32)

        for index, row in enumerate(rows):
            output[index] = row

        return output

    def _filter(self, **kwargs: object) -> SimpleNamespace:
        values = {
            "min_area": 0,
            "max_area": 24000000,
            "min_score": 0.5,
            "min_ratio": 0,
            "max_ratio": 24000000,
            "rasterized_mask": None,
        }
        values.update(kwargs)
        return SimpleNamespace(**values)

    def test_filters_by_requested_labels(self) -> None:
        output = self._output(
            [0, 0.9, 0.1, 0.1, 0.3, 0.3],
            [2, 0.8, 0.4, 0.4, 0.6, 0.6],
        )

        detections = collect_host_detections(
            [((0, 0, 1000, 1000), output)],
            self.model,
            1000,
            1000,
            500,
            500,
            ("person",),
            {},
        )

        self.assertEqual(
            [detection.label for detection in detections],
            ["person"],
        )

    def test_object_filter_uses_detect_pixel_area(self) -> None:
        output = self._output([0, 0.9, 0.1, 0.1, 0.3, 0.3])
        tile_outputs = [((0, 0, 1000, 1000), output)]

        filtered = collect_host_detections(
            tile_outputs,
            self.model,
            1000,
            1000,
            500,
            500,
            ("person",),
            {"person": self._filter(min_area=10001)},
        )
        kept = collect_host_detections(
            tile_outputs,
            self.model,
            1000,
            1000,
            500,
            500,
            ("person",),
            {"person": self._filter(min_area=10000)},
        )

        self.assertEqual(filtered, [])
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].box, (100, 100, 300, 300))

    def test_nms_keeps_best_box_per_label(self) -> None:
        output = self._output(
            [0, 0.9, 0.1, 0.1, 0.5, 0.5],
            [0, 0.8, 0.11, 0.11, 0.49, 0.49],
            [2, 0.7, 0.1, 0.1, 0.5, 0.5],
            [2, 0.6, 0.6, 0.6, 0.9, 0.9],
        )

        detections = collect_host_detections(
            [((0, 0, 1000, 1000), output)],
            self.model,
            1000,
            1000,
            500,
            500,
            ("person", "car"),
            {},
        )

        self.assertEqual(
            [(detection.label, detection.detection_index) for detection in detections],
            [("person", 0), ("car", 1), ("car", 2)],
        )

        for detection, expected in zip(detections, (0.9, 0.7, 0.6)):
            self.assertAlmostEqual(detection.confidence, expected, places=5)

    def test_nms_order_is_stable_for_equal_scores(self) -> None:
        output = self._output(
            [0, 0.9, 0.1, 0.1, 0.3, 0.3],
            [2, 0.9, 0.6, 0.6, 0.9, 0.9],
        )

        detections = collect_host_detections(
            [((0, 0, 1000, 1000), output)],
            self.model,
            1000,
            1000,
            500,
            500,
            ("person", "car"),
            {},
        )

        self.assertEqual(
            [detection.label for detection in detections],
            ["car", "person"],
        )
        self.assertEqual(
            [detection.detection_index for detection in detections],
            [0, 1],
        )

    def test_empty_labels_return_no_detections(self) -> None:
        output = self._output([0, 0.9, 0.1, 0.1, 0.5, 0.5])

        detections = collect_host_detections(
            [((0, 0, 1000, 1000), output)],
            self.model,
            1000,
            1000,
            500,
            500,
            (),
            {},
        )

        self.assertEqual(detections, [])

    def test_nms_keeps_boxes_at_exact_threshold_and_suppresses_above(self) -> None:
        exact_threshold = self._output(
            [0, 0.9, 0.1, 0.1, 0.2, 0.2],
            [0, 0.8, 0.1, 0.1, 0.2, 0.3],
        )
        above_threshold = self._output(
            [0, 0.9, 0.1, 0.1, 0.2, 0.2],
            [0, 0.8, 0.1, 0.1, 0.2, 0.25],
        )

        kept = collect_host_detections(
            [((0, 0, 1000, 1000), exact_threshold)],
            self.model,
            1000,
            1000,
            500,
            500,
            ("person",),
            {},
        )
        suppressed = collect_host_detections(
            [((0, 0, 1000, 1000), above_threshold)],
            self.model,
            1000,
            1000,
            500,
            500,
            ("person",),
            {},
        )
        custom_threshold = collect_host_detections(
            [((0, 0, 1000, 1000), exact_threshold)],
            self.model,
            1000,
            1000,
            500,
            500,
            ("person",),
            {},
            iou_threshold=0.49,
        )

        self.assertEqual(len(kept), 2)
        self.assertAlmostEqual(kept[0].confidence, 0.9, places=5)
        self.assertAlmostEqual(kept[1].confidence, 0.8, places=5)
        self.assertEqual(len(suppressed), 1)
        self.assertAlmostEqual(suppressed[0].confidence, 0.9, places=5)
        self.assertEqual(len(custom_threshold), 1)
        self.assertAlmostEqual(custom_threshold[0].confidence, 0.9, places=5)

    def test_nms_is_deterministic_across_tiles(self) -> None:
        first_tile = self._output(
            [0, 0.8, 0.1, 0.1, 0.2, 0.2],
            [0, 0.8, 0.2, 0.1, 0.3, 0.2],
        )
        second_tile = self._output(
            [0, 0.8, 0.1, 0.1, 0.2, 0.2],
            [2, 0.8, 0.1, 0.1, 0.2, 0.2],
        )
        tile_outputs = [
            ((0, 0, 1000, 1000), first_tile),
            ((0, 0, 1000, 1000), second_tile),
        ]

        first = collect_host_detections(
            tile_outputs,
            self.model,
            1000,
            1000,
            500,
            500,
            ("person", "car"),
            {},
        )
        second = collect_host_detections(
            tile_outputs,
            self.model,
            1000,
            1000,
            500,
            500,
            ("person", "car"),
            {},
        )

        self.assertEqual(first, second)
        self.assertEqual(
            [(detection.label, detection.box) for detection in first],
            [
                ("car", (100, 100, 200, 200)),
                ("person", (100, 100, 200, 200)),
                ("person", (100, 200, 200, 300)),
            ],
        )
        self.assertEqual(
            [detection.detection_index for detection in first],
            [0, 1, 2],
        )


class TestDetectHostsOnDemand(unittest.TestCase):
    def setUp(self) -> None:
        self.model = ModelConfig(width=8, height=6, labelmap_path=LABELMAP_PATH)
        self.detections = np.zeros(OUTPUT_SHAPE, dtype=np.float32)
        self.detections[0] = [0, 0.9, 0.1, 0.2, 0.5, 0.6]
        self.subscribers: list[FakeSubscriber] = []

    def _subscriber_factory(self, result: object):
        def factory(topic: str) -> FakeSubscriber:
            subscriber = FakeSubscriber(topic, result)
            self.subscribers.append(subscriber)
            return subscriber

        return factory

    def test_detects_hosts_in_one_small_tile(self) -> None:
        queue = FakeQueue(self.model, self.detections)
        frame = np.zeros((6, 8, 3), dtype=np.uint8)

        detections = detect_hosts_on_demand(
            queue,
            self.model,
            frame,
            ("person",),
            {},
            8,
            6,
            timeout=1.0,
            subscriber_factory=self._subscriber_factory(True),
        )

        self.assertEqual(len(queue.connection_ids), 1)
        self.assertEqual(len(detections), 1)
        self.assertEqual(detections[0].label, "person")
        self.assertEqual(detections[0].box, (2, 1, 5, 3))
        self.assertEqual(detections[0].detection_index, 0)

    def test_empty_labels_skip_detection(self) -> None:
        queue = FakeQueue(self.model, self.detections)
        frame = np.zeros((6, 8, 3), dtype=np.uint8)

        detections = detect_hosts_on_demand(
            queue,
            self.model,
            frame,
            (),
            {},
            8,
            6,
            timeout=1.0,
            subscriber_factory=self._subscriber_factory(True),
        )

        self.assertEqual(detections, [])
        self.assertEqual(queue.connection_ids, [])

    def test_timeout_covers_all_tiles(self) -> None:
        queue = FakeQueue(self.model, self.detections)
        frame = np.zeros((48, 64, 3), dtype=np.uint8)

        with self.assertRaises(OnDemandDetectionTimeout):
            detect_hosts_on_demand(
                queue,
                self.model,
                frame,
                ("person",),
                {},
                64,
                48,
                timeout=0.01,
                subscriber_factory=self._subscriber_factory(False),
            )

        self.assertEqual(len(queue.connection_ids), 1)
        self.assertTrue(self.subscribers[0].stopped)

    def test_detector_error_is_propagated(self) -> None:
        queue = FakeQueue(self.model, self.detections, error=RuntimeError("detector"))
        frame = np.zeros((6, 8, 3), dtype=np.uint8)

        with self.assertRaises(OnDemandDetectionError):
            detect_hosts_on_demand(
                queue,
                self.model,
                frame,
                ("person",),
                {},
                8,
                6,
                timeout=1.0,
                subscriber_factory=self._subscriber_factory(True),
            )

        self.assertTrue(self.subscribers[0].stopped)


class FakeLifecycle:
    def __init__(
        self,
        states: str | list[str],
        detection_queues: dict[str, object] | None = None,
    ) -> None:
        self._states = [states] if isinstance(states, str) else list(states)
        self.detection_queues = detection_queues or {}
        self.calls = 0

    def get_state(self, scene: str) -> str:
        self.calls += 1

        if len(self._states) > 1:
            return self._states.pop(0)

        return self._states[0]


class TestOnDemandHostResolution(unittest.TestCase):
    def _make_config(
        self,
        enabled: bool = False,
        track: list[str] | None = None,
    ) -> tuple[SimpleNamespace, SimpleNamespace]:
        model = SimpleNamespace(
            scene="default",
            merged_labelmap={
                0: "person",
                1: "car",
                2: "truck",
                3: "license_plate",
            },
        )
        camera = SimpleNamespace(
            detect=SimpleNamespace(enabled=enabled, width=640, height=360),
            objects=SimpleNamespace(track=list(track or []), filters={}),
        )
        config = SimpleNamespace(
            cameras={"front_door": camera},
            all_attributes_map={
                "person": [],
                "car": ["license_plate"],
                "truck": ["license_plate"],
                "license_plate": ["license_plate"],
            },
            model_for_camera=lambda name: model,
        )
        return config, model

    def _reference_frame(self) -> RecordingFrame:
        image = np.zeros((120, 160, 3), dtype=np.uint8)
        success, encoded = cv2.imencode(".jpg", image)
        self.assertTrue(success)
        return RecordingFrame(
            data=encoded.tobytes(),
            width=160,
            height=120,
            stream_type="main",
            frame_time=1000.0,
        )

    def test_running_executes_one_union_detection(self) -> None:
        config, model = self._make_config()
        queue = object()
        lifecycle = FakeLifecycle("running", {model.scene: queue})
        detections = [
            OnDemandDetection("person", 0.9, (10, 10, 50, 50), 0),
            OnDemandDetection("car", 0.8, (60, 10, 120, 60), 1),
        ]

        with patch(
            "myVision.api.media.detect_hosts_on_demand", return_value=detections
        ) as detect:
            result = _detect_ondemand_hosts(
                config,
                "front_door",
                self._reference_frame(),
                [FACE_KIND, PLATE_KIND],
                lifecycle,
            )

        self.assertEqual(detect.call_count, 1)
        self.assertEqual(set(detect.call_args.args[3]), {"person", "car", "truck"})
        self.assertNotIn("license_plate", detect.call_args.args[3])
        self.assertEqual(result.host_sources[FACE_KIND], "ondemand")
        self.assertEqual(result.host_sources[PLATE_KIND], "ondemand")
        self.assertEqual(result.hosts[FACE_KIND][0].label, "person")
        self.assertEqual(result.hosts[PLATE_KIND][0].label, "car")
        self.assertFalse(result.hosts_truncated)

    def test_face_only_fallback_uses_person_label(self) -> None:
        config, model = self._make_config()
        lifecycle = FakeLifecycle("running", {model.scene: object()})

        with patch(
            "myVision.api.media.detect_hosts_on_demand", return_value=[]
        ) as detect:
            result = _detect_ondemand_hosts(
                config,
                "front_door",
                self._reference_frame(),
                [FACE_KIND],
                lifecycle,
            )

        self.assertEqual(detect.call_args.args[3], ["person"])
        self.assertEqual(result.host_sources, {FACE_KIND: "ondemand"})
        self.assertEqual(result.hosts, {FACE_KIND: []})

    def test_plate_only_fallback_uses_vehicle_labels(self) -> None:
        config, model = self._make_config()
        lifecycle = FakeLifecycle("running", {model.scene: object()})

        with patch(
            "myVision.api.media.detect_hosts_on_demand", return_value=[]
        ) as detect:
            result = _detect_ondemand_hosts(
                config,
                "front_door",
                self._reference_frame(),
                [PLATE_KIND],
                lifecycle,
            )

        self.assertEqual(set(detect.call_args.args[3]), {"car", "truck"})
        self.assertEqual(result.host_sources, {PLATE_KIND: "ondemand"})
        self.assertEqual(result.hosts, {PLATE_KIND: []})

    def test_enabled_detection_skips_ondemand(self) -> None:
        config, _ = self._make_config(enabled=True, track=["person", "car"])

        with patch("myVision.api.media.detect_hosts_on_demand") as detect:
            result = _detect_ondemand_hosts(
                config,
                "front_door",
                self._reference_frame(),
                [FACE_KIND, PLATE_KIND],
                None,
            )

        detect.assert_not_called()
        self.assertEqual(result.hosts, {})
        self.assertEqual(result.host_sources, {})
        self.assertEqual(result.host_errors, {})

    def test_starting_waits_until_running(self) -> None:
        config, model = self._make_config()
        lifecycle = FakeLifecycle(
            ["starting", "starting", "running"], {model.scene: object()}
        )

        with (
            patch("myVision.api.media.detect_hosts_on_demand", return_value=[]),
            patch("myVision.api.media.time.sleep", return_value=None),
        ):
            result = _detect_ondemand_hosts(
                config,
                "front_door",
                self._reference_frame(),
                [FACE_KIND],
                lifecycle,
                start_timeout=1.0,
            )

        self.assertGreaterEqual(lifecycle.calls, 3)
        self.assertEqual(result.host_sources[FACE_KIND], "ondemand")

    def test_starting_timeout_returns_unavailable(self) -> None:
        config, model = self._make_config()
        lifecycle = FakeLifecycle("starting", {model.scene: object()})

        with (
            patch("myVision.api.media.detect_hosts_on_demand") as detect,
            patch("myVision.api.media.time.sleep", return_value=None),
        ):
            result = _detect_ondemand_hosts(
                config,
                "front_door",
                self._reference_frame(),
                [FACE_KIND, PLATE_KIND],
                lifecycle,
                start_timeout=0.01,
            )

        detect.assert_not_called()
        self.assertEqual(result.host_errors[FACE_KIND], "unavailable")
        self.assertEqual(result.host_errors[PLATE_KIND], "unavailable")

    def test_stopped_model_returns_unavailable(self) -> None:
        config, model = self._make_config()
        lifecycle = FakeLifecycle("stopped", {model.scene: object()})

        with patch("myVision.api.media.detect_hosts_on_demand") as detect:
            result = _detect_ondemand_hosts(
                config,
                "front_door",
                self._reference_frame(),
                [FACE_KIND],
                lifecycle,
            )

        detect.assert_not_called()
        self.assertEqual(result.host_errors[FACE_KIND], "unavailable")

    def test_missing_lifecycle_returns_unavailable(self) -> None:
        config, _ = self._make_config()

        with patch("myVision.api.media.detect_hosts_on_demand") as detect:
            result = _detect_ondemand_hosts(
                config,
                "front_door",
                self._reference_frame(),
                [FACE_KIND],
                None,
            )

        detect.assert_not_called()
        self.assertEqual(result.host_errors[FACE_KIND], "unavailable")

    def test_detection_timeout_maps_to_timeout(self) -> None:
        config, model = self._make_config()
        lifecycle = FakeLifecycle("running", {model.scene: object()})

        with patch(
            "myVision.api.media.detect_hosts_on_demand",
            side_effect=OnDemandDetectionTimeout("timeout"),
        ):
            result = _detect_ondemand_hosts(
                config,
                "front_door",
                self._reference_frame(),
                [FACE_KIND, PLATE_KIND],
                lifecycle,
            )

        self.assertEqual(result.host_errors[FACE_KIND], "timeout")
        self.assertEqual(result.host_errors[PLATE_KIND], "timeout")
        self.assertEqual(result.hosts, {})

    def test_detection_error_maps_to_failed(self) -> None:
        config, model = self._make_config()
        lifecycle = FakeLifecycle("running", {model.scene: object()})

        with patch(
            "myVision.api.media.detect_hosts_on_demand",
            side_effect=OnDemandDetectionError("failed"),
        ):
            result = _detect_ondemand_hosts(
                config,
                "front_door",
                self._reference_frame(),
                [FACE_KIND],
                lifecycle,
            )

        self.assertEqual(result.host_errors[FACE_KIND], "failed")
        self.assertEqual(result.hosts, {})

    def test_license_plate_detection_is_not_a_vehicle_host(self) -> None:
        config, model = self._make_config()
        lifecycle = FakeLifecycle("running", {model.scene: object()})
        detections = [
            OnDemandDetection("license_plate", 0.99, (10, 10, 50, 50), 0),
        ]

        with patch(
            "myVision.api.media.detect_hosts_on_demand", return_value=detections
        ):
            result = _detect_ondemand_hosts(
                config,
                "front_door",
                self._reference_frame(),
                [PLATE_KIND],
                lifecycle,
            )

        self.assertEqual(result.hosts[PLATE_KIND], [])

    def test_hosts_are_capped_at_six(self) -> None:
        config, model = self._make_config()
        lifecycle = FakeLifecycle("running", {model.scene: object()})
        detections = [
            OnDemandDetection(
                "person", 0.9, (10, 10 + index * 2, 50, 50 + index * 2), index
            )
            for index in range(8)
        ]

        with patch(
            "myVision.api.media.detect_hosts_on_demand", return_value=detections
        ):
            result = _detect_ondemand_hosts(
                config,
                "front_door",
                self._reference_frame(),
                [FACE_KIND],
                lifecycle,
            )

        self.assertEqual(len(result.hosts[FACE_KIND]), 6)
        self.assertTrue(result.hosts_truncated)


class TestOnDemandFrameMetadata(unittest.TestCase):
    def _apply(
        self,
        frame: dict,
        result: OnDemandHostResult,
        is_reference: bool,
    ) -> list[str]:
        return _apply_host_frame_metadata(
            frame,
            HostEventQueryResult(
                events=[],
                enabled_types=[],
                host_sources={},
                host_errors={},
            ),
            result,
            [FACE_KIND],
            1005.0,
            160,
            120,
            is_reference,
            {},
        )

    def _host(self) -> TargetHost:
        return TargetHost(
            label="person",
            kind=PERSON_HOST_KIND,
            box=(10, 20, 110, 220),
            source=HOST_SOURCE_ONDEMAND,
            event_id=None,
            approximate=False,
            confidence=0.9,
        )

    def test_reference_hosts_are_exact_and_reused_hosts_are_approximate(self) -> None:
        host = self._host()
        result = OnDemandHostResult(
            hosts={FACE_KIND: [host]},
            host_sources={FACE_KIND: HOST_SOURCE_ONDEMAND},
            host_errors={},
            hosts_truncated=True,
        )
        reference: dict = {}
        reused: dict = {}

        self._apply(reference, result, True)
        self._apply(reused, result, False)

        self.assertFalse(reference["hosts"][0]["approximate"])
        self.assertTrue(reused["hosts"][0]["approximate"])
        self.assertEqual(reference["hosts"][0]["box"], reused["hosts"][0]["box"])
        self.assertEqual(reference["hosts"][0]["box"], [10, 20, 110, 220])
        self.assertEqual(reference["hosts"][0]["event_id"], None)
        self.assertEqual(reference["hosts"][0]["source"], HOST_SOURCE_ONDEMAND)
        self.assertTrue(reference["hosts_truncated"])
        self.assertTrue(reused["hosts_truncated"])
        self.assertFalse(host.approximate)

    def test_error_metadata_is_reused_without_partial_hosts(self) -> None:
        result = OnDemandHostResult(
            hosts={FACE_KIND: []},
            host_sources={},
            host_errors={FACE_KIND: "timeout"},
        )
        reference: dict = {}
        reused: dict = {}

        self._apply(reference, result, True)
        self._apply(reused, result, False)

        self.assertEqual(reference["hosts"], [])
        self.assertEqual(reused["hosts"], [])
        self.assertEqual(reference["host_errors"], {FACE_KIND: "timeout"})
        self.assertEqual(reused["host_errors"], {FACE_KIND: "timeout"})
        self.assertEqual(reference["host_sources"], {})
        self.assertEqual(reference["no_host_types"], [])

    def test_empty_result_marks_the_type_as_having_no_host(self) -> None:
        result = OnDemandHostResult(hosts={}, host_sources={}, host_errors={})
        frame: dict = {}

        no_host_types = self._apply(frame, result, False)

        self.assertEqual(no_host_types, [FACE_KIND])
        self.assertEqual(frame["hosts"], [])
        self.assertEqual(frame["host_sources"], {})
        self.assertEqual(frame["host_errors"], {})
        self.assertEqual(frame["no_host_types"], [FACE_KIND])
        self.assertFalse(frame["hosts_truncated"])


if __name__ == "__main__":
    unittest.main()
