"""Tests for deterministic reports, Markdown summaries, and overlays."""

from __future__ import annotations

import hashlib
import json
import math
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

from myVision.detection_evaluation.dataset import load_yolo_dataset
from myVision.detection_evaluation.metrics import evaluate_predictions
from myVision.detection_evaluation.models import (
    Box,
    EvaluationDataset,
    GroundTruthBox,
    ImageRecord,
    PredictionBox,
    PredictionSet,
)
from myVision.detection_evaluation.predictions import load_predictions
from myVision.detection_evaluation.report import (
    REPORT_JSON_FILENAME,
    REPORT_MARKDOWN_FILENAME,
    build_report,
    render_markdown,
    write_reports,
)
from myVision.detection_evaluation.visualization import (
    CONFUSION_COLOR,
    FN_COLOR,
    FP_COLOR,
    OVERLAY_SUBDIR,
    TP_COLOR,
    generate_overlays,
)


def make_overlay_case() -> tuple[EvaluationDataset, PredictionSet]:
    dataset = EvaluationDataset(
        classes=("car", "person"),
        images={
            "sub/frame.png": ImageRecord(path="sub/frame.png", width=400, height=300),
            "other.png": ImageRecord(path="other.png", width=400, height=300),
        },
        ground_truths=(
            GroundTruthBox(
                image_path="sub/frame.png",
                label="car",
                box=Box(10, 10, 50, 50),
            ),
            GroundTruthBox(
                image_path="sub/frame.png",
                label="person",
                box=Box(100, 10, 140, 50),
            ),
            GroundTruthBox(
                image_path="sub/frame.png",
                label="car",
                box=Box(300, 10, 340, 50),
            ),
        ),
    )
    predictions = PredictionSet(
        predictions={
            "sub/frame.png": (
                PredictionBox(
                    image_path="sub/frame.png",
                    label="car",
                    score=0.9,
                    box=Box(10, 10, 50, 50),
                    index=0,
                ),
                PredictionBox(
                    image_path="sub/frame.png",
                    label="car",
                    score=0.8,
                    box=Box(100, 10, 140, 50),
                    index=1,
                ),
                PredictionBox(
                    image_path="sub/frame.png",
                    label="person",
                    score=0.7,
                    box=Box(200, 10, 240, 50),
                    index=2,
                ),
            )
        }
    )
    return dataset, predictions


