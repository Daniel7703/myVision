"""Tests for the detection training API endpoints."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient

from myVision.config.detection_finetune import (
    DEFAULT_ARTIFACT_MAX_BYTES,
    DEFAULT_MAX_CONCURRENT_JOBS,
    DEFAULT_MAX_WALL_CLOCK_SECONDS,
    DEFAULT_MIN_FREE_DEVICE_MEMORY_BYTES,
    DEFAULT_MIN_FREE_MEMORY_BYTES,
    DEFAULT_WORKSPACE_MAX_BYTES,
)
from myVision.detection_dataset import storage as dataset_storage
from myVision.detection_training import storage as training_storage
from myVision.detection_training.manager import TrainingManager
from myVision.models import Event
from myVision.test.detection_training_helpers import (
    DEFAULT_PLAN,
    STUB_RUNNER,
    build_dataset_version,
    make_probes,
    write_base_model,
)
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from myVision.util.builtin import load_labels

VIEWER_HEADERS = {"remote-user": "viewer", "remote-role": "viewer"}

HOLD_PLAN: dict[str, Any] = {
    "events": [{"type": "progress", "epoch": 1, "total_epochs": 2}],
    "hold_seconds": 30,
    "artifact_files": {"model.onnx": "fake-model", "labelmap.txt": "cat\n"},
}

VALID_PARAMS: dict[str, Any] = {
    "epochs": 2,
    "batch_size": 4,
    "input_size": 320,
    "learning_rate": 0.001,
}


class TestHttpDetectionTraining(BaseTestHttp):
    def setUp(self):
        super().setUp([Event])
        self._temp_dir = tempfile.TemporaryDirectory(prefix="frigate-training-http-")
        self.addCleanup(self._temp_dir.cleanup)
        self.root = os.path.realpath(self._temp_dir.name)
        self.dataset_root = os.path.join(self.root, "datasets")
        self.training_root = os.path.join(self.root, "training")
        self._use_env(dataset_storage.DATASET_DIR_ENV_VAR, self.dataset_root)
        self._use_env(training_storage.TRAINING_DIR_ENV_VAR, self.training_root)
        dataset_storage.ensure_layout()

        self.base_model = write_base_model(self.root)
        self.runner_path = os.path.join(self.root, "stub_runner.py")

        with open(self.runner_path, "w", encoding="utf-8") as handle:
            handle.write(STUB_RUNNER)

        self.plan_path = os.path.join(self.root, "plan.json")
        self.write_plan(DEFAULT_PLAN)
        self.dataset_id, self.version_id = build_dataset_version()
        self.published: list[dict[str, Any]] = []
        self.app = self._create_app()

    def _use_env(self, name: str, value: str) -> None:
        previous = os.environ.get(name)
        os.environ[name] = value

        def restore() -> None:
            if previous is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = previous

        self.addCleanup(restore)

    def write_plan(self, plan: dict[str, Any]) -> None:
        with open(self.plan_path, "w", encoding="utf-8") as handle:
            json.dump(plan, handle)

    def _create_app(self, finetune: dict | None = None):
        if finetune is not None:
            self.minimal_config["detection_finetune"] = finetune

        with patch(
            "myVision.detectors.detector_config.load_labels",
            return_value=load_labels("labelmap.txt"),
        ):
            return super().create_app()

    def command_factory(self, spec_path: str, workspace: str) -> list[str]:
        return [
            sys.executable,
            self.runner_path,
            "--spec",
            spec_path,
            "--plan",
            self.plan_path,
        ]

    def make_manager(self, app: Any, **kwargs: Any) -> TrainingManager:
        probes = kwargs.pop("probes", None) or make_probes()
        manager = TrainingManager(
            config_provider=lambda: app.frigate_config.detection_finetune,
            base_model_provider=lambda: [self.base_model],
            publisher=self.published.append,
            command_factory=self.command_factory,
            probes=probes,
            poll_interval=0.05,
            terminate_grace_seconds=2.0,
            **kwargs,
        )
        self.addCleanup(manager.wait_for_idle, 15.0)

        return manager

    @contextmanager
    def client(self, app: Any = None, *, manager: TrainingManager | None = None):
        """Yield an authenticated client with the stub manager installed."""
        target = app or self.app

        with AuthTestClient(target) as client:
            if manager is not None:
                target.state.detection_training_manager = manager

            yield client

    def submit_body(self, **overrides: Any) -> dict[str, Any]:
        body = {
            "dataset_id": self.dataset_id,
            "version_id": self.version_id,
            "base_model": self.base_model["id"],
            "params": dict(VALID_PARAMS),
        }
        body.update(overrides)

        return body

    # ---- runtime configuration ------------------------------------------

    def test_config_endpoint_returns_effective_defaults(self):
        with self.client() as client:
            response = client.get("/detection-training/config")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertEqual(
            body["config"],
            {
                "max_concurrent_jobs": DEFAULT_MAX_CONCURRENT_JOBS,
                "max_wall_clock_seconds": DEFAULT_MAX_WALL_CLOCK_SECONDS,
                "workspace_max_bytes": DEFAULT_WORKSPACE_MAX_BYTES,
                "artifact_max_bytes": DEFAULT_ARTIFACT_MAX_BYTES,
                "min_free_memory_bytes": DEFAULT_MIN_FREE_MEMORY_BYTES,
                "min_free_device_memory_bytes": DEFAULT_MIN_FREE_DEVICE_MEMORY_BYTES,
                "devices": [],
            },
        )
        self.assertEqual(body["parameter_ranges"]["epochs"], {"min": 1, "max": 1000})
        self.assertEqual(body["parameter_ranges"]["batch_size"], {"min": 1, "max": 256})
        self.assertEqual(
            body["parameter_ranges"]["input_size"],
            {"min": 32, "max": 2048, "stride": 32},
        )
        self.assertEqual(
            body["parameter_ranges"]["learning_rate"], {"min": 1e-06, "max": 1.0}
        )

    def test_config_endpoint_returns_configured_overrides(self):
        app = self._create_app(
            {
                "max_concurrent_jobs": 2,
                "max_wall_clock_seconds": 600,
                "workspace_max_bytes": 1024,
                "artifact_max_bytes": 2048,
                "devices": ["cuda:0"],
            }
        )

        with self.client(app) as client:
            config = client.get("/detection-training/config").json()["config"]

        self.assertEqual(config["max_concurrent_jobs"], 2)
        self.assertEqual(config["max_wall_clock_seconds"], 600)
        self.assertEqual(config["workspace_max_bytes"], 1024)
        self.assertEqual(config["artifact_max_bytes"], 2048)
        self.assertEqual(config["devices"], ["cuda:0"])
        self.assertEqual(config["min_free_memory_bytes"], DEFAULT_MIN_FREE_MEMORY_BYTES)

    def test_base_models_endpoint_lists_available_models(self):
        manager = self.make_manager(self.app)

        with self.client(manager=manager) as client:
            response = client.get("/detection-training/base-models")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["base_models"],
            [self.base_model],
        )

    # ---- authorization ---------------------------------------------------

    def test_unauthenticated_requests_are_rejected_and_nothing_is_written(self):
        with TestClient(self.app) as client:
            self.assertEqual(client.get("/detection-training/jobs").status_code, 403)
            self.assertEqual(client.get("/detection-training/config").status_code, 403)
            self.assertEqual(
                client.post(
                    "/detection-training/jobs", json=self.submit_body()
                ).status_code,
                403,
            )

        self.assertEqual(training_storage.list_job_ids(), [])

    def test_viewer_requests_are_rejected_and_no_job_is_created(self):
        with self.client() as client:
            attempts = [
                ("GET", "/detection-training/jobs", {}),
                ("GET", "/detection-training/config", {}),
                ("GET", "/detection-training/base-models", {}),
                ("POST", "/detection-training/jobs", {"json": self.submit_body()}),
                ("GET", "/detection-training/jobs/" + "0" * 32, {}),
                ("GET", "/detection-training/jobs/" + "0" * 32 + "/telemetry", {}),
                ("POST", "/detection-training/jobs/" + "0" * 32 + "/cancel", {}),
                ("POST", "/detection-training/jobs/" + "0" * 32 + "/retrain", {}),
                ("DELETE", "/detection-training/jobs/" + "0" * 32 + "/artifact", {}),
            ]

            for method, url, kwargs in attempts:
                with self.subTest(method=method, url=url):
                    response = client.request(
                        method, url, headers=VIEWER_HEADERS, **kwargs
                    )
                    self.assertEqual(response.status_code, 403)

        self.assertEqual(training_storage.list_job_ids(), [])

    # ---- submission ------------------------------------------------------

    def test_submitting_a_job_runs_it_and_exposes_its_history(self):
        manager = self.make_manager(self.app)

        with self.client(manager=manager) as client:
            created = client.post("/detection-training/jobs", json=self.submit_body())

            self.assertEqual(created.status_code, 201)
            job = created.json()["job"]
            self.assertEqual(job["dataset_id"], self.dataset_id)
            self.assertEqual(job["version_id"], self.version_id)
            self.assertEqual(job["submitted_by"], "admin")

            manager.wait_for_terminal(job["job_id"], 30)

            listed = client.get("/detection-training/jobs")
            self.assertEqual(
                [entry["job_id"] for entry in listed.json()["jobs"]],
                [job["job_id"]],
            )

            detail = client.get(f"/detection-training/jobs/{job['job_id']}")
            self.assertEqual(detail.status_code, 200)
            self.assertEqual(detail.json()["job"]["state"], "completed")
            self.assertEqual(detail.json()["job"]["artifact"]["format"], "onnx")

            telemetry = client.get(
                f"/detection-training/jobs/{job['job_id']}/telemetry"
            )
            self.assertEqual(telemetry.status_code, 200)
            events = telemetry.json()["events"]
            self.assertEqual([event["sequence"] for event in events], [1, 2, 3, 4])
            self.assertTrue(all(event["job_id"] == job["job_id"] for event in events))

        self.assertEqual(len(self.published), 4)

    def test_out_of_range_parameters_are_rejected_with_the_range_and_value(self):
        manager = self.make_manager(self.app)

        with self.client(manager=manager) as client:
            response = client.post(
                "/detection-training/jobs",
                json=self.submit_body(params={**VALID_PARAMS, "epochs": 0}),
            )

        self.assertEqual(response.status_code, 400)
        body = response.json()
        self.assertFalse(body["success"])
        self.assertIn("1", body["message"])
        self.assertIn("1000", body["message"])
        self.assertIn("0", body["message"])
        self.assertEqual(manager.list_jobs(), [])
        self.assertEqual(training_storage.list_job_ids(), [])

    def test_unavailable_base_model_is_rejected_without_creating_a_job(self):
        manager = self.make_manager(self.app)

        with self.client(manager=manager) as client:
            response = client.post(
                "/detection-training/jobs",
                json=self.submit_body(base_model="missing-model"),
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("missing-model", response.json()["message"])
        self.assertEqual(manager.list_jobs(), [])
        self.assertEqual(training_storage.list_job_ids(), [])

    def test_unknown_dataset_version_is_rejected_without_creating_a_job(self):
        manager = self.make_manager(self.app)

        with self.client(manager=manager) as client:
            response = client.post(
                "/detection-training/jobs",
                json=self.submit_body(version_id="does-not-exist"),
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(manager.list_jobs(), [])
        self.assertEqual(training_storage.list_job_ids(), [])

    def test_unknown_fields_in_a_submission_are_rejected(self):
        manager = self.make_manager(self.app)

        with self.client(manager=manager) as client:
            response = client.post(
                "/detection-training/jobs",
                json=self.submit_body(unexpected="value"),
            )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(manager.list_jobs(), [])

    # ---- job actions -----------------------------------------------------

    def test_cancelling_a_running_job(self):
        self.write_plan(HOLD_PLAN)
        manager = self.make_manager(self.app)

        with self.client(manager=manager) as client:
            created = client.post("/detection-training/jobs", json=self.submit_body())
            job_id = created.json()["job"]["job_id"]
            self.assertEqual(created.json()["job"]["state"], "running")

            cancelled = client.post(f"/detection-training/jobs/{job_id}/cancel")

            self.assertEqual(cancelled.status_code, 200)
            self.assertEqual(cancelled.json()["job"]["state"], "cancelled")
            self.assertEqual(cancelled.json()["job"]["cancelled_by"], "admin")

            again = client.post(f"/detection-training/jobs/{job_id}/cancel")
            self.assertEqual(again.status_code, 409)

    def test_retraining_a_finished_job_creates_a_new_job(self):
        manager = self.make_manager(self.app)

        with self.client(manager=manager) as client:
            created = client.post("/detection-training/jobs", json=self.submit_body())
            job_id = created.json()["job"]["job_id"]
            manager.wait_for_terminal(job_id, 30)

            retrained = client.post(f"/detection-training/jobs/{job_id}/retrain")

            self.assertEqual(retrained.status_code, 201)
            self.assertNotEqual(retrained.json()["job"]["job_id"], job_id)
            manager.wait_for_terminal(retrained.json()["job"]["job_id"], 30)

            original = client.get(f"/detection-training/jobs/{job_id}").json()["job"]
            self.assertEqual(original["state"], "completed")

    def test_deleting_an_artifact(self):
        manager = self.make_manager(self.app)

        with self.client(manager=manager) as client:
            created = client.post("/detection-training/jobs", json=self.submit_body())
            job_id = created.json()["job"]["job_id"]
            manager.wait_for_terminal(job_id, 30)

            deleted = client.delete(f"/detection-training/jobs/{job_id}/artifact")

            self.assertEqual(deleted.status_code, 200)
            self.assertIsNone(deleted.json()["job"]["artifact"])
            self.assertFalse(os.path.exists(training_storage.artifact_dir(job_id)))

            again = client.delete(f"/detection-training/jobs/{job_id}/artifact")
            self.assertEqual(again.status_code, 409)

    def test_unknown_jobs_are_reported_as_not_found(self):
        manager = self.make_manager(self.app)
        missing = "0" * 32

        with self.client(manager=manager) as client:
            self.assertEqual(
                client.get(f"/detection-training/jobs/{missing}").status_code, 404
            )
            self.assertEqual(
                client.get(f"/detection-training/jobs/{missing}/telemetry").status_code,
                404,
            )
            self.assertEqual(
                client.post(f"/detection-training/jobs/{missing}/cancel").status_code,
                404,
            )
            self.assertEqual(
                client.post(f"/detection-training/jobs/{missing}/retrain").status_code,
                404,
            )
            self.assertEqual(
                client.delete(
                    f"/detection-training/jobs/{missing}/artifact"
                ).status_code,
                404,
            )

    def test_an_invalid_job_id_is_rejected(self):
        manager = self.make_manager(self.app)

        with self.client(manager=manager) as client:
            response = client.get("/detection-training/jobs/not-a-job-id")

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["success"])

    def test_a_blocked_job_reports_its_preflight_diagnostics(self):
        manager = self.make_manager(
            self.app, probes=make_probes(available_modules=("onnxruntime",))
        )

        with self.client(manager=manager) as client:
            created = client.post("/detection-training/jobs", json=self.submit_body())
            job = created.json()["job"]

            self.assertEqual(created.status_code, 201)
            self.assertEqual(job["state"], "queued")
            self.assertTrue(job["blocked"])
            self.assertFalse(job["preflight_passed"])
            failed = [check for check in job["preflight"] if not check["ok"]]
            self.assertEqual([check["name"] for check in failed], ["dependencies"])
            self.assertIn("torch", failed[0]["message"])


if __name__ == "__main__":
    unittest.main()
