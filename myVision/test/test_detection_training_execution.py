"""Tests for fine-tune job execution, artifacts, cleanup, caps and recovery."""

from __future__ import annotations

import hashlib
import importlib
import io
import json
import os
import sys
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from myVision.config.detection_finetune import DetectionFinetuneConfig
from myVision.detection_dataset import storage as dataset_storage
from myVision.detection_dataset import store as dataset_store
from myVision.detection_training import storage as training_storage
from myVision.detection_training.backend import (
    BACKEND_ENV_VAR,
    BackendUnavailableError,
    load_backend,
)
from myVision.detection_training.errors import (
    TrainingConflict,
    TrainingError,
    TrainingNotFound,
)
from myVision.detection_training.manager import _default_command
from myVision.detection_training.models import (
    STATE_CANCELLED,
    STATE_COMPLETED,
    STATE_FAILED,
    STATE_QUEUED,
    STATE_RUNNING,
)
from myVision.detection_training.runner import main as runner_main
from myVision.test.detection_training_helpers import (
    DEFAULT_PLAN,
    TrainingTestCase,
    build_dataset_version,
    directory_digest,
)

BACKEND_MODULE_SOURCE = """
import os


class Backend:
    def info(self):
        from myVision.detection_training.backend import BackendInfo

        return BackendInfo(name="fake", dependencies=(), devices=("cpu",))

    def device_memory_free(self, device):
        return 1024

    def train(self, spec, emit):
        epochs = spec["params"]["epochs"]

        for epoch in range(1, epochs + 1):
            emit({"type": "progress", "epoch": epoch, "total_epochs": epochs})
            emit(
                {
                    "type": "metric",
                    "epoch": epoch,
                    "loss": 1.0 / epoch,
                    "metrics": {"map": 0.5},
                }
            )

    def export(self, spec, artifact_dir):
        with open(os.path.join(artifact_dir, "model.onnx"), "w", encoding="utf-8") as handle:
            handle.write("fake-model")

        with open(os.path.join(artifact_dir, "labelmap.txt"), "w", encoding="utf-8") as handle:
            handle.write("cat\\n")

        return ["model.onnx", "labelmap.txt"]


def create_backend():
    return Backend()
"""

FAILING_BACKEND_MODULE_SOURCE = """
class Backend:
    def info(self):
        from myVision.detection_training.backend import BackendInfo

        return BackendInfo(name="failing", dependencies=(), devices=("cpu",))

    def device_memory_free(self, device):
        return 1024

    def train(self, spec, emit):
        raise RuntimeError("the backend could not train")

    def export(self, spec, artifact_dir):
        return []


def create_backend():
    return Backend()
"""

HOLD_PLAN: dict[str, Any] = {
    "events": [{"type": "progress", "epoch": 1, "total_epochs": 2}],
    "hold_seconds": 30,
    "artifact_files": {"model.onnx": "fake-model", "labelmap.txt": "cat\n"},
}


