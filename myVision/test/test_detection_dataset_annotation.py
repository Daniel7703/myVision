"""Tests for annotation image sources, manual boxes and unconfirmed candidates."""

from __future__ import annotations

import os
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from myVision.detection_dataset import candidates, sources, store
from myVision.detection_dataset.models import (
    METHOD_AUTO_DETECT,
    METHOD_MANUAL,
    METHOD_SEGMENTATION,
    SOURCE_EVENT_SNAPSHOT,
    SOURCE_PAUSED_FRAME,
    SOURCE_UPLOAD,
    ImageSource,
)
from myVision.detection_dataset.storage import DatasetStorageError
from myVision.detectors.detector_config import ModelConfig
from myVision.test.detection_dataset_helpers import (
    MAX_FILE_BYTES,
    QUOTA_BYTES,
    DatasetStorageTestCase,
    decode,
    encode_jpeg,
    encode_png,
)
from myVision.util.image import UntrackedSharedMemory

OUTPUT_SHAPE = (20, 6)
LABELMAP_PATH = str(Path(__file__).resolve().parents[2] / "labelmap.txt")


class FakeSubscriber:
    def __init__(self, topic: str, result: object) -> None:
        self.topic = topic
        self.result = result
        self.stopped = False

    def check_for_update(self, timeout: float = 5) -> str | None:
        if isinstance(self.result, Exception):
            raise self.result

        if self.result is False:
            return None

        return f"object_detector/{self.topic}/"

    def stop(self) -> None:
        self.stopped = True


class FakeDetectionQueue:
    """A queue that answers like a detector process through shared memory."""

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

    def put(self, connection_id: str) -> None:
        self.connection_ids.append(connection_id)

        if self.error is not None:
            raise self.error

        if self.detections is None:
            return

        output_shm = UntrackedSharedMemory(name=f"out-{connection_id}", create=False)
        np.ndarray(OUTPUT_SHAPE, dtype=np.float32, buffer=output_shm.buf)[:] = (
            self.detections
        )
        output_shm.close()


class StubSegmenter:
    def __init__(
        self,
        regions: list[tuple[float, float, float, float]] | None = None,
        error: Exception | None = None,
        delay: float = 0.0,
    ) -> None:
        self.regions = regions or []
        self.error = error
        self.delay = delay
        self.calls = 0

    def segment(self, image, prompts, timeout):
        self.calls += 1

        if self.delay:
            time.sleep(self.delay)

        if self.error is not None:
            raise self.error

        return list(self.regions)


