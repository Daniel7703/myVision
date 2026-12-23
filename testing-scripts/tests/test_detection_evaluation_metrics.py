"""Tests for matching, P/R/F1, mAP, confusion matrix, and size buckets."""

from __future__ import annotations

import math
import unittest

from myVision.detection_evaluation.metrics import (
    BACKGROUND_LABEL,
    IOU_THRESHOLDS,
    evaluate_predictions,
)
from myVision.detection_evaluation.models import (
    Box,
    EvaluationDataset,
    GroundTruthBox,
    ImageRecord,
    PredictionBox,
    PredictionSet,
)


def make_dataset(
    classes: tuple[str, ...],
    ground_truths: list[GroundTruthBox],
    width: int = 1000,
    height: int = 1000,
) -> EvaluationDataset:
    return EvaluationDataset(
        classes=tuple(sorted(classes)),
        images={"img.jpg": ImageRecord(path="img.jpg", width=width, height=height)},
        ground_truths=tuple(ground_truths),
    )


def box(x1: float, y1: float, x2: float, y2: float) -> Box:
    return Box(x1, y1, x2, y2)


def gt(
    label: str,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    image_path: str = "img.jpg",
) -> GroundTruthBox:
    return GroundTruthBox(
        image_path=image_path,
        label=label,
        box=box(x1, y1, x2, y2),
    )


def make_predictions(
    predictions: list[tuple[str, float, tuple[float, float, float, float]]],
    image_path: str = "img.jpg",
) -> PredictionSet:
    items = [
        PredictionBox(
            image_path=image_path,
            label=label,
            score=score,
            box=box(*coordinates),
            index=index,
        )
        for index, (label, score, coordinates) in enumerate(predictions)
    ]
    return PredictionSet(predictions={image_path: tuple(items)})


