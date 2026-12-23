"""Tests for fine-tune job submission, the state machine and preflight."""

from __future__ import annotations

import os
import time
import unittest
from typing import Any

from myVision.config.detection_finetune import DetectionFinetuneConfig
from myVision.detection_training import storage as training_storage
from myVision.detection_training.errors import (
    TrainingConflict,
    TrainingNotFound,
    TrainingValidationError,
)
from myVision.detection_training.models import (
    STATE_CANCELLED,
    STATE_COMPLETED,
    STATE_FAILED,
    STATE_QUEUED,
    STATE_RUNNING,
    TRAINING_STATES,
    can_transition,
)
from myVision.detection_training.params import (
    MAX_BATCH_SIZE,
    MAX_EPOCHS,
    MAX_INPUT_SIZE,
    MIN_BATCH_SIZE,
    MIN_EPOCHS,
    MIN_INPUT_SIZE,
)
from myVision.detection_training.preflight import (
    CHECK_DEPENDENCIES,
    CHECK_DEVICE,
    CHECK_DEVICE_MEMORY,
    CHECK_DISK,
    CHECK_EXPORT_RUNTIME,
    CHECK_MEMORY,
    PreflightProbes,
)
from myVision.test.detection_training_helpers import (
    StubBackend,
    TrainingTestCase,
    build_dataset_version,
    make_probes,
)

HOLD_PLAN: dict[str, Any] = {
    "events": [{"type": "progress", "epoch": 1, "total_epochs": 2}],
    "hold_seconds": 30,
    "artifact_files": {"model.onnx": "fake-model", "labelmap.txt": "cat\n"},
}