class AnnotationTestCase(DatasetStorageTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.dataset = store.create_dataset("D1", max_bytes=MAX_FILE_BYTES)
        self.label = store.add_label(
            self.dataset.dataset_id, "cat", max_bytes=MAX_FILE_BYTES
        )

    def add_image(self, value: int = 40):
        return store.add_image(
            self.dataset.dataset_id,
            data=encode_png(value=value),
            extension=".png",
            width=64,
            height=48,
            source=ImageSource(type=SOURCE_UPLOAD),
            max_bytes=MAX_FILE_BYTES,
            quota_bytes=QUOTA_BYTES,
        )


class TestImageSources(AnnotationTestCase):
    def test_paused_frame_copy_records_source(self) -> None:
        frame_data = encode_png(value=90)
        frame = SimpleNamespace(data=frame_data, stream_type="main", frame_time=1234.5)
        outside_before = self.files_outside_storage()

        image = sources.add_paused_frame_image(
            self.dataset.dataset_id,
            camera_name="front_door",
            frame_time=1234.5,
            frame_loader=lambda camera, frame_time: frame,
            max_bytes=MAX_FILE_BYTES,
            quota_bytes=QUOTA_BYTES,
        )

        self.assertEqual(image.source.type, SOURCE_PAUSED_FRAME)
        self.assertEqual(image.source.camera, "front_door")
        self.assertEqual(image.source.timestamp, 1234.5)
        self.assertEqual(image.width, 64)
        self.assertEqual(image.height, 48)
        self.assertEqual(frame.data, frame_data)
        self.assertEqual(self.files_outside_storage(), outside_before)

    def test_paused_frame_requires_main_stream(self) -> None:
        frame = SimpleNamespace(data=encode_png(), stream_type="sub", frame_time=10.0)

        with self.assertRaises(DatasetStorageError) as raised:
            sources.add_paused_frame_image(
                self.dataset.dataset_id,
                camera_name="front_door",
                frame_time=10.0,
                frame_loader=lambda camera, frame_time: frame,
                max_bytes=MAX_FILE_BYTES,
                quota_bytes=QUOTA_BYTES,
            )

        self.assertIn("main stream", str(raised.exception))
        self.assertEqual(store.load_dataset(self.dataset.dataset_id).images, [])

    def test_unreadable_paused_frame_creates_no_entry(self) -> None:
        def loader(camera: str, frame_time: float):
            raise RuntimeError("recording unavailable")

        with self.assertRaises(DatasetStorageError):
            sources.add_paused_frame_image(
                self.dataset.dataset_id,
                camera_name="front_door",
                frame_time=10.0,
                frame_loader=loader,
                max_bytes=MAX_FILE_BYTES,
                quota_bytes=QUOTA_BYTES,
            )

        self.assertEqual(store.load_dataset(self.dataset.dataset_id).images, [])
        self.assertEqual(self.files_inside_storage(), [self._dataset_manifest()])

    def test_missing_paused_frame_creates_no_entry(self) -> None:
        with self.assertRaises(DatasetStorageError):
            sources.add_paused_frame_image(
                self.dataset.dataset_id,
                camera_name="front_door",
                frame_time=10.0,
                frame_loader=lambda camera, frame_time: None,
                max_bytes=MAX_FILE_BYTES,
                quota_bytes=QUOTA_BYTES,
            )

        self.assertEqual(store.load_dataset(self.dataset.dataset_id).images, [])

    def test_event_snapshot_copy_records_source_and_keeps_file(self) -> None:
        snapshot_dir = os.path.join(self.temp_root, "clips")
        os.makedirs(snapshot_dir, exist_ok=True)
        snapshot_path = os.path.join(snapshot_dir, "front_door-event-1-clean.webp")
        payload = encode_png(value=70)
        with open(snapshot_path, "wb") as handle:
            handle.write(payload)

        event = SimpleNamespace(
            id="event-1", camera="front_door", start_time=999.0, has_snapshot=True
        )

        with patch(
            "myVision.util.file.get_event_snapshot_path",
            return_value=(snapshot_path, True),
        ):
            image = sources.add_event_snapshot_image(
                self.dataset.dataset_id,
                event=event,
                max_bytes=MAX_FILE_BYTES,
                quota_bytes=QUOTA_BYTES,
            )

        self.assertEqual(image.source.type, SOURCE_EVENT_SNAPSHOT)
        self.assertEqual(image.source.camera, "front_door")
        self.assertEqual(image.source.event_id, "event-1")
        self.assertEqual(image.source.timestamp, 999.0)

        with open(snapshot_path, "rb") as handle:
            self.assertEqual(handle.read(), payload)

    def test_missing_event_snapshot_creates_no_entry(self) -> None:
        event = SimpleNamespace(
            id="event-2", camera="front_door", start_time=1.0, has_snapshot=False
        )

        with patch(
            "myVision.util.file.get_event_snapshot_path", return_value=(None, False)
        ):
            with self.assertRaises(DatasetStorageError):
                sources.add_event_snapshot_image(
                    self.dataset.dataset_id,
                    event=event,
                    max_bytes=MAX_FILE_BYTES,
                    quota_bytes=QUOTA_BYTES,
                )

        self.assertEqual(store.load_dataset(self.dataset.dataset_id).images, [])

    def test_upload_records_source(self) -> None:
        image = sources.add_uploaded_image(
            self.dataset.dataset_id,
            filename="frame.png",
            content_type="image/png",
            data=encode_png(),
            max_bytes=MAX_FILE_BYTES,
            quota_bytes=QUOTA_BYTES,
        )

        self.assertEqual(image.source.type, SOURCE_UPLOAD)
        self.assertEqual(image.source.upload_name, "frame.png")

    def test_rejected_upload_type_writes_nothing(self) -> None:
        before = self.files_inside_storage()

        with self.assertRaises(DatasetStorageError) as raised:
            sources.add_uploaded_image(
                self.dataset.dataset_id,
                filename="notes.txt",
                content_type="text/plain",
                data=b"not an image",
                max_bytes=MAX_FILE_BYTES,
                quota_bytes=QUOTA_BYTES,
            )

        self.assertIn("Unsupported image type", str(raised.exception))
        self.assertEqual(self.files_inside_storage(), before)

    def test_rejected_upload_size_writes_nothing(self) -> None:
        before = self.files_inside_storage()

        with self.assertRaises(DatasetStorageError):
            sources.add_uploaded_image(
                self.dataset.dataset_id,
                filename="frame.png",
                content_type="image/png",
                data=encode_png(),
                max_bytes=16,
                quota_bytes=QUOTA_BYTES,
            )

        self.assertEqual(self.files_inside_storage(), before)

    def _dataset_manifest(self) -> str:
        return f"datasets/{self.dataset.dataset_id}/dataset.json"


class TestManualBoxes(AnnotationTestCase):
    def test_creates_box_with_image_size_and_pixels(self) -> None:
        image = self.add_image()

        annotation = store.add_annotation(
            self.dataset.dataset_id,
            image.image_id,
            label_id=self.label.label_id,
            box={"x1": 10, "y1": 12, "x2": 40, "y2": 30},
            max_bytes=MAX_FILE_BYTES,
        )

        stored = store.load_dataset(self.dataset.dataset_id).images[0]

        self.assertEqual(annotation.source, METHOD_MANUAL)
        self.assertEqual(
            (annotation.x1, annotation.y1, annotation.x2, annotation.y2),
            (10.0, 12.0, 40.0, 30.0),
        )
        self.assertEqual((stored.width, stored.height), (64, 48))
        self.assertEqual(len(stored.annotations), 1)

    def test_rejects_box_outside_image(self) -> None:
        image = self.add_image()

        with self.assertRaises(DatasetStorageError) as raised:
            store.add_annotation(
                self.dataset.dataset_id,
                image.image_id,
                label_id=self.label.label_id,
                box={"x1": 10, "y1": 10, "x2": 500, "y2": 30},
                max_bytes=MAX_FILE_BYTES,
            )

        self.assertIn("leaves the image", str(raised.exception))
        self.assertEqual(
            store.load_dataset(self.dataset.dataset_id).images[0].annotations, []
        )

    def test_rejects_zero_area_box(self) -> None:
        image = self.add_image()

        for box in (
            {"x1": 10, "y1": 10, "x2": 10, "y2": 30},
            {"x1": 10, "y1": 10, "x2": 20, "y2": 10},
            {"x1": 20, "y1": 30, "x2": 10, "y2": 10},
        ):
            with self.subTest(box=box):
                with self.assertRaises(DatasetStorageError) as raised:
                    store.add_annotation(
                        self.dataset.dataset_id,
                        image.image_id,
                        label_id=self.label.label_id,
                        box=box,
                        max_bytes=MAX_FILE_BYTES,
                    )

                self.assertIn("zero area", str(raised.exception))

    def test_rejects_missing_label(self) -> None:
        image = self.add_image()

        with self.assertRaises(DatasetStorageError) as raised:
            store.add_annotation(
                self.dataset.dataset_id,
                image.image_id,
                label_id="",
                box={"x1": 1, "y1": 1, "x2": 5, "y2": 5},
                max_bytes=MAX_FILE_BYTES,
            )

        self.assertIn("label is required", str(raised.exception))

    def test_rejects_non_numeric_coordinate(self) -> None:
        image = self.add_image()

        with self.assertRaises(DatasetStorageError):
            store.add_annotation(
                self.dataset.dataset_id,
                image.image_id,
                label_id=self.label.label_id,
                box={"x1": "left", "y1": 1, "x2": 5, "y2": 5},
                max_bytes=MAX_FILE_BYTES,
            )

    def test_adjust_and_delete_keep_other_annotations(self) -> None:
        image = self.add_image()
        first = store.add_annotation(
            self.dataset.dataset_id,
            image.image_id,
            label_id=self.label.label_id,
            box={"x1": 1, "y1": 1, "x2": 10, "y2": 10},
            max_bytes=MAX_FILE_BYTES,
        )
        second = store.add_annotation(
            self.dataset.dataset_id,
            image.image_id,
            label_id=self.label.label_id,
            box={"x1": 20, "y1": 20, "x2": 30, "y2": 30},
            max_bytes=MAX_FILE_BYTES,
        )

        store.update_annotation(
            self.dataset.dataset_id,
            image.image_id,
            first.annotation_id,
            box={"x1": 2, "y1": 2, "x2": 12, "y2": 12},
            max_bytes=MAX_FILE_BYTES,
        )
        updated = store.load_dataset(self.dataset.dataset_id).images[0].annotations
        by_id = {annotation.annotation_id: annotation for annotation in updated}

        self.assertEqual(
            (by_id[first.annotation_id].x1, by_id[first.annotation_id].x2),
            (2.0, 12.0),
        )
        self.assertEqual(
            (by_id[second.annotation_id].x1, by_id[second.annotation_id].y2),
            (20.0, 30.0),
        )

        store.delete_annotation(
            self.dataset.dataset_id,
            image.image_id,
            first.annotation_id,
            max_bytes=MAX_FILE_BYTES,
        )
        remaining = store.load_dataset(self.dataset.dataset_id).images[0].annotations

        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0].annotation_id, second.annotation_id)


