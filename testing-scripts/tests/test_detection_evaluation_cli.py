"""Tests for the detection evaluation CLI entry point and error handling."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

from myVision.detection_evaluation.cli import run
from myVision.detection_evaluation.report import (
    REPORT_JSON_FILENAME,
    REPORT_MARKDOWN_FILENAME,
)
from myVision.detection_evaluation.visualization import OVERLAY_SUBDIR


def write_image(path: Path, width: int = 100, height: int = 100) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = np.zeros((height, width, 3), dtype=np.uint8)
    if not cv2.imwrite(str(path), image):
        raise AssertionError(f"failed to write test image {path}")


def invoke_cli(argv: list[str]) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = run(argv)
    return code, stdout.getvalue(), stderr.getvalue()


def create_yolo_dataset(root: Path) -> tuple[Path, Path, Path]:
    images_dir = root / "images"
    labels_dir = root / "labels"
    classes_file = root / "classes.txt"
    labels_dir.mkdir(parents=True)
    classes_file.write_text("person\ncar\n", encoding="utf-8")
    write_image(images_dir / "cam" / "a.jpg", 100, 100)
    (labels_dir / "cam").mkdir()
    (labels_dir / "cam" / "a.txt").write_text("0 0.5 0.5 0.4 0.4\n", encoding="utf-8")
    return images_dir, labels_dir, classes_file


def write_predictions_file(
    path: Path, payload: list[dict[str, object]] | None = None
) -> Path:
    if payload is None:
        payload = [
            {
                "image": "cam/a.jpg",
                "predictions": [
                    {
                        "label": "person",
                        "score": 0.9,
                        "box": [30, 30, 70, 70],
                    }
                ],
            }
        ]
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


class TestCliEntryPoint(unittest.TestCase):
    def test_help_command(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        script = repo_root / "testing-scripts" / "detection_eval.py"
        env = os.environ.copy()
        env["PYTHONPATH"] = str(repo_root / "testing-scripts")
        completed = subprocess.run(
            [sys.executable, str(script), "--help"],
            cwd=repo_root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("usage:", completed.stdout)
        self.assertIn("--format", completed.stdout)

    def test_yolo_cli_writes_reports_and_selected_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            images_dir, labels_dir, classes_file = create_yolo_dataset(root)
            predictions_file = write_predictions_file(root / "predictions.json")
            output_dir = root / "output"

            code, stdout, stderr = invoke_cli(
                [
                    "--format",
                    "yolo",
                    "--images-dir",
                    str(images_dir),
                    "--labels-dir",
                    str(labels_dir),
                    "--classes-file",
                    str(classes_file),
                    "--predictions",
                    str(predictions_file),
                    "--output-dir",
                    str(output_dir),
                    "--overlay-image",
                    "cam/a.jpg",
                ]
            )

            self.assertEqual(code, 0, stderr)
            self.assertIn("Reports written", stdout)
            json_path = output_dir / REPORT_JSON_FILENAME
            markdown_path = output_dir / REPORT_MARKDOWN_FILENAME
            self.assertTrue(json_path.is_file())
            self.assertTrue(markdown_path.is_file())
            report = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(report["classes"], ["car", "person"])
            self.assertEqual(report["counts"]["ground_truths"], 1)
            self.assertEqual(report["counts"]["true_positives"], 1)
            self.assertEqual(report["counts"]["false_positives"], 0)
            self.assertEqual(report["counts"]["false_negatives"], 0)
            self.assertAlmostEqual(report["overall"]["micro"]["f1"], 1.0)
            self.assertAlmostEqual(report["map"]["map_50"], 1.0)
            self.assertTrue((output_dir / OVERLAY_SUBDIR / "cam" / "a.jpg").is_file())
            self.assertTrue(
                (output_dir / REPORT_MARKDOWN_FILENAME)
                .read_text(encoding="utf-8")
                .startswith("# Detection Evaluation Report")
            )

    def test_coco_cli_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            images_dir = root / "images"
            write_image(images_dir / "frame.png", 120, 80)
            coco_path = root / "coco.json"
            coco_path.write_text(
                json.dumps(
                    {
                        "categories": [
                            {"id": 1, "name": "person"},
                            {"id": 2, "name": "car"},
                        ],
                        "images": [
                            {
                                "id": 1,
                                "file_name": "frame.png",
                                "width": 120,
                                "height": 80,
                            }
                        ],
                        "annotations": [
                            {
                                "image_id": 1,
                                "category_id": 2,
                                "bbox": [10, 10, 20, 20],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            predictions_file = root / "predictions.json"
            predictions_file.write_text(
                json.dumps(
                    [
                        {
                            "image": "frame.png",
                            "predictions": [
                                {
                                    "label": "car",
                                    "score": 0.95,
                                    "box": [10, 10, 30, 30],
                                }
                            ],
                        }
                    ]
                ),
                encoding="utf-8",
            )
            output_dir = root / "output"

            code, stdout, stderr = invoke_cli(
                [
                    "--format",
                    "coco",
                    "--images-dir",
                    str(images_dir),
                    "--coco-json",
                    str(coco_path),
                    "--predictions",
                    str(predictions_file),
                    "--output-dir",
                    str(output_dir),
                    "--confidence-threshold",
                    "0.5",
                    "--iou-threshold",
                    "0.5",
                ]
            )

            self.assertEqual(code, 0, stderr)
            self.assertIn("Evaluated 1 image(s)", stdout)
            report = json.loads(
                (output_dir / REPORT_JSON_FILENAME).read_text(encoding="utf-8")
            )
            self.assertEqual(report["classes"], ["car", "person"])
            self.assertEqual(report["counts"]["true_positives"], 1)
            self.assertNotIn("overlays", [path.name for path in output_dir.iterdir()])

    def test_dataset_validation_failure_prints_all_errors_and_writes_nothing(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            images_dir, labels_dir, classes_file = create_yolo_dataset(root)
            with (labels_dir / "cam" / "a.txt").open("a", encoding="utf-8") as handle:
                handle.write("9 0.5 0.5 0.2 0.2\n0 0.1 0.5 0.5 0.5\n")
            (labels_dir / "ghost.txt").write_text("", encoding="utf-8")
            predictions_file = write_predictions_file(root / "predictions.json")
            output_dir = root / "output"

            code, stdout, stderr = invoke_cli(
                [
                    "--format",
                    "yolo",
                    "--images-dir",
                    str(images_dir),
                    "--labels-dir",
                    str(labels_dir),
                    "--classes-file",
                    str(classes_file),
                    "--predictions",
                    str(predictions_file),
                    "--output-dir",
                    str(output_dir),
                ]
            )

            self.assertEqual(code, 1)
            self.assertEqual(stdout, "")
            self.assertIn("input validation issue(s)", stderr)
            self.assertIn("line 2", stderr)
            self.assertIn("line 3", stderr)
            self.assertIn("unknown class id 9", stderr)
            self.assertIn("outside image bounds", stderr)
            self.assertIn("missing image", stderr)
            self.assertFalse((output_dir / REPORT_JSON_FILENAME).exists())
            self.assertFalse((output_dir / REPORT_MARKDOWN_FILENAME).exists())
            self.assertFalse((output_dir / OVERLAY_SUBDIR).exists())

    def test_prediction_validation_failure_prints_all_errors_and_writes_nothing(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            images_dir, labels_dir, classes_file = create_yolo_dataset(root)
            predictions_file = write_predictions_file(
                root / "predictions.json",
                [
                    {
                        "image": "missing.jpg",
                        "predictions": [
                            {
                                "label": "person",
                                "score": 0.9,
                                "box": [0, 0, 10, 10],
                            }
                        ],
                    },
                    {
                        "image": "cam/a.jpg",
                        "predictions": [
                            {
                                "label": "person",
                                "score": 1.5,
                                "box": [0, 0, 10, 10],
                            },
                            {
                                "label": "unknown",
                                "score": 0.5,
                                "box": [40, 40, 20, 20],
                            },
                        ],
                    },
                ],
            )
            output_dir = root / "output"

            code, stdout, stderr = invoke_cli(
                [
                    "--format",
                    "yolo",
                    "--images-dir",
                    str(images_dir),
                    "--labels-dir",
                    str(labels_dir),
                    "--classes-file",
                    str(classes_file),
                    "--predictions",
                    str(predictions_file),
                    "--output-dir",
                    str(output_dir),
                ]
            )

            self.assertEqual(code, 1)
            self.assertEqual(stdout, "")
            self.assertIn("[0].image", stderr)
            self.assertIn("unknown image path", stderr)
            self.assertIn("[1].predictions[0]", stderr)
            self.assertIn("within [0, 1]", stderr)
            self.assertIn("[1].predictions[1]", stderr)
            self.assertIn("unknown label", stderr)
            self.assertIn("x2 > x1", stderr)
            self.assertFalse((output_dir / REPORT_JSON_FILENAME).exists())
            self.assertFalse((output_dir / REPORT_MARKDOWN_FILENAME).exists())

    def test_missing_predictions_file_and_bad_output_dir_fail(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            images_dir, labels_dir, classes_file = create_yolo_dataset(root)
            output_dir = root / "output"
            missing_predictions = root / "missing.json"

            code, _, stderr = invoke_cli(
                [
                    "--format",
                    "yolo",
                    "--images-dir",
                    str(images_dir),
                    "--labels-dir",
                    str(labels_dir),
                    "--classes-file",
                    str(classes_file),
                    "--predictions",
                    str(missing_predictions),
                    "--output-dir",
                    str(output_dir),
                ]
            )
            self.assertEqual(code, 1)
            self.assertIn("prediction file does not exist", stderr)
            self.assertFalse((output_dir / REPORT_JSON_FILENAME).exists())

            predictions_file = write_predictions_file(root / "predictions.json")
            blocked_output = root / "output-is-file"
            blocked_output.write_text("not a directory", encoding="utf-8")
            code, _, stderr = invoke_cli(
                [
                    "--format",
                    "yolo",
                    "--images-dir",
                    str(images_dir),
                    "--labels-dir",
                    str(labels_dir),
                    "--classes-file",
                    str(classes_file),
                    "--predictions",
                    str(predictions_file),
                    "--output-dir",
                    str(blocked_output),
                ]
            )
            self.assertEqual(code, 1)
            self.assertIn("output directory is not usable", stderr)
            self.assertEqual(
                blocked_output.read_text(encoding="utf-8"),
                "not a directory",
            )

    def test_cli_config_and_overlay_validation_failures(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            images_dir, labels_dir, classes_file = create_yolo_dataset(root)
            predictions_file = write_predictions_file(root / "predictions.json")
            output_dir = root / "output"

            base_args = [
                "--format",
                "yolo",
                "--images-dir",
                str(images_dir),
                "--labels-dir",
                str(labels_dir),
                "--classes-file",
                str(classes_file),
                "--predictions",
                str(predictions_file),
                "--output-dir",
                str(output_dir),
            ]

            code, _, stderr = invoke_cli(
                base_args + ["--confidence-threshold", "1.5", "--iou-threshold", "0"]
            )
            self.assertEqual(code, 1)
            self.assertIn("--confidence-threshold", stderr)
            self.assertIn("--iou-threshold", stderr)
            self.assertFalse((output_dir / REPORT_JSON_FILENAME).exists())

            code, _, stderr = invoke_cli(base_args + ["--overlay-image", "missing.jpg"])
            self.assertEqual(code, 1)
            self.assertIn("unknown dataset image path", stderr)
            self.assertFalse((output_dir / REPORT_JSON_FILENAME).exists())

            code, _, stderr = invoke_cli(
                [
                    "--format",
                    "coco",
                    "--images-dir",
                    str(images_dir),
                    "--predictions",
                    str(predictions_file),
                    "--output-dir",
                    str(output_dir),
                ]
            )
            self.assertEqual(code, 1)
            self.assertIn("--coco-json is required", stderr)

    def test_overlays_flag_renders_all_images(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            images_dir, labels_dir, classes_file = create_yolo_dataset(root)
            write_image(images_dir / "cam" / "b.jpg", 100, 100)
            predictions_file = write_predictions_file(root / "predictions.json")
            output_dir = root / "output"

            code, _, stderr = invoke_cli(
                [
                    "--format",
                    "yolo",
                    "--images-dir",
                    str(images_dir),
                    "--labels-dir",
                    str(labels_dir),
                    "--classes-file",
                    str(classes_file),
                    "--predictions",
                    str(predictions_file),
                    "--output-dir",
                    str(output_dir),
                    "--overlays",
                ]
            )

            self.assertEqual(code, 0, stderr)
            self.assertTrue((output_dir / OVERLAY_SUBDIR / "cam" / "a.jpg").is_file())
            self.assertTrue((output_dir / OVERLAY_SUBDIR / "cam" / "b.jpg").is_file())


if __name__ == "__main__":
    unittest.main()
