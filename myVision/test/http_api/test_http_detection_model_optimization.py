"""Tests for the detection model optimization HTTP API."""

import os
import socket
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import numpy as np
import ruamel.yaml
from fastapi.testclient import TestClient

from myVision.api import detection_models as dm
from myVision.detectors.adaptation.artifacts import ArtifactStore
from myVision.detectors.adaptation.capabilities import capability_for
from myVision.detectors.adaptation.chain import AdaptationRequest
from myVision.detectors.adaptation.status import (
    ArtifactSource,
    LoadLevel,
    OptimizationState,
    OptimizationStatus,
    unknown_optimization,
)
from myVision.models import Event
from myVision.object_detection.lifecycle import (
    ModelLifecycleManager,
    ModelRuntimeStatePersistence,
    UnknownModelError,
)
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

try:
    import openvino as ov
    import openvino.opset13 as opset
except ImportError:  # pragma: no cover - OpenVINO ships with the image
    ov = None
    opset = None

SCENE = "yolo26n"
ACCELERATED_BACKEND = "openvino:GPU"


def labelmap(count: int) -> str:
    return "\n".join(f"class_{index}" for index in range(count))


class FakeResponse:
    """A streamed response that is only ever read for its redirect."""

    def __init__(self, status_code: int, headers: dict[str, str]) -> None:
        self.status_code = status_code
        self.headers = headers

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False


class FakeSession:
    """A session that answers with prepared responses and records its requests."""

    def __init__(self, responses: list[FakeResponse]) -> None:
        self.responses = list(responses)
        self.requests: list[str] = []
        self.trust_env = True

    def get(self, url: str, **_kwargs: Any) -> FakeResponse:
        self.requests.append(url)
        return self.responses.pop(0)

    def close(self) -> None:
        pass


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


def _status(**changes: Any) -> OptimizationStatus:
    fields: dict[str, Any] = {
        "state": OptimizationState.optimized,
        "backend": ACCELERATED_BACKEND,
        "backend_label": "OpenVINO GPU",
        "artifact_format": "openvino-ir",
        "source": ArtifactSource.cache,
        "reason": "an optimized artifact was registered and verified",
        "load_level": LoadLevel.cache,
        "fingerprint": "a" * 64,
        "verification": {"passed": True, "completed": True, "max_abs_diff": 0.0},
        "probes": (
            {
                "key": ACCELERATED_BACKEND,
                "label": "OpenVINO GPU",
                "available": True,
                "reason": "the device is present",
                "reason_kind": None,
            },
        ),
    }
    fields.update(changes)
    return OptimizationStatus(**fields)


class StubChain:
    """A chain whose outcome is declared, recording every call it received."""

    def __init__(self, status: OptimizationStatus | None = None) -> None:
        self.status = status if status is not None else _status()
        self.adopt_calls: list[dict[str, Any]] = []
        self.generate_calls: list[AdaptationRequest] = []
        self.locked_calls: list[tuple[AdaptationRequest, Any]] = []
        self.unadapted_calls: list[Any] = []

    def adopt(
        self,
        request: AdaptationRequest,
        capability: Any,
        source_path: str,
        *,
        origin: str | None = None,
    ) -> OptimizationStatus:
        staged = Path(source_path)
        companion = staged.with_suffix(".bin")
        self.adopt_calls.append(
            {
                "request": request,
                "capability": capability,
                "source_path": source_path,
                "origin": origin,
                # the endpoint deletes its staging directory when it returns, so
                # what was staged is recorded while the file still exists
                "source_bytes": staged.read_bytes() if staged.is_file() else None,
                "companion_bytes": (
                    companion.read_bytes() if companion.is_file() else None
                ),
            }
        )
        return self.status

    def generate(self, request: AdaptationRequest) -> OptimizationStatus:
        self.generate_calls.append(request)
        return self.status

    def report_locked_device(
        self, request: AdaptationRequest, device: Any
    ) -> OptimizationStatus:
        self.locked_calls.append((request, device))
        return self.status

    def report_unadapted(self, detector_config: Any) -> OptimizationStatus:
        self.unadapted_calls.append(detector_config)
        return self.status


class StubLifecycle:
    """A lifecycle that only answers state questions and records every call."""

    def __init__(self, state: str = "running", unknown_scenes: bool = False) -> None:
        self.state = state
        self.unknown_scenes = unknown_scenes
        self.calls: list[tuple[str, str]] = []

    def get_state(self, scene: str) -> str:
        self.calls.append(("get_state", scene))

        if self.unknown_scenes:
            raise UnknownModelError(f"Unknown detection model scene: {scene}")

        return self.state


