"""Tests for YOLO and COCO dataset loading and validation."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

from myVision.detection_evaluation.dataset import load_coco_dataset, load_yolo_dataset
from myVision.detection_evaluation.models import EvaluationInputError


def write_image(path: Path, width: int = 100, height: int = 100) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = np.zeros((height, width, 3), dtype=np.uint8)
    if not cv2.imwrite(str(path), image):
        raise AssertionError(f"failed to write test image {path}")


class TestYoloDatasetLoading(unittest.TestCase):
    def test_loads_images_labels_and_sorted_classes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            images_dir = root / "images"
            labels_dir = root / "labels"
            classes_file = root / "classes.txt"
            labels_dir.mkdir()
            classes_file.write_text("zebra\nperson\ncar\n", encoding="utf-8")

            write_image(images_dir / "cam" / "a.jpg", 200, 100)
            write_image(images_dir / "cam" / "b.png", 50, 80)
            (labels_dir / "cam").mkdir()
            (labels_dir / "cam" / "a.txt").write_text(
                "2 0.5 0.5 0.2 0.4\n", encoding="utf-8"
            )
            (labels_dir / "cam" / "b.txt").write_text(
                "1 0.5 0.5 1.0 1.0\n2 0.2 0.2 0.2 0.2\n",
                encoding="utf-8",
            )

            dataset = load_yolo_dataset(images_dir, labels_dir, classes_file)

        self.assertEqual(dataset.classes, ("car", "person", "zebra"))
        self.assertEqual(dataset.image_paths(), ("cam/a.jpg", "cam/b.png"))
        self.assertEqual(dataset.images["cam/a.jpg"].width, 200)
        self.assertEqual(dataset.images["cam/a.jpg"].height, 100)
        self.assertEqual(dataset.images["cam/b.png"].width, 50)
        self.assertEqual(dataset.images["cam/b.png"].height, 80)

        first_boxes = dataset.ground_truths_by_image()["cam/a.jpg"]
        self.assertEqual(len(first_boxes), 1)
        self.assertEqual(first_boxes[0].label, "car")
        self.assertAlmostEqual(first_boxes[0].box.x1, 80.0)
        self.assertAlmostEqual(first_boxes[0].box.y1, 30.0)
        self.assertAlmostEqual(first_boxes[0].box.x2, 120.0)
        self.assertAlmostEqual(first_boxes[0].box.y2, 70.0)

        second_boxes = dataset.ground_truths_by_image()["cam/b.png"]
        self.assertEqual(
            [item.label for item in second_boxes],
            ["car", "person"],
        )
        expected_boxes = [
            (5.0, 8.0, 15.0, 24.0),
            (0.0, 0.0, 50.0, 80.0),
        ]
        for item, expected in zip(second_boxes, expected_boxes):
            actual = (
                item.box.x1,
                item.box.y1,
                item.box.x2,
                item.box.y2,
            )
            for got, want in zip(actual, expected):
                self.assertAlmostEqual(got, want)

    def test_image_without_label_file_has_zero_boxes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            images_dir = root / "images"
            labels_dir = root / "labels"
            classes_file = root / "classes.txt"
            labels_dir.mkdir()
            classes_file.write_text("person\n", encoding="utf-8")
            write_image(images_dir / "empty.jpg")

            dataset = load_yolo_dataset(images_dir, labels_dir, classes_file)

        self.assertEqual(dataset.ground_truths, ())
        self.assertIn("empty.jpg", dataset.images)

    def test_collects_yolo_validation_errors_with_locations(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            images_dir = root / "images"
            labels_dir = root / "labels"
            classes_file = root / "classes.txt"
            labels_dir.mkdir()
            classes_file.write_text("car\nperson\n", encoding="utf-8")

            write_image(images_dir / "ok.jpg")
            write_image(images_dir / "dupe.jpg")
            write_image(images_dir / "dupe.png")
            (labels_dir / "ok.txt").write_text(
                "5 0.5 0.5 0.5 0.5\n"
                "0 0.1 0.5 0.5 0.5\n"
                "0 0.5 0.5\n"
                "bad 0.5 0.5 0.2 0.2\n"
                "0 nan 0.5 0.2 0.2\n",
                encoding="utf-8",
            )
            (labels_dir / "ghost.txt").write_text("", encoding="utf-8")

            with self.assertRaises(EvaluationInputError) as context:
                load_yolo_dataset(images_dir, labels_dir, classes_file)

            issues = context.exception.issues
            messages = [str(issue) for issue in issues]
            labels_source = str(labels_dir / "ok.txt")

            self.assertGreaterEqual(len(issues), 7)
            self.assertTrue(
                any(
                    issue.source == labels_source
                    and issue.location == "line 1"
                    and "unknown class id 5" in issue.message
                    for issue in issues
                )
            )
            self.assertTrue(
                any(
                    issue.source == labels_source
                    and issue.location == "line 2"
                    and "outside image bounds" in issue.message
                    for issue in issues
                )
            )
            self.assertTrue(
                any(
                    issue.source == labels_source
                    and issue.location == "line 3"
                    and "expected 5 values" in issue.message
                    for issue in issues
                )
            )
            self.assertTrue(
                any(
                    issue.source == labels_source
                    and issue.location == "line 4"
                    and "invalid class id" in issue.message
                    for issue in issues
                )
            )
            self.assertTrue(
                any(
                    issue.source == labels_source
                    and issue.location == "line 5"
                    and "finite" in issue.message
                    for issue in issues
                )
            )
            self.assertTrue(
                any(
                    issue.source == str(labels_dir / "ghost.txt")
                    and "missing image" in issue.message
                    for issue in issues
                )
            )
            self.assertTrue(
                any(
                    "multiple images share the same label file" in message
                    for message in messages
                )
            )

    def test_rejects_empty_or_missing_class_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            images_dir = root / "images"
            labels_dir = root / "labels"
            classes_file = root / "classes.txt"
            images_dir.mkdir()
            labels_dir.mkdir()
            classes_file.write_text("\n  \n", encoding="utf-8")

            with self.assertRaises(EvaluationInputError) as context:
                load_yolo_dataset(images_dir, labels_dir, classes_file)
            self.assertTrue(
                any(
                    "class list is empty" in issue.message
                    for issue in context.exception.issues
                )
            )

            classes_file.unlink()
            with self.assertRaises(EvaluationInputError) as context:
                load_yolo_dataset(images_dir, labels_dir, classes_file)
            self.assertTrue(
                any(
                    "does not exist" in issue.message
                    for issue in context.exception.issues
                )
            )

    def test_rejects_missing_directories(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            classes_file = root / "classes.txt"
            classes_file.write_text("car\n", encoding="utf-8")
            with self.assertRaises(EvaluationInputError) as context:
                load_yolo_dataset(
                    root / "missing-images",
                    root / "missing-labels",
                    classes_file,
                )
            messages = [issue.message for issue in context.exception.issues]
            self.assertTrue(
                any("images directory does not exist" in msg for msg in messages)
            )
            self.assertTrue(
                any("labels directory does not exist" in msg for msg in messages)
            )


class TestCocoDatasetLoading(unittest.TestCase):
    def test_loads_coco_images_categories_and_annotations(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            images_dir = root / "images"
            write_image(images_dir / "nested" / "one.png", 320, 240)
            write_image(images_dir / "two.jpg", 640, 480)
            coco_data = {
                "categories": [
                    {"id": 1, "name": "person"},
                    {"id": 2, "name": "car"},
                ],
                "images": [
                    {
                        "id": 10,
                        "file_name": "./nested/one.png",
                        "width": 320,
                        "height": 240,
                    },
                    {
                        "id": 11,
                        "file_name": "two.jpg",
                        "width": 640,
                        "height": 480,
                    },
                ],
                "annotations": [
                    {
                        "id": 1,
                        "image_id": 10,
                        "category_id": 2,
                        "bbox": [10, 20, 100, 50],
                    },
                    {
                        "id": 2,
                        "image_id": 11,
                        "category_id": 1,
                        "bbox": [0, 0, 320, 240],
                    },
                ],
            }
            coco_path = root / "annotations.json"
            coco_path.write_text(json.dumps(coco_data), encoding="utf-8")

            dataset = load_coco_dataset(coco_path, images_dir)

        self.assertEqual(dataset.classes, ("car", "person"))
        self.assertEqual(dataset.image_paths(), ("nested/one.png", "two.jpg"))
        self.assertEqual(dataset.images["nested/one.png"].width, 320)
        self.assertEqual(dataset.images["nested/one.png"].height, 240)
        boxes = dataset.ground_truths_by_image()["nested/one.png"]
        self.assertEqual(len(boxes), 1)
        self.assertEqual(boxes[0].label, "car")
        self.assertEqual(
            (boxes[0].box.x1, boxes[0].box.y1, boxes[0].box.x2, boxes[0].box.y2),
            (10.0, 20.0, 110.0, 70.0),
        )
        person_boxes = dataset.ground_truths_by_image()["two.jpg"]
        self.assertEqual(person_boxes[0].label, "person")
        self.assertEqual(person_boxes[0].box.area, 320.0 * 240.0)

    def test_collects_coco_validation_errors_with_locations(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            images_dir = root / "images"
            write_image(images_dir / "a.png", 100, 100)
            coco_data = {
                "categories": [
                    {"id": 1, "name": "person"},
                    {"id": 2, "name": "car"},
                    {"id": 3, "name": "person"},
                ],
                "images": [
                    {"id": 1, "file_name": "a.png", "width": 100, "height": 100},
                    {"id": 1, "file_name": "a.png", "width": 100, "height": 100},
                    {"id": 2, "file_name": "a.png", "width": 100, "height": 100},
                    {"id": 3, "file_name": "missing.png", "width": 100, "height": 100},
                    {
                        "id": 4,
                        "file_name": "../escape.png",
                        "width": 100,
                        "height": 100,
                    },
                ],
                "annotations": [
                    {"image_id": 999, "category_id": 1, "bbox": [0, 0, 10, 10]},
                    {"image_id": 1, "category_id": 99, "bbox": [0, 0, 10, 10]},
                    {"image_id": 1, "category_id": 1, "bbox": [0, 0, 500, 200]},
                    {"image_id": 1, "category_id": 1, "bbox": [10, 10, 0, 5]},
                    {"image_id": 1, "category_id": 1, "bbox": [10, 10]},
                    "bad annotation",
                ],
            }
            coco_path = root / "annotations.json"
            coco_path.write_text(json.dumps(coco_data), encoding="utf-8")

            with self.assertRaises(EvaluationInputError) as context:
                load_coco_dataset(coco_path, images_dir)

        issues = context.exception.issues
        source = str(coco_path)
        self.assertTrue(all(issue.source == source for issue in issues))
        self.assertTrue(
            any(
                issue.location == "categories[2]"
                and "duplicate category name" in issue.message
                for issue in issues
            )
        )
        self.assertTrue(
            any(
                issue.location == "images[1].id"
                and "duplicate image id 1" in issue.message
                for issue in issues
            )
        )
        self.assertTrue(
            any(
                issue.location == "images[2].file_name"
                and "duplicate image record" in issue.message
                for issue in issues
            )
        )
        self.assertTrue(
            any(
                issue.location == "images[3].file_name"
                and "missing image file" in issue.message
                for issue in issues
            )
        )
        self.assertTrue(
            any(
                issue.location == "images[4]"
                and "invalid file_name" in issue.message
                and "must not contain '..'" in issue.message
                for issue in issues
            )
        )
        self.assertTrue(
            any(
                issue.location == "annotations[0]"
                and "missing image id 999" in issue.message
                for issue in issues
            )
        )
        self.assertTrue(
            any(
                issue.location == "annotations[1]"
                and "unknown category_id 99" in issue.message
                for issue in issues
            )
        )
        self.assertTrue(
            any(
                issue.location == "annotations[2]"
                and "outside image bounds" in issue.message
                for issue in issues
            )
        )
        self.assertTrue(
            any(
                issue.location == "annotations[3]"
                and "width and height must be positive" in issue.message
                for issue in issues
            )
        )
        self.assertTrue(
            any(
                issue.location == "annotations[4]"
                and "bbox must be a list of four numbers" in issue.message
                for issue in issues
            )
        )
        self.assertTrue(
            any(
                issue.location == "annotations[5]"
                and "annotation must be an object" in issue.message
                for issue in issues
            )
        )

    def test_rejects_empty_categories_and_invalid_json(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            images_dir = root / "images"
            images_dir.mkdir()
            coco_path = root / "annotations.json"
            coco_path.write_text(
                json.dumps({"categories": [], "images": [], "annotations": []}),
                encoding="utf-8",
            )
            with self.assertRaises(EvaluationInputError) as context:
                load_coco_dataset(coco_path, images_dir)
            self.assertTrue(
                any(
                    "class list is empty" in issue.message
                    for issue in context.exception.issues
                )
            )

            coco_path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(EvaluationInputError) as context:
                load_coco_dataset(coco_path, images_dir)
            issue = context.exception.issues[0]
            self.assertIn("line 1", issue.location)
            self.assertIn("invalid JSON", issue.message)


if __name__ == "__main__":
    unittest.main()