class TestTrainingSubmission(TrainingTestCase):
    """Task 6.1: submission and parameter validation."""

    def setUp(self) -> None:
        super().setUp()
        self.dataset_id, self.version_id = build_dataset_version()

    def assertNoJobWasCreated(self, manager: Any) -> None:
        self.assertEqual(manager.list_jobs(), [])
        self.assertEqual(training_storage.list_job_ids(), [])

    def test_valid_submission_is_recorded_with_its_parameters(self):
        manager = self.make_manager()

        job = self.submit(
            manager,
            self.dataset_id,
            self.version_id,
            params={"epochs": 3, "batch_size": 8, "input_size": 416},
        )

        self.assertEqual(job.dataset_id, self.dataset_id)
        self.assertEqual(job.version_id, self.version_id)
        self.assertEqual(job.version_name, "v1")
        self.assertEqual(job.base_model["id"], self.base_model["id"])
        self.assertEqual(job.submitted_by, "admin")
        self.assertEqual(
            job.params,
            {
                "epochs": 3,
                "batch_size": 8,
                "input_size": 416,
                "learning_rate": 0.001,
                "device": "cpu",
            },
        )
        self.assertIn(job.state, (STATE_QUEUED, STATE_RUNNING))
        self.assertTrue(os.path.isfile(training_storage.job_file(job.job_id)))
        self.assertEqual(manager.get(job.job_id).job_id, job.job_id)

    def test_valid_submission_stays_queued_when_the_concurrency_limit_is_reached(self):
        self.write_plan(HOLD_PLAN)
        manager = self.make_manager(
            config=DetectionFinetuneConfig(max_concurrent_jobs=1)
        )

        first = self.submit(manager, self.dataset_id, self.version_id)
        second = self.submit(manager, self.dataset_id, self.version_id)

        self.assertEqual(first.state, STATE_RUNNING)
        self.assertEqual(second.state, STATE_QUEUED)
        self.assertIn("1", second.queue_reason or "")
        self.assertFalse(second.blocked)

        manager.cancel(first.job_id)
        manager.cancel(second.job_id)

    def test_epochs_outside_the_allowed_range_is_rejected(self):
        manager = self.make_manager()

        for value in (0, MAX_EPOCHS + 1, -5):
            with self.assertRaises(TrainingValidationError) as caught:
                self.submit(
                    manager, self.dataset_id, self.version_id, params={"epochs": value}
                )

            message = str(caught.exception)
            self.assertIn(str(MIN_EPOCHS), message)
            self.assertIn(str(MAX_EPOCHS), message)
            self.assertIn(str(value), message)

        self.assertNoJobWasCreated(manager)

    def test_batch_size_outside_the_allowed_range_is_rejected(self):
        manager = self.make_manager()

        for value in (0, MAX_BATCH_SIZE + 1):
            with self.assertRaises(TrainingValidationError) as caught:
                self.submit(
                    manager,
                    self.dataset_id,
                    self.version_id,
                    params={"batch_size": value},
                )

            message = str(caught.exception)
            self.assertIn(str(MIN_BATCH_SIZE), message)
            self.assertIn(str(MAX_BATCH_SIZE), message)
            self.assertIn(str(value), message)

        self.assertNoJobWasCreated(manager)

    def test_input_size_must_be_in_range_and_a_multiple_of_32(self):
        manager = self.make_manager()

        for value in (MIN_INPUT_SIZE - 1, MAX_INPUT_SIZE + 32, 321):
            with self.assertRaises(TrainingValidationError) as caught:
                self.submit(
                    manager,
                    self.dataset_id,
                    self.version_id,
                    params={"input_size": value},
                )

            message = str(caught.exception)
            self.assertIn(str(value), message)

        self.assertNoJobWasCreated(manager)

    def test_learning_rate_outside_the_allowed_range_is_rejected(self):
        manager = self.make_manager()

        for value in (0.0, 1.5, -0.1):
            with self.assertRaises(TrainingValidationError) as caught:
                self.submit(
                    manager,
                    self.dataset_id,
                    self.version_id,
                    params={"learning_rate": value},
                )

            message = str(caught.exception)
            self.assertIn(str(value), message)
            self.assertIn("1e-06", message)

        self.assertNoJobWasCreated(manager)

    def test_unusable_parameter_values_are_rejected(self):
        manager = self.make_manager()

        for params in (
            {"epochs": None},
            {"epochs": "ten"},
            {"epochs": 2.5},
            {"epochs": True},
            {"batch_size": float("nan")},
            {"learning_rate": float("inf")},
            {"input_size": "320"},
        ):
            with self.assertRaises(TrainingValidationError):
                self.submit(manager, self.dataset_id, self.version_id, params=params)

        self.assertNoJobWasCreated(manager)

    def test_device_outside_the_configured_devices_is_rejected(self):
        manager = self.make_manager(config=DetectionFinetuneConfig(devices=["cuda:0"]))

        with self.assertRaises(TrainingValidationError) as caught:
            self.submit(
                manager, self.dataset_id, self.version_id, params={"device": "cuda:1"}
            )

        message = str(caught.exception)
        self.assertIn("cuda:0", message)
        self.assertIn("cuda:1", message)
        self.assertNoJobWasCreated(manager)

    def test_configured_device_is_accepted(self):
        self.write_plan(HOLD_PLAN)
        manager = self.make_manager(config=DetectionFinetuneConfig(devices=["cuda:0"]))

        job = self.submit(
            manager, self.dataset_id, self.version_id, params={"device": "cuda:0"}
        )

        self.assertEqual(job.device, "cuda:0")
        manager.cancel(job.job_id)

    def test_unavailable_base_model_is_rejected(self):
        manager = self.make_manager()

        with self.assertRaises(TrainingValidationError) as caught:
            self.submit(
                manager,
                self.dataset_id,
                self.version_id,
                base_model="missing-model",
            )

        message = str(caught.exception)
        self.assertIn("missing-model", message)
        self.assertIn(self.base_model["id"], message)
        self.assertNoJobWasCreated(manager)

    def test_unknown_dataset_version_is_rejected(self):
        manager = self.make_manager()

        with self.assertRaises(TrainingValidationError):
            self.submit(manager, self.dataset_id, "does-not-exist")

        with self.assertRaises(TrainingValidationError):
            self.submit(manager, "does-not-exist", self.version_id)

        self.assertNoJobWasCreated(manager)

    def test_dataset_version_without_annotations_is_rejected(self):
        dataset_id, version_id = build_dataset_version(annotations=False)
        manager = self.make_manager()

        with self.assertRaises(TrainingValidationError) as caught:
            self.submit(manager, dataset_id, version_id)

        self.assertIn("annotation", str(caught.exception))
        self.assertNoJobWasCreated(manager)

    def test_missing_dataset_or_version_is_rejected(self):
        manager = self.make_manager()

        with self.assertRaises(TrainingValidationError):
            manager.submit(
                dataset_id=None,
                version_id=None,
                base_model=self.base_model["id"],
                params={
                    "epochs": 1,
                    "batch_size": 1,
                    "input_size": 320,
                    "learning_rate": 0.01,
                },
            )

        self.assertNoJobWasCreated(manager)


