"""Tests for the offline evaluation of a training artifact."""

from __future__ import annotations

import json
import os
import sys
import unittest
from typing import Any

from myVision.detection_dataset import store as dataset_store
from myVision.detection_training import evaluation
from myVision.detection_training import storage as training_storage
from myVision.detection_training.errors import (
    TrainingConflict,
    TrainingError,
    TrainingNotFound,
)
from myVision.test.detection_training_helpers import (
    ARTIFACT_RUNNER,
    STUB_PREDICTOR,
    TrainingTestCase,
    build_dataset_version,
    directory_digest,
    ov,
    write_openvino_ir,
)


class StubDetector:
    """A detector that returns prepared detections instead of running a model."""

    def __init__(self, detections: list[tuple[str, float, tuple[float, ...]]]):
        self.detections = detections
        self.calls: list[tuple[tuple[int, ...], float]] = []

    def detect(self, tensor: Any, threshold: float) -> list[Any]:
        self.calls.append((tuple(tensor.shape), threshold))
        return list(self.detections)


@unittest.skipIf(ov is None, "OpenVINO is not installed")
class EvaluationTestCase(TrainingTestCase):
    """Base class that builds a job with a tiny but real exported model."""

    def setUp(self) -> None:
        super().setUp()
        self.dataset_id, self.version_id = build_dataset_version(images=2)

        self.source_dir = os.path.join(self.root, "artifact-source")
        os.makedirs(self.source_dir)
        self.write_ir(self.source_dir)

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

    @staticmethod
    def write_ir(
        directory: str,
        *,
        input_shape: tuple[int, ...] = (1, 3, 64, 64),
        output_shape: tuple[int, ...] = (1, 5, 10),
        name: str = "model",
    ) -> str:
        """Write a minimal OpenVINO IR with a fixed input and constant output."""
        return write_openvino_ir(
            directory,
            input_shape=input_shape,
            output_shape=output_shape,
            name=name,
        )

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

    def make_evaluating_manager(self, *, stub_predictions: bool = True):
        return self.make_manager(
            command_factory=self.artifact_command_factory,
            evaluation_command_factory=(
                self.prediction_command_factory if stub_predictions else None
            ),
        )

    def completed_job(self, manager: Any) -> Any:
        job = self.submit(manager, self.dataset_id, self.version_id)
        return manager.wait_for_terminal(job.job_id, 30)

    def model_description(self) -> dict[str, Any]:
        return {
            "detector": "openvino",
            "path": os.path.join(self.source_dir, "model.xml"),
            "labelmap_path": os.path.join(self.source_dir, "labelmap.txt"),
            "model_type": "yolo-generic",
            "input_tensor": "nchw",
            "input_dtype": "float",
            "input_pixel_format": "bgr",
            "width": 32,
            "height": 32,
        }


class TestEvaluationDataset(EvaluationTestCase):
    def test_the_ground_truth_comes_from_the_frozen_version(self):
        version = dataset_store.load_version(self.dataset_id, self.version_id)

        dataset = evaluation.build_evaluation_dataset(version)

        self.assertEqual(dataset.classes, ("cat",))
        self.assertEqual(len(dataset.images), 2)
        self.assertEqual(len(dataset.ground_truths), 2)

        for ground_truth in dataset.ground_truths:
            self.assertEqual(ground_truth.label, "cat")
            self.assertEqual(ground_truth.box.as_list(), [4.0, 6.0, 40.0, 30.0])
            self.assertIn(ground_truth.image_path, dataset.images)

    def test_the_exported_model_is_described_for_a_detector_plugin(self):
        description = evaluation.describe_model(
            os.path.join(self.source_dir, "model.xml"), "openvino"
        )

        self.assertEqual(description["detector"], "openvino")
        self.assertEqual(description["model_type"], "yolo-generic")
        self.assertEqual(description["input_tensor"], "nchw")
        self.assertEqual(description["input_dtype"], "float")
        self.assertEqual(description["width"], 64)
        self.assertEqual(description["height"], 64)

    def test_an_unreadable_model_is_reported(self):
        with self.assertRaises(TrainingError):
            evaluation.describe_model(
                os.path.join(self.source_dir, "labelmap.txt"), "openvino"
            )