class _OptimizationApiTestCase(BaseTestHttp):
    def setUp(self):
        super().setUp(models=[Event])

        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = self.directory.name

        self.outside_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.outside_directory.cleanup)
        self.outside = self.outside_directory.name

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

        self.stats: dict[str, Any] = {"detectors": {}}
        self.app = self._app()

    def _app(self):
        app = self.create_app(enforce_default_admin=True)
        app.stats_emitter = SimpleNamespace(get_latest_stats=lambda: self.stats)
        return app

    @property
    def imported_root(self) -> str:
        return os.path.join(self.root, "imported")

    @property
    def optimized_root(self) -> str:
        return os.path.join(self.root, "optimized")

    def _store(self) -> ArtifactStore:
        return ArtifactStore(root=self.optimized_root)

    def _viewer_headers(self) -> dict[str, str]:
        return {"remote-user": "viewer", "remote-role": "viewer"}

    def _upload_ir(
        self,
        client: AuthTestClient,
        *,
        labelmap_count: int = 80,
        license_id: str | None = None,
    ):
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
            data={"license": license_id} if license_id is not None else None,
        )

    def _import_model(self, client: AuthTestClient) -> dict[str, Any]:
        imported = self._upload_ir(client)
        self.assertEqual(imported.status_code, 200, imported.text)
        return imported.json()["model"]

    def _scene_app(
        self,
        model: dict[str, Any],
        *,
        devices: list[str] | None = None,
        scene: str = SCENE,
        camera_scene: str | None = None,
        extra: dict[str, Any] | None = None,
    ):
        self.minimal_config["models"] = [
            {
                "scene": scene,
                "path": model["path"],
                "devices": devices or ["cpu"],
                "width": 64,
                "height": 64,
            }
        ]
        # a camera only resolves to a scene that is configured, so the camera
        # follows the scene this app is built for
        self.minimal_config["cameras"]["front_door"]["detect"]["scene"] = (
            camera_scene if camera_scene is not None else scene
        )

        if extra:
            self.minimal_config.update(extra)

        return self._app()

    def _incoming_artifact(
        self,
        name: str = "incoming.xml",
        *,
        input_shape: tuple[int, ...] = (1, 3, 64, 64),
        output_shape: tuple[int, ...] = (1, 84, 100),
        directory: str | None = None,
    ) -> str:
        target_dir = directory or os.path.join(self.root, "incoming")
        os.makedirs(target_dir, exist_ok=True)
        xml_bytes, bin_bytes = openvino_ir_bytes(
            target_dir, input_shape=input_shape, output_shape=output_shape
        )
        path = os.path.join(target_dir, name)
        base = os.path.splitext(path)[0]

        with open(path, "wb") as xml_file:
            xml_file.write(xml_bytes)

        with open(f"{base}.bin", "wb") as bin_file:
            bin_file.write(bin_bytes)

        return path

    def _publish_artifact(
        self,
        model: dict[str, Any] | None,
        *,
        fingerprint: str,
        backend: str = ACCELERATED_BACKEND,
        model_id: str | None = None,
        source_path: str | None = None,
    ) -> str:
        capability = capability_for(backend)
        self.assertIsNotNone(capability)
        assert capability is not None
        store = self._store()
        staging = store.new_staging_dir(fingerprint)
        artifact = staging / capability.artifact_subdir / "artifact.xml"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_bytes(b"artifact-bytes")
        store.publish(
            fingerprint,
            staging,
            artifact,
            {
                "fingerprint": fingerprint,
                "backend": capability.key,
                "source_model": {
                    "path": source_path
                    or (model["path"] if model is not None else "/models/other.onnx"),
                    "digest": "d" * 64,
                    "model_id": model_id
                    if model_id is not None
                    else (model["model_id"] if model is not None else None),
                },
                "verification": {"passed": True, "completed": True},
            },
        )
        return fingerprint

    def _staging_leftovers(self) -> list[str]:
        staging = os.path.join(self.optimized_root, ".staging")

        if not os.path.isdir(staging):
            return []

        return sorted(os.listdir(staging))

    def _chain(self, chain: StubChain):
        return patch.object(dm, "_adaptation_chain", lambda: chain)


