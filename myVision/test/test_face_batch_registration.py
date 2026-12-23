"""Tests for validating and writing batch face registrations."""

import base64
import os
import shutil
import tempfile
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from myVision.data_processing.common.face.detector import DetectionResult
from myVision.data_processing.real_time.face import FaceRealTimeProcessor
from myVision.models import Event, TrackedTarget
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


def _encode(image: np.ndarray) -> str:
    ok, buffer = cv2.imencode(".jpg", image)
    assert ok
    return base64.b64encode(buffer.tobytes()).decode("ascii")


def _face_row(box=(10, 10, 110, 130)) -> DetectionResult:
    x1, y1, x2, y2 = box
    return DetectionResult(
        face=box,
        landmarks=(
            (x1 + 10.0, y1 + 10.0),
            (x2 - 10.0, y1 + 10.0),
            ((x1 + x2) / 2, (y1 + y2) / 2),
            (x1 + 10.0, y2 - 10.0),
            (x2 - 10.0, y2 - 10.0),
        ),
        confidence=0.9,
    )


class TestBatchFaceRegistration(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.face_dir = os.path.join(self.root, "faces")
        self.face_patch = patch(
            "myVision.data_processing.real_time.face.FACE_DIR", self.face_dir
        )
        self.face_patch.start()
        self.addCleanup(self.face_patch.stop)

        self.processor = FaceRealTimeProcessor.__new__(FaceRealTimeProcessor)
        self.processor.face_detector = Mock()
        self.processor.face_detector.detect.return_value = _face_row()
        self.processor.recognizer = Mock()

        self.image = np.full((200, 200, 3), 127, np.uint8)
        self.images = [_encode(self.image) for _ in range(3)]

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_registers_every_valid_sample(self):
        result = self.processor.handle_request(
            "register_face_batch",
            {"face_name": "Alice", "images": self.images},
        )

        self.assertTrue(result["success"])
        self.assertEqual(result["registered"], 3)
        folder = os.path.join(self.face_dir, "Alice")
        self.assertEqual(len(os.listdir(folder)), 3)
        self.assertTrue(all(name.endswith(".webp") for name in os.listdir(folder)))
        self.processor.recognizer.clear.assert_called_once_with()

    def test_rejects_the_batch_without_writing_when_a_sample_fails(self):
        self.processor.face_detector.detect.side_effect = [
            _face_row(),
            None,
            _face_row(),
        ]

        result = self.processor.handle_request(
            "register_face_batch",
            {"face_name": "Alice", "images": self.images},
        )

        self.assertFalse(result["success"])
        self.assertEqual(result["failed_index"], 1)
        self.assertIn("Sample 2", result["message"])
        self.assertFalse(os.path.exists(os.path.join(self.face_dir, "Alice")))
        self.processor.recognizer.clear.assert_not_called()

    def test_rolls_back_written_samples_when_a_write_fails(self):
        real_open = open
        calls = {"count": 0}

        def failing_open(path, mode="r", *args, **kwargs):
            if mode == "wb":
                calls["count"] += 1

                if calls["count"] == 2:
                    raise OSError("disk full")

            return real_open(path, mode, *args, **kwargs)

        with patch(
            "myVision.data_processing.real_time.face.open",
            side_effect=failing_open,
            create=True,
        ):
            result = self.processor.handle_request(
                "register_face_batch",
                {"face_name": "Alice", "images": self.images},
            )

        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "io_error")
        self.assertEqual(result["failed_index"], 1)
        self.assertFalse(os.path.exists(os.path.join(self.face_dir, "Alice")))
        self.processor.recognizer.clear.assert_not_called()

    def test_rejects_unknown_as_a_face_name(self):
        result = self.processor.handle_request(
            "register_face_batch",
            {"face_name": "unknown", "images": self.images},
        )

        self.assertFalse(result["success"])
        self.assertIn("Invalid face name", result["message"])
        self.assertFalse(os.path.exists(os.path.join(self.face_dir, "unknown")))
        self.processor.face_detector.detect.assert_not_called()

    def test_requires_between_three_and_five_samples(self):
        result = self.processor.handle_request(
            "register_face_batch",
            {"face_name": "Alice", "images": self.images[:2]},
        )

        self.assertFalse(result["success"])
        self.assertIn("between 3 and 5", result["message"])
        self.processor.face_detector.detect.assert_not_called()


class TestHttpFaceBatchRegistration(BaseTestHttp):
    def setUp(self):
        super().setUp([Event, TrackedTarget])
        self.db.create_tables([TrackedTarget], safe=True)
        self.app = super().create_app()
        self.app.frigate_config.face_recognition.enabled = True

        self.root = tempfile.mkdtemp()
        self.face_dir = os.path.join(self.root, "faces")
        os.makedirs(self.face_dir)
        face_patch = patch("myVision.api.classification.FACE_DIR", self.face_dir)
        face_patch.start()
        self.addCleanup(face_patch.stop)

        self.embeddings = Mock()
        self.app.embeddings = self.embeddings

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        self.app.dependency_overrides.clear()
        super().tearDown()

    def _files(self):
        return [
            ("files", (f"{index}.jpg", f"image-{index}".encode(), "image/jpeg"))
            for index in range(3)
        ]

    def test_registers_a_valid_batch(self):
        self.embeddings.register_face_batch.return_value = {
            "success": True,
            "registered": 3,
            "message": "Successfully registered face samples.",
        }

        with AuthTestClient(self.app) as client:
            response = client.post(
                "/faces/Alice/register_batch",
                files=self._files(),
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"])
        self.assertEqual(response.json()["registered"], 3)
        self.embeddings.register_face_batch.assert_called_once_with(
            "Alice", [b"image-0", b"image-1", b"image-2"]
        )

    def test_rejects_unknown_as_a_face_name(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/faces/unknown/register_batch",
                files=self._files(),
            )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["success"])
        self.embeddings.register_face_batch.assert_not_called()

    def test_rejects_a_batch_outside_the_sample_limit(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/faces/Alice/register_batch",
                files=[
                    ("files", ("1.jpg", b"one", "image/jpeg")),
                    ("files", ("2.jpg", b"two", "image/jpeg")),
                ],
            )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["success"])
        self.embeddings.register_face_batch.assert_not_called()

    def test_reports_the_failing_sample_and_creates_no_target(self):
        self.embeddings.register_face_batch.return_value = {
            "success": False,
            "failed_index": 1,
            "message": "Sample 2: No face was detected.",
        }

        with AuthTestClient(self.app) as client:
            response = client.post(
                "/faces/Alice/register_batch",
                files=self._files(),
            )

            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["failed_index"], 1)
            self.assertEqual(TrackedTarget.select().count(), 0)
            self.assertFalse(os.path.exists(os.path.join(self.face_dir, "Alice")))

    def test_maps_write_failures_to_server_errors(self):
        self.embeddings.register_face_batch.return_value = {
            "success": False,
            "failed_index": 1,
            "error": "io_error",
            "message": "Could not save the face samples.",
        }

        with AuthTestClient(self.app) as client:
            response = client.post(
                "/faces/Alice/register_batch",
                files=self._files(),
            )

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["error"], "io_error")


if __name__ == "__main__":
    unittest.main()