class TestPrediction(EvaluationTestCase):
    def spec(self) -> dict[str, Any]:
        version = dataset_store.load_version(self.dataset_id, self.version_id)

        return evaluation.build_spec(
            job_id="a" * 32,
            report_id="b" * 32,
            model=self.model_description(),
            version=version,
        )

    def test_detections_are_mapped_onto_image_pixels(self):
        detector = StubDetector([("cat", 0.9, (0.25, 0.5, 0.75, 1.0))])

        entries = evaluation.predict(self.spec(), detector=detector)

        self.assertEqual(len(entries), 2)
        for entry in entries:
            self.assertEqual(
                entry["predictions"],
                [{"label": "cat", "score": 0.9, "box": [32.0, 12.0, 64.0, 36.0]}],
            )
        self.assertEqual(detector.calls[0], ((1, 32, 32, 3), 0.4))

    def test_boxes_without_an_area_are_dropped(self):
        detector = StubDetector([("cat", 0.9, (0.5, 0.5, 0.5, 0.5))])

        entries = evaluation.predict(self.spec(), detector=detector)

        self.assertEqual([entry["predictions"] for entry in entries], [[], []])

    def test_an_unreadable_image_is_reported(self):
        spec = self.spec()
        spec["images"][0]["file"] = os.path.join(self.root, "missing.png")

        with self.assertRaises(evaluation.EvaluationRunError):
            evaluation.predict(spec, detector=StubDetector([]))

    def test_a_missing_model_is_reported(self):
        spec = self.spec()
        del spec["model"]

        with self.assertRaises(evaluation.EvaluationRunError):
            evaluation.predict(spec, detector=StubDetector([]))

    def test_the_entry_point_refuses_an_unusable_specification(self):
        path = os.path.join(self.root, "broken-spec.json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("{not json")

        code = evaluation.main(
            ["--spec", path, "--output", os.path.join(self.root, "out.json")]
        )

        self.assertEqual(code, 2)
        self.assertFalse(os.path.exists(os.path.join(self.root, "out.json")))


class TestManagerEvaluation(EvaluationTestCase):
    def test_a_finished_job_is_evaluated_and_its_report_is_stored(self):
        manager = self.make_evaluating_manager()
        job = self.completed_job(manager)

        record = manager.evaluate(job.job_id, created_by="admin")

        self.assertEqual(record["job_id"], job.job_id)
        self.assertEqual(record["created_by"], "admin")
        self.assertEqual(record["dataset_id"], self.dataset_id)
        self.assertEqual(record["version_id"], self.version_id)
        self.assertEqual(record["artifact_digest"], job.artifact["digest"])
        self.assertEqual(record["report"]["classes"], ["cat"])
        self.assertEqual(record["report"]["counts"]["ground_truths"], 2)
        self.assertEqual(record["report"]["counts"]["predictions_total"], 0)
        self.assertTrue(record["markdown"])

        self.assertEqual(manager.evaluations(job.job_id), [record])
        self.assertEqual(manager.evaluation(job.job_id, record["report_id"]), record)
        self.assertTrue(
            os.path.isfile(
                training_storage.evaluation_report_file(job.job_id, record["report_id"])
            )
        )

    def test_predictions_are_scored_against_the_ground_truth(self):
        self.write_prediction_plan(
            {
                "predictions": {
                    "0": [{"label": "cat", "score": 0.9, "box": [4, 6, 40, 30]}],
                    "1": [],
                }
            }
        )
        manager = self.make_evaluating_manager()
        job = self.completed_job(manager)

        record = manager.evaluate(job.job_id)

        counts = record["report"]["counts"]
        self.assertEqual(counts["true_positives"], 1)
        self.assertEqual(counts["false_positives"], 0)
        self.assertEqual(counts["false_negatives"], 1)

    def test_the_dataset_version_is_not_modified_by_an_evaluation(self):
        manager = self.make_evaluating_manager()
        job = self.completed_job(manager)
        before = directory_digest(self.dataset_root)
        version_before = dataset_store.load_version(self.dataset_id, self.version_id)

        manager.evaluate(job.job_id)

        self.assertEqual(directory_digest(self.dataset_root), before)
        version_after = dataset_store.load_version(self.dataset_id, self.version_id)
        self.assertEqual(version_after.to_dict(), version_before.to_dict())

    def test_a_job_without_an_artifact_cannot_be_evaluated(self):
        self.write_plan({"error": "boom", "exit_code": 1})
        manager = self.make_manager()
        job = self.submit(manager, self.dataset_id, self.version_id)
        manager.wait_for_terminal(job.job_id, 30)

        with self.assertRaises(TrainingConflict):
            manager.evaluate(job.job_id)

    def test_an_unknown_job_cannot_be_evaluated(self):
        manager = self.make_evaluating_manager()

        with self.assertRaises(TrainingNotFound):
            manager.evaluate("f" * 32)

        with self.assertRaises(TrainingNotFound):
            manager.evaluation(self.completed_job(manager).job_id, "f" * 32)

    def test_a_changed_artifact_cannot_be_evaluated(self):
        manager = self.make_evaluating_manager()
        job = self.completed_job(manager)

        with open(
            training_storage.artifact_file(job.job_id, "model.xml"),
            "a",
            encoding="utf-8",
        ) as handle:
            handle.write("<!-- changed -->")

        with self.assertRaisesRegex(TrainingError, "changed"):
            manager.evaluate(job.job_id)

    def test_thresholds_outside_the_allowed_range_are_rejected(self):
        manager = self.make_evaluating_manager()
        job = self.completed_job(manager)

        with self.assertRaisesRegex(TrainingError, "confidence threshold"):
            manager.evaluate(job.job_id, confidence_threshold=1.5)

        with self.assertRaisesRegex(TrainingError, "IoU threshold"):
            manager.evaluate(job.job_id, iou_threshold=-0.1)

        self.assertEqual(manager.evaluations(job.job_id), [])

    def test_a_failing_prediction_process_is_reported(self):
        self.write_prediction_plan({"error": "the predictor stopped", "exit_code": 3})
        manager = self.make_evaluating_manager()
        job = self.completed_job(manager)

        with self.assertRaisesRegex(TrainingError, "the predictor stopped"):
            manager.evaluate(job.job_id)

    def test_predictions_that_do_not_match_the_dataset_are_rejected(self):
        self.write_prediction_plan(
            {
                "predictions": {
                    "0": [{"label": "dog", "score": 0.9, "box": [4, 6, 40, 30]}]
                }
            }
        )
        manager = self.make_evaluating_manager()
        job = self.completed_job(manager)

        with self.assertRaisesRegex(TrainingError, "do not match the dataset version"):
            manager.evaluate(job.job_id)

    def test_the_offline_process_predicts_with_the_existing_detector_plugin(self):
        manager = self.make_evaluating_manager(stub_predictions=False)
        job = self.completed_job(manager)

        record = manager.evaluate(job.job_id)

        self.assertEqual(record["report"]["counts"]["predictions_total"], 0)
        self.assertEqual(record["report"]["counts"]["ground_truths"], 2)
        self.assertTrue(
            os.path.isfile(
                training_storage.evaluation_predictions_file(
                    job.job_id, record["report_id"]
                )
            )
        )


if __name__ == "__main__":
    unittest.main()