class TestTrainingStateMachine(TrainingTestCase):
    """Task 6.2: the job state machine and its terminal records."""

    def setUp(self) -> None:
        super().setUp()
        self.dataset_id, self.version_id = build_dataset_version()

    def test_state_transitions_only_move_forward(self):
        self.assertTrue(can_transition(STATE_QUEUED, STATE_RUNNING))
        self.assertTrue(can_transition(STATE_QUEUED, STATE_CANCELLED))
        self.assertTrue(can_transition(STATE_QUEUED, STATE_FAILED))
        self.assertTrue(can_transition(STATE_RUNNING, STATE_COMPLETED))
        self.assertTrue(can_transition(STATE_RUNNING, STATE_FAILED))
        self.assertTrue(can_transition(STATE_RUNNING, STATE_CANCELLED))

        for terminal in (STATE_COMPLETED, STATE_FAILED, STATE_CANCELLED):
            for target in TRAINING_STATES:
                self.assertFalse(can_transition(terminal, target))

        self.assertFalse(can_transition(STATE_RUNNING, STATE_QUEUED))
        self.assertFalse(can_transition(STATE_QUEUED, STATE_COMPLETED))

    def test_completed_job_records_end_time_and_reason(self):
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 30)

        self.assertEqual(final.state, STATE_COMPLETED)
        self.assertIsNotNone(final.started_at)
        self.assertIsNotNone(final.ended_at)
        self.assertTrue(final.end_reason)
        self.assertIsNone(final.pid)

    def test_failed_job_records_the_reason(self):
        self.write_plan(
            {
                "events": [{"type": "progress", "epoch": 1, "total_epochs": 2}],
                "error": "the training run exploded",
                "exit_code": 1,
            }
        )
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 30)

        self.assertEqual(final.state, STATE_FAILED)
        self.assertEqual(final.end_reason, "the training run exploded")
        self.assertIsNotNone(final.ended_at)
        self.assertIsNone(final.artifact)

    def test_failed_job_without_a_message_records_the_exit_code(self):
        self.write_plan({"events": [], "exit_code": 3})
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        final = manager.wait_for_terminal(job.job_id, 30)

        self.assertEqual(final.state, STATE_FAILED)
        self.assertIn("3", final.end_reason or "")

    def test_cancelled_job_reaches_a_terminal_state(self):
        self.write_plan(HOLD_PLAN)
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        cancelled = manager.cancel(job.job_id, "admin")

        self.assertEqual(cancelled.state, STATE_CANCELLED)
        self.assertEqual(cancelled.cancelled_by, "admin")
        self.assertIsNotNone(cancelled.cancelled_at)
        self.assertIsNotNone(cancelled.ended_at)

    def test_retrain_creates_a_new_job_and_keeps_the_original_record(self):
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        original = manager.wait_for_terminal(job.job_id, 30)
        self.assertEqual(original.state, STATE_COMPLETED)
        before = original.to_dict()

        retrained = manager.retrain(job.job_id, "admin")
        manager.wait_for_terminal(retrained.job_id, 30)

        self.assertNotEqual(retrained.job_id, original.job_id)
        self.assertEqual(retrained.dataset_id, original.dataset_id)
        self.assertEqual(retrained.version_id, original.version_id)
        self.assertEqual(retrained.params, original.params)
        self.assertEqual(retrained.base_model["id"], original.base_model["id"])
        self.assertEqual(manager.get(original.job_id).to_dict(), before)

    def test_retrain_of_an_unfinished_job_is_refused(self):
        self.write_plan(HOLD_PLAN)
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)

        with self.assertRaises(TrainingConflict):
            manager.retrain(job.job_id)

        manager.cancel(job.job_id)

    def test_retrain_of_an_unknown_job_is_refused(self):
        manager = self.make_manager()

        with self.assertRaises(TrainingNotFound):
            manager.retrain("0" * 32)

    def test_a_finished_job_cannot_be_cancelled_again(self):
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)
        manager.wait_for_terminal(job.job_id, 30)

        with self.assertRaises(TrainingConflict):
            manager.cancel(job.job_id)

    def test_unknown_job_lookup_is_refused(self):
        manager = self.make_manager()

        with self.assertRaises(TrainingNotFound):
            manager.get("0" * 32)

        with self.assertRaises(TrainingNotFound):
            manager.telemetry("0" * 32)


