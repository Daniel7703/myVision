"""Tests for the detection dataset and annotation API endpoints."""

from __future__ import annotations

import os
import tempfile
import unittest
import zipfile
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient

from myVision.config.detection_finetune import (
    DEFAULT_ARTIFACT_MAX_BYTES,
    DEFAULT_DATASET_MAX_BYTES,
    DEFAULT_DATASET_MAX_FILE_BYTES,
    DEFAULT_EXPORT_MAX_BYTES,
    DEFAULT_MAX_CONCURRENT_JOBS,
    DEFAULT_MAX_WALL_CLOCK_SECONDS,
    DEFAULT_MIN_FREE_DEVICE_MEMORY_BYTES,
    DEFAULT_MIN_FREE_MEMORY_BYTES,
    DEFAULT_WORKSPACE_MAX_BYTES,
)
from myVision.detection_dataset import storage, store
from myVision.models import Event
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from myVision.util.builtin import load_labels

VIEWER_HEADERS = {"remote-user": "viewer", "remote-role": "viewer"}


def _png_bytes(width: int = 64, height: int = 48, value: int = 40) -> bytes:
    image = np.full((height, width, 3), value, dtype=np.uint8)
    success, encoded = cv2.imencode(".png", image)
    assert success
    return encoded.tobytes()


def _noise_png_bytes(width: int = 512, height: int = 512) -> bytes:
    generator = np.random.default_rng(seed=7)
    image = generator.integers(0, 255, (height, width, 3), dtype=np.uint8)
    success, encoded = cv2.imencode(".png", image)
    assert success
    return encoded.tobytes()


