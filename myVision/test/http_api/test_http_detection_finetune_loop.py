"""End to end walk of the detection fine-tune loop over the HTTP API.

The walk starts with an annotated dataset, freezes a version, trains on it,
evaluates the exported artifact, publishes it and assigns it to a camera. Every
step asserts the result that an administrator can observe in the interface.
"""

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

from myVision.api import detection_models as dm
from myVision.detection_dataset import storage as dataset_storage
from myVision.detection_training import storage as training_storage
from myVision.detection_training.manager import TrainingManager
from myVision.models import Event
from myVision.test.detection_training_helpers import (
    STUB_PREDICTOR,
    directory_digest,
    make_probes,
    ov,
    png_bytes,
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

# The training subprocess of this walk reports progress and metrics and then
# exports the prepared artifact, so the job history of the interface is filled.
TELEMETRY_RUNNER = """
import json
import os
import shutil
import sys

arguments = sys.argv[1:]
spec_path = arguments[arguments.index("--spec") + 1]
source_dir = arguments[arguments.index("--source") + 1]

with open(spec_path, encoding="utf-8") as handle:
    spec = json.load(handle)

total_epochs = int(spec["params"]["epochs"])

for epoch in range(1, total_epochs + 1):
    print(
        json.dumps({"type": "progress", "epoch": epoch, "total_epochs": total_epochs}),
        flush=True,
    )
    print(
        json.dumps(
            {
                "type": "metric",
                "epoch": epoch,
                "loss": 1.0 / epoch,
                "metrics": {"val_map": 0.5 + 0.1 * epoch},
            }
        ),
        flush=True,
    )

names = []

for name in sorted(os.listdir(source_dir)):
    shutil.copyfile(
        os.path.join(source_dir, name), os.path.join(spec["artifact_dir"], name)
    )
    names.append(name)

print(json.dumps({"type": "artifact", "files": names}), flush=True)
"""


@unittest.skipIf(ov is None, "OpenVINO is not installed")
class TestHttpDetectionFinetuneLoop(BaseTestHttp):
    def setUp(self):
        super().setUp([Event])
        self._temp_dir = tempfile.TemporaryDirectory(prefix="frigate-finetune-loop-")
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

        self.runner_path = os.path.join(self.root, "telemetry_runner.py")
        with open(self.runner_path, "w", encoding="utf-8") as handle:
            handle.write(TELEMETRY_RUNNER)

        self.predictor_path = os.path.join(self.root, "stub_predictor.py")
        with open(self.predictor_path, "w", encoding="utf-8") as handle:
            handle.write(STUB_PREDICTOR)

        self.prediction_plan_path = os.path.join(self.root, "prediction-plan.json")
        with open(self.prediction_plan_path, "w", encoding="utf-8") as handle:
            json.dump(self.prediction_plan(), handle)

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

    @staticmethod
    def prediction_plan() -> dict[str, Any]:
        """One matching box per image and one extra wrong box on the second."""
        return {
            "predictions": {
                "0": [{"label": "cat", "score": 0.9, "box": [10, 12, 40, 30]}],
                "1": [
                    {"label": "cat", "score": 0.8, "box": [10, 12, 40, 30]},
                    {"label": "cat", "score": 0.7, "box": [44, 34, 60, 44]},
                ],
            }
        }

    def command_factory(self, spec_path: str, workspace: str) -> list[str]:
        return [
            sys.executable,
            self.runner_path,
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
            command_factory=self.command_factory,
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

    # ---- the walk -------------------------------------------------------

    def test_the_loop_runs_from_annotation_to_camera_assignment(self):
        with self.client() as client:
            # 1. A dataset with a label, two uploaded images and manual boxes.
            dataset = client.post(
                "/detection-datasets", json={"name": "Loop", "description": "walk"}
            ).json()["dataset"]
            dataset_id = dataset["dataset_id"]

            label = client.post(
                f"/detection-datasets/{dataset_id}/labels", json={"name": "cat"}
            ).json()["label"]
            label_id = label["label_id"]

            image_ids: list[str] = []

            for index in range(2):
                uploaded = client.post(
                    f"/detection-datasets/{dataset_id}/images/upload",
                    files={
                        "file": (
                            f"frame-{index}.png",
                            png_bytes(value=40 + index),
                            "image/png",
                        )
                    },
                )
                self.assertEqual(uploaded.status_code, 201, uploaded.text)
                image = uploaded.json()["image"]
                self.assertEqual(image["source"]["type"], "upload")
                self.assertEqual(image["source"]["upload_name"], f"frame-{index}.png")
                image_ids.append(image["image_id"])

                annotated = client.post(
                    f"/detection-datasets/{dataset_id}/images/"
                    f"{image['image_id']}/annotations",
                    json={
                        "label_id": label_id,
                        "x1": 10,
                        "y1": 12,
                        "x2": 40,
                        "y2": 30,
                        "source": "manual",
                    },
                )
                self.assertEqual(annotated.status_code, 201, annotated.text)
                self.assertEqual(annotated.json()["annotation"]["source"], "manual")

            stats = client.get(f"/detection-datasets/{dataset_id}/stats").json()[
                "stats"
            ]
            self.assertEqual(stats["image_count"], 2)
            self.assertEqual(stats["annotation_count"], 2)
            self.assertEqual(
                [
                    (entry["name"], entry["annotation_count"])
                    for entry in stats["labels"]
                ],
                [("cat", 2)],
            )

            # 2. An immutable version that later edits do not change.
            version = client.post(
                f"/detection-datasets/{dataset_id}/versions", json={"name": "v1"}
            ).json()["version"]
            version_id = version["version_id"]
            self.assertEqual(version["image_count"], 2)
            self.assertEqual(version["annotation_count"], 2)

            extra = client.post(
                f"/detection-datasets/{dataset_id}/images/upload",
                files={"file": ("extra.png", png_bytes(value=90), "image/png")},
            ).json()["image"]
            client.post(
                f"/detection-datasets/{dataset_id}/images/{extra['image_id']}"
                "/annotations",
                json={"label_id": label_id, "x1": 2, "y1": 2, "x2": 20, "y2": 20},
            )

            frozen = client.get(
                f"/detection-datasets/{dataset_id}/versions/{version_id}"
            ).json()
            current = client.get(f"/detection-datasets/{dataset_id}/stats").json()[
                "stats"
            ]
            self.assertEqual(frozen["version"]["image_count"], 2)
            self.assertEqual(frozen["version"]["annotation_count"], 2)
            self.assertEqual(len(frozen["images"]), 2)
            self.assertEqual(current["image_count"], 3)
            self.assertEqual(current["annotation_count"], 3)

            split = client.get(
                f"/detection-datasets/{dataset_id}/versions/{version_id}/split",
                params={"ratio": 0.5},
            ).json()["split"]
            self.assertEqual(len(split["train"]) + len(split["val"]), 2)
            self.assertEqual(sorted(split["train"] + split["val"]), sorted(image_ids))

            # 3. A training job on the version that reaches its terminal state.
            submitted = client.post(
                "/detection-training/jobs",
                json={
                    "dataset_id": dataset_id,
                    "version_id": version_id,
                    "base_model": self.base_model["id"],
                    "params": dict(VALID_PARAMS),
                },
            )
            self.assertEqual(submitted.status_code, 201, submitted.text)
            job_id = submitted.json()["job"]["job_id"]

            terminal = self.manager.wait_for_terminal(job_id, 30)
            self.assertEqual(terminal.state, "completed")

            job = client.get(f"/detection-training/jobs/{job_id}").json()["job"]
            self.assertEqual(job["state"], "completed")
            self.assertTrue(job["preflight_passed"])
            self.assertTrue(job["ended_at"])
            self.assertEqual(job["artifact"]["base_model"]["id"], self.base_model["id"])
            self.assertEqual(job["artifact"]["dataset_id"], dataset_id)
            self.assertEqual(job["artifact"]["version_id"], version_id)
            digest = job["artifact"]["digest"]

            telemetry = client.get(
                f"/detection-training/jobs/{job_id}/telemetry"
            ).json()["events"]
            self.assertEqual([event["job_id"] for event in telemetry], [job_id] * 4)
            self.assertEqual(
                [event["type"] for event in telemetry],
                ["progress", "metric", "progress", "metric"],
            )
            self.assertEqual([event["sequence"] for event in telemetry], [1, 2, 3, 4])
            self.assertEqual(telemetry[-1]["epoch"], 2)
            self.assertEqual(telemetry[-1]["total_epochs"], 2)

            # 4. An evaluation report of that artifact, dataset left untouched.
            dataset_before = directory_digest(self.dataset_root)
            evaluation = client.post(
                f"/detection-training/jobs/{job_id}/evaluations",
                json={"confidence_threshold": 0.5, "iou_threshold": 0.5},
            )
            self.assertEqual(evaluation.status_code, 201, evaluation.text)
            report = evaluation.json()["evaluation"]
            self.assertEqual(report["job_id"], job_id)
            self.assertEqual(report["artifact_digest"], digest)
            self.assertEqual(report["version_id"], version_id)
            self.assertEqual(report["report"]["classes"], ["cat"])

            overall = report["report"]["overall"]["micro"]
            self.assertEqual(overall["true_positives"], 2)
            self.assertEqual(overall["false_positives"], 1)
            self.assertEqual(overall["false_negatives"], 0)
            self.assertEqual(directory_digest(self.dataset_root), dataset_before)

            # 5. Go-live through the model manager validation.
            published = client.post(
                f"/models/training-artifacts/{job_id}/publish",
                json={"report_id": report["report_id"]},
            )
            self.assertEqual(published.status_code, 201, published.text)
            model = published.json()["model"]
            self.assertEqual(model["origin"], "trained")
            self.assertEqual(model["source"], "trained")
            self.assertEqual(model["license"], "unspecified")
            self.assertEqual(model["training"]["job_id"], job_id)
            self.assertEqual(model["training"]["base_model"], self.base_model["name"])
            self.assertEqual(model["training"]["dataset_id"], dataset_id)
            self.assertEqual(model["training"]["dataset_version"], "v1")
            self.assertEqual(
                model["training"]["evaluation_report_id"], report["report_id"]
            )

            catalog = client.get("/models", headers=VIEWER_HEADERS).json()
            self.assertEqual(
                [entry["model_id"] for entry in catalog], [model["model_id"]]
            )
            self.assertEqual(catalog[0]["origin"], "trained")
            self.assertEqual(catalog[0]["training"]["job_id"], job_id)

            with open(
                os.path.join(os.path.dirname(model["path"]), "metadata.json"),
                encoding="utf-8",
            ) as handle:
                metadata = json.load(handle)

            self.assertEqual(metadata["source"], "trained")
            self.assertEqual(metadata["training"]["artifact_digest"], digest)

            # 6. Assignment to one camera through the existing configuration flow.
            config_path = os.path.join(self.root, "config.yml")

            with open(config_path, "w", encoding="utf-8") as config_file:
                ruamel.yaml.YAML().dump(self.minimal_config, config_file)

            with patch("myVision.api.app.find_config_file", return_value=config_path):
                assigned = client.put(
                    "/config/set",
                    json={
                        "config_data": {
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
                        "replace_paths": ["models"],
                        "requires_restart": 1,
                    },
                )

            self.assertEqual(assigned.status_code, 200, assigned.text)
            self.assertIn("restart", assigned.json()["message"])

            with open(config_path, encoding="utf-8") as config_file:
                saved = ruamel.yaml.YAML(typ="safe").load(config_file)

            self.assertEqual(saved["models"][0]["path"], model["path"])
            self.assertEqual(
                saved["cameras"]["front_door"]["detect"]["scene"], "trained"
            )

            # The running detection configuration is unchanged before the restart.
            self.assertFalse(
                any(
                    getattr(configured, "path", None) == model["path"]
                    for configured in self.app.frigate_config.models
                )
            )

            # 7. A referenced model is protected from deletion.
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

            with AuthTestClient(scene_app) as scene_client:
                listed = scene_client.get("/models", headers=VIEWER_HEADERS)
                blocked = scene_client.delete(f"/models/{model['model_id']}")

            self.assertEqual(listed.status_code, 200, listed.text)
            self.assertTrue(listed.json()[0]["configured"])
            self.assertEqual(listed.json()[0]["referenced_by"], ["front_door"])
            self.assertEqual(blocked.status_code, 409, blocked.text)
            self.assertTrue(os.path.isdir(os.path.dirname(model["path"])))

    def test_a_viewer_cannot_walk_the_loop(self):
        with self.client() as client:
            attempts = [
                ("GET", "/detection-datasets"),
                ("POST", "/detection-datasets"),
                ("GET", "/detection-training/jobs"),
                ("POST", "/detection-training/jobs"),
            ]

            for method, url in attempts:
                with self.subTest(method=method, url=url):
                    response = client.request(
                        method,
                        url,
                        headers=VIEWER_HEADERS,
                        json={"name": "x"} if method == "POST" else None,
                    )
                    self.assertEqual(response.status_code, 403)

        self.assertEqual(self.manager.list_jobs(), [])


if __name__ == "__main__":
    unittest.main()