class TestMatchingAndClassMetrics(unittest.TestCase):
    def test_filters_predictions_by_confidence_threshold_inclusive(self) -> None:
        dataset = make_dataset(("car",), [gt("car", 0, 0, 10, 10)])
        predictions = make_predictions(
            [
                ("car", 0.49, (0, 0, 10, 10)),
                ("car", 0.5, (0, 0, 10, 10)),
            ]
        )

        result = evaluate_predictions(dataset, predictions, confidence_threshold=0.5)

        self.assertEqual(result.counts.predictions_total, 2)
        self.assertEqual(result.counts.predictions_evaluated, 1)
        self.assertEqual(result.counts.true_positives, 1)
        self.assertEqual(result.per_class[0].false_negatives, 0)

    def test_same_class_match_is_preferred_over_higher_iou_cross_class(self) -> None:
        dataset = make_dataset(
            ("car", "person"),
            [
                gt("car", 0, 0, 10, 10),
                gt("person", 2, 0, 12, 10),
            ],
        )
        predictions = make_predictions([("car", 0.9, (4, 0, 14, 10))])

        result = evaluate_predictions(
            dataset,
            predictions,
            confidence_threshold=0.5,
            iou_threshold=0.3,
        )

        self.assertEqual(len(result.matches.true_positives), 1)
        self.assertEqual(result.matches.true_positives[0].ground_truth.label, "car")
        self.assertEqual(result.matches.confusions, ())
        self.assertEqual(result.counts.true_positives, 1)
        self.assertEqual(result.counts.false_negatives, 1)
        by_label = {metric.label: metric for metric in result.per_class}
        self.assertEqual(by_label["car"].true_positives, 1)
        self.assertEqual(by_label["person"].false_negatives, 1)

    def test_cross_class_confusion_counts_as_false_positive_and_false_negative(
        self,
    ) -> None:
        dataset = make_dataset(
            ("car", "person"),
            [gt("car", 0, 0, 10, 10)],
        )
        predictions = make_predictions([("person", 0.9, (0, 0, 10, 10))])

        result = evaluate_predictions(dataset, predictions)

        self.assertEqual(result.counts.true_positives, 0)
        self.assertEqual(result.counts.false_positives, 1)
        self.assertEqual(result.counts.false_negatives, 1)
        self.assertEqual(result.counts.confusions, 1)
        self.assertEqual(len(result.matches.confusions), 1)
        self.assertEqual(result.matches.unmatched_predictions, ())
        self.assertEqual(result.matches.unmatched_ground_truths, ())
        by_label = {metric.label: metric for metric in result.per_class}
        self.assertEqual(by_label["car"].false_negatives, 1)
        self.assertEqual(by_label["person"].false_positives, 1)
        self.assertEqual(result.micro.precision, 0.0)
        self.assertEqual(result.micro.recall, 0.0)
        self.assertEqual(result.micro.f1, 0.0)

    def test_greedy_matching_uses_each_ground_truth_once(self) -> None:
        dataset = make_dataset(("car",), [gt("car", 0, 0, 10, 10)])
        predictions = make_predictions(
            [
                ("car", 0.8, (0, 0, 10, 10)),
                ("car", 0.9, (0, 0, 10, 10)),
            ]
        )

        result = evaluate_predictions(dataset, predictions)

        self.assertEqual(result.counts.true_positives, 1)
        self.assertEqual(result.counts.false_positives, 1)
        self.assertEqual(result.matches.true_positives[0].prediction.score, 0.9)
        self.assertEqual(
            [prediction.score for prediction in result.matches.unmatched_predictions],
            [0.8],
        )

    def test_equal_score_ties_order_by_box_then_original_index(self) -> None:
        dataset = make_dataset(("car",), [gt("car", 0, 0, 10, 10)])
        predictions = make_predictions(
            [
                ("car", 0.5, (1, 0, 10, 10)),
                ("car", 0.5, (0, 0, 10, 10)),
            ]
        )

        result = evaluate_predictions(dataset, predictions)

        self.assertEqual(len(result.matches.true_positives), 1)
        self.assertEqual(result.matches.true_positives[0].prediction.box.x1, 0.0)
        self.assertEqual(
            [item.box.x1 for item in result.matches.unmatched_predictions],
            [1.0],
        )

        identical = make_predictions(
            [
                ("car", 0.5, (0, 0, 10, 10)),
                ("car", 0.5, (0, 0, 10, 10)),
            ]
        )
        identical_result = evaluate_predictions(dataset, identical)
        self.assertEqual(identical_result.matches.true_positives[0].prediction.index, 0)
        self.assertEqual(identical_result.matches.unmatched_predictions[0].index, 1)

    def test_matches_at_exact_iou_threshold(self) -> None:
        dataset = make_dataset(("car",), [gt("car", 0, 0, 10, 10)])
        predictions = make_predictions([("car", 0.9, (0, 0, 10, 5))])

        matched = evaluate_predictions(dataset, predictions, iou_threshold=0.5)
        unmatched = evaluate_predictions(dataset, predictions, iou_threshold=0.55)

        self.assertEqual(matched.counts.true_positives, 1)
        self.assertEqual(unmatched.counts.true_positives, 0)
        self.assertEqual(unmatched.counts.false_positives, 1)
        self.assertEqual(unmatched.counts.false_negatives, 1)

    def test_micro_and_macro_averages_use_active_declared_classes(self) -> None:
        dataset = make_dataset(
            ("car", "person", "truck"),
            [
                gt("car", 0, 0, 10, 10),
                gt("person", 20, 0, 30, 10),
            ],
        )
        predictions = make_predictions(
            [
                ("car", 0.9, (0, 0, 10, 10)),
                ("person", 0.8, (100, 100, 110, 110)),
            ]
        )

        result = evaluate_predictions(dataset, predictions)

        self.assertEqual(result.macro.classes, ("car", "person"))
        self.assertAlmostEqual(result.micro.precision, 0.5)
        self.assertAlmostEqual(result.micro.recall, 0.5)
        self.assertAlmostEqual(result.micro.f1, 0.5)
        self.assertAlmostEqual(result.macro.precision, 0.5)
        self.assertAlmostEqual(result.macro.recall, 0.5)
        self.assertAlmostEqual(result.macro.f1, 0.5)
        truck = next(metric for metric in result.per_class if metric.label == "truck")
        self.assertEqual(
            (truck.true_positives, truck.false_positives, truck.false_negatives),
            (0, 0, 0),
        )
        self.assertEqual((truck.precision, truck.recall, truck.f1), (0.0, 0.0, 0.0))

    def test_zero_predictions_and_zero_ground_truths_are_finite(self) -> None:
        dataset_with_gt = make_dataset(("car",), [gt("car", 0, 0, 10, 10)])
        no_predictions = evaluate_predictions(
            dataset_with_gt, PredictionSet(predictions={})
        )

        self.assertEqual(no_predictions.counts.true_positives, 0)
        self.assertEqual(no_predictions.counts.false_negatives, 1)
        self.assertEqual(no_predictions.micro.precision, 0.0)
        self.assertEqual(no_predictions.micro.recall, 0.0)
        self.assertEqual(no_predictions.micro.f1, 0.0)
        self.assertEqual(no_predictions.average_precision.map_50, 0.0)
        self.assertEqual(no_predictions.average_precision.map_50_95, 0.0)
        self.assertEqual(no_predictions.confusion_matrix.matrix[0][-1], 1)
        self.assertTrue(
            all(
                math.isfinite(value)
                for metric in no_predictions.per_class
                for value in (metric.precision, metric.recall, metric.f1)
            )
        )

        dataset_without_gt = make_dataset(("car", "person"), [])
        predictions = make_predictions([("person", 0.9, (0, 0, 10, 10))])
        no_gt = evaluate_predictions(dataset_without_gt, predictions)

        self.assertEqual(no_gt.counts.false_positives, 1)
        self.assertEqual(no_gt.counts.confusions, 0)
        self.assertEqual(no_gt.macro.classes, ("person",))
        self.assertEqual(no_gt.average_precision.map_50, 0.0)
        self.assertEqual(no_gt.confusion_matrix.matrix[-1][1], 1)
        self.assertEqual(
            {bucket.name: bucket.false_positives for bucket in no_gt.size_buckets},
            {"small": 1, "medium": 0, "large": 0},
        )

        empty_dataset = make_dataset((), [])
        empty_result = evaluate_predictions(
            empty_dataset, PredictionSet(predictions={})
        )
        self.assertEqual(empty_result.classes, ())
        self.assertEqual(empty_result.confusion_matrix.row_labels, (BACKGROUND_LABEL,))
        self.assertEqual(empty_result.average_precision.map_50, 0.0)

    def test_rejects_invalid_thresholds(self) -> None:
        dataset = make_dataset(("car",), [])
        predictions = PredictionSet(predictions={})
        for confidence, iou in (
            (-0.1, 0.5),
            (1.1, 0.5),
            (float("nan"), 0.5),
            (0.5, 0.0),
            (0.5, 1.1),
        ):
            with self.subTest(confidence=confidence, iou=iou):
                with self.assertRaises(ValueError):
                    evaluate_predictions(
                        dataset,
                        predictions,
                        confidence_threshold=confidence,
                        iou_threshold=iou,
                    )