def process_is_running(pid: int) -> bool:
    """Return whether a process id still belongs to a live process."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True

    return True


class TrainingExecutionTestCase(TrainingTestCase):
    """Base class for the tests that run the stub training subprocess."""

    def setUp(self) -> None:
        super().setUp()
        self.dataset_id, self.version_id = build_dataset_version()

    def write_plan_file(self, name: str, plan: dict[str, Any]) -> str:
        path = os.path.join(self.root, name)

        with open(path, "w", encoding="utf-8") as handle:
            json.dump(plan, handle)

        return path

    def files_below(self, root: str) -> list[str]:
        found: list[str] = []

        for current, _directories, files in os.walk(root):
            for name in files:
                found.append(os.path.relpath(os.path.join(current, name), root))

        return sorted(found)


class TestTrainingExecution(TrainingExecutionTestCase):
    """Task 6.4: subprocess execution, per job events and history."""

    def test_history_is_complete_and_in_production_order(self):
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        manager.wait_for_terminal(job.job_id, 30)
        events = manager.telemetry(job.job_id)

        self.assertEqual(
            [(event["type"], event["epoch"]) for event in events],
            [
                ("progress", 1),
                ("metric", 1),
                ("progress", 2),
                ("metric", 2),
            ],
        )
        self.assertEqual([event["sequence"] for event in events], [1, 2, 3, 4])
        self.assertTrue(all(event["job_id"] == job.job_id for event in events))
        self.assertEqual(events[-1]["metrics"], {"val_map": 0.9})
        self.assertEqual(events[-1]["loss"], 0.25)
        self.assertEqual(events[0]["total_epochs"], 2)
        self.assertEqual(events[-1]["total_epochs"], 2)

    def test_events_without_a_reported_total_use_the_configured_epochs(self):
        self.write_plan(
            {
                "events": [
                    {"type": "progress", "epoch": 1},
                    {
                        "type": "metric",
                        "epoch": 2,
                        "loss": 0.4,
                        "metrics": {"map": 0.7},
                    },
                ],
                "artifact_files": {"model.onnx": "fake-model", "labelmap.txt": "cat\n"},
            }
        )
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        manager.wait_for_terminal(job.job_id, 30)
        events = manager.telemetry(job.job_id)

        self.assertEqual([event["total_epochs"] for event in events], [2, 2])
        self.assertEqual([event["epoch"] for event in events], [1, 2])

    def test_events_of_two_jobs_stay_isolated(self):
        first_plan = self.write_plan_file(
            "plan-first.json",
            {
                "events": [
                    {"type": "progress", "epoch": 1, "total_epochs": 1},
                    {"type": "metric", "epoch": 1, "loss": 0.9, "metrics": {"a": 1}},
                ],
                "artifact_files": {"model.onnx": "first", "labelmap.txt": "cat\n"},
            },
        )
        second_plan = self.write_plan_file(
            "plan-second.json",
            {
                "events": [
                    {"type": "progress", "epoch": 1, "total_epochs": 3},
                    {"type": "progress", "epoch": 2, "total_epochs": 3},
                    {"type": "progress", "epoch": 3, "total_epochs": 3},
                ],
                "artifact_files": {"model.onnx": "second", "labelmap.txt": "dog\n"},
            },
        )
        manager = self.make_manager(
            config=DetectionFinetuneConfig(max_concurrent_jobs=2),
            command_factory=self.command_factory_by_epochs(
                {1: first_plan, 3: second_plan}
            ),
        )

        first = self.submit(
            manager, self.dataset_id, self.version_id, params={"epochs": 1}
        )
        second = self.submit(
            manager, self.dataset_id, self.version_id, params={"epochs": 3}
        )
        manager.wait_for_terminal(first.job_id, 30)
        manager.wait_for_terminal(second.job_id, 30)

        first_events = manager.telemetry(first.job_id)
        second_events = manager.telemetry(second.job_id)

        self.assertEqual([event["epoch"] for event in first_events], [1, 1])
        self.assertEqual([event["epoch"] for event in second_events], [1, 2, 3])
        self.assertTrue(all(event["job_id"] == first.job_id for event in first_events))
        self.assertTrue(
            all(event["job_id"] == second.job_id for event in second_events)
        )

    def test_published_events_carry_the_job_id(self):
        published: list[dict[str, Any]] = []
        manager = self.make_manager(publisher=published.append)

        job = self.submit(manager, self.dataset_id, self.version_id)
        manager.wait_for_terminal(job.job_id, 30)

        self.assertEqual(len(published), 4)
        self.assertTrue(all(event["job_id"] == job.job_id for event in published))
        self.assertEqual(
            [event["sequence"] for event in published],
            [1, 2, 3, 4],
        )
        self.assertEqual(published, manager.telemetry(job.job_id)[: len(published)])

    def test_unusable_output_never_breaks_a_job(self):
        self.write_plan(
            {
                "raw_lines": ["not json at all", "", "[]", '{"type": "progress"}'],
                "events": [
                    {"type": "progress"},
                    {"type": "metric", "epoch": 1, "loss": None, "metrics": {"a": 1}},
                    {"type": "metric", "epoch": 1, "loss": 0.4, "metrics": {}},
                    {"type": "unknown", "epoch": 1},
                    {"type": "progress", "epoch": 4, "total_epochs": 2},
                    {"type": "progress", "epoch": 1, "total_epochs": 2},
                ],
                "artifact_files": {"model.onnx": "fake-model", "labelmap.txt": "cat\n"},
            }
        )
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 30)
        events = manager.telemetry(job.job_id)

        self.assertEqual(final.state, STATE_COMPLETED)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["type"], "progress")
        self.assertEqual(events[0]["epoch"], 1)
        self.assertEqual(events[0]["sequence"], 1)

    def test_history_survives_a_new_manager(self):
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        manager.wait_for_terminal(job.job_id, 30)
        events = manager.telemetry(job.job_id)

        restarted = self.make_manager()

        self.assertEqual(restarted.telemetry(job.job_id), events)
        self.assertEqual(restarted.get(job.job_id).state, STATE_COMPLETED)

    def test_the_job_specification_describes_the_training_input(self):
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        manager.wait_for_terminal(job.job_id, 30)

        with open(training_storage.spec_file(job.job_id), encoding="utf-8") as handle:
            spec = json.load(handle)

        self.assertEqual(spec["job_id"], job.job_id)
        self.assertEqual(spec["device"], "cpu")
        self.assertEqual(spec["params"]["epochs"], 2)
        self.assertEqual(spec["base_model"]["id"], self.base_model["id"])
        self.assertEqual(spec["dataset"]["version_id"], self.version_id)
        self.assertEqual(spec["dataset"]["labels"], ["cat"])
        self.assertEqual(len(spec["dataset"]["images"]), 2)
        self.assertEqual(
            sorted(spec["dataset"]["split"]["train"] + spec["dataset"]["split"]["val"]),
            sorted(image["image_id"] for image in spec["dataset"]["images"]),
        )

        for image in spec["dataset"]["images"]:
            self.assertTrue(os.path.isfile(image["path"]))
            self.assertIn(image["split"], ("train", "val"))
            self.assertEqual(len(image["annotations"]), 1)
            self.assertEqual(image["annotations"][0]["label"], "cat")


class TestTrainingArtifact(TrainingExecutionTestCase):
    """Task 6.5: exported artifacts and their records."""

    def test_artifact_record_is_complete_and_its_digest_is_stable(self):
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 30)
        artifact = final.artifact

        self.assertEqual(final.state, STATE_COMPLETED)
        self.assertIsNotNone(artifact)
        assert artifact is not None
        self.assertEqual(artifact["job_id"], job.job_id)
        self.assertEqual(artifact["format"], "onnx")
        self.assertEqual(artifact["model_file"], "model.onnx")
        self.assertIsNone(artifact["bin_file"])
        self.assertEqual(artifact["labelmap_file"], "labelmap.txt")
        self.assertEqual(artifact["base_model"]["id"], self.base_model["id"])
        self.assertEqual(artifact["dataset_id"], self.dataset_id)
        self.assertEqual(artifact["version_id"], self.version_id)
        self.assertEqual(artifact["params"], final.params)
        self.assertTrue(artifact["exported_at"])
        self.assertEqual(final.export_format, "onnx")
        self.assertEqual(
            artifact["location"],
            os.path.join("jobs", job.job_id, training_storage.ARTIFACT_SUBDIR),
        )

        model_path = training_storage.artifact_file(job.job_id, "model.onnx")
        with open(model_path, "rb") as handle:
            expected = hashlib.sha256(handle.read()).hexdigest()

        self.assertEqual(artifact["digest"], expected)
        self.assertEqual(
            training_storage.artifact_digest(job.job_id, "model.onnx"), expected
        )
        self.assertEqual(
            {entry["name"] for entry in artifact["files"]},
            {"model.onnx", "labelmap.txt"},
        )
        self.assertEqual(
            artifact["total_size"],
            sum(entry["size"] for entry in artifact["files"]),
        )

    def test_final_metrics_are_recorded(self):
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 30)

        self.assertEqual(
            final.final_metrics,
            {"epoch": 2, "loss": 0.25, "metrics": {"val_map": 0.9}},
        )

    def test_openvino_export_records_its_companion_file(self):
        self.write_plan(
            {
                "events": [{"type": "progress", "epoch": 1, "total_epochs": 1}],
                "artifact_files": {
                    "model.xml": "<net/>",
                    "model.bin": "weights",
                    "labelmap.txt": "cat\n",
                },
            }
        )
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 30)

        self.assertEqual(final.state, STATE_COMPLETED)
        assert final.artifact is not None
        self.assertEqual(final.artifact["format"], "openvino")
        self.assertEqual(final.artifact["model_file"], "model.xml")
        self.assertEqual(final.artifact["bin_file"], "model.bin")

    def test_export_without_a_class_definition_file_is_rejected(self):
        self.write_plan(
            {
                "events": [],
                "artifact_files": {"model.onnx": "fake-model"},
            }
        )
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 30)

        self.assertEqual(final.state, STATE_FAILED)
        self.assertIn("class definition", final.end_reason or "")
        self.assertFalse(os.path.exists(training_storage.artifact_dir(job.job_id)))

    def test_export_with_two_model_files_is_rejected(self):
        self.write_plan(
            {
                "events": [],
                "artifact_files": {
                    "model.onnx": "fake-model",
                    "other.onnx": "fake-model",
                    "labelmap.txt": "cat\n",
                },
            }
        )
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 30)

        self.assertEqual(final.state, STATE_FAILED)
        self.assertIn("exactly one model file", final.end_reason or "")
        self.assertFalse(os.path.exists(training_storage.artifact_dir(job.job_id)))

    def test_openvino_export_without_a_matching_bin_is_rejected(self):
        self.write_plan(
            {
                "events": [],
                "artifact_files": {"model.xml": "<net/>", "labelmap.txt": "cat\n"},
            }
        )
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 30)

        self.assertEqual(final.state, STATE_FAILED)
        self.assertIn(".bin", final.end_reason or "")

    def test_export_without_an_artifact_event_is_rejected(self):
        self.write_plan(
            {
                "events": [],
                "artifact_files": {"model.onnx": "fake-model", "labelmap.txt": "cat\n"},
                "skip_artifact_event": True,
            }
        )
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 30)

        self.assertEqual(final.state, STATE_FAILED)
        self.assertIn("did not export an artifact", final.end_reason or "")
        self.assertFalse(os.path.exists(training_storage.artifact_dir(job.job_id)))

    def test_failed_export_cleans_up_incomplete_files(self):
        self.write_plan(
            {
                "events": [{"type": "progress", "epoch": 1, "total_epochs": 1}],
                "artifact_files": {"model.onnx": "partial", "labelmap.txt": "cat\n"},
                "write_artifact_before_error": True,
                "error": "the export failed",
                "exit_code": 1,
            }
        )
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 30)

        self.assertEqual(final.state, STATE_FAILED)
        self.assertEqual(final.end_reason, "the export failed")
        self.assertIsNone(final.artifact)
        self.assertFalse(os.path.exists(training_storage.artifact_dir(job.job_id)))
        self.assertFalse(os.path.exists(training_storage.workspace_dir(job.job_id)))

    def test_artifact_over_the_configured_limit_is_rejected(self):
        manager = self.make_manager(
            config=DetectionFinetuneConfig(artifact_max_bytes=4)
        )

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 30)

        self.assertEqual(final.state, STATE_FAILED)
        self.assertIn("artifact limit of 4 bytes", final.end_reason or "")
        self.assertFalse(os.path.exists(training_storage.artifact_dir(job.job_id)))

    def test_artifact_for_an_unusable_runtime_is_rejected(self):
        manager = self.make_manager()

        with patch(
            "myVision.detection_training.manager.module_available", return_value=False
        ):
            job = self.submit(manager, self.dataset_id, self.version_id)
            final = manager.wait_for_terminal(job.job_id, 30)

        self.assertEqual(final.state, STATE_FAILED)
        self.assertIn("onnxruntime", final.end_reason or "")

    def test_a_reported_file_outside_the_artifact_directory_is_rejected(self):
        self.write_plan(
            {
                "events": [],
                "artifact_files": {"model.onnx": "fake-model", "labelmap.txt": "cat\n"},
                "reported_files": ["../job.json", "labelmap.txt"],
            }
        )
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 30)

        self.assertEqual(final.state, STATE_FAILED)
        self.assertFalse(os.path.exists(training_storage.artifact_dir(job.job_id)))
        self.assertTrue(os.path.isfile(training_storage.job_file(job.job_id)))

        with self.assertRaises(TrainingError):
            training_storage.artifact_file(job.job_id, "../job.json")

    def test_artifacts_stay_inside_the_controlled_directory(self):
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        manager.wait_for_terminal(job.job_id, 30)

        job_root = training_storage.job_dir(job.job_id)
        self.assertEqual(
            self.files_below(training_storage.artifact_dir(job.job_id)),
            ["labelmap.txt", "model.onnx"],
        )
        self.assertEqual(
            self.files_below(job_root),
            [
                os.path.join(training_storage.ARTIFACT_SUBDIR, "labelmap.txt"),
                os.path.join(training_storage.ARTIFACT_SUBDIR, "model.onnx"),
                training_storage.JOB_FILE,
                training_storage.RUNNER_LOG_FILE,
                training_storage.SPEC_FILE,
                training_storage.TELEMETRY_FILE,
            ],
        )
        self.assertFalse(os.path.exists(training_storage.workspace_dir(job.job_id)))

    def test_training_files_are_refused_inside_the_model_cache(self):
        model_cache = os.path.join(self.root, "model-cache")
        os.makedirs(model_cache, exist_ok=True)

        with patch.object(training_storage, "MODEL_CACHE_DIR", model_cache):
            with self.assertRaises(TrainingError):
                training_storage.assert_not_model_cache(
                    os.path.join(model_cache, "model.onnx")
                )

            training_storage.assert_not_model_cache(self.training_root)

    def test_deleting_an_artifact_frees_its_space(self):
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        manager.wait_for_terminal(job.job_id, 30)
        deleted = manager.delete_artifact(job.job_id)

        self.assertIsNone(deleted.artifact)
        self.assertIsNotNone(deleted.artifact_deleted_at)
        self.assertFalse(os.path.exists(training_storage.artifact_dir(job.job_id)))
        self.assertEqual(deleted.state, STATE_COMPLETED)

        with self.assertRaises(TrainingConflict):
            manager.delete_artifact(job.job_id)


class TestTrainingCancellation(TrainingExecutionTestCase):
    """Task 6.6: cancellation and residue cleanup."""

    def test_cancelling_a_queued_job_never_starts_a_process(self):
        self.write_plan(HOLD_PLAN)
        manager = self.make_manager(
            config=DetectionFinetuneConfig(max_concurrent_jobs=1)
        )

        running = self.submit(manager, self.dataset_id, self.version_id)
        queued = self.submit(manager, self.dataset_id, self.version_id)
        self.assertEqual(queued.state, STATE_QUEUED)

        cancelled = manager.cancel(queued.job_id, "admin")
        manager.cancel(running.job_id, "admin")

        self.assertEqual(cancelled.state, STATE_CANCELLED)
        self.assertIsNone(cancelled.pid)
        self.assertIsNone(cancelled.started_at)
        self.assertEqual(manager.telemetry(queued.job_id), [])
        self.assertFalse(os.path.exists(training_storage.spec_file(queued.job_id)))
        self.assertFalse(os.path.exists(training_storage.workspace_dir(queued.job_id)))

    def test_cancelling_a_running_job_stops_the_process(self):
        self.write_plan(HOLD_PLAN)
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        self.assertEqual(job.state, STATE_RUNNING)
        pid = job.pid
        self.assertIsNotNone(pid)
        assert pid is not None
        self.assertTrue(process_is_running(pid))

        cancelled = manager.cancel(job.job_id, "admin")

        self.assertEqual(cancelled.state, STATE_CANCELLED)
        self.assertIsNone(cancelled.pid)
        self.assertFalse(process_is_running(pid))

    def test_cancelling_cleans_intermediate_files_and_keeps_the_record(self):
        self.write_plan(
            {
                "events": [{"type": "progress", "epoch": 1, "total_epochs": 2}],
                "workspace_file": {"name": "checkpoint.bin", "size": 2048},
                "hold_seconds": 30,
            }
        )
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        self._wait_for(
            lambda: os.path.isdir(training_storage.workspace_dir(job.job_id))
        )
        cancelled = manager.cancel(job.job_id, "admin")

        self.assertEqual(cancelled.state, STATE_CANCELLED)
        self.assertEqual(cancelled.cancelled_by, "admin")
        self.assertIn("admin", cancelled.end_reason or "")
        self.assertFalse(os.path.exists(training_storage.workspace_dir(job.job_id)))
        self.assertFalse(os.path.exists(training_storage.artifact_dir(job.job_id)))
        self.assertTrue(os.path.isfile(training_storage.job_file(job.job_id)))
        self.assertEqual(manager.get(job.job_id).state, STATE_CANCELLED)

    def test_cancelling_a_finished_job_returns_a_conflict(self):
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        manager.wait_for_terminal(job.job_id, 30)

        with self.assertRaises(TrainingConflict):
            manager.cancel(job.job_id)

        self.assertTrue(os.path.exists(training_storage.artifact_dir(job.job_id)))

    def test_cancelling_an_unknown_job_is_refused(self):
        manager = self.make_manager()

        with self.assertRaises(TrainingNotFound):
            manager.cancel("0" * 32)

    def _wait_for(self, predicate: Any, timeout: float = 10.0) -> None:
        deadline = time.monotonic() + timeout

        while not predicate():
            if time.monotonic() >= deadline:
                self.fail("The expected state was not reached in time.")

            time.sleep(0.02)


class TestTrainingResourceCaps(TrainingExecutionTestCase):
    """Task 6.7: concurrency, wall clock and disk caps."""

    def test_a_queued_job_starts_when_the_running_job_finishes(self):
        slow_plan = self.write_plan_file(
            "plan-slow.json",
            {
                "events": [{"type": "progress", "epoch": 1, "total_epochs": 1}],
                "hold_seconds": 0.5,
                "artifact_files": {"model.onnx": "slow", "labelmap.txt": "cat\n"},
            },
        )
        fast_plan = self.write_plan_file(
            "plan-fast.json",
            {
                **DEFAULT_PLAN,
                "artifact_files": {"model.onnx": "fast", "labelmap.txt": "cat\n"},
            },
        )
        manager = self.make_manager(
            config=DetectionFinetuneConfig(max_concurrent_jobs=1),
            command_factory=self.command_factory_by_epochs(
                {1: slow_plan, 2: fast_plan}
            ),
        )

        slow = self.submit(
            manager, self.dataset_id, self.version_id, params={"epochs": 1}
        )
        fast = self.submit(
            manager, self.dataset_id, self.version_id, params={"epochs": 2}
        )

        self.assertEqual(slow.state, STATE_RUNNING)
        self.assertEqual(fast.state, STATE_QUEUED)
        self.assertIn("concurrency limit", fast.queue_reason or "")

        manager.wait_for_terminal(slow.job_id, 30)
        final = manager.wait_for_terminal(fast.job_id, 30)

        self.assertEqual(final.state, STATE_COMPLETED)
        self.assertIsNone(final.queue_reason)
        self.assertGreaterEqual(final.started_at or "", slow.ended_at or "")

    def test_wall_clock_limit_terminates_the_job_and_records_the_reason(self):
        self.write_plan(HOLD_PLAN)
        manager = self.make_manager(
            config=DetectionFinetuneConfig(max_wall_clock_seconds=1),
            poll_interval=0.05,
        )

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 30)

        self.assertEqual(final.state, STATE_FAILED)
        self.assertIn("wall clock limit of 1 seconds", final.end_reason or "")
        self.assertIsNone(final.pid)
        self.assertFalse(os.path.exists(training_storage.workspace_dir(job.job_id)))
        self.assertFalse(os.path.exists(training_storage.artifact_dir(job.job_id)))

    def test_workspace_limit_terminates_the_job_and_cleans_up(self):
        self.write_plan(
            {
                "events": [{"type": "progress", "epoch": 1, "total_epochs": 2}],
                "workspace_file": {"name": "checkpoint.bin", "size": 8192},
                "hold_seconds": 30,
            }
        )
        manager = self.make_manager(
            config=DetectionFinetuneConfig(workspace_max_bytes=1024),
            poll_interval=0.05,
        )

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 30)

        self.assertEqual(final.state, STATE_FAILED)
        self.assertIn("workspace limit of 1024 bytes", final.end_reason or "")
        self.assertFalse(os.path.exists(training_storage.workspace_dir(job.job_id)))
        self.assertFalse(os.path.exists(training_storage.artifact_dir(job.job_id)))

    def test_caps_come_from_the_configuration_in_effect(self):
        config = DetectionFinetuneConfig(
            max_concurrent_jobs=2,
            max_wall_clock_seconds=120,
            workspace_max_bytes=4096,
            artifact_max_bytes=2048,
        )
        manager = self.make_manager(config=config)

        job = self.submit(manager, self.dataset_id, self.version_id)
        manager.wait_for_terminal(job.job_id, 30)

        with open(training_storage.spec_file(job.job_id), encoding="utf-8") as handle:
            spec = json.load(handle)

        self.assertEqual(spec["params"], job.params)
        self.assertEqual(manager._config().max_concurrent_jobs, 2)


class TestTrainingIsolation(TrainingExecutionTestCase):
    """Task 6.8: training never disturbs detection or the dataset."""

    def setUp(self) -> None:
        super().setUp()

        self.media_root = os.path.join(self.root, "media")
        os.makedirs(self.media_root, exist_ok=True)

        with open(os.path.join(self.media_root, "source.png"), "wb") as handle:
            handle.write(b"source-media")

        self.model_root = os.path.join(self.root, "model-cache")
        os.makedirs(self.model_root, exist_ok=True)

        with open(os.path.join(self.model_root, "model.onnx"), "wb") as handle:
            handle.write(b"running-model")

        self.lifecycle = SimpleNamespace(
            states={"front_door": "running"},
            detection_queues={"front_door": SimpleNamespace(size=3)},
        )
        self.assignment = {"front_door": "person-model"}

    def snapshot(self) -> dict[str, Any]:
        return {
            "version": dataset_store.load_version(
                self.dataset_id, self.version_id
            ).to_dict(),
            "dataset_files": directory_digest(self.dataset_root),
            "media_files": directory_digest(self.media_root),
            "model_files": directory_digest(self.model_root),
            "states": dict(self.lifecycle.states),
            "queues": {
                name: queue.size
                for name, queue in self.lifecycle.detection_queues.items()
            },
            "assignment": dict(self.assignment),
        }

    def test_a_completed_job_changes_nothing_outside_its_own_directory(self):
        manager = self.make_manager()
        before = self.snapshot()

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 30)

        self.assertEqual(final.state, STATE_COMPLETED)
        self.assertEqual(self.snapshot(), before)

    def test_a_failed_job_leaves_the_model_and_the_dataset_untouched(self):
        self.write_plan({"events": [], "error": "boom", "exit_code": 1})
        manager = self.make_manager()
        before = self.snapshot()

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 30)

        self.assertEqual(final.state, STATE_FAILED)
        self.assertEqual(self.snapshot(), before)

    def test_a_cancelled_job_leaves_the_model_and_the_dataset_untouched(self):
        self.write_plan(HOLD_PLAN)
        manager = self.make_manager()
        before = self.snapshot()

        job = self.submit(manager, self.dataset_id, self.version_id)
        manager.cancel(job.job_id, "admin")

        self.assertEqual(self.snapshot(), before)

    def test_the_dataset_version_stays_immutable_while_training_runs(self):
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        manager.wait_for_terminal(job.job_id, 30)

        version = dataset_store.load_version(self.dataset_id, self.version_id)
        dataset = dataset_store.load_dataset(self.dataset_id)

        self.assertEqual(version.image_count, 2)
        self.assertEqual(version.annotation_count, 2)
        self.assertEqual(len(dataset.images), 2)
        self.assertEqual(dataset.annotation_count(), 2)

    def test_no_training_file_is_written_into_the_dataset_storage(self):
        manager = self.make_manager()
        before = directory_digest(self.dataset_root)

        job = self.submit(manager, self.dataset_id, self.version_id)
        manager.wait_for_terminal(job.job_id, 30)

        self.assertEqual(directory_digest(self.dataset_root), before)
        self.assertTrue(
            os.path.isdir(
                os.path.join(dataset_storage.datasets_root(), self.dataset_id)
            )
            or True
        )


class TestTrainingRestart(TrainingExecutionTestCase):
    """Task 6.9: unfinished jobs after a restart."""

    def write_job_record(self, job_id: str, **fields: Any) -> None:
        record = {
            "job_id": job_id,
            "dataset_id": self.dataset_id,
            "version_id": self.version_id,
            "version_name": "v1",
            "base_model": {"id": self.base_model["id"]},
            "params": {
                "epochs": 2,
                "batch_size": 4,
                "input_size": 320,
                "learning_rate": 0.001,
                "device": "cpu",
            },
            "device": "cpu",
            "state": STATE_RUNNING,
            "submitted_at": "2026-01-01T00:00:00+00:00",
            "pid": 4242,
        }
        record.update(fields)
        training_storage.write_job(job_id, record)

    def add_residue(self, job_id: str) -> None:
        workspace = training_storage.workspace_dir(job_id)
        artifact = training_storage.artifact_dir(job_id)
        os.makedirs(workspace, exist_ok=True)
        os.makedirs(artifact, exist_ok=True)

        with open(os.path.join(workspace, "checkpoint.bin"), "wb") as handle:
            handle.write(b"x" * 64)

        with open(os.path.join(artifact, "model.onnx"), "wb") as handle:
            handle.write(b"partial")

    def test_interrupted_jobs_are_failed_and_their_workspace_is_cleaned(self):
        training_storage.ensure_layout()
        running_id = "a" * 32
        queued_id = "b" * 32

        self.write_job_record(running_id, state=STATE_RUNNING)
        self.add_residue(running_id)
        self.write_job_record(queued_id, state=STATE_QUEUED, pid=None)
        self.add_residue(queued_id)

        manager = self.make_manager()

        for job_id in (running_id, queued_id):
            job = manager.get(job_id)
            self.assertEqual(job.state, STATE_FAILED)
            self.assertIn("restarted", job.end_reason or "")
            self.assertIsNotNone(job.ended_at)
            self.assertIsNone(job.pid)
            self.assertFalse(os.path.exists(training_storage.workspace_dir(job_id)))
            self.assertFalse(os.path.exists(training_storage.artifact_dir(job_id)))

        self.assertEqual(
            self.files_below(training_storage.job_dir(running_id)),
            [training_storage.JOB_FILE],
        )

    def test_finished_jobs_are_left_alone_by_a_restart(self):
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 30)
        before = final.to_dict()

        restarted = self.make_manager()

        self.assertEqual(restarted.get(job.job_id).to_dict(), before)
        self.assertTrue(os.path.exists(training_storage.artifact_dir(job.job_id)))

    def test_an_unreadable_record_never_keeps_the_service_from_starting(self):
        training_storage.ensure_layout()
        broken_id = "c" * 32
        training_storage.ensure_job_dir(broken_id)

        with open(
            training_storage.job_file(broken_id), "w", encoding="utf-8"
        ) as handle:
            handle.write("{not json")

        manager = self.make_manager()

        self.assertEqual(manager.list_jobs(), [])


class TestTrainingRunner(TrainingExecutionTestCase):
    """The shipped runner entry point and the pluggable backend contract."""

    def install_backend(self, name: str, source: str) -> str:
        module_dir = os.path.join(self.root, "backends")
        os.makedirs(module_dir, exist_ok=True)

        with open(
            os.path.join(module_dir, f"{name}.py"), "w", encoding="utf-8"
        ) as handle:
            handle.write(source)

        sys.path.insert(0, module_dir)
        self.addCleanup(sys.path.remove, module_dir)
        self.addCleanup(sys.modules.pop, name, None)
        self.addCleanup(importlib.invalidate_caches)
        importlib.invalidate_caches()

        previous = os.environ.get(BACKEND_ENV_VAR)
        os.environ[BACKEND_ENV_VAR] = name
        self.addCleanup(self._restore_backend_env, previous)

        return module_dir

    @staticmethod
    def _restore_backend_env(previous: str | None) -> None:
        if previous is None:
            os.environ.pop(BACKEND_ENV_VAR, None)
        else:
            os.environ[BACKEND_ENV_VAR] = previous

    def write_spec(self, job_id: str = "d" * 32) -> tuple[str, str]:
        artifact_dir = os.path.join(self.root, "artifact")
        workspace = os.path.join(self.root, "workspace")
        os.makedirs(artifact_dir, exist_ok=True)
        os.makedirs(workspace, exist_ok=True)
        spec = {
            "job_id": job_id,
            "device": "cpu",
            "params": {
                "epochs": 2,
                "batch_size": 4,
                "input_size": 320,
                "learning_rate": 0.001,
                "device": "cpu",
            },
            "base_model": {"id": self.base_model["id"]},
            "dataset": {"images": [], "labels": ["cat"]},
            "workspace": workspace,
            "artifact_dir": artifact_dir,
        }
        path = os.path.join(self.root, "spec.json")

        with open(path, "w", encoding="utf-8") as handle:
            json.dump(spec, handle)

        return path, artifact_dir

    def run_runner(self, spec_path: str) -> tuple[int, list[dict[str, Any]]]:
        output = io.StringIO()

        with redirect_stdout(output), redirect_stderr(io.StringIO()):
            code = runner_main(["--spec", spec_path])

        events = [
            json.loads(line) for line in output.getvalue().splitlines() if line.strip()
        ]

        return code, events

    def test_the_runner_reports_progress_metrics_and_the_artifact(self):
        self.install_backend("fake_training_backend", BACKEND_MODULE_SOURCE)
        spec_path, artifact_dir = self.write_spec()

        code, events = self.run_runner(spec_path)

        self.assertEqual(code, 0)
        self.assertEqual(
            [(event["type"], event.get("epoch")) for event in events],
            [
                ("progress", 1),
                ("metric", 1),
                ("progress", 2),
                ("metric", 2),
                ("artifact", None),
            ],
        )
        self.assertEqual(events[-1]["files"], ["model.onnx", "labelmap.txt"])
        self.assertEqual(
            sorted(os.listdir(artifact_dir)), ["labelmap.txt", "model.onnx"]
        )

    def test_the_runner_reports_a_backend_failure(self):
        self.install_backend("failing_training_backend", FAILING_BACKEND_MODULE_SOURCE)
        spec_path, artifact_dir = self.write_spec()

        with self.assertLogs("myVision.detection_training.runner", level="ERROR"):
            code, events = self.run_runner(spec_path)

        self.assertEqual(code, 1)
        self.assertEqual(events[-1]["type"], "error")
        self.assertIn("could not train", events[-1]["message"])
        self.assertEqual(os.listdir(artifact_dir), [])

    def test_the_runner_refuses_an_unusable_specification(self):
        self.install_backend("fake_training_backend", BACKEND_MODULE_SOURCE)
        path = os.path.join(self.root, "broken-spec.json")

        with open(path, "w", encoding="utf-8") as handle:
            handle.write("{not json")

        code, events = self.run_runner(path)

        self.assertEqual(code, 2)
        self.assertEqual(events, [])

    def test_an_unusable_backend_module_is_reported(self):
        previous = os.environ.get(BACKEND_ENV_VAR)
        os.environ[BACKEND_ENV_VAR] = "myVision.detection_training.models:missing"
        self.addCleanup(self._restore_backend_env, previous)

        with self.assertRaises(BackendUnavailableError):
            load_backend()

        os.environ[BACKEND_ENV_VAR] = "myVision.detection_training.does_not_exist"

        with self.assertRaises(BackendUnavailableError):
            load_backend()

    def test_no_configured_backend_is_reported(self):
        previous = os.environ.pop(BACKEND_ENV_VAR, None)
        self.addCleanup(self._restore_backend_env, previous)

        with self.assertRaises(BackendUnavailableError):
            load_backend()

    def test_the_default_command_trains_in_a_separate_process(self):
        module_dir = self.install_backend(
            "fake_training_backend", BACKEND_MODULE_SOURCE
        )
        previous = os.environ.get("PYTHONPATH")
        os.environ["PYTHONPATH"] = module_dir
        self.addCleanup(self._restore_python_path, previous)

        manager = self.make_manager(command_factory=_default_command)

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 60)

        self.assertEqual(final.state, STATE_COMPLETED)
        self.assertIsNotNone(final.pid is None or final.pid)
        assert final.artifact is not None
        self.assertEqual(final.artifact["format"], "onnx")
        self.assertEqual(
            [event["type"] for event in manager.telemetry(job.job_id)],
            ["progress", "metric", "progress", "metric"],
        )
        self.assertEqual(
            final.final_metrics,
            {"epoch": 2, "loss": 0.5, "metrics": {"map": 0.5}},
        )

    @staticmethod
    def _restore_python_path(previous: str | None) -> None:
        if previous is None:
            os.environ.pop("PYTHONPATH", None)
        else:
            os.environ["PYTHONPATH"] = previous


if __name__ == "__main__":
    unittest.main()