def write_image(path: Path, width: int, height: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = np.zeros((height, width, 3), dtype=np.uint8)
    if not cv2.imwrite(str(path), image):
        raise AssertionError(f"failed to write image {path}")


class TestReportGeneration(unittest.TestCase):
    def test_report_contains_required_sections_and_is_finite(self) -> None:
        dataset, predictions = make_overlay_case()
        result = evaluate_predictions(dataset, predictions)
        report = build_report(result)

        self.assertEqual(report["schema_version"], "1.0")
        self.assertEqual(report["parameters"]["confidence_threshold"], 0.5)
        self.assertEqual(report["classes"], ["car", "person"])
        self.assertEqual(report["counts"]["ground_truths"], 3)
        self.assertEqual(report["counts"]["predictions_total"], 3)
        self.assertEqual(report["counts"]["predictions_evaluated"], 3)
        self.assertEqual(report["counts"]["predictions_below_threshold"], 0)
        self.assertEqual(report["counts"]["true_positives"], 1)
        self.assertEqual(report["counts"]["false_positives"], 2)
        self.assertEqual(report["counts"]["false_negatives"], 2)
        self.assertEqual(report["counts"]["confusions"], 1)
        self.assertEqual(
            [item["label"] for item in report["per_class"]],
            ["car", "person"],
        )
        matrix = report["confusion_matrix"]
        self.assertEqual(matrix["row_labels"], ["car", "person", "background"])
        self.assertEqual(matrix["column_labels"], ["car", "person", "background"])
        self.assertEqual(
            matrix["matrix"],
            [[1, 0, 1], [1, 0, 0], [0, 1, 0]],
        )
        self.assertEqual(report["size_buckets"]["medium"]["ground_truths"], 3)
        self.assertEqual(report["size_buckets"]["medium"]["false_positives"], 2)
        self.assertAlmostEqual(
            report["size_buckets"]["medium"]["recall"], 1.0 / 3.0, places=5
        )
        self.assertIn("map_50", report["map"])
        self.assertIn("per_class", report["map"])

        serialized = json.dumps(report, allow_nan=False)
        self.assertNotIn("NaN", serialized)
        self.assertNotIn("Infinity", serialized)

        def assert_finite(value: object) -> None:
            if isinstance(value, float):
                self.assertTrue(math.isfinite(value))
            elif isinstance(value, dict):
                for item in value.values():
                    assert_finite(item)
            elif isinstance(value, list):
                for item in value:
                    assert_finite(item)

        assert_finite(report)

    def test_markdown_summary_contains_metrics_and_failure_stats(self) -> None:
        dataset, predictions = make_overlay_case()
        result = evaluate_predictions(dataset, predictions)
        report = build_report(result)
        markdown = render_markdown(report)

        self.assertIn("# Detection Evaluation Report", markdown)
        self.assertIn("## Parameters", markdown)
        self.assertIn("## Failure Statistics", markdown)
        self.assertIn("## Overall Metrics", markdown)
        self.assertIn("## Per-Class Metrics", markdown)
        self.assertIn("## Confusion Matrix", markdown)
        self.assertIn("## Average Precision", markdown)
        self.assertIn("## Size Buckets", markdown)
        self.assertIn("Class confusions", markdown)
        self.assertNotIn("NaN", markdown)
        self.assertNotIn("Infinity", markdown)

        composed = dataset
        no_predictions = evaluate_predictions(composed, PredictionSet(predictions={}))
        empty_markdown = render_markdown(build_report(no_predictions))
        self.assertIn("0.0000", empty_markdown)
        self.assertNotIn("NaN", empty_markdown)
        self.assertNotIn("Infinity", empty_markdown)

    def test_reports_are_deterministic_across_traversal_and_input_order(self) -> None:
        reports: list[str] = []
        markdowns: list[str] = []
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            for variant, image_order, prediction_order in (
                ("first", ("b.png", "a.png"), ("b.png", "a.png")),
                ("second", ("a.png", "b.png"), ("a.png", "b.png")),
            ):
                variant_root = root / variant
                images_dir = variant_root / "images"
                labels_dir = variant_root / "labels"
                classes_file = variant_root / "classes.txt"
                labels_dir.mkdir(parents=True)
                classes_file.write_text("zebra\ncar\n", encoding="utf-8")
                for filename in image_order:
                    write_image(images_dir / filename, 100, 100)
                    (labels_dir / Path(filename).with_suffix(".txt")).write_text(
                        "1 0.5 0.5 0.5 0.5\n", encoding="utf-8"
                    )
                predictions_payload = []
                for filename in prediction_order:
                    predictions_payload.append(
                        {
                            "image": filename,
                            "predictions": [
                                {
                                    "label": "car",
                                    "score": 0.9,
                                    "box": [25, 25, 75, 75],
                                }
                            ],
                        }
                    )
                predictions_file = variant_root / "predictions.json"
                predictions_file.write_text(
                    json.dumps(predictions_payload), encoding="utf-8"
                )
                dataset = load_yolo_dataset(images_dir, labels_dir, classes_file)
                prediction_set = load_predictions(predictions_file, dataset)
                result = evaluate_predictions(dataset, prediction_set)
                report = build_report(result)
                reports.append(
                    json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False)
                )
                markdowns.append(render_markdown(report))

                output_a = variant_root / "out-a"
                output_b = variant_root / "out-b"
                write_reports(output_a, report, markdowns[-1])
                write_reports(output_b, report, markdowns[-1])
                self.assertEqual(
                    (output_a / REPORT_JSON_FILENAME).read_bytes(),
                    (output_b / REPORT_JSON_FILENAME).read_bytes(),
                )
                self.assertEqual(
                    (output_a / REPORT_MARKDOWN_FILENAME).read_bytes(),
                    (output_b / REPORT_MARKDOWN_FILENAME).read_bytes(),
                )

        self.assertEqual(reports[0], reports[1])
        self.assertEqual(markdowns[0], markdowns[1])

    def test_write_reports_creates_json_and_markdown_files(self) -> None:
        dataset, predictions = make_overlay_case()
        result = evaluate_predictions(dataset, predictions)
        report = build_report(result)
        markdown = render_markdown(report)
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir) / "nested" / "out"
            json_path, markdown_path = write_reports(output_dir, report, markdown)

            self.assertEqual(json_path.name, REPORT_JSON_FILENAME)
            self.assertEqual(markdown_path.name, REPORT_MARKDOWN_FILENAME)
            self.assertTrue(json_path.is_file())
            self.assertTrue(markdown_path.is_file())
            loaded = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(loaded, report)
            self.assertEqual(markdown_path.read_text(encoding="utf-8"), markdown)
            leftovers = list(output_dir.glob(".detection-evaluation-*"))
            self.assertEqual(leftovers, [])