class TestConfusionMatrixAndSizeBuckets(unittest.TestCase):
    def test_confusion_matrix_with_background_rows_and_columns(self) -> None:
        dataset = make_dataset(
            ("car", "person"),
            [
                gt("car", 0, 0, 10, 10),
                gt("person", 20, 0, 30, 10),
                gt("car", 40, 0, 50, 10),
            ],
        )
        predictions = make_predictions(
            [
                ("car", 0.9, (0, 0, 10, 10)),
                ("car", 0.8, (20, 0, 30, 10)),
                ("person", 0.7, (60, 0, 70, 10)),
            ]
        )

        result = evaluate_predictions(dataset, predictions)

        matrix = result.confusion_matrix
        self.assertEqual(matrix.row_labels, ("car", "person", BACKGROUND_LABEL))
        self.assertEqual(matrix.column_labels, ("car", "person", BACKGROUND_LABEL))
        self.assertEqual(
            matrix.matrix,
            (
                (1, 0, 1),
                (1, 0, 0),
                (0, 1, 0),
            ),
        )
        by_label = {metric.label: metric for metric in result.per_class}
        self.assertEqual(by_label["car"].true_positives, 1)
        self.assertEqual(by_label["car"].false_positives, 1)
        self.assertEqual(by_label["car"].false_negatives, 1)
        self.assertEqual(by_label["person"].true_positives, 0)
        self.assertEqual(by_label["person"].false_positives, 1)
        self.assertEqual(by_label["person"].false_negatives, 1)

    def test_size_bucket_boundaries_and_false_positives(self) -> None:
        dataset = make_dataset(
            ("car", "person"),
            [
                gt("car", 0, 0, 31, 32),
                gt("car", 100, 0, 132, 32),
                gt("person", 200, 0, 295, 96),
                gt("person", 400, 0, 496, 96),
            ],
        )
        predictions = make_predictions(
            [
                ("car", 0.95, (0, 0, 31, 32)),
                ("car", 0.9, (100, 0, 132, 32)),
                ("car", 0.85, (400, 0, 496, 96)),
                ("person", 0.8, (600, 0, 632, 32)),
            ]
        )

        result = evaluate_predictions(dataset, predictions)

        buckets = {bucket.name: bucket for bucket in result.size_buckets}
        self.assertEqual(buckets["small"].ground_truths, 1)
        self.assertEqual(buckets["small"].true_positives, 1)
        self.assertEqual(buckets["small"].false_negatives, 0)
        self.assertEqual(buckets["small"].false_positives, 0)
        self.assertEqual(buckets["small"].recall, 1.0)

        self.assertEqual(buckets["medium"].ground_truths, 2)
        self.assertEqual(buckets["medium"].true_positives, 1)
        self.assertEqual(buckets["medium"].false_negatives, 1)
        self.assertEqual(buckets["medium"].false_positives, 1)
        self.assertEqual(buckets["medium"].recall, 0.5)

        self.assertEqual(buckets["large"].ground_truths, 1)
        self.assertEqual(buckets["large"].true_positives, 0)
        self.assertEqual(buckets["large"].false_negatives, 1)
        self.assertEqual(buckets["large"].false_positives, 1)
        self.assertEqual(buckets["large"].recall, 0.0)


