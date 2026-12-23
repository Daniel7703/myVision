"""Tests for the detection model manager HTTP API."""

import os
import tempfile
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import ruamel.yaml
from fastapi.testclient import TestClient

from myVision.api import detection_models as dm
from myVision.models import Event
from myVision.object_detection.lifecycle import (
    ModelStateConflictError,
    UnknownModelError,
)
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

try:
    import openvino as ov
    import openvino.opset13 as opset
except ImportError:  # pragma: no cover - OpenVINO ships with the image
    ov = None
    opset = None


def labelmap(count: int) -> str:
    return "\n".join(f"class_{index}" for index in range(count))


def openvino_ir_bytes(
    directory: str,
    *,
    input_shape: tuple[int, ...] = (1, 3, 64, 64),
    output_shape: tuple[int, ...] = (1, 84, 100),
) -> tuple[bytes, bytes]:
    """Build a minimal OpenVINO IR and return its .xml and .bin bytes."""
    xml_path = os.path.join(directory, "source.xml")
    source = opset.parameter(input_shape, ov.Type.f32, name="images")
    output = opset.constant(np.zeros(output_shape, dtype=np.float32))
    result = opset.result(output, name="output0")
    model = ov.Model([result], [source], "test")
    ov.save_model(model, xml_path, compress_to_fp16=False)
    bin_path = os.path.join(directory, "source.bin")

    with open(xml_path, "rb") as xml_file, open(bin_path, "rb") as bin_file:
        return xml_file.read(), bin_file.read()


