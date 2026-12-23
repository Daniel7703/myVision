"""Tests for standardized prediction JSON loading and validation."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from myVision.detection_evaluation.models import (
    EvaluationDataset,
    EvaluationInputError,
    ImageRecord,
)
from myVision.detection_evaluation.predictions import load_predictions


def make_dataset() -> EvaluationDataset:
    return EvaluationDataset(
        classes=("car", "person"),
        images={
            "a.jpg": ImageRecord(path="a.jpg", width=100, height=80),
            "sub/b.png": ImageRecord(path="sub/b.png", width=200, height=100),
        },
        ground_truths=(),
    )


class TestPredictionLoading(unittest.TestCase):
    def test_loads_valid_predictions_and_preserves_index(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            predictions_path = Path(temp_dir) / "predictions.json"
            payload = [
                {
                    "image": "sub/b.png",
                    "predictions": [
                        {
                            "label": "person",
                            "score": 0.9,
                            "box": [0, 0, 200, 100],
                        }
                    ],
                },
                {
                    "image": "./a.jpg",
                    "predictions": [
                        {
                            "label": "car",
                            "score": 0.25,
                            "box": [10.5, 5, 50.25, 40],
                        },
                        {
                            "label": "person",
                            "score": 0.5,
                            "box": [1, 2, 3, 4],
                        },
                    ],
                },
            ]
            predictions_path.write_text(json.dumps(payload), encoding="utf-8")

            result = load_predictions(predictions_path, make_dataset())

        self.assertEqual(result.total_count(), 3)
        self.assertEqual(list(result.predictions), ["a.jpg", "sub/b.png"])
        self.assertEqual(result.for_image("missing.jpg"), ())
        first = result.for_image("a.jpg")
        self.assertEqual([item.index for item in first], [0, 1])
        self.assertEqual([item.label for item in first], ["car", "person"])
        self.assertEqual([item.score for item in first], [0.25, 0.5])
        self.assertEqual(first[0].box.as_list(), [10.5, 5.0, 50.25, 40.0])

    def test_loads_empty_prediction_list(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            predictions_path = Path(temp_dir) / "predictions.json"
            predictions_path.write_text("[]", encoding="utf-8")

            result = load_predictions(predictions_path, make_dataset())

        self.assertEqual(result.total_count(), 0)
        self.assertEqual(result.for_image("a.jpg"), ())

    def test_loads_entry_with_empty_predictions(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            predictions_path = Path(temp_dir) / "predictions.json"
            payload = [{"image": "a.jpg", "predictions": []}]
            predictions_path.write_text(json.dumps(payload), encoding="utf-8")

            result = load_predictions(predictions_path, make_dataset())

        self.assertEqual(result.total_count(), 0)
        self.assertEqual(result.for_image("a.jpg"), ())

    def test_collects_prediction_validation_errors_with_indexes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            predictions_path = Path(temp_dir) / "predictions.json"
            payload = [
                "not an object",
                {
                    "image": "unknown.jpg",
                    "predictions": [
                        {
                            "label": "car",
                            "score": 0.5,
                            "box": [0, 0, 10, 10],
                        }
                    ],
                },
                {
                    "image": "a.jpg",
                    "predictions": [
                        {
                            "label": "truck",
                            "score": 0.5,
                            "box": [0, 0, 10, 10],
                        },
                        {
                            "label": "car",
                            "score": 1.5,
                            "box": [0, 0, 10, 10],
                        },
                        {
                            "label": "car",
                            "score": -0.1,
                            "box": [0, 0, 10, 10],
                        },
                        {
                            "label": "car",
                            "score": float("nan"),
                            "box": [0, 0, 10, 10],
                        },
                        {
                            "label": "car",
                            "score": 0.5,
                            "box": [10, 10, 5, 20],
                        },
                        {
                            "label": "car",
                            "score": 0.5,
                            "box": [0, 10, 10, 5],
                        },
                        {
                            "label": "car",
                            "score": 0.5,
                            "box": [0, 0, 101, 10],
                        },
                        {
                            "label": "car",
                            "score": 0.5,
                            "box": [-1, 0, 10, 10],
                        },
                        {
                            "label": "car",
                            "score": 0.5,
                            "box": [0, 0, 10],
                        },
                        {
                            "label": "car",
                            "score": True,
                            "box": [0, 0, 10, 10],
                        },
                        {
                            "label": 123,
                            "score": 0.5,
                            "box": [0, 0, 10, 10],
                        },
                        "not a prediction",
                    ],
                },
                {"image": "a.jpg", "predictions": []},
                {
                    "image": "sub/b.png",
                    "predictions": "not a list",
                },
                {"predictions": []},
                {"image": "../escape.jpg", "predictions": []},
            ]
            predictions_path.write_text(json.dumps(payload), encoding="utf-8")

            with self.assertRaises(EvaluationInputError) as context:
                load_predictions(predictions_path, make_dataset())

        issues = context.exception.issues
        source = str(predictions_path)
        self.assertTrue(all(issue.source == source for issue in issues))

        def has_issue(location: str, fragment: str) -> bool:
            return any(
                issue.location == location and fragment in issue.message
                for issue in issues
            )

        self.assertTrue(has_issue("[0]", "image entry must be an object"))
        self.assertTrue(has_issue("[1].image", "unknown image path"))
        self.assertTrue(has_issue("[2].predictions[0]", "unknown label"))
        self.assertTrue(has_issue("[2].predictions[1]", "within [0, 1]"))
        self.assertTrue(has_issue("[2].predictions[2]", "within [0, 1]"))
        self.assertTrue(has_issue("[2].predictions[3]", "finite number"))
        self.assertTrue(has_issue("[2].predictions[4]", "x2 > x1"))
        self.assertTrue(has_issue("[2].predictions[5]", "y2 > y1"))
        self.assertTrue(has_issue("[2].predictions[6]", "outside image bounds"))
        self.assertTrue(has_issue("[2].predictions[7]", "negative coordinates"))
        self.assertTrue(has_issue("[2].predictions[8]", "four numbers"))
        self.assertTrue(has_issue("[2].predictions[9]", "finite number"))
        self.assertTrue(has_issue("[2].predictions[10]", "label must be a string"))
        self.assertTrue(
            has_issue("[2].predictions[11]", "prediction must be an object")
        )
        self.assertTrue(has_issue("[3].image", "duplicate prediction entry"))
        self.assertTrue(has_issue("[4].predictions", "predictions must be a list"))
        self.assertTrue(has_issue("[5].image", "image must be a non-empty string"))
        self.assertTrue(has_issue("[6].image", "invalid image path"))

    def test_rejects_missing_file_malformed_json_and_non_list_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            missing = root / "missing.json"
            with self.assertRaises(EvaluationInputError) as context:
                load_predictions(missing, make_dataset())
            self.assertIn("does not exist", context.exception.issues[0].message)

            malformed = root / "bad.json"
            malformed.write_text("{bad", encoding="utf-8")
            with self.assertRaises(EvaluationInputError) as context:
                load_predictions(malformed, make_dataset())
            self.assertIn("line 1", context.exception.issues[0].location)
            self.assertIn("invalid JSON", context.exception.issues[0].message)

            non_list = root / "object.json"
            non_list.write_text("{}", encoding="utf-8")
            with self.assertRaises(EvaluationInputError) as context:
                load_predictions(non_list, make_dataset())
            self.assertIn("must be a list", context.exception.issues[0].message)


if __name__ == "__main__":
    unittest.main()