class TestOverlayGeneration(unittest.TestCase):
    def test_generates_overlays_with_distinct_colors_without_touching_source(
        self,
    ) -> None:
        dataset, predictions = make_overlay_case()
        result = evaluate_predictions(dataset, predictions)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            images_dir = root / "images"
            output_dir = root / "output"
            source_path = images_dir / "sub" / "frame.png"
            write_image(source_path, 400, 300)
            write_image(images_dir / "other.png", 400, 300)
            source_hash = hashlib.sha256(source_path.read_bytes()).hexdigest()
            source_files_before = sorted(
                path.relative_to(images_dir).as_posix()
                for path in images_dir.rglob("*")
                if path.is_file()
            )

            written = generate_overlays(
                dataset,
                result,
                images_dir,
                output_dir,
                image_paths=["sub/frame.png"],
            )

            expected_path = output_dir / OVERLAY_SUBDIR / "sub" / "frame.png"
            self.assertEqual(written, [expected_path])
            self.assertTrue(expected_path.is_file())
            self.assertFalse((output_dir / OVERLAY_SUBDIR / "other.png").exists())
            self.assertEqual(
                hashlib.sha256(source_path.read_bytes()).hexdigest(),
                source_hash,
            )
            self.assertEqual(
                sorted(
                    path.relative_to(images_dir).as_posix()
                    for path in images_dir.rglob("*")
                    if path.is_file()
                ),
                source_files_before,
            )

            original = cv2.imread(str(source_path))
            rendered = cv2.imread(str(expected_path))
            assert original is not None
            assert rendered is not None
            self.assertEqual(rendered.shape, original.shape)
            self.assertFalse(np.array_equal(rendered, original))

            colors = [TP_COLOR, FP_COLOR, FN_COLOR, CONFUSION_COLOR]
            self.assertEqual(len(set(colors)), 4)
            for color in colors:
                matches = np.all(rendered == np.array(color), axis=2)
                self.assertGreater(
                    int(matches.sum()),
                    0,
                    f"expected overlay color {color} in rendered image",
                )

    def test_rejects_unknown_overlay_image_path(self) -> None:
        dataset, predictions = make_overlay_case()
        result = evaluate_predictions(dataset, predictions)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            images_dir = root / "images"
            write_image(images_dir / "sub" / "frame.png", 400, 300)
            with self.assertRaises(ValueError):
                generate_overlays(
                    dataset,
                    result,
                    images_dir,
                    root / "out",
                    image_paths=["missing.png"],
                )


if __name__ == "__main__":
    unittest.main()