class TestDetectionModelsApi(BaseTestHttp):
    def setUp(self):
        super().setUp(models=[Event])

        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = self.directory.name

        self.cache_patch = patch.object(dm, "MODEL_CACHE_DIR", self.root)
        self.cache_patch.start()
        self.addCleanup(self.cache_patch.stop)

        self.config_cache_patch = patch(
            "myVision.config.config.MODEL_CACHE_DIR", self.root
        )
        self.config_cache_patch.start()
        self.addCleanup(self.config_cache_patch.stop)

        self.label_patch = patch(
            "myVision.detectors.detector_config.load_labels", return_value={}
        )
        self.label_patch.start()
        self.addCleanup(self.label_patch.stop)

        self.app = self.create_app(enforce_default_admin=True)

    @property
    def imported_root(self) -> str:
        return os.path.join(self.root, "imported")

    def _viewer_headers(self) -> dict[str, str]:
        return {"remote-user": "viewer", "remote-role": "viewer"}

    def _upload_ir(self, client: AuthTestClient, *, labelmap_count: int = 80):
        source_dir = os.path.join(self.root, f"source-{uuid.uuid4().hex}")
        os.makedirs(source_dir)
        xml_bytes, bin_bytes = openvino_ir_bytes(source_dir)

        return client.post(
            "/models/import/upload",
            files={
                "model": ("yolo26n.xml", xml_bytes, "application/xml"),
                "model_bin": ("yolo26n.bin", bin_bytes, "application/octet-stream"),
                "labelmap": (
                    "labelmap.txt",
                    labelmap(labelmap_count).encode(),
                    "text/plain",
                ),
            },
        )

    def _imported_entries(self) -> list[str]:
        if not os.path.isdir(self.imported_root):
            return []

        return os.listdir(self.imported_root)

    def test_list_models_is_readable_by_any_authenticated_user(self):
        with AuthTestClient(self.app) as client:
            response = client.get("/models", headers=self._viewer_headers())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])

    def test_list_models_requires_authentication(self):
        with TestClient(self.app) as client:
            response = client.get("/models")

        self.assertEqual(response.status_code, 401)

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_import_validate_list_and_delete_flow(self):
        with AuthTestClient(self.app) as client:
            imported = self._upload_ir(client)

            self.assertEqual(imported.status_code, 200, imported.text)
            body = imported.json()
            self.assertTrue(body["success"])

            model = body["model"]
            model_id = model["model_id"]
            self.assertEqual(model["class_count"], 80)
            self.assertEqual(model["labelmap_class_count"], 80)
            self.assertTrue(os.path.isfile(model["path"]))
            self.assertFalse(model["configured"])

            listed = client.get("/models", headers=self._viewer_headers())
            self.assertEqual(listed.status_code, 200)
            self.assertEqual([entry["model_id"] for entry in listed.json()], [model_id])

            valid = client.post(
                "/models/validate",
                json={"model_id": model_id, "labelmap_text": labelmap(80)},
            )
            self.assertEqual(valid.status_code, 200, valid.text)
            self.assertEqual(valid.json()["validation"]["class_count"], 80)

            invalid = client.post(
                "/models/validate",
                json={"model_id": model_id, "labelmap_text": labelmap(3)},
            )
            self.assertEqual(invalid.status_code, 400)
            self.assertIn("80", invalid.json()["message"])
            self.assertIn("3", invalid.json()["message"])

            deleted = client.delete(f"/models/{model_id}")
            self.assertEqual(deleted.status_code, 200, deleted.text)
            self.assertTrue(deleted.json()["success"])

        self.assertFalse(os.path.exists(os.path.dirname(model["path"])))

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_delete_referenced_model_is_rejected(self):
        with AuthTestClient(self.app) as client:
            imported = self._upload_ir(client)

        self.assertEqual(imported.status_code, 200, imported.text)
        model = imported.json()["model"]

        self.minimal_config["models"] = [{"path": model["path"], "devices": ["cpu"]}]
        conflict_app = self.create_app(enforce_default_admin=True)

        with AuthTestClient(conflict_app) as client:
            response = client.delete(f"/models/{model['model_id']}")

        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("in use", response.json()["message"])
        self.assertEqual(response.json()["configured_scenes"], ["default"])
        self.assertEqual(response.json()["referenced_by"], ["front_door"])
        self.assertTrue(os.path.isdir(os.path.dirname(model["path"])))

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_camera_scene_reference_blocks_deletion(self):
        with AuthTestClient(self.app) as client:
            imported = self._upload_ir(client)

        self.assertEqual(imported.status_code, 200, imported.text)
        model = imported.json()["model"]

        self.minimal_config["models"] = [
            {
                "scene": "yolo26n",
                "path": model["path"],
                "devices": ["cpu"],
                "width": 64,
                "height": 64,
            }
        ]
        self.minimal_config["cameras"]["front_door"]["detect"]["scene"] = "yolo26n"
        scene_app = self.create_app(enforce_default_admin=True)

        with AuthTestClient(scene_app) as client:
            listed = client.get("/models", headers=self._viewer_headers())
            self.assertEqual(listed.status_code, 200, listed.text)
            entry = listed.json()[0]
            self.assertTrue(entry["configured"])
            self.assertEqual(entry["configured_scenes"], ["yolo26n"])
            self.assertEqual(entry["referenced_by"], ["front_door"])

            response = client.delete(f"/models/{model['model_id']}")

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["configured_scenes"], ["yolo26n"])
        self.assertTrue(os.path.isdir(os.path.dirname(model["path"])))

    def test_delete_rejects_frigate_plus_models(self):
        plus_id = uuid.uuid4().hex

        with AuthTestClient(self.app) as client:
            self.app.frigate_config.models.append(
                SimpleNamespace(
                    scene="default",
                    plus_id=plus_id,
                    path=f"plus://{plus_id}",
                    labelmap_path=None,
                )
            )
            response = client.delete(f"/models/{plus_id}")

        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("myVision+", response.json()["message"])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_full_import_assign_reject_delete_and_rollback_flow(self):
        with AuthTestClient(self.app) as client:
            imported = self._upload_ir(client)

        self.assertEqual(imported.status_code, 200, imported.text)
        model = imported.json()["model"]
        model_dir = os.path.dirname(model["path"])
        config_path = os.path.join(self.root, "config.yml")

        with open(config_path, "w", encoding="utf-8") as config_file:
            ruamel.yaml.YAML().dump(self.minimal_config, config_file)

        with patch("myVision.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                assigned = client.put(
                    "/config/set",
                    json={
                        "config_data": {
                            "models": [
                                {
                                    "scene": "yolo26n",
                                    "path": model["path"],
                                    "devices": ["cpu"],
                                    "width": 64,
                                    "height": 64,
                                }
                            ],
                            "cameras": {"front_door": {"detect": {"scene": "yolo26n"}}},
                        },
                        "replace_paths": ["models"],
                        "requires_restart": 1,
                    },
                )

        self.assertEqual(assigned.status_code, 200, assigned.text)
        self.assertIn("restart", assigned.json()["message"])

        with open(config_path, encoding="utf-8") as config_file:
            saved = ruamel.yaml.YAML(typ="safe").load(config_file)

        self.assertEqual(saved["models"][0]["path"], model["path"])
        self.assertEqual(saved["cameras"]["front_door"]["detect"]["scene"], "yolo26n")

        self.minimal_config = saved
        scene_app = self.create_app(enforce_default_admin=True)

        with AuthTestClient(scene_app) as client:
            listed = client.get("/models")
            self.assertEqual(listed.status_code, 200, listed.text)
            entry = listed.json()[0]
            self.assertTrue(entry["configured"])
            self.assertEqual(entry["configured_scenes"], ["yolo26n"])
            self.assertEqual(entry["referenced_by"], ["front_door"])

            blocked = client.delete(f"/models/{model['model_id']}")

        self.assertEqual(blocked.status_code, 409, blocked.text)
        self.assertTrue(os.path.isdir(model_dir))

        with patch("myVision.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(scene_app) as client:
                rolled_back = client.put(
                    "/config/set",
                    json={
                        "config_data": {
                            "models": [{"devices": ["cpu"]}],
                            "cameras": {"front_door": {"detect": {"scene": "default"}}},
                        },
                        "replace_paths": ["models"],
                        "requires_restart": 1,
                    },
                )

        self.assertEqual(rolled_back.status_code, 200, rolled_back.text)

        with open(config_path, encoding="utf-8") as config_file:
            restored = ruamel.yaml.YAML(typ="safe").load(config_file)

        self.assertNotIn("path", restored["models"][0])
        self.assertEqual(
            restored["cameras"]["front_door"]["detect"]["scene"], "default"
        )

        self.minimal_config = restored
        final_app = self.create_app(enforce_default_admin=True)

        with AuthTestClient(final_app) as client:
            deleted = client.delete(f"/models/{model['model_id']}")
            remaining = client.get("/models")

        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(remaining.json(), [])
        self.assertFalse(os.path.exists(model_dir))

    def test_viewers_cannot_import_validate_or_delete(self):
        with AuthTestClient(self.app) as client:
            imported = client.post(
                "/models/import/upload",
                headers=self._viewer_headers(),
                files={"model": ("model.onnx", b"weights", "application/octet-stream")},
            )
            validated = client.post(
                "/models/validate",
                headers=self._viewer_headers(),
                json={"model_id": uuid.uuid4().hex},
            )
            deleted = client.delete(
                f"/models/{uuid.uuid4().hex}", headers=self._viewer_headers()
            )

        self.assertEqual(imported.status_code, 403)
        self.assertEqual(validated.status_code, 403)
        self.assertEqual(deleted.status_code, 403)
        self.assertEqual(self._imported_entries(), [])

    def test_openvino_upload_without_bin_is_rejected(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/models/import/upload",
                files={
                    "model": ("model.xml", b"<net/>", "application/xml"),
                    "labelmap": ("labelmap.txt", labelmap(80).encode(), "text/plain"),
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn(".bin", response.json()["message"])
        self.assertEqual(self._imported_entries(), [])

    def test_upload_rejects_path_traversal(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/models/import/upload",
                files={
                    "model": (
                        "../../evil.onnx",
                        b"weights",
                        "application/octet-stream",
                    )
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self._imported_entries(), [])

    def test_upload_rejects_unlisted_extension(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/models/import/upload",
                files={"model": ("model.exe", b"weights", "application/octet-stream")},
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("Unsupported file extension", response.json()["message"])
        self.assertEqual(self._imported_entries(), [])

    def test_upload_rejects_oversized_file(self):
        with patch.object(dm, "MAX_MODEL_FILE_BYTES", 4):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/models/import/upload",
                    files={
                        "model": (
                            "model.onnx",
                            b"12345",
                            "application/octet-stream",
                        )
                    },
                )

        self.assertEqual(response.status_code, 400)
        self.assertIn("maximum allowed size", response.json()["message"])
        self.assertEqual(self._imported_entries(), [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_labelmap_class_mismatch_is_rejected(self):
        with AuthTestClient(self.app) as client:
            response = self._upload_ir(client, labelmap_count=3)

        self.assertEqual(response.status_code, 400)
        self.assertIn("expected 80 classes", response.json()["message"])
        self.assertEqual(self._imported_entries(), [])

    def test_validate_unknown_model_returns_404(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/models/validate", json={"model_id": uuid.uuid4().hex}
            )

        self.assertEqual(response.status_code, 404)

    def test_delete_unknown_model_returns_404(self):
        with AuthTestClient(self.app) as client:
            response = client.delete(f"/models/{uuid.uuid4().hex}")

        self.assertEqual(response.status_code, 404)

    def test_url_import_rejects_loopback(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/models/import/url",
                json={"url": "https://127.0.0.1/model.onnx"},
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("not allowed", response.json()["message"])
        self.assertEqual(self._imported_entries(), [])

    def test_url_import_rejects_non_https(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/models/import/url",
                json={"url": "http://example.com/model.onnx"},
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("HTTPS", response.json()["message"])
        self.assertEqual(self._imported_entries(), [])

    def test_config_set_rolls_back_a_missing_imported_model(self):
        config_path = os.path.join(self.root, "config.yml")

        with open(config_path, "w", encoding="utf-8") as config_file:
            ruamel.yaml.YAML().dump(self.minimal_config, config_file)

        with open(config_path, encoding="utf-8") as config_file:
            original = config_file.read()

        missing_path = os.path.join(self.imported_root, uuid.uuid4().hex, "model.onnx")

        with patch("myVision.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.put(
                    "/config/set",
                    json={
                        "config_data": {
                            "models": [{"path": missing_path, "devices": ["cpu"]}]
                        },
                        "replace_paths": ["models"],
                        "requires_restart": 1,
                    },
                )

        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("does not exist", response.json()["message"])

        with open(config_path, encoding="utf-8") as config_file:
            self.assertEqual(config_file.read(), original)

    def test_lifecycle_actions_require_admin(self):
        lifecycle = Mock()
        self.app.model_lifecycle = lifecycle

        with AuthTestClient(self.app) as client:
            started = client.post(
                "/models/default/start", headers=self._viewer_headers()
            )
            stopped = client.post(
                "/models/default/stop", headers=self._viewer_headers()
            )

        self.assertEqual(started.status_code, 403)
        self.assertEqual(stopped.status_code, 403)
        lifecycle.start_model.assert_not_called()
        lifecycle.stop_model.assert_not_called()

    def test_start_model_returns_lifecycle_result(self):
        lifecycle = Mock()
        lifecycle.start_model.return_value = {
            "success": True,
            "scene": "default",
            "state": "starting",
            "affected_cameras": ["front"],
        }
        self.app.model_lifecycle = lifecycle

        with AuthTestClient(self.app) as client:
            response = client.post("/models/default/start")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), lifecycle.start_model.return_value)
        lifecycle.start_model.assert_called_once_with("default")
        lifecycle.stop_model.assert_not_called()

    def test_stop_model_returns_lifecycle_result(self):
        lifecycle = Mock()
        lifecycle.stop_model.return_value = {
            "success": True,
            "scene": "default",
            "state": "stopped",
            "affected_cameras": ["front"],
            "persisted": True,
        }
        self.app.model_lifecycle = lifecycle

        with AuthTestClient(self.app) as client:
            response = client.post("/models/default/stop")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), lifecycle.stop_model.return_value)
        lifecycle.stop_model.assert_called_once_with("default")
        lifecycle.start_model.assert_not_called()

    def test_lifecycle_unknown_scene_returns_404(self):
        lifecycle = Mock()
        lifecycle.start_model.side_effect = UnknownModelError("missing")
        self.app.model_lifecycle = lifecycle

        with AuthTestClient(self.app) as client:
            response = client.post("/models/missing/start")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["message"], "Unknown detection model scene.")

    def test_lifecycle_transition_conflict_returns_409(self):
        lifecycle = Mock()
        lifecycle.stop_model.side_effect = ModelStateConflictError("busy")
        self.app.model_lifecycle = lifecycle

        with AuthTestClient(self.app) as client:
            response = client.post("/models/default/stop")

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.json()["message"],
            "Detection model is changing state. Try again shortly.",
        )

    def test_lifecycle_unavailable_returns_503(self):
        self.app.model_lifecycle = None

        with AuthTestClient(self.app) as client:
            response = client.post("/models/default/start")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json()["message"],
            "Detection model lifecycle control is unavailable.",
        )

    def test_lifecycle_internal_error_does_not_leak_details(self):
        lifecycle = Mock()
        lifecycle.start_model.side_effect = RuntimeError("boom")
        self.app.model_lifecycle = lifecycle

        with AuthTestClient(self.app) as client:
            response = client.post("/models/default/start")

        self.assertEqual(response.status_code, 500)
        self.assertNotIn("boom", response.text)
        self.assertEqual(
            response.json()["message"],
            "Unable to change the detection model state.",
        )


if __name__ == "__main__":
    unittest.main()