class TestOptimizationStatusListing(_OptimizationApiTestCase):
    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_an_unconfigured_model_reports_the_unknown_state(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)
            listed = client.get("/models", headers=self._viewer_headers())

        self.assertEqual(listed.status_code, 200, listed.text)
        entry = listed.json()[0]
        self.assertEqual(entry["model_id"], model["model_id"])
        self.assertEqual(entry["optimization"], unknown_optimization())

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_configured_scene_reports_what_its_detector_reported(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        reported = _status().to_dict()
        self.stats = {"detectors": {"cpu": {"optimization": reported}}}
        app = self._scene_app(model, camera_scene=SCENE)

        with AuthTestClient(app) as client:
            listed = client.get("/models", headers=self._viewer_headers())

        self.assertEqual(listed.status_code, 200, listed.text)
        entry = listed.json()[0]
        self.assertEqual(entry["configured_scenes"], [SCENE])
        self.assertEqual(entry["optimization"]["state"], "optimized")
        self.assertEqual(entry["optimization"]["backend"], ACCELERATED_BACKEND)
        self.assertEqual(entry["optimization"]["artifact_format"], "openvino-ir")
        self.assertEqual(entry["optimization"]["source"], "cache")
        self.assertEqual(entry["optimization"]["reason"], reported["reason"])
        self.assertEqual(entry["optimization"]["probes"], reported["probes"])
        self.assertEqual(entry["optimization"]["detectors"], {"cpu": reported})

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_the_most_urgent_state_wins_across_detectors(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        self.stats = {
            "detectors": {
                "cpu": {"optimization": _status().to_dict()},
                "cpu#2": {
                    "optimization": _status(
                        state=OptimizationState.failed,
                        source=None,
                        load_level=LoadLevel.original,
                        reason="the export failed",
                    ).to_dict()
                },
            }
        }
        app = self._scene_app(model, devices=["cpu", "cpu"], camera_scene=SCENE)

        with AuthTestClient(app) as client:
            listed = client.get("/models")

        self.assertEqual(listed.status_code, 200, listed.text)
        optimization = listed.json()[0]["optimization"]
        self.assertEqual(optimization["state"], "failed")
        self.assertEqual(optimization["reason"], "the export failed")
        self.assertEqual(sorted(optimization["detectors"]), ["cpu", "cpu#2"])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_an_unknown_detector_status_never_hides_a_reported_state(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        self.stats = {
            "detectors": {
                "cpu": {"optimization": unknown_optimization()},
                "cpu#2": {
                    "optimization": _status(
                        state=OptimizationState.not_optimized,
                        source=None,
                        artifact_format=None,
                        load_level=LoadLevel.original,
                        reason="automatic optimization is disabled",
                    ).to_dict()
                },
            }
        }
        app = self._scene_app(model, devices=["cpu", "cpu"], camera_scene=SCENE)

        with AuthTestClient(app) as client:
            listed = client.get("/models")

        self.assertEqual(listed.status_code, 200, listed.text)
        optimization = listed.json()[0]["optimization"]
        self.assertEqual(optimization["state"], "not_optimized")
        self.assertEqual(optimization["reason"], "automatic optimization is disabled")

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_model_whose_detectors_report_nothing_is_unknown(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model, camera_scene=SCENE)

        with AuthTestClient(app) as client:
            listed = client.get("/models")

        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json()[0]["optimization"]["state"], "unknown")

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_model_whose_detectors_all_report_unknown_stays_unknown(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        self.stats = {"detectors": {"cpu": {"optimization": unknown_optimization()}}}
        app = self._scene_app(model, camera_scene=SCENE)

        with AuthTestClient(app) as client:
            listed = client.get("/models")

        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json()[0]["optimization"]["state"], "unknown")

    def test_listing_requires_authentication(self):
        with TestClient(self.app) as client:
            response = client.get("/models")

        self.assertEqual(response.status_code, 401)


class TestLicenseNotice(_OptimizationApiTestCase):
    """The license notice follows the imported asset, never an artifact."""

    def _licensed_model(self, client: AuthTestClient) -> dict[str, Any]:
        imported = self._upload_ir(client, license_id="AGPL-3.0")
        self.assertEqual(imported.status_code, 200, imported.text)
        model = imported.json()["model"]
        self.assertEqual(model["license"], "AGPL-3.0")
        return model

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_reported_optimization_status_does_not_replace_the_license(self):
        with AuthTestClient(self.app) as client:
            model = self._licensed_model(client)

        reported = _status().to_dict()
        self.stats = {"detectors": {"cpu": {"optimization": reported}}}
        app = self._scene_app(model, camera_scene=SCENE)

        with AuthTestClient(app) as client:
            listed = client.get("/models", headers=self._viewer_headers())

        self.assertEqual(listed.status_code, 200, listed.text)
        entry = listed.json()[0]
        # the notice the page shows is driven by this field, and the
        # optimization status is added next to it
        self.assertEqual(entry["license"], "AGPL-3.0")
        self.assertEqual(entry["optimization"]["state"], "optimized")

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_generating_and_registering_artifacts_keeps_the_license(self):
        with AuthTestClient(self.app) as client:
            model = self._licensed_model(client)

        app = self._scene_app(model, devices=["onnx"])
        app.model_lifecycle = StubLifecycle()
        chain = StubChain()
        artifact = self._incoming_artifact()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                generated = client.post(f"/models/{SCENE}/optimize")
                registered = client.post(
                    f"/models/{SCENE}/artifacts",
                    json={"backend": ACCELERATED_BACKEND, "path": artifact},
                )
                listed = client.get("/models", headers=self._viewer_headers())

        self.assertEqual(generated.status_code, 200, generated.text)
        self.assertEqual(registered.status_code, 200, registered.text)
        self.assertEqual(len(chain.generate_calls), 1)
        self.assertEqual(len(chain.adopt_calls), 1)

        entry = listed.json()[0]
        self.assertEqual(entry["license"], "AGPL-3.0")
        self.assertEqual(entry["optimization"]["state"], "unknown")

        stored = dm._read_imported_metadata(
            os.path.join(self.imported_root, model["model_id"])
        )
        self.assertIsNotNone(stored)
        self.assertEqual(stored["license"], "AGPL-3.0")


class TestArtifactRegistration(_OptimizationApiTestCase):
    def _register(
        self,
        client: AuthTestClient,
        body: dict[str, Any],
        scene: str = SCENE,
        headers: dict[str, str] | None = None,
    ):
        return client.post(f"/models/{scene}/artifacts", json=body, headers=headers)

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_viewers_cannot_register_an_artifact(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain()
        artifact = self._incoming_artifact()
        before = Path(artifact).read_bytes()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(
                    client,
                    {"backend": ACCELERATED_BACKEND, "path": artifact},
                    scene=SCENE,
                    headers=self._viewer_headers(),
                )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(chain.adopt_calls, [])
        self.assertEqual(Path(artifact).read_bytes(), before)
        self.assertEqual(self._staging_leftovers(), [])
        self.assertEqual(self._store().list_fingerprints(), [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_an_unknown_scene_is_not_found(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(
                    client,
                    {"backend": ACCELERATED_BACKEND, "path": "/nowhere.xml"},
                    scene="missing",
                )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(chain.adopt_calls, [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_scene_that_is_not_an_imported_model_is_refused(self):
        custom = os.path.join(self.root, "custom")
        os.makedirs(custom, exist_ok=True)
        custom_model = os.path.join(custom, "model.onnx")

        with open(custom_model, "wb") as model_file:
            model_file.write(b"weights")

        self.minimal_config["models"] = [
            {"scene": SCENE, "path": custom_model, "devices": ["cpu"]}
        ]
        self.minimal_config["cameras"]["front_door"]["detect"]["scene"] = SCENE
        app = self._app()
        chain = StubChain()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(
                    client,
                    {
                        "backend": ACCELERATED_BACKEND,
                        "path": self._incoming_artifact(),
                    },
                )

        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("imported", response.json()["message"])
        self.assertEqual(chain.adopt_calls, [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_an_unknown_backend_is_rejected(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(
                    client,
                    {"backend": "not-a-backend", "path": self._incoming_artifact()},
                )

        self.assertEqual(response.status_code, 400)
        self.assertIn("Unknown backend", response.json()["message"])
        self.assertEqual(chain.adopt_calls, [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_backend_without_an_artifact_is_rejected(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(
                    client,
                    {"backend": "onnx:cuda", "path": self._incoming_artifact()},
                )

        self.assertEqual(response.status_code, 400)
        self.assertIn("no optimized artifact", response.json()["message"])
        self.assertEqual(chain.adopt_calls, [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_path_outside_the_model_cache_is_rejected(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain()
        outside = self._incoming_artifact(directory=self.outside)

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(
                    client, {"backend": ACCELERATED_BACKEND, "path": outside}
                )

        self.assertEqual(response.status_code, 400)
        self.assertIn("inside the model cache", response.json()["message"])
        self.assertEqual(chain.adopt_calls, [])
        self.assertEqual(self._staging_leftovers(), [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_relative_path_is_rejected(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(
                    client, {"backend": ACCELERATED_BACKEND, "path": "incoming.xml"}
                )

        self.assertEqual(response.status_code, 400)
        self.assertIn("absolute", response.json()["message"])
        self.assertEqual(chain.adopt_calls, [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_path_with_a_parent_component_is_rejected(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain()
        self._incoming_artifact()
        traversal = os.path.join(
            self.root, "incoming", "..", "incoming", "incoming.xml"
        )

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(
                    client, {"backend": ACCELERATED_BACKEND, "path": traversal}
                )

        self.assertEqual(response.status_code, 400)
        self.assertIn("..", response.json()["message"])
        self.assertEqual(chain.adopt_calls, [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_an_imported_original_model_is_never_registered_as_an_artifact(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain()
        before = Path(model["path"]).read_bytes()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(
                    client, {"backend": ACCELERATED_BACKEND, "path": model["path"]}
                )

        self.assertEqual(response.status_code, 400)
        self.assertIn("imported original model", response.json()["message"])
        self.assertEqual(chain.adopt_calls, [])
        self.assertEqual(Path(model["path"]).read_bytes(), before)

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_missing_artifact_file_is_not_found(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(
                    client,
                    {
                        "backend": ACCELERATED_BACKEND,
                        "path": os.path.join(self.root, "incoming", "missing.xml"),
                    },
                )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(chain.adopt_calls, [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_wrong_extension_is_rejected(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain()
        wrong = os.path.join(self.root, "incoming", "incoming.onnx")
        os.makedirs(os.path.dirname(wrong), exist_ok=True)

        with open(wrong, "wb") as artifact_file:
            artifact_file.write(b"not an openvino artifact")

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(
                    client, {"backend": ACCELERATED_BACKEND, "path": wrong}
                )

        self.assertEqual(response.status_code, 400)
        self.assertIn(".xml", response.json()["message"])
        self.assertEqual(chain.adopt_calls, [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_exactly_one_of_path_and_url_is_required(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain()
        artifact = self._incoming_artifact()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                both = self._register(
                    client,
                    {
                        "backend": ACCELERATED_BACKEND,
                        "path": artifact,
                        "url": "https://example.com/artifact.xml",
                    },
                )
                neither = self._register(client, {"backend": ACCELERATED_BACKEND})

        self.assertEqual(both.status_code, 400)
        self.assertEqual(neither.status_code, 400)
        self.assertEqual(chain.adopt_calls, [])
        self.assertEqual(self._staging_leftovers(), [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_url_that_resolves_to_a_loopback_address_is_rejected(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(
                    client,
                    {
                        "backend": ACCELERATED_BACKEND,
                        "url": "https://127.0.0.1/artifact.xml",
                        "companion_url": "https://127.0.0.1/artifact.bin",
                    },
                )

        self.assertEqual(response.status_code, 400)
        self.assertIn("not allowed", response.json()["message"])
        self.assertEqual(chain.adopt_calls, [])
        self.assertEqual(self._staging_leftovers(), [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_url_that_resolves_to_a_private_address_is_rejected(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(
                    client,
                    {
                        "backend": ACCELERATED_BACKEND,
                        "url": "https://10.0.0.1/artifact.xml",
                        "companion_url": "https://10.0.0.1/artifact.bin",
                    },
                )

        self.assertEqual(response.status_code, 400)
        self.assertIn("private", response.json()["message"])
        self.assertEqual(chain.adopt_calls, [])
        self.assertEqual(self._staging_leftovers(), [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_url_that_redirects_to_a_private_address_is_rejected(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain()
        session = FakeSession(
            [FakeResponse(302, {"location": "https://10.0.0.1/artifact.xml"})]
        )

        def resolve(host: str, port: int, **_kwargs: Any) -> list[tuple[Any, ...]]:
            address = "10.0.0.1" if host == "10.0.0.1" else "93.184.216.34"
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

        with self._chain(chain):
            with patch(
                "myVision.api.detection_models.socket.getaddrinfo", side_effect=resolve
            ):
                with patch(
                    "myVision.api.detection_models.requests.Session",
                    return_value=session,
                ):
                    with AuthTestClient(app) as client:
                        response = self._register(
                            client,
                            {
                                "backend": ACCELERATED_BACKEND,
                                "url": "https://example.com/artifact.xml",
                            },
                        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("not allowed", response.json()["message"])
        # the redirect was never followed, so the private hop was never requested
        self.assertEqual(session.requests, ["https://example.com/artifact.xml"])
        self.assertEqual(chain.adopt_calls, [])
        self.assertEqual(self._staging_leftovers(), [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_format_the_import_validation_cannot_read_is_rejected(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain()
        os.makedirs(os.path.join(self.root, "incoming"), exist_ok=True)
        artifact = os.path.join(self.root, "incoming", "incoming.rknn")

        with open(artifact, "wb") as artifact_file:
            artifact_file.write(b"rknn-bytes")

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(client, {"backend": "rknn", "path": artifact})

        self.assertEqual(response.status_code, 400)
        self.assertIn("import validation cannot read", response.json()["message"])
        self.assertEqual(chain.adopt_calls, [])
        self.assertEqual(self._staging_leftovers(), [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_an_artifact_whose_input_shape_differs_is_never_registered(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain()
        artifact = self._incoming_artifact(input_shape=(1, 3, 32, 32))

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(
                    client, {"backend": ACCELERATED_BACKEND, "path": artifact}
                )

        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("does not match the original model", response.json()["message"])
        self.assertEqual(chain.adopt_calls, [])
        self.assertEqual(self._staging_leftovers(), [])
        self.assertEqual(self._store().list_fingerprints(), [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_an_artifact_whose_output_shape_differs_is_never_registered(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain()
        artifact = self._incoming_artifact(output_shape=(1, 85, 100))

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(
                    client, {"backend": ACCELERATED_BACKEND, "path": artifact}
                )

        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(chain.adopt_calls, [])
        self.assertEqual(self._staging_leftovers(), [])
        self.assertEqual(self._store().list_fingerprints(), [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_verified_artifact_is_handed_to_the_adaptation_layer(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain()
        artifact = self._incoming_artifact()
        before = Path(artifact).read_bytes()
        companion_before = Path(f"{os.path.splitext(artifact)[0]}.bin").read_bytes()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(
                    client, {"backend": ACCELERATED_BACKEND, "path": artifact}
                )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["scene"], SCENE)
        self.assertEqual(body["model_id"], model["model_id"])
        self.assertEqual(body["optimization"]["state"], "optimized")
        self.assertEqual(body["optimization"]["backend"], ACCELERATED_BACKEND)

        self.assertEqual(len(chain.adopt_calls), 1)
        call = chain.adopt_calls[0]
        self.assertEqual(call["capability"].key, ACCELERATED_BACKEND)
        self.assertEqual(call["origin"], "path")
        self.assertEqual(call["request"].model_path, model["path"])
        self.assertEqual(call["request"].model_id, model["model_id"])
        self.assertTrue(call["request"].auto_optimize)
        self.assertTrue(call["request"].refresh_probes)

        staged = Path(call["source_path"])
        self.assertTrue(
            str(staged).startswith(os.path.join(self.optimized_root, ".staging"))
        )
        self.assertEqual(call["source_bytes"], before)
        self.assertEqual(call["companion_bytes"], companion_before)

        # the request only reads the artifact and leaves nothing behind
        self.assertEqual(Path(artifact).read_bytes(), before)
        self.assertEqual(self._staging_leftovers(), [])
        self.assertEqual(self._store().list_fingerprints(), [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_an_artifact_that_fails_verification_is_unprocessable(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain(
            _status(
                state=OptimizationState.failed,
                source=None,
                artifact_format=None,
                load_level=None,
                reason="equivalence verification failed: output 0 differs",
                verification={
                    "passed": False,
                    "completed": True,
                    "max_abs_diff": 1.0,
                },
            )
        )
        artifact = self._incoming_artifact()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(
                    client, {"backend": ACCELERATED_BACKEND, "path": artifact}
                )

        self.assertEqual(response.status_code, 422, response.text)
        body = response.json()
        self.assertFalse(body["success"])
        self.assertIn("equivalence verification failed", body["message"])
        self.assertEqual(body["scene"], SCENE)
        self.assertEqual(body["model_id"], model["model_id"])
        self.assertEqual(body["optimization"]["state"], "failed")
        self.assertEqual(len(chain.adopt_calls), 1)
        self.assertEqual(self._staging_leftovers(), [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_an_artifact_that_is_not_published_is_a_conflict(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model)
        chain = StubChain(
            _status(
                state=OptimizationState.not_optimized,
                source=None,
                artifact_format=None,
                load_level=None,
                reason="automatic optimization is disabled, so no artifact is registered",
                verification=None,
            )
        )
        artifact = self._incoming_artifact()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(
                    client, {"backend": ACCELERATED_BACKEND, "path": artifact}
                )

        self.assertEqual(response.status_code, 409, response.text)
        body = response.json()
        self.assertFalse(body["success"])
        self.assertIn("No optimized artifact was published", body["message"])
        self.assertEqual(body["optimization"]["state"], "not_optimized")
        self.assertEqual(self._staging_leftovers(), [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_disabled_switch_is_passed_to_the_adaptation_layer(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(
            model, extra={"detector_optimization": {"auto_optimize": False}}
        )
        chain = StubChain()
        artifact = self._incoming_artifact()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._register(
                    client, {"backend": ACCELERATED_BACKEND, "path": artifact}
                )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(chain.adopt_calls[0]["request"].auto_optimize)


class TestArtifactDeletion(_OptimizationApiTestCase):
    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_viewers_cannot_delete_artifacts(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        fingerprint = self._publish_artifact(model, fingerprint="a" * 64)

        with AuthTestClient(self.app) as client:
            response = client.delete(
                f"/models/{model['model_id']}/artifacts",
                headers=self._viewer_headers(),
            )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self._store().list_fingerprints(), [fingerprint])

    def test_artifacts_of_an_unknown_model_are_not_found(self):
        with AuthTestClient(self.app) as client:
            response = client.delete(f"/models/{uuid.uuid4().hex}/artifacts")

        self.assertEqual(response.status_code, 404)

    def test_a_model_id_outside_the_imported_cache_is_rejected(self):
        with AuthTestClient(self.app) as client:
            response = client.delete("/models/not-a-model-id/artifacts")

        self.assertEqual(response.status_code, 400)
        self.assertIn("Invalid model id", response.json()["message"])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_artifacts_of_a_model_in_use_cannot_be_deleted(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        fingerprint = self._publish_artifact(model, fingerprint="a" * 64)
        app = self._scene_app(model, camera_scene=SCENE)

        with AuthTestClient(app) as client:
            response = client.delete(f"/models/{model['model_id']}/artifacts")

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["configured_scenes"], [SCENE])
        self.assertEqual(response.json()["referenced_by"], ["front_door"])
        self.assertEqual(self._store().list_fingerprints(), [fingerprint])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_artifacts_of_an_unused_model_are_deleted(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)
            other = self._import_model(client)

        mine = self._publish_artifact(model, fingerprint="a" * 64)
        also_mine = self._publish_artifact(model, fingerprint="b" * 64)
        theirs = self._publish_artifact(other, fingerprint="c" * 64)

        with AuthTestClient(self.app) as client:
            response = client.delete(f"/models/{model['model_id']}/artifacts")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(sorted(response.json()["removed"]), sorted([mine, also_mine]))
        self.assertEqual(self._store().list_fingerprints(), [theirs])

    def test_frigate_plus_models_keep_their_artifacts(self):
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
            response = client.delete(f"/models/{plus_id}/artifacts")

        self.assertEqual(response.status_code, 409, response.text)


class TestOptimizeEndpoint(_OptimizationApiTestCase):
    def _optimize(
        self,
        client: AuthTestClient,
        scene: str = SCENE,
        headers: dict[str, str] | None = None,
    ):
        return client.post(f"/models/{scene}/optimize", headers=headers)

    def test_viewers_cannot_optimize_a_model(self):
        chain = StubChain()

        with self._chain(chain):
            with AuthTestClient(self.app) as client:
                response = self._optimize(
                    client, scene="default", headers=self._viewer_headers()
                )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(chain.generate_calls, [])

    def test_optimization_is_unavailable_without_lifecycle_control(self):
        with AuthTestClient(self.app) as client:
            response = self._optimize(client, scene="default")

        self.assertEqual(response.status_code, 503)
        self.assertIn("unavailable", response.json()["message"])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_stopped_model_is_not_optimized_and_keeps_its_persisted_stop(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model, devices=["onnx"])
        persistence = ModelRuntimeStatePersistence(
            path=os.path.join(self.root, "runtime-state.json")
        )
        lifecycle = ModelLifecycleManager(app.frigate_config, {}, {}, {}, persistence)
        lifecycle.stop_model(SCENE)
        app.model_lifecycle = lifecycle
        persisted_before = persistence.load()
        chain = StubChain()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._optimize(client)

        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("stopped", response.json()["message"])
        self.assertEqual(chain.generate_calls, [])
        self.assertEqual(chain.adopt_calls, [])
        self.assertEqual(lifecycle.get_state(SCENE), "stopped")
        self.assertEqual(sorted(persisted_before), [SCENE])
        self.assertEqual(persisted_before[SCENE]["state"], "stopped")
        self.assertEqual(persistence.load(), persisted_before)
        self.assertEqual(self._store().list_fingerprints(), [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_stopping_model_is_not_optimized(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model, devices=["onnx"])
        lifecycle = StubLifecycle(state="stopping")
        app.model_lifecycle = lifecycle
        chain = StubChain()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._optimize(client)

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(chain.generate_calls, [])
        self.assertEqual(lifecycle.calls, [("get_state", SCENE)])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_an_unknown_scene_is_not_found(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model, devices=["onnx"])
        app.model_lifecycle = StubLifecycle(unknown_scenes=True)
        chain = StubChain()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._optimize(client)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(chain.generate_calls, [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_scene_the_config_does_not_define_is_not_found(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model, devices=["onnx"])
        app.model_lifecycle = StubLifecycle()
        chain = StubChain()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._optimize(client, scene="missing")

        self.assertEqual(response.status_code, 404)
        self.assertIn("missing", response.json()["message"])
        self.assertEqual(chain.generate_calls, [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_missing_model_file_is_not_found(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model, devices=["onnx"])
        os.unlink(model["path"])
        app.model_lifecycle = StubLifecycle()
        chain = StubChain()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._optimize(client)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(chain.generate_calls, [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_an_artifact_is_generated_for_a_detector_that_adapts(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model, devices=["onnx"])
        lifecycle = StubLifecycle()
        app.model_lifecycle = lifecycle
        chain = StubChain()

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._optimize(client)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["scene"], SCENE)
        self.assertEqual(body["optimization"]["state"], "optimized")

        self.assertEqual(len(chain.generate_calls), 1)
        request = chain.generate_calls[0]
        self.assertEqual(request.model_path, model["path"])
        self.assertEqual(request.model_id, model["model_id"])
        self.assertTrue(request.auto_optimize)
        self.assertTrue(request.refresh_probes)
        self.assertEqual(chain.adopt_calls, [])
        self.assertEqual(chain.locked_calls, [])
        self.assertEqual(chain.unadapted_calls, [])
        # an export never talks to a detector or a detection queue
        self.assertEqual(lifecycle.calls, [("get_state", SCENE)])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_configured_device_keeps_priority(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model, devices=["onnx:GPU"])
        app.model_lifecycle = StubLifecycle()
        chain = StubChain(
            _status(
                state=OptimizationState.not_optimized,
                backend=None,
                backend_label=None,
                source=None,
                artifact_format=None,
                load_level=None,
                fingerprint=None,
                verification=None,
                probes=(),
                reason=(
                    "the detector device is configured explicitly (GPU), so "
                    "hardware adaptation does not intervene"
                ),
            )
        )

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._optimize(client)

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["optimization"]["state"], "not_optimized")
        self.assertEqual(chain.generate_calls, [])
        self.assertEqual(len(chain.locked_calls), 1)
        self.assertEqual(chain.locked_calls[0][1], "GPU")

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_detector_that_does_not_adapt_reports_diagnostics(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model, devices=["cpu"])
        app.model_lifecycle = StubLifecycle()
        chain = StubChain(
            _status(
                state=OptimizationState.not_optimized,
                backend=None,
                backend_label=None,
                source=None,
                artifact_format=None,
                load_level=None,
                fingerprint=None,
                verification=None,
                reason=(
                    "the cpu detector loads its model directly, so hardware "
                    "adaptation only reports diagnostics"
                ),
            )
        )

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._optimize(client)

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(chain.generate_calls, [])
        self.assertEqual(len(chain.unadapted_calls), 1)
        self.assertEqual(chain.unadapted_calls[0].type, "cpu")

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_a_disabled_switch_publishes_nothing(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(
            model,
            devices=["onnx"],
            extra={"detector_optimization": {"auto_optimize": False}},
        )
        app.model_lifecycle = StubLifecycle()
        chain = StubChain(
            _status(
                state=OptimizationState.not_optimized,
                source=None,
                artifact_format=None,
                load_level=None,
                fingerprint=None,
                verification=None,
                reason=(
                    "automatic optimization is disabled, so no artifact is exported"
                ),
            )
        )

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._optimize(client)

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(len(chain.generate_calls), 1)
        self.assertFalse(chain.generate_calls[0].auto_optimize)
        self.assertEqual(self._store().list_fingerprints(), [])

    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_an_export_that_fails_verification_is_unprocessable(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)

        app = self._scene_app(model, devices=["onnx"])
        app.model_lifecycle = StubLifecycle()
        chain = StubChain(
            _status(
                state=OptimizationState.failed,
                source=None,
                load_level=LoadLevel.original,
                reason="equivalence verification failed: output 0 differs",
                verification={"passed": False, "completed": True, "max_abs_diff": 1.0},
            )
        )

        with self._chain(chain):
            with AuthTestClient(app) as client:
                response = self._optimize(client)

        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["optimization"]["state"], "failed")
        self.assertEqual(self._store().list_fingerprints(), [])


class TestModelDeletionCleansArtifacts(_OptimizationApiTestCase):
    @unittest.skipUnless(ov is not None, "OpenVINO is not installed")
    def test_deleting_a_model_removes_its_artifacts(self):
        with AuthTestClient(self.app) as client:
            model = self._import_model(client)
            other = self._import_model(client)

        mine = self._publish_artifact(model, fingerprint="a" * 64)
        theirs = self._publish_artifact(other, fingerprint="c" * 64)

        with AuthTestClient(self.app) as client:
            response = client.delete(f"/models/{model['model_id']}")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["removed_artifacts"], [mine])
        self.assertEqual(self._store().list_fingerprints(), [theirs])
        self.assertFalse(os.path.exists(os.path.dirname(model["path"])))


class TestSwitchConfigWrite(_OptimizationApiTestCase):
    def test_only_an_admin_can_change_the_switch(self):
        config_path = os.path.join(self.root, "config.yml")

        with open(config_path, "w", encoding="utf-8") as config_file:
            ruamel.yaml.YAML().dump(self.minimal_config, config_file)

        with open(config_path, encoding="utf-8") as config_file:
            original = config_file.read()

        payload = {
            "config_data": {"detector_optimization": {"auto_optimize": False}},
            "requires_restart": 1,
        }

        with patch("myVision.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                refused = client.put(
                    "/config/set", json=payload, headers=self._viewer_headers()
                )

                with open(config_path, encoding="utf-8") as config_file:
                    after_refusal = config_file.read()

                accepted = client.put("/config/set", json=payload)

        self.assertEqual(refused.status_code, 403)
        self.assertEqual(after_refusal, original)

        self.assertEqual(accepted.status_code, 200, accepted.text)

        with open(config_path, encoding="utf-8") as config_file:
            saved = ruamel.yaml.YAML(typ="safe").load(config_file)

        self.assertEqual(saved["detector_optimization"], {"auto_optimize": False})

    def test_an_unknown_switch_option_is_rejected(self):
        config_path = os.path.join(self.root, "config.yml")

        with open(config_path, "w", encoding="utf-8") as config_file:
            ruamel.yaml.YAML().dump(self.minimal_config, config_file)

        with open(config_path, encoding="utf-8") as config_file:
            original = config_file.read()

        with patch("myVision.api.app.find_config_file", return_value=config_path):
            with AuthTestClient(self.app) as client:
                response = client.put(
                    "/config/set",
                    json={
                        "config_data": {
                            "detector_optimization": {"auto_optimise": False}
                        },
                        "requires_restart": 1,
                    },
                )

        self.assertEqual(response.status_code, 400, response.text)

        with open(config_path, encoding="utf-8") as config_file:
            self.assertEqual(config_file.read(), original)


if __name__ == "__main__":
    unittest.main()