class TestTrainingPreflight(TrainingTestCase):
    """Task 6.3: preflight checks and their per item diagnostics."""

    def setUp(self) -> None:
        super().setUp()
        self.dataset_id, self.version_id = build_dataset_version()

    def checks_by_name(self, job: Any) -> dict[str, dict[str, Any]]:
        return {check["name"]: check for check in job.preflight}

    def test_passing_preflight_starts_the_job_and_reports_every_check(self):
        self.write_plan(HOLD_PLAN)
        manager = self.make_manager()

        job = self.submit(manager, self.dataset_id, self.version_id)

        self.assertEqual(job.state, STATE_RUNNING)
        self.assertTrue(job.preflight_passed)
        self.assertEqual(
            sorted(self.checks_by_name(job)),
            sorted(
                [
                    CHECK_DEPENDENCIES,
                    CHECK_DEVICE,
                    CHECK_DEVICE_MEMORY,
                    CHECK_MEMORY,
                    CHECK_DISK,
                    CHECK_EXPORT_RUNTIME,
                ]
            ),
        )
        self.assertTrue(all(check["ok"] for check in job.preflight))

        manager.cancel(job.job_id)

    def test_missing_training_dependencies_keep_the_job_queued(self):
        manager = self.make_manager(
            probes=make_probes(available_modules=("onnxruntime",))
        )

        job = self.submit(manager, self.dataset_id, self.version_id)

        self.assertEqual(job.state, STATE_QUEUED)
        self.assertTrue(job.blocked)
        self.assertFalse(job.preflight_passed)
        self.assertIsNone(job.pid)
        failure = self.checks_by_name(job)[CHECK_DEPENDENCIES]
        self.assertFalse(failure["ok"])
        self.assertIn("torch", failure["message"])
        self.assertEqual(failure["details"]["missing_modules"], ["torch"])
        self.assertIn("torch", job.queue_reason or "")

    def test_missing_backend_reports_a_diagnostic_instead_of_failing(self):
        from myVision.detection_training.backend import BackendUnavailableError

        def loader() -> Any:
            raise BackendUnavailableError("No training backend is installed.")

        probes = make_probes()
        probes.backend_loader = loader
        manager = self.make_manager(probes=probes)

        job = self.submit(manager, self.dataset_id, self.version_id)

        self.assertEqual(job.state, STATE_QUEUED)
        failure = self.checks_by_name(job)[CHECK_DEPENDENCIES]
        self.assertFalse(failure["ok"])
        self.assertIn("No training backend is installed.", failure["message"])

    def test_device_occupied_by_a_running_model_blocks_the_job(self):
        manager = self.make_manager(probes=make_probes(occupancy={"cpu": "front_door"}))

        job = self.submit(manager, self.dataset_id, self.version_id)

        self.assertEqual(job.state, STATE_QUEUED)
        self.assertTrue(job.blocked)
        failure = self.checks_by_name(job)[CHECK_DEVICE]
        self.assertFalse(failure["ok"])
        self.assertIn("front_door", failure["message"])
        self.assertEqual(failure["details"]["occupied_by"], "front_door")

    def test_device_the_backend_does_not_support_blocks_the_job(self):
        manager = self.make_manager(
            config=DetectionFinetuneConfig(devices=["cuda:9"]),
            probes=make_probes(),
        )

        job = self.submit(
            manager, self.dataset_id, self.version_id, params={"device": "cuda:9"}
        )

        self.assertEqual(job.state, STATE_QUEUED)
        failure = self.checks_by_name(job)[CHECK_DEVICE]
        self.assertFalse(failure["ok"])
        self.assertIn("cuda:9", failure["message"])

    def test_insufficient_device_memory_blocks_the_job(self):
        manager = self.make_manager(
            config=DetectionFinetuneConfig(
                devices=["cuda:0"],
                min_free_device_memory_bytes=16 * 1024 * 1024 * 1024,
            ),
            probes=make_probes(),
        )

        job = self.submit(
            manager, self.dataset_id, self.version_id, params={"device": "cuda:0"}
        )
        checks = self.checks_by_name(job)

        self.assertEqual(job.state, STATE_QUEUED)
        self.assertFalse(checks[CHECK_DEVICE_MEMORY]["ok"])
        self.assertEqual(
            checks[CHECK_DEVICE_MEMORY]["details"]["required_bytes"],
            16 * 1024 * 1024 * 1024,
        )
        self.assertEqual(
            checks[CHECK_DEVICE_MEMORY]["details"]["free_bytes"],
            8 * 1024 * 1024 * 1024,
        )

    def test_insufficient_system_memory_blocks_the_job(self):
        manager = self.make_manager(
            config=DetectionFinetuneConfig(min_free_memory_bytes=4096),
            probes=make_probes(system_memory=1024),
        )

        job = self.submit(manager, self.dataset_id, self.version_id)
        failure = self.checks_by_name(job)[CHECK_MEMORY]

        self.assertEqual(job.state, STATE_QUEUED)
        self.assertFalse(failure["ok"])
        self.assertEqual(failure["details"]["free_bytes"], 1024)
        self.assertEqual(failure["details"]["required_bytes"], 4096)

    def test_insufficient_workspace_space_blocks_the_job(self):
        manager = self.make_manager(
            config=DetectionFinetuneConfig(workspace_max_bytes=8192),
            probes=make_probes(disk_free=1024),
        )

        job = self.submit(manager, self.dataset_id, self.version_id)
        failure = self.checks_by_name(job)[CHECK_DISK]

        self.assertEqual(job.state, STATE_QUEUED)
        self.assertFalse(failure["ok"])
        self.assertEqual(failure["details"]["free_bytes"], 1024)
        self.assertEqual(failure["details"]["required_bytes"], 8192)

    def test_missing_export_runtime_blocks_the_job(self):
        manager = self.make_manager(probes=make_probes(available_modules=("torch",)))

        job = self.submit(manager, self.dataset_id, self.version_id)
        failure = self.checks_by_name(job)[CHECK_EXPORT_RUNTIME]

        self.assertEqual(job.state, STATE_QUEUED)
        self.assertFalse(failure["ok"])
        self.assertEqual(failure["details"]["available_formats"], [])

    def test_failed_preflight_writes_no_training_files(self):
        manager = self.make_manager(
            probes=make_probes(available_modules=("onnxruntime",))
        )

        job = self.submit(manager, self.dataset_id, self.version_id)

        self.assertEqual(job.state, STATE_QUEUED)
        self.assertEqual(
            sorted(os.listdir(training_storage.job_dir(job.job_id))),
            [training_storage.JOB_FILE],
        )
        self.assertFalse(os.path.exists(training_storage.workspace_dir(job.job_id)))
        self.assertFalse(os.path.exists(training_storage.artifact_dir(job.job_id)))
        self.assertFalse(os.path.exists(training_storage.spec_file(job.job_id)))
        self.assertEqual(manager.telemetry(job.job_id), [])

    def test_a_blocked_job_is_not_started_later(self):
        manager = self.make_manager(
            probes=make_probes(available_modules=("onnxruntime",))
        )

        job = self.submit(manager, self.dataset_id, self.version_id)
        self.assertTrue(job.blocked)

        time.sleep(0.2)
        self.assertEqual(manager.get(job.job_id).state, STATE_QUEUED)
        self.assertEqual(manager.list_jobs()[0].state, STATE_QUEUED)

    def test_one_blocked_job_does_not_keep_the_next_job_from_starting(self):
        self.write_plan(HOLD_PLAN)
        installed = {"onnxruntime", "openvino"}
        probes = PreflightProbes(
            backend_loader=StubBackend,
            module_available=lambda name: name in installed,
            device_occupancy=lambda device: None,
            system_memory_free=lambda: 8 * 1024 * 1024 * 1024,
            disk_free=lambda path: 64 * 1024 * 1024 * 1024,
        )
        manager = self.make_manager(probes=probes)

        blocked = self.submit(manager, self.dataset_id, self.version_id)
        self.assertTrue(blocked.blocked)

        # The missing dependency becomes available for the next submission.
        installed.add("torch")
        second = self.submit(manager, self.dataset_id, self.version_id)

        self.assertEqual(second.state, STATE_RUNNING)
        manager.cancel(second.job_id)


if __name__ == "__main__":
    unittest.main()