class TestHttpDetectionDatasets(BaseTestHttp):
    def setUp(self):
        super().setUp([Event])
        self._temp_dir = tempfile.TemporaryDirectory(prefix="frigate-dataset-http-")
        self.addCleanup(self._temp_dir.cleanup)
        self.temp_root = os.path.realpath(self._temp_dir.name)
        self.storage_root = os.path.join(self.temp_root, "storage")
        previous = os.environ.get(storage.DATASET_DIR_ENV_VAR)
        os.environ[storage.DATASET_DIR_ENV_VAR] = self.storage_root
        self.addCleanup(self._restore_env, previous)
        storage.ensure_layout()
        self.app = self._create_app()

    @staticmethod
    def _restore_env(previous: str | None) -> None:
        if previous is None:
            os.environ.pop(storage.DATASET_DIR_ENV_VAR, None)
        else:
            os.environ[storage.DATASET_DIR_ENV_VAR] = previous

    def _create_app(self, finetune: dict | None = None):
        if finetune is not None:
            self.minimal_config["detection_finetune"] = finetune

        with patch(
            "myVision.detectors.detector_config.load_labels",
            return_value=load_labels("labelmap.txt"),
        ):
            return super().create_app()

    def _create_dataset(self, client, name: str = "D1") -> str:
        response = client.post("/detection-datasets", json={"name": name})
        self.assertEqual(response.status_code, 201)
        return response.json()["dataset"]["dataset_id"]

    def _create_label(self, client, dataset_id: str, name: str = "cat") -> str:
        response = client.post(
            f"/detection-datasets/{dataset_id}/labels", json={"name": name}
        )
        self.assertEqual(response.status_code, 201)
        return response.json()["label"]["label_id"]

    def _upload_image(self, client, dataset_id: str, value: int = 40) -> dict:
        response = client.post(
            f"/detection-datasets/{dataset_id}/images/upload",
            files={"file": ("frame.png", _png_bytes(value=value), "image/png")},
        )
        self.assertEqual(response.status_code, 201)
        return response.json()["image"]

    def _annotate(self, client, dataset_id: str, image_id: str, label_id: str) -> dict:
        response = client.post(
            f"/detection-datasets/{dataset_id}/images/{image_id}/annotations",
            json={
                "label_id": label_id,
                "x1": 10,
                "y1": 12,
                "x2": 40,
                "y2": 30,
            },
        )
        self.assertEqual(response.status_code, 201)
        return response.json()["annotation"]

    # ---- runtime configuration ------------------------------------------

    def test_config_endpoint_returns_effective_defaults(self):
        with AuthTestClient(self.app) as client:
            response = client.get("/detection-datasets/config")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertEqual(
            body["config"],
            {
                "dataset_max_bytes": DEFAULT_DATASET_MAX_BYTES,
                "dataset_max_file_bytes": DEFAULT_DATASET_MAX_FILE_BYTES,
                "export_max_bytes": DEFAULT_EXPORT_MAX_BYTES,
                "max_concurrent_jobs": DEFAULT_MAX_CONCURRENT_JOBS,
                "max_wall_clock_seconds": DEFAULT_MAX_WALL_CLOCK_SECONDS,
                "workspace_max_bytes": DEFAULT_WORKSPACE_MAX_BYTES,
                "artifact_max_bytes": DEFAULT_ARTIFACT_MAX_BYTES,
                "min_free_memory_bytes": DEFAULT_MIN_FREE_MEMORY_BYTES,
                "min_free_device_memory_bytes": DEFAULT_MIN_FREE_DEVICE_MEMORY_BYTES,
                "devices": [],
            },
        )

    def test_config_endpoint_returns_configured_overrides(self):
        app = self._create_app(
            {
                "dataset_max_bytes": 4096,
                "dataset_max_file_bytes": 512,
                "export_max_bytes": 2048,
                "max_concurrent_jobs": 2,
                "devices": ["cuda:0"],
            }
        )

        with AuthTestClient(app) as client:
            response = client.get("/detection-datasets/config")

        self.assertEqual(response.status_code, 200)
        config = response.json()["config"]
        self.assertEqual(config["dataset_max_bytes"], 4096)
        self.assertEqual(config["dataset_max_file_bytes"], 512)
        self.assertEqual(config["export_max_bytes"], 2048)
        self.assertEqual(config["max_concurrent_jobs"], 2)
        self.assertEqual(config["devices"], ["cuda:0"])
        self.assertEqual(
            config["max_wall_clock_seconds"], DEFAULT_MAX_WALL_CLOCK_SECONDS
        )

    # ---- authorization ---------------------------------------------------

    def test_unauthenticated_requests_are_rejected_and_nothing_is_written(self):
        with TestClient(self.app) as client:
            self.assertEqual(client.get("/detection-datasets").status_code, 403)
            self.assertEqual(client.get("/detection-datasets/config").status_code, 403)
            self.assertEqual(
                client.post("/detection-datasets", json={"name": "D1"}).status_code, 403
            )

        self.assertEqual(store.list_datasets(), [])

    def test_viewer_requests_are_rejected_and_dataset_is_unchanged(self):
        with AuthTestClient(self.app) as client:
            dataset_id = self._create_dataset(client)
            label_id = self._create_label(client, dataset_id)
            image = self._upload_image(client, dataset_id)
            self._annotate(client, dataset_id, image["image_id"], label_id)
            before = client.get(f"/detection-datasets/{dataset_id}").json()

            attempts = [
                ("GET", "/detection-datasets", {}),
                ("POST", "/detection-datasets", {"json": {"name": "D2"}}),
                ("GET", "/detection-datasets/config", {}),
                ("GET", f"/detection-datasets/{dataset_id}/stats", {}),
                ("PATCH", f"/detection-datasets/{dataset_id}", {"json": {"name": "X"}}),
                ("DELETE", f"/detection-datasets/{dataset_id}", {}),
                (
                    "POST",
                    f"/detection-datasets/{dataset_id}/labels",
                    {"json": {"name": "dog"}},
                ),
                (
                    "POST",
                    f"/detection-datasets/{dataset_id}/images/upload",
                    {"files": {"file": ("f.png", _png_bytes(), "image/png")}},
                ),
                (
                    "POST",
                    f"/detection-datasets/{dataset_id}/images/{image['image_id']}/annotations",
                    {
                        "json": {
                            "label_id": label_id,
                            "x1": 1,
                            "y1": 1,
                            "x2": 5,
                            "y2": 5,
                        }
                    },
                ),
                (
                    "POST",
                    f"/detection-datasets/{dataset_id}/images/{image['image_id']}/candidates/detect",
                    {"json": {}},
                ),
                (
                    "POST",
                    f"/detection-datasets/{dataset_id}/images/{image['image_id']}/candidates/segment",
                    {"json": {"positive_points": [{"x": 10, "y": 10}]}},
                ),
                (
                    "POST",
                    f"/detection-datasets/{dataset_id}/versions",
                    {"json": {"name": "v1"}},
                ),
                ("GET", "/detection-datasets/exports", {}),
            ]

            for method, url, kwargs in attempts:
                with self.subTest(method=method, url=url):
                    response = client.request(
                        method, url, headers=VIEWER_HEADERS, **kwargs
                    )
                    self.assertEqual(response.status_code, 403)

            after = client.get(f"/detection-datasets/{dataset_id}").json()

        self.assertEqual(before, after)
        self.assertEqual(len(store.list_datasets()), 1)

    # ---- datasets, labels and annotations --------------------------------

    def test_dataset_lifecycle_endpoints(self):
        with AuthTestClient(self.app) as client:
            dataset_id = self._create_dataset(client)

            listed = client.get("/detection-datasets")
            self.assertEqual(listed.status_code, 200)
            self.assertEqual(
                [entry["dataset_id"] for entry in listed.json()["datasets"]],
                [dataset_id],
            )

            patched = client.patch(
                f"/detection-datasets/{dataset_id}",
                json={"name": "Renamed", "description": "notes"},
            )
            self.assertEqual(patched.status_code, 200)
            self.assertEqual(patched.json()["dataset"]["name"], "Renamed")

            stats = client.get(f"/detection-datasets/{dataset_id}/stats")
            self.assertEqual(stats.status_code, 200)
            self.assertEqual(stats.json()["stats"]["image_count"], 0)

            split = client.get(f"/detection-datasets/{dataset_id}/split?ratio=0.8")
            self.assertEqual(split.status_code, 200)
            self.assertEqual(split.json()["split"]["ratio"], 0.8)

            invalid_split = client.get(
                f"/detection-datasets/{dataset_id}/split?ratio=2"
            )
            self.assertEqual(invalid_split.status_code, 400)

            deleted = client.delete(f"/detection-datasets/{dataset_id}")
            self.assertEqual(deleted.status_code, 200)
            self.assertEqual(
                client.get(f"/detection-datasets/{dataset_id}").status_code, 404
            )

    def test_invalid_dataset_id_is_rejected(self):
        with AuthTestClient(self.app) as client:
            response = client.get("/detection-datasets/not-an-id")

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["success"])

    def test_labels_annotations_and_image_content(self):
        with AuthTestClient(self.app) as client:
            dataset_id = self._create_dataset(client)
            label_id = self._create_label(client, dataset_id)
            image = self._upload_image(client, dataset_id)
            image_id = image["image_id"]

            self.assertEqual(image["width"], 64)
            self.assertEqual(image["height"], 48)
            self.assertEqual(image["source"]["type"], "upload")

            content = client.get(
                f"/detection-datasets/{dataset_id}/images/{image_id}/content"
            )
            self.assertEqual(content.status_code, 200)
            self.assertEqual(content.headers["content-type"], "image/png")
            self.assertEqual(content.content, _png_bytes())

            annotation = self._annotate(client, dataset_id, image_id, label_id)
            self.assertEqual(annotation["source"], "manual")
            self.assertEqual(
                (
                    annotation["x1"],
                    annotation["y1"],
                    annotation["x2"],
                    annotation["y2"],
                ),
                (10.0, 12.0, 40.0, 30.0),
            )

            partial = client.patch(
                f"/detection-datasets/{dataset_id}/images/{image_id}/annotations/{annotation['annotation_id']}",
                json={"x1": 2},
            )
            self.assertEqual(partial.status_code, 400)

            updated = client.patch(
                f"/detection-datasets/{dataset_id}/images/{image_id}/annotations/{annotation['annotation_id']}",
                json={"x1": 2, "y1": 2, "x2": 12, "y2": 12, "corrected": True},
            )
            self.assertEqual(updated.status_code, 200)
            self.assertTrue(updated.json()["annotation"]["corrected"])

            removed = client.delete(
                f"/detection-datasets/{dataset_id}/images/{image_id}/annotations/{annotation['annotation_id']}"
            )
            self.assertEqual(removed.status_code, 200)
            self.assertEqual(removed.json()["dataset"]["images"][0]["annotations"], [])

    def test_invalid_boxes_are_rejected_with_readable_errors(self):
        with AuthTestClient(self.app) as client:
            dataset_id = self._create_dataset(client)
            label_id = self._create_label(client, dataset_id)
            image_id = self._upload_image(client, dataset_id)["image_id"]
            url = f"/detection-datasets/{dataset_id}/images/{image_id}/annotations"

            outside = client.post(
                url,
                json={"label_id": label_id, "x1": 10, "y1": 10, "x2": 500, "y2": 30},
            )
            self.assertEqual(outside.status_code, 400)
            self.assertIn("leaves the image", outside.json()["message"])

            zero_area = client.post(
                url,
                json={"label_id": label_id, "x1": 10, "y1": 10, "x2": 10, "y2": 30},
            )
            self.assertEqual(zero_area.status_code, 400)
            self.assertIn("zero area", zero_area.json()["message"])

            missing_label = client.post(
                url, json={"label_id": "", "x1": 1, "y1": 1, "x2": 5, "y2": 5}
            )
            self.assertEqual(missing_label.status_code, 400)
            self.assertIn("label is required", missing_label.json()["message"])

            unknown_label = client.post(
                url,
                json={
                    "label_id": "0" * 32,
                    "x1": 1,
                    "y1": 1,
                    "x2": 5,
                    "y2": 5,
                },
            )
            self.assertEqual(unknown_label.status_code, 404)

            unknown_source = client.post(
                url,
                json={
                    "label_id": label_id,
                    "x1": 1,
                    "y1": 1,
                    "x2": 5,
                    "y2": 5,
                    "source": "magic",
                },
            )
            self.assertEqual(unknown_source.status_code, 400)

            dataset = client.get(f"/detection-datasets/{dataset_id}").json()["dataset"]
            self.assertEqual(dataset["images"][0]["annotations"], [])

    def test_upload_limits_are_enforced(self):
        with AuthTestClient(self.app) as client:
            dataset_id = self._create_dataset(client)

            unsupported = client.post(
                f"/detection-datasets/{dataset_id}/images/upload",
                files={"file": ("notes.txt", b"not an image", "text/plain")},
            )
            self.assertEqual(unsupported.status_code, 400)
            self.assertIn("Unsupported image type", unsupported.json()["message"])

            empty = client.post(
                f"/detection-datasets/{dataset_id}/images/upload",
                files={"file": ("frame.png", b"", "image/png")},
            )
            self.assertEqual(empty.status_code, 400)

        small_app = self._create_app({"dataset_max_file_bytes": 4096})

        with AuthTestClient(small_app) as client:
            dataset_id = self._create_dataset(client)
            oversized = client.post(
                f"/detection-datasets/{dataset_id}/images/upload",
                files={"file": ("frame.png", _noise_png_bytes(), "image/png")},
            )

        self.assertEqual(oversized.status_code, 413)
        self.assertIn("single file limit", oversized.json()["message"])
        self.assertEqual(store.load_dataset(dataset_id).images, [])

    # ---- sources ---------------------------------------------------------

    def test_paused_frame_endpoint_copies_the_main_stream_frame(self):
        frame = SimpleNamespace(
            data=_png_bytes(value=90), stream_type="main", frame_time=1234.5
        )

        with AuthTestClient(self.app) as client:
            dataset_id = self._create_dataset(client)

            unknown_camera = client.post(
                f"/detection-datasets/{dataset_id}/images/paused-frame",
                json={"camera": "back_yard", "frame_time": 1234.5},
            )
            self.assertEqual(unknown_camera.status_code, 404)

            with patch("myVision.api.media.get_recording_frame", return_value=frame):
                response = client.post(
                    f"/detection-datasets/{dataset_id}/images/paused-frame",
                    json={"camera": "front_door", "frame_time": 1234.5},
                )

            self.assertEqual(response.status_code, 201)
            image = response.json()["image"]
            self.assertEqual(image["source"]["type"], "paused_frame")
            self.assertEqual(image["source"]["camera"], "front_door")
            self.assertEqual(image["source"]["timestamp"], 1234.5)

            sub_frame = SimpleNamespace(
                data=_png_bytes(), stream_type="sub", frame_time=10.0
            )

            with patch(
                "myVision.api.media.get_recording_frame", return_value=sub_frame
            ):
                refused = client.post(
                    f"/detection-datasets/{dataset_id}/images/paused-frame",
                    json={"camera": "front_door", "frame_time": 10.0},
                )

            self.assertEqual(refused.status_code, 400)
            self.assertIn("main stream", refused.json()["message"])

    def test_event_snapshot_endpoint_copies_the_snapshot(self):
        snapshot_dir = os.path.join(self.temp_root, "clips")
        os.makedirs(snapshot_dir, exist_ok=True)
        snapshot_path = os.path.join(snapshot_dir, "front_door-event-1-clean.png")
        payload = _png_bytes(value=70)
        with open(snapshot_path, "wb") as handle:
            handle.write(payload)

        self.insert_mock_event("event-1", start_time=999.0)

        with AuthTestClient(self.app) as client:
            dataset_id = self._create_dataset(client)

            missing = client.post(
                f"/detection-datasets/{dataset_id}/images/event",
                json={"event_id": "does-not-exist"},
            )
            self.assertEqual(missing.status_code, 404)

            with patch(
                "myVision.util.file.get_event_snapshot_path",
                return_value=(snapshot_path, True),
            ):
                response = client.post(
                    f"/detection-datasets/{dataset_id}/images/event",
                    json={"event_id": "event-1"},
                )

            self.assertEqual(response.status_code, 201)
            image = response.json()["image"]
            self.assertEqual(image["source"]["type"], "event_snapshot")
            self.assertEqual(image["source"]["event_id"], "event-1")
            self.assertEqual(image["source"]["timestamp"], 999.0)

        with open(snapshot_path, "rb") as handle:
            self.assertEqual(handle.read(), payload)

    # ---- candidates ------------------------------------------------------

    def test_candidates_stay_unconfirmed_and_write_nothing(self):
        with AuthTestClient(self.app) as client:
            dataset_id = self._create_dataset(client)
            label_id = self._create_label(client, dataset_id)
            image_id = self._upload_image(client, dataset_id)["image_id"]

            detected = client.post(
                f"/detection-datasets/{dataset_id}/images/{image_id}/candidates/detect",
                json={"labels": ["person"]},
            )
            self.assertEqual(detected.status_code, 200)
            self.assertEqual(detected.json()["status"], "unavailable")
            self.assertEqual(detected.json()["candidates"], [])

            segmented = client.post(
                f"/detection-datasets/{dataset_id}/images/{image_id}/candidates/segment",
                json={
                    "positive_points": [{"x": 10, "y": 10}],
                    "negative_points": [{"x": 30, "y": 30}],
                    "box": {"x1": 4, "y1": 6, "x2": 20, "y2": 22},
                },
            )
            self.assertEqual(segmented.status_code, 200)
            self.assertEqual(segmented.json()["status"], "unavailable")
            self.assertEqual(segmented.json()["candidates"], [])

            empty_prompt = client.post(
                f"/detection-datasets/{dataset_id}/images/{image_id}/candidates/segment",
                json={},
            )
            self.assertEqual(empty_prompt.status_code, 200)
            self.assertEqual(empty_prompt.json()["status"], "failed")

            dataset = client.get(f"/detection-datasets/{dataset_id}").json()["dataset"]
            self.assertEqual(dataset["images"][0]["annotations"], [])

            # Manual boxes still work while automatic candidates are unavailable.
            manual = self._annotate(client, dataset_id, image_id, label_id)
            self.assertEqual(manual["source"], "manual")

    # ---- sequences, versions and exports ---------------------------------

    def test_sequences_versions_and_exports(self):
        with AuthTestClient(self.app) as client:
            dataset_id = self._create_dataset(client)
            label_id = self._create_label(client, dataset_id)
            first = self._upload_image(client, dataset_id, value=10)
            second = self._upload_image(client, dataset_id, value=20)
            self._annotate(client, dataset_id, first["image_id"], label_id)

            sequence = client.post(
                f"/detection-datasets/{dataset_id}/sequences",
                json={
                    "name": "arrival",
                    "image_ids": [second["image_id"], first["image_id"]],
                    "camera": "front_door",
                    "source_event_id": "event-1",
                    "start_time": 100.0,
                    "end_time": 200.0,
                },
            )
            self.assertEqual(sequence.status_code, 201)
            sequence_id = sequence.json()["sequence"]["sequence_id"]

            detail = client.get(
                f"/detection-datasets/{dataset_id}/sequences/{sequence_id}"
            )
            self.assertEqual(detail.status_code, 200)
            self.assertEqual(
                [entry["image_id"] for entry in detail.json()["images"]],
                [second["image_id"], first["image_id"]],
            )

            version = client.post(
                f"/detection-datasets/{dataset_id}/versions", json={"name": "v1"}
            )
            self.assertEqual(version.status_code, 201)
            version_id = version.json()["version"]["version_id"]
            self.assertEqual(version.json()["version"]["image_count"], 2)

            versions = client.get(f"/detection-datasets/{dataset_id}/versions")
            self.assertEqual(
                [entry["version_id"] for entry in versions.json()["versions"]],
                [version_id],
            )

            version_detail = client.get(
                f"/detection-datasets/{dataset_id}/versions/{version_id}"
            )
            self.assertEqual(version_detail.status_code, 200)
            self.assertEqual(version_detail.json()["stats"]["annotation_count"], 1)
            self.assertEqual(
                [label["name"] for label in version_detail.json()["labels"]], ["cat"]
            )

            export = client.post(
                f"/detection-datasets/{dataset_id}/versions/{version_id}/exports",
                json={"format": "coco", "split_ratio": 0.5},
            )
            self.assertEqual(export.status_code, 201)
            export_id = export.json()["export"]["export_id"]
            self.assertEqual(export.json()["export"]["format"], "coco")

            exports = client.get(f"/detection-datasets/exports?dataset_id={dataset_id}")
            self.assertEqual(
                [entry["export_id"] for entry in exports.json()["exports"]], [export_id]
            )

            download = client.get(f"/detection-datasets/exports/{export_id}/download")
            self.assertEqual(download.status_code, 200)
            with zipfile.ZipFile(BytesIO(download.content)) as archive:
                names = archive.namelist()
            self.assertIn("annotations/instances.json", names)
            self.assertIn(f"images/{first['image_id']}.png", names)

            deleted_export = client.delete(f"/detection-datasets/exports/{export_id}")
            self.assertEqual(deleted_export.status_code, 200)
            self.assertEqual(
                client.get(
                    f"/detection-datasets/exports/{export_id}/download"
                ).status_code,
                404,
            )

            deleted_version = client.delete(
                f"/detection-datasets/{dataset_id}/versions/{version_id}"
            )
            self.assertEqual(deleted_version.status_code, 200)
            self.assertEqual(
                client.get(f"/detection-datasets/{dataset_id}/versions").json()[
                    "versions"
                ],
                [],
            )

    def test_export_rejects_unknown_format_and_oversized_exports(self):
        with AuthTestClient(self.app) as client:
            dataset_id = self._create_dataset(client)
            label_id = self._create_label(client, dataset_id)
            image = self._upload_image(client, dataset_id)
            self._annotate(client, dataset_id, image["image_id"], label_id)
            version_id = client.post(
                f"/detection-datasets/{dataset_id}/versions", json={"name": "v1"}
            ).json()["version"]["version_id"]
            url = f"/detection-datasets/{dataset_id}/versions/{version_id}/exports"

            unknown = client.post(url, json={"format": "pascal"})
            self.assertEqual(unknown.status_code, 400)
            self.assertIn("Unsupported export format", unknown.json()["message"])
            self.assertEqual(os.listdir(storage.exports_root()), [])

            missing_version = client.post(
                f"/detection-datasets/{dataset_id}/versions/{'0' * 32}/exports",
                json={"format": "coco"},
            )
            self.assertEqual(missing_version.status_code, 404)

        small_app = self._create_app({"export_max_bytes": 32})

        with AuthTestClient(small_app) as client:
            dataset_id = self._create_dataset(client)
            label_id = self._create_label(client, dataset_id)
            image = self._upload_image(client, dataset_id)
            self._annotate(client, dataset_id, image["image_id"], label_id)
            version_id = client.post(
                f"/detection-datasets/{dataset_id}/versions", json={"name": "v1"}
            ).json()["version"]["version_id"]

            oversized = client.post(
                f"/detection-datasets/{dataset_id}/versions/{version_id}/exports",
                json={"format": "coco"},
            )

        self.assertEqual(oversized.status_code, 413)
        self.assertIn("export limit", oversized.json()["message"])
        self.assertEqual(os.listdir(storage.exports_root()), [])


if __name__ == "__main__":
    unittest.main()
