"""Tests for the evaluation gate and the go-live of a training artifact."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

import ruamel.yaml
from fastapi.testclient import TestClient

from myVision.api import detection_models as dm
from myVision.detection_dataset import storage as dataset_storage
from myVision.detection_dataset import store as dataset_store
from myVision.detection_training import storage as training_storage
from myVision.detection_training.manager import TrainingManager
from myVision.models import Event
from myVision.test.detection_training_helpers import (
    ARTIFACT_RUNNER,
    STUB_PREDICTOR,
    build_dataset_version,
    directory_digest,
    make_probes,
    ov,
    write_base_model,
    write_openvino_ir,
)
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

VIEWER_HEADERS = {"remote-user": "viewer", "remote-role": "viewer"}

VALID_PARAMS: dict[str, Any] = {
    "epochs": 2,
    "batch_size": 4,
    "input_size": 320,
    "learning_rate": 0.001,
}


@unittest.skipIf(ov is None, "OpenVINO is not installed")
class TestHttpDetectionTrainingPublish(BaseTestHttp):
    def setUp(self):
        super().setUp([Event])
        self._temp_dir = tempfile.TemporaryDirectory(prefix="frigate-publish-http-")
        self.addCleanup(self._temp_dir.cleanup)
        self.root = os.path.realpath(self._temp_dir.name)
        self.cache_root = os.path.join(self.root, "model-cache")
        self.dataset_root = os.path.join(self.root, "datasets")
        self.training_root = os.path.join(self.root, "training")
        os.makedirs(self.cache_root)
        self._use_env(dataset_storage.DATASET_DIR_ENV_VAR, self.dataset_root)
        self._use_env(training_storage.TRAINING_DIR_ENV_VAR, self.training_root)
        dataset_storage.ensure_layout()

        self.cache_patch = patch.object(dm, "MODEL_CACHE_DIR", self.cache_root)
        self.cache_patch.start()
        self.addCleanup(self.cache_patch.stop)

        self.config_cache_patch = patch(
            "myVision.config.config.MODEL_CACHE_DIR", self.cache_root
        )
        self.config_cache_patch.start()
        self.addCleanup(self.config_cache_patch.stop)

        self.label_patch = patch(
            "myVision.detectors.detector_config.load_labels", return_value={}
        )
        self.label_patch.start()
        self.addCleanup(self.label_patch.stop)

        self.base_model = write_base_model(self.root)
        self.source_dir = os.path.join(self.root, "artifact-source")
        os.makedirs(self.source_dir)
        write_openvino_ir(self.source_dir)

        with open(
            os.path.join(self.source_dir, "labelmap.txt"), "w", encoding="utf-8"
        ) as handle:
            handle.write("cat\n")

        self.artifact_runner_path = os.path.join(self.root, "artifact_runner.py")
        with open(self.artifact_runner_path, "w", encoding="utf-8") as handle:
            handle.write(ARTIFACT_RUNNER)

        self.predictor_path = os.path.join(self.root, "stub_predictor.py")
        with open(self.predictor_path, "w", encoding="utf-8") as handle:
            handle.write(STUB_PREDICTOR)

        self.prediction_plan_path = os.path.join(self.root, "prediction-plan.json")
        self.write_prediction_plan({"predictions": {}})

        self.dataset_id, self.version_id = build_dataset_version()
        self.minimal_config["cameras"]["back_yard"] = {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.2:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 720, "width": 1280, "fps": 5},
        }
        self.app = self.create_app(enforce_default_admin=True)
        self.manager = self.make_manager(self.app)

    def _use_env(self, name: str, value: str) -> None:
        previous = os.environ.get(name)
        os.environ[name] = value

        def restore() -> None:
            if previous is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = previous

        self.addCleanup(restore)

    # ---- fixtures -------------------------------------------------------

    @property
    def imported_root(self) -> str:
        return os.path.join(self.cache_root, "imported")

    def write_prediction_plan(self, plan: dict[str, Any]) -> None:
        with open(self.prediction_plan_path, "w", encoding="utf-8") as handle:
            json.dump(plan, handle)

    def artifact_command_factory(self, spec_path: str, workspace: str) -> list[str]:
        return [
            sys.executable,
            self.artifact_runner_path,
            "--spec",
            spec_path,
            "--source",
            self.source_dir,
        ]

    def prediction_command_factory(self, spec_path: str, output_path: str) -> list[str]:
        return [
            sys.executable,
            self.predictor_path,
            "--spec",
            spec_path,
            "--output",
            output_path,
            "--plan",
            self.prediction_plan_path,
        ]

    def make_manager(self, app: Any) -> TrainingManager:
        manager = TrainingManager(
            config_provider=lambda: app.frigate_config.detection_finetune,
            base_model_provider=lambda: [self.base_model],
            command_factory=self.artifact_command_factory,
            evaluation_command_factory=self.prediction_command_factory,
            probes=make_probes(),
            poll_interval=0.05,
            terminate_grace_seconds=2.0,
        )
        self.addCleanup(manager.wait_for_idle, 15.0)

        return manager

    @contextmanager
    def client(self):
        """Yield an authenticated client that uses the stub training manager."""
        with AuthTestClient(self.app) as client:
            # The application lifespan builds its own manager on startup, so the
            # stub is installed once the application is running.
            self.app.state.detection_training_manager = self.manager

            yield client

    def submit_body(self) -> dict[str, Any]:
        return {
            "dataset_id": self.dataset_id,
            "version_id": self.version_id,
            "base_model": self.base_model["id"],
            "params": dict(VALID_PARAMS),
        }

    def run_job(self, client: AuthTestClient, manager: TrainingManager) -> str:
        created = client.post("/detection-training/jobs", json=self.submit_body())
        self.assertEqual(created.status_code, 201, created.text)
        job_id = created.json()["job"]["job_id"]
        job = manager.wait_for_terminal(job_id, 30)
        self.assertEqual(job.state, "completed")

        return job_id

    def evaluate(self, client: AuthTestClient, job_id: str) -> dict[str, Any]:
        response = client.post(
            f"/detection-training/jobs/{job_id}/evaluations", json={}
        )
        self.assertEqual(response.status_code, 201, response.text)

        return response.json()["evaluation"]

    def publish(self, client: AuthTestClient, job_id: str, report_id: Any) -> Any:
        return client.post(
            f"/models/training-artifacts/{job_id}/publish",
            json={"report_id": report_id},
        )

    def assert_nothing_was_published(self) -> None:
        names = (
            os.listdir(self.imported_root) if os.path.isdir(self.imported_root) else []
        )
        self.assertEqual(names, [])

    # ---- authorization --------------------------------------------------

    def test_a_viewer_cannot_evaluate_or_publish(self):
        with self.client() as client:
            job_id = self.run_job(client, self.manager)

            attempts = [
                (
                    "POST",
                    f"/detection-training/jobs/{job_id}/evaluations",
                    {"json": {}},
                ),
                ("GET", f"/detection-training/jobs/{job_id}/evaluations", {}),
                (
                    "POST",
                    f"/models/training-artifacts/{job_id}/publish",
                    {"json": {"report_id": "b" * 32}},
                ),
            ]

            for method, url, kwargs in attempts:
                with self.subTest(method=method, url=url):
                    response = client.request(
                        method, url, headers=VIEWER_HEADERS, **kwargs
                    )
                    self.assertEqual(response.status_code, 403)

        self.assertEqual(self.manager.evaluations(job_id), [])
        self.assert_nothing_was_published()

    def test_an_unauthenticated_request_cannot_publish(self):
        with TestClient(self.app) as client:
            response = client.post(
                f"/models/training-artifacts/{'a' * 32}/publish",
                json={"report_id": "b" * 32},
            )

        self.assertEqual(response.status_code, 403)
        self.assert_nothing_was_published()

    # ---- the evaluation gate --------------------------------------------

    def test_an_evaluation_report_is_stored_and_readable(self):
        with self.client() as client:
            job_id = self.run_job(client, self.manager)
            evaluation = self.evaluate(client, job_id)

            listed = client.get(f"/detection-training/jobs/{job_id}/evaluations")
            single = client.get(
                f"/detection-training/jobs/{job_id}/evaluations/"
                f"{evaluation['report_id']}"
            )
            missing_job = client.get(f"/detection-training/jobs/{'f' * 32}/evaluations")
            missing_report = client.get(
                f"/detection-training/jobs/{job_id}/evaluations/{'f' * 32}"
            )

        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json()["evaluations"], [evaluation])
        self.assertEqual(single.status_code, 200)
        self.assertEqual(single.json()["evaluation"], evaluation)
        self.assertEqual(missing_job.status_code, 404)
        self.assertEqual(missing_report.status_code, 404)
        self.assertEqual(evaluation["job_id"], job_id)
        self.assertEqual(evaluation["dataset_id"], self.dataset_id)
        self.assertEqual(evaluation["report"]["classes"], ["cat"])

    def test_an_evaluation_leaves_the_dataset_and_its_images_unchanged(self):
        before = directory_digest(self.dataset_root)
        version_before = dataset_store.load_version(self.dataset_id, self.version_id)

        with self.client() as client:
            job_id = self.run_job(client, self.manager)
            self.evaluate(client, job_id)

        version_after = dataset_store.load_version(self.dataset_id, self.version_id)

        self.assertEqual(directory_digest(self.dataset_root), before)
        self.assertEqual(version_after.to_dict(), version_before.to_dict())

    def test_publishing_without_an_evaluation_report_is_rejected(self):
        with self.client() as client:
            job_id = self.run_job(client, self.manager)
            response = self.publish(client, job_id, None)

        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("evaluation", response.json()["message"].lower())
        self.assert_nothing_was_published()

    def test_publishing_with_an_unknown_report_is_rejected(self):
        with self.client() as client:
            job_id = self.run_job(client, self.manager)
            response = self.publish(client, job_id, "f" * 32)

        self.assertEqual(response.status_code, 404, response.text)
        self.assert_nothing_was_published()

    def test_publishing_with_a_report_of_another_artifact_is_rejected(self):
        with self.client() as client:
            job_id = self.run_job(client, self.manager)
            evaluation = self.evaluate(client, job_id)

        report_path = training_storage.evaluation_report_file(
            job_id, evaluation["report_id"]
        )

        with open(report_path, encoding="utf-8") as handle:
            document = json.load(handle)

        document["artifact_digest"] = "0" * 64

        with open(report_path, "w", encoding="utf-8") as handle:
            json.dump(document, handle)

        with self.client() as client:
            response = self.publish(client, job_id, evaluation["report_id"])

        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("does not match", response.json()["message"])
        self.assert_nothing_was_published()

    # ---- go-live --------------------------------------------------------

    def test_a_finished_job_is_published_with_its_training_information(self):
        with self.client() as client:
            job_id = self.run_job(client, self.manager)
            evaluation = self.evaluate(client, job_id)
            response = self.publish(client, job_id, evaluation["report_id"])
            listed = client.get("/models", headers=VIEWER_HEADERS)

        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertTrue(body["success"])

        model = body["model"]
        self.assertEqual(model["origin"], "trained")
        self.assertEqual(model["source"], "trained")
        self.assertEqual(model["license"], "unspecified")
        self.assertTrue(os.path.isfile(model["path"]))
        self.assertEqual(model["training"]["job_id"], job_id)
        self.assertEqual(model["training"]["base_model"], "base.onnx")
        self.assertEqual(model["training"]["dataset_id"], self.dataset_id)
        self.assertEqual(model["training"]["dataset_version"], "v1")
        self.assertEqual(
            model["training"]["evaluation_report_id"], evaluation["report_id"]
        )
        self.assertEqual(model["training"]["published_by"], "admin")

        self.assertEqual(listed.status_code, 200)
        self.assertEqual(
            [entry["model_id"] for entry in listed.json()], [model["model_id"]]
        )

        asset_dir = os.path.dirname(model["path"])
        self.assertEqual(
            sorted(os.listdir(asset_dir)),
            ["labelmap.txt", "metadata.json", "model.bin", "model.xml"],
        )

    def test_an_abandoned_artifact_can_be_deleted_and_frees_its_space(self):
        with self.client() as client:
            job_id = self.run_job(client, self.manager)
            artifact_dir = training_storage.artifact_dir(job_id)
            self.assertTrue(os.path.isdir(artifact_dir))

            deleted = client.delete(f"/detection-training/jobs/{job_id}/artifact")
            job = client.get(f"/detection-training/jobs/{job_id}").json()["job"]
            published = self.publish(client, job_id, "b" * 32)

        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertFalse(os.path.exists(artifact_dir))
        self.assertIsNone(job["artifact"])
        self.assertTrue(job["artifact_deleted_at"])
        self.assertEqual(job["state"], "completed")
        self.assertEqual(published.status_code, 409, published.text)
        self.assert_nothing_was_published()

    # ---- deletion and assignment ----------------------------------------

    def publish_model(self) -> dict[str, Any]:
        with self.client() as client:
            job_id = self.run_job(client, self.manager)
            evaluation = self.evaluate(client, job_id)
            response = self.publish(client, job_id, evaluation["report_id"])

        self.assertEqual(response.status_code, 201, response.text)

        return response.json()["model"]

    def test_a_published_model_can_be_deleted_when_no_scene_uses_it(self):
        model = self.publish_model()
        dataset_before = directory_digest(self.dataset_root)
        job_before = {
            job_id: directory_digest(os.path.join(self.training_root, "jobs", job_id))
            for job_id in training_storage.list_job_ids()
        }

        with self.client() as client:
            deleted = client.delete(f"/models/{model['model_id']}")
            listed = client.get("/models", headers=VIEWER_HEADERS)

        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(listed.json(), [])
        self.assertFalse(os.path.exists(os.path.dirname(model["path"])))
        self.assertEqual(directory_digest(self.dataset_root), dataset_before)
        self.assertEqual(
            {
                job_id: directory_digest(
                    os.path.join(self.training_root, "jobs", job_id)
                )
                for job_id in training_storage.list_job_ids()
            },
            job_before,
        )

    def test_a_published_model_in_use_cannot_be_deleted(self):
        model = self.publish_model()
        self.minimal_config["models"] = [
            {
                "scene": "trained",
                "path": model["path"],
                "devices": ["cpu"],
                "width": 64,
                "height": 64,
            },
            {"scene": "default", "devices": ["cpu"]},
        ]
        self.minimal_config["cameras"]["front_door"]["detect"]["scene"] = "trained"
        scene_app = self.create_app(enforce_default_admin=True)

        with AuthTestClient(scene_app) as client:
            listed = client.get("/models", headers=VIEWER_HEADERS)
            response = client.delete(f"/models/{model['model_id']}")

        self.assertEqual(listed.status_code, 200, listed.text)
        entry = listed.json()[0]
        self.assertTrue(entry["configured"])
        self.assertEqual(entry["configured_scenes"], ["trained"])
        self.assertEqual(entry["referenced_by"], ["front_door"])
        self.assertEqual(response.status_code, 409, response.text)
        self.assertTrue(os.path.isdir(os.path.dirname(model["path"])))

    def _config_set(self, client: AuthTestClient, config_data: dict[str, Any]) -> Any:
        config_path = os.path.join(self.root, "config.yml")

        with open(config_path, "w", encoding="utf-8") as config_file:
            ruamel.yaml.YAML().dump(self.minimal_config, config_file)

        with patch("myVision.api.app.find_config_file", return_value=config_path):
            response = client.put(
                "/config/set",
                json={
                    "config_data": config_data,
                    "replace_paths": ["models"],
                    "requires_restart": 1,
                },
            )

        with open(config_path, encoding="utf-8") as config_file:
            saved = ruamel.yaml.YAML(typ="safe").load(config_file)

        return response, saved

    def test_a_published_model_can_become_the_default_model(self):
        model = self.publish_model()

        with self.client() as client:
            response, saved = self._config_set(
                client,
                {
                    "models": [
                        {
                            "path": model["path"],
                            "devices": ["cpu"],
                            "width": 64,
                            "height": 64,
                        }
                    ]
                },
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("restart", response.json()["message"])
        self.assertEqual(saved["models"][0]["path"], model["path"])
        self.assertEqual(saved["models"][0].get("scene", "default"), "default")

        # The running detection configuration is untouched until the restart.
        self.assertFalse(
            any(
                getattr(configured, "path", None) == model["path"]
                for configured in self.app.frigate_config.models
            )
        )

    def test_a_published_model_can_be_assigned_to_one_camera(self):
        model = self.publish_model()

        with self.client() as client:
            response, saved = self._config_set(
                client,
                {
                    "models": [
                        {
                            "scene": "trained",
                            "path": model["path"],
                            "devices": ["cpu"],
                            "width": 64,
                            "height": 64,
                        },
                        {"scene": "default", "devices": ["cpu"]},
                    ],
                    "cameras": {"front_door": {"detect": {"scene": "trained"}}},
                },
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("restart", response.json()["message"])
        self.assertEqual(saved["models"][0]["scene"], "trained")
        self.assertEqual(saved["cameras"]["front_door"]["detect"]["scene"], "trained")
        self.assertNotIn("scene", saved["cameras"]["back_yard"].get("detect", {}) or {})


if __name__ == "__main__":
    unittest.main()