class TestDetectionCandidates(AnnotationTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.model = ModelConfig(width=8, height=6, labelmap_path=LABELMAP_PATH)
        self.image = self.add_image()
        # A frame at the model input size uses a single detection tile, which
        # keeps the candidate mapping of these tests deterministic.
        self.decoded = decode(encode_png(width=8, height=6))

    def _detections(self, *rows: list[float]) -> np.ndarray:
        output = np.zeros(OUTPUT_SHAPE, dtype=np.float32)

        for index, row in enumerate(rows):
            output[index] = row

        return output

    def _factory(self, result: object):
        return lambda topic: FakeSubscriber(topic, result)

    def _queue(self, detections=None, error=None) -> FakeDetectionQueue:
        return FakeDetectionQueue(self.model, detections, error)

    def test_candidates_are_returned_unconfirmed_and_not_written(self) -> None:
        queue = self._queue(self._detections([0, 0.9, 0.1, 0.2, 0.5, 0.6]))

        result = candidates.generate_detection_candidates(
            self.decoded,
            detection_queue=queue,
            model_config=self.model,
            labels=("person",),
            timeout=1.0,
            subscriber_factory=self._factory(True),
        )

        self.assertEqual(result.status, candidates.STATUS_OK)
        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(result.candidates[0].label, "person")
        self.assertAlmostEqual(result.candidates[0].confidence, 0.9, places=5)
        self.assertFalse(result.candidates[0].confirmed)
        self.assertEqual(result.candidates[0].source, METHOD_AUTO_DETECT)
        self.assertEqual(
            store.load_dataset(self.dataset.dataset_id).images[0].annotations, []
        )

    def test_confirmed_candidate_records_source_and_correction(self) -> None:
        queue = self._queue(self._detections([0, 0.9, 0.1, 0.2, 0.5, 0.6]))
        result = candidates.generate_detection_candidates(
            self.decoded,
            detection_queue=queue,
            model_config=self.model,
            labels=("person",),
            timeout=1.0,
            subscriber_factory=self._factory(True),
        )
        candidate = result.candidates[0]

        annotation = store.add_annotation(
            self.dataset.dataset_id,
            self.image.image_id,
            label_id=self.label.label_id,
            box={
                "x1": candidate.box[0],
                "y1": candidate.box[1],
                "x2": candidate.box[2],
                "y2": candidate.box[3],
            },
            source=METHOD_AUTO_DETECT,
            corrected=True,
            max_bytes=MAX_FILE_BYTES,
        )

        stored = store.load_dataset(self.dataset.dataset_id).images[0]

        self.assertEqual(annotation.source, METHOD_AUTO_DETECT)
        self.assertTrue(annotation.corrected)
        self.assertEqual(stored.annotation_method, METHOD_AUTO_DETECT)

    def test_discarded_candidate_writes_nothing(self) -> None:
        queue = self._queue(self._detections([0, 0.9, 0.1, 0.2, 0.5, 0.6]))
        result = candidates.generate_detection_candidates(
            self.decoded,
            detection_queue=queue,
            model_config=self.model,
            labels=("person",),
            timeout=1.0,
            subscriber_factory=self._factory(True),
        )

        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(
            store.load_dataset(self.dataset.dataset_id).images[0].annotations, []
        )

    def test_nothing_detected_is_not_a_failure(self) -> None:
        queue = self._queue(self._detections())

        result = candidates.generate_detection_candidates(
            self.decoded,
            detection_queue=queue,
            model_config=self.model,
            labels=("person",),
            timeout=1.0,
            subscriber_factory=self._factory(True),
        )

        self.assertEqual(result.status, candidates.STATUS_OK)
        self.assertEqual(result.candidates, ())

    def test_missing_detection_queue_is_unavailable(self) -> None:
        result = candidates.generate_detection_candidates(
            self.decoded,
            detection_queue=None,
            model_config=self.model,
            labels=("person",),
            timeout=1.0,
        )

        self.assertEqual(result.status, candidates.STATUS_UNAVAILABLE)
        self.assertFalse(result.ok)
        self.assertIsNotNone(result.message)

    def test_detection_failure_is_reported_as_failure(self) -> None:
        queue = self._queue(error=RuntimeError("detector down"))

        result = candidates.generate_detection_candidates(
            self.decoded,
            detection_queue=queue,
            model_config=self.model,
            labels=("person",),
            timeout=1.0,
            subscriber_factory=self._factory(True),
        )

        self.assertEqual(result.status, candidates.STATUS_FAILED)
        self.assertEqual(result.candidates, ())

    def test_detection_timeout_is_reported_as_timeout(self) -> None:
        queue = self._queue(self._detections([0, 0.9, 0.1, 0.2, 0.5, 0.6]))

        result = candidates.generate_detection_candidates(
            self.decoded,
            detection_queue=queue,
            model_config=self.model,
            labels=("person",),
            timeout=0.01,
            subscriber_factory=self._factory(False),
        )

        self.assertEqual(result.status, candidates.STATUS_TIMEOUT)
        self.assertEqual(result.candidates, ())

    def test_subscriber_error_is_reported_as_failure(self) -> None:
        queue = self._queue(self._detections([0, 0.9, 0.1, 0.2, 0.5, 0.6]))

        result = candidates.generate_detection_candidates(
            self.decoded,
            detection_queue=queue,
            model_config=self.model,
            labels=("person",),
            timeout=1.0,
            subscriber_factory=self._factory(RuntimeError("subscriber failed")),
        )

        self.assertEqual(result.status, candidates.STATUS_FAILED)

    def test_manual_boxes_still_work_when_detection_is_unavailable(self) -> None:
        result = candidates.generate_detection_candidates(
            self.decoded,
            detection_queue=None,
            model_config=self.model,
            timeout=1.0,
        )

        self.assertFalse(result.ok)

        annotation = store.add_annotation(
            self.dataset.dataset_id,
            self.image.image_id,
            label_id=self.label.label_id,
            box={"x1": 1, "y1": 1, "x2": 10, "y2": 10},
            max_bytes=MAX_FILE_BYTES,
        )

        self.assertEqual(annotation.source, METHOD_MANUAL)


class TestSegmentationCandidates(AnnotationTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.image = self.add_image()
        self.decoded = decode(encode_png())

    def test_point_prompts_return_unconfirmed_candidates(self) -> None:
        segmenter = StubSegmenter([(4.0, 6.0, 20.0, 22.0)])
        prompts = candidates.PromptSet(
            positive_points=((10.0, 10.0),), negative_points=((30.0, 30.0),)
        )

        result = candidates.generate_segmentation_candidates(
            self.decoded, prompts, segmenter=segmenter
        )

        self.assertEqual(result.status, candidates.STATUS_OK)
        self.assertEqual(len(result.candidates), 1)
        self.assertFalse(result.candidates[0].confirmed)
        self.assertEqual(result.candidates[0].source, METHOD_SEGMENTATION)
        self.assertEqual(
            store.load_dataset(self.dataset.dataset_id).images[0].annotations, []
        )

    def test_box_prompt_returns_candidates(self) -> None:
        segmenter = StubSegmenter([(4.0, 6.0, 20.0, 22.0)])
        prompts = candidates.PromptSet(box=(4.0, 6.0, 20.0, 22.0))

        result = candidates.generate_segmentation_candidates(
            self.decoded, prompts, segmenter=segmenter
        )

        self.assertEqual(result.status, candidates.STATUS_OK)
        self.assertEqual(result.candidates[0].box, (4.0, 6.0, 20.0, 22.0))

    def test_empty_prompt_is_rejected(self) -> None:
        result = candidates.generate_segmentation_candidates(
            self.decoded,
            candidates.PromptSet(),
            segmenter=StubSegmenter([(1, 1, 2, 2)]),
        )

        self.assertEqual(result.status, candidates.STATUS_FAILED)

    def test_missing_model_falls_back_to_manual(self) -> None:
        prompts = candidates.PromptSet(positive_points=((10.0, 10.0),))

        result = candidates.generate_segmentation_candidates(self.decoded, prompts)

        self.assertEqual(result.status, candidates.STATUS_UNAVAILABLE)
        self.assertEqual(result.candidates, ())

        annotation = store.add_annotation(
            self.dataset.dataset_id,
            self.image.image_id,
            label_id=self.label.label_id,
            box={"x1": 1, "y1": 1, "x2": 10, "y2": 10},
            max_bytes=MAX_FILE_BYTES,
        )

        self.assertEqual(annotation.source, METHOD_MANUAL)

    def test_timeout_falls_back_to_manual(self) -> None:
        segmenter = StubSegmenter([(1.0, 1.0, 2.0, 2.0)], delay=0.5)
        prompts = candidates.PromptSet(positive_points=((10.0, 10.0),))

        result = candidates.generate_segmentation_candidates(
            self.decoded, prompts, segmenter=segmenter, timeout=0.01
        )

        self.assertEqual(result.status, candidates.STATUS_TIMEOUT)
        self.assertEqual(result.candidates, ())

    def test_segmentation_failure_falls_back_to_manual(self) -> None:
        segmenter = StubSegmenter(error=RuntimeError("model failed"))
        prompts = candidates.PromptSet(positive_points=((10.0, 10.0),))

        result = candidates.generate_segmentation_candidates(
            self.decoded, prompts, segmenter=segmenter
        )

        self.assertEqual(result.status, candidates.STATUS_FAILED)

    def test_prompt_tensor_contract(self) -> None:
        prompts = candidates.PromptSet(
            positive_points=((10.0, 10.0),),
            negative_points=((20.0, 20.0),),
            box=(4.0, 6.0, 20.0, 22.0),
        )

        tensor = candidates.encode_prompt_tensor(self.decoded, prompts)

        self.assertEqual(
            tensor.shape,
            (
                1,
                3 + candidates.SEGMENTATION_PROMPT_CHANNELS,
                candidates.SEGMENTATION_INPUT_SIZE,
                candidates.SEGMENTATION_INPUT_SIZE,
            ),
        )
        self.assertEqual(tensor.dtype, np.float32)

    def test_mask_is_converted_to_regions(self) -> None:
        mask = np.zeros((1, 1, 24, 32), dtype=np.float32)
        mask[0, 0, 4:10, 8:20] = 1.0

        regions = candidates.mask_to_regions(mask, 64, 48)

        self.assertEqual(len(regions), 1)
        x1, y1, x2, y2 = regions[0]
        self.assertAlmostEqual(x1, 16.0, places=5)
        self.assertAlmostEqual(y1, 8.0, places=5)
        self.assertAlmostEqual(x2, 40.0, places=5)
        self.assertAlmostEqual(y2, 20.0, places=5)

    def test_installed_model_is_read_from_controlled_directory(self) -> None:
        self.assertIsNone(candidates.installed_segmentation_model())

        os.makedirs(candidates.segmentation_root(), exist_ok=True)
        model_path = os.path.join(candidates.segmentation_root(), "model.onnx")
        with open(model_path, "wb") as handle:
            handle.write(b"stub")

        self.assertEqual(candidates.installed_segmentation_model(), model_path)

    def test_unknown_image_bytes_are_rejected(self) -> None:
        with self.assertRaises(DatasetStorageError):
            candidates.decode_image(b"not an image")


class TestSourceHelpers(AnnotationTestCase):
    def test_read_image_size_returns_pixels(self) -> None:
        self.assertEqual(sources.read_image_size(encode_jpeg(20, 10)), (20, 10))

    def test_read_image_size_rejects_empty_and_invalid(self) -> None:
        with self.assertRaises(DatasetStorageError):
            sources.read_image_size(b"")

        with self.assertRaises(DatasetStorageError):
            sources.read_image_size(b"not an image")


if __name__ == "__main__":
    unittest.main()