class TestAveragePrecision(unittest.TestCase):
    def test_perfect_detection_and_iou_threshold_sweep(self) -> None:
        dataset = make_dataset(("car",), [gt("car", 0, 0, 10, 10)])
        perfect = evaluate_predictions(
            dataset,
            make_predictions([("car", 0.9, (0, 0, 10, 10))]),
        )
        self.assertAlmostEqual(perfect.average_precision.map_50, 1.0)
        self.assertAlmostEqual(perfect.average_precision.map_75, 1.0)
        self.assertAlmostEqual(perfect.average_precision.map_50_95, 1.0)

        iou_half = evaluate_predictions(
            dataset,
            make_predictions([("car", 0.9, (0, 0, 10, 5))]),
        )
        self.assertEqual(len(IOU_THRESHOLDS), 10)
        self.assertAlmostEqual(iou_half.average_precision.map_50, 1.0)
        self.assertAlmostEqual(iou_half.average_precision.map_75, 0.0)
        self.assertAlmostEqual(iou_half.average_precision.map_50_95, 0.1)
        car_ap = iou_half.average_precision.per_class[0]
        self.assertEqual(car_ap.label, "car")
        self.assertEqual(car_ap.ground_truths, 1)
        self.assertAlmostEqual(car_ap.ap_50, 1.0)
        self.assertAlmostEqual(car_ap.ap_75, 0.0)
        self.assertAlmostEqual(car_ap.ap_50_95, 0.1)

    def test_map_uses_101_point_recall_interpolation(self) -> None:
        dataset = make_dataset(
            ("car",),
            [
                gt("car", 0, 0, 10, 10),
                gt("car", 20, 0, 30, 10),
            ],
        )
        predictions = make_predictions(
            [
                ("car", 0.9, (0, 0, 10, 10)),
                ("car", 0.8, (100, 0, 110, 10)),
                ("car", 0.7, (20, 0, 30, 10)),
            ]
        )

        result = evaluate_predictions(dataset, predictions)

        expected = (51.0 * 1.0 + 50.0 * (2.0 / 3.0)) / 101.0
        self.assertAlmostEqual(result.average_precision.map_50, expected, places=9)
        self.assertAlmostEqual(result.average_precision.map_50_95, expected, places=9)

    def test_map_excludes_classes_without_ground_truth_and_cross_class(self) -> None:
        dataset = make_dataset(
            ("car", "person"),
            [gt("car", 0, 0, 10, 10)],
        )
        predictions = make_predictions(
            [
                ("car", 0.9, (0, 0, 10, 10)),
                ("person", 0.8, (100, 0, 110, 10)),
            ]
        )

        result = evaluate_predictions(dataset, predictions)

        self.assertAlmostEqual(result.average_precision.map_50, 1.0)
        self.assertAlmostEqual(result.average_precision.map_75, 1.0)
        self.assertAlmostEqual(result.average_precision.map_50_95, 1.0)
        per_class = {item.label: item for item in result.average_precision.per_class}
        self.assertEqual(per_class["person"].ground_truths, 0)
        self.assertEqual(per_class["person"].ap_50, 0.0)
        self.assertEqual(per_class["person"].ap_75, 0.0)
        self.assertEqual(per_class["person"].ap_50_95, 0.0)

        cross_class = evaluate_predictions(
            dataset,
            make_predictions([("person", 0.9, (0, 0, 10, 10))]),
        )
        self.assertEqual(cross_class.average_precision.map_50, 0.0)
        self.assertEqual(cross_class.average_precision.map_50_95, 0.0)

        no_predictions = evaluate_predictions(dataset, PredictionSet(predictions={}))
        self.assertEqual(no_predictions.average_precision.map_50, 0.0)
        self.assertEqual(no_predictions.average_precision.map_75, 0.0)
        self.assertEqual(no_predictions.average_precision.map_50_95, 0.0)

        no_gt_dataset = make_dataset(("car",), [])
        no_gt = evaluate_predictions(
            no_gt_dataset,
            make_predictions([("car", 0.9, (0, 0, 10, 10))]),
        )
        self.assertEqual(no_gt.average_precision.map_50, 0.0)
        self.assertEqual(no_gt.average_precision.per_class[0].ground_truths, 0)

    def test_map_limits_predictions_per_image_per_class_to_100(self) -> None:
        dataset = make_dataset(("car",), [gt("car", 0, 0, 10, 10)])
        false_positives = [
            ("car", 0.9, (100 + index * 20, 0, 110 + index * 20, 10))
            for index in range(100)
        ]
        predictions = false_positives + [("car", 0.1, (0, 0, 10, 10))]

        truncated = evaluate_predictions(
            dataset,
            make_predictions(predictions),
            confidence_threshold=0.0,
        )
        self.assertEqual(truncated.average_precision.map_50, 0.0)
        self.assertEqual(truncated.average_precision.per_class[0].ap_50_95, 0.0)

        included = evaluate_predictions(
            dataset,
            make_predictions(predictions[1:]),
            confidence_threshold=0.0,
        )
        expected = 101.0 * 0.01 / 101.0
        self.assertAlmostEqual(included.average_precision.map_50, expected, places=9)


if __name__ == "__main__":
    unittest.main()
