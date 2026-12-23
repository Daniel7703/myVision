"""Tests for the offline detection evaluation API endpoint."""

from __future__ import annotations

import io
import json
import unittest
import zipfile
from unittest.mock import patch

import cv2
import numpy as np

from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from myVision.util.builtin import load_labels


def _jpeg_bytes() -> bytes:
    image = np.zeros((100, 100, 3), dtype=np.uint8)
    success, encoded = cv2.imencode(".jpg", image)
    assert success
    return encoded.tobytes()


def _zip_bytes(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


class TestHttpDetectionEvaluation(BaseTestHttp):
    def setUp(self):
        super().setUp([])
        with patch(
            "myVision.detectors.detector_config.load_labels",
            return_value=load_labels("labelmap.txt"),
        ):
            self.app = super().create_app()

    def _post(
        self,
        *,
        data: dict[str, str],
        files: dict[str, tuple[str, bytes, str]],
        client: AuthTestClient,
    ):
        return client.post("/detection-evaluation/run", data=data, files=files)

    def test_yolo_evaluation_returns_report_and_markdown(self):
        images = _zip_bytes({"images/frame.jpg": _jpeg_bytes()})
        labels = _zip_bytes({"labels/frame.txt": b"0 0.25 0.25 0.4 0.4\n"})
        predictions = json.dumps(
            [
                {
                    "image": "frame.jpg",
                    "predictions": [
                        {
                            "label": "person",
                            "score": 0.9,
                            "box": [5, 5, 45, 45],
                        }
                    ],
                }
            ]
        ).encode()
        with AuthTestClient(self.app) as client:
            response = self._post(
                data={
                    "format": "yolo",
                    "confidence_threshold": "0.5",
                    "iou_threshold": "0.5",
                    "generate_overlays": "false",
                },
                files={
                    "images_zip": ("images.zip", images, "application/zip"),
                    "labels_zip": ("labels.zip", labels, "application/zip"),
                    "classes_file": ("classes.txt", b"person\ncar\n", "text/plain"),
                    "predictions": (
                        "predictions.json",
                        predictions,
                        "application/json",
                    ),
                },
                client=client,
            )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["report"]["counts"]["true_positives"], 1)
        self.assertEqual(body["report"]["map"]["map_50"], 1.0)
        self.assertIn("person", body["markdown"])
        self.assertEqual(body["overlays"], [])

    def test_coco_evaluation_with_overlays(self):
        images = _zip_bytes({"frame.jpg": _jpeg_bytes()})
        annotations = json.dumps(
            {
                "categories": [{"id": 1, "name": "person"}],
                "images": [
                    {
                        "id": 1,
                        "file_name": "frame.jpg",
                        "width": 100,
                        "height": 100,
                    }
                ],
                "annotations": [
                    {
                        "id": 1,
                        "image_id": 1,
                        "category_id": 1,
                        "bbox": [5, 5, 40, 40],
                    }
                ],
            }
        ).encode()
        predictions = json.dumps(
            [
                {
                    "image": "frame.jpg",
                    "predictions": [
                        {
                            "label": "person",
                            "score": 0.9,
                            "box": [5, 5, 45, 45],
                        }
                    ],
                }
            ]
        ).encode()
        with AuthTestClient(self.app) as client:
            response = self._post(
                data={
                    "format": "coco",
                    "confidence_threshold": "0.5",
                    "iou_threshold": "0.5",
                    "generate_overlays": "true",
                },
                files={
                    "images_zip": ("images.zip", images, "application/zip"),
                    "annotations_file": (
                        "annotations.json",
                        annotations,
                        "application/json",
                    ),
                    "predictions": (
                        "predictions.json",
                        predictions,
                        "application/json",
                    ),
                },
                client=client,
            )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertEqual(len(body["overlays"]), 1)
        self.assertEqual(body["overlays"][0]["path"], "overlays/frame.jpg")
        self.assertEqual(body["overlays"][0]["content_type"], "image/jpeg")
        self.assertTrue(body["overlays"][0]["data_base64"])

    def test_invalid_predictions_return_validation_issues(self):
        images = _zip_bytes({"frame.jpg": _jpeg_bytes()})
        labels = _zip_bytes({"frame.txt": b"0 0.25 0.25 0.4 0.4\n"})
        predictions = json.dumps(
            [
                {
                    "image": "frame.jpg",
                    "predictions": [
                        {
                            "label": "unknown",
                            "score": 0.9,
                            "box": [5, 5, 45, 45],
                        }
                    ],
                }
            ]
        ).encode()
        with AuthTestClient(self.app) as client:
            response = self._post(
                data={"format": "yolo", "generate_overlays": "false"},
                files={
                    "images_zip": ("images.zip", images, "application/zip"),
                    "labels_zip": ("labels.zip", labels, "application/zip"),
                    "classes_file": ("classes.txt", b"person\n", "text/plain"),
                    "predictions": (
                        "predictions.json",
                        predictions,
                        "application/json",
                    ),
                },
                client=client,
            )

        self.assertEqual(response.status_code, 400)
        body = response.json()
        self.assertFalse(body["success"])
        self.assertTrue(body["issues"])

    def test_rejects_path_traversal_archive(self):
        images = _zip_bytes({"../evil.txt": b"nope"})
        predictions = b"[]"
        with AuthTestClient(self.app) as client:
            response = self._post(
                data={"format": "yolo"},
                files={
                    "images_zip": ("images.zip", images, "application/zip"),
                    "predictions": (
                        "predictions.json",
                        predictions,
                        "application/json",
                    ),
                },
                client=client,
            )

        self.assertEqual(response.status_code, 400)
        body = response.json()
        self.assertFalse(body["success"])
        self.assertTrue(body["issues"])

    def test_requires_yolo_labels_and_classes(self):
        images = _zip_bytes({"frame.jpg": _jpeg_bytes()})
        with AuthTestClient(self.app) as client:
            response = self._post(
                data={"format": "yolo"},
                files={
                    "images_zip": ("images.zip", images, "application/zip"),
                    "predictions": ("predictions.json", b"[]", "application/json"),
                },
                client=client,
            )

        self.assertEqual(response.status_code, 400)
        body = response.json()
        self.assertFalse(body["success"])
        self.assertTrue(body["issues"])


if __name__ == "__main__":
    unittest.main()
