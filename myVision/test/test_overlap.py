"""Tests for shared box overlap metrics and post-processing utilities."""

import unittest

import numpy as np

from myVision.util.image import intersection_over_union
from myVision.util.overlap import (
    OverlapMetric,
    box_merge,
    box_nms,
    box_overlap_matrix,
    box_weighted_fusion,
)


class TestBoxOverlapMatrix(unittest.TestCase):
    def test_iou_metric_shape_and_values(self) -> None:
        first = np.array([[0, 0, 10, 10]], dtype=np.float64)
        second = np.array(
            [
                [0, 0, 10, 10],
                [5, 0, 15, 10],
                [10, 0, 20, 10],
            ],
            dtype=np.float64,
        )

        overlaps = box_overlap_matrix(first, second, metric=OverlapMetric.IOU)

        self.assertEqual(overlaps.shape, (1, 3))
        self.assertEqual(overlaps.dtype, np.float64)
        np.testing.assert_allclose(overlaps, [[1.0, 1.0 / 3.0, 0.0]])

    def test_ios_metric_divides_by_smaller_area(self) -> None:
        first = np.array([[0, 0, 10, 10]], dtype=np.float64)
        second = np.array([[2, 2, 4, 4], [5, 0, 15, 10]], dtype=np.float64)

        overlaps = box_overlap_matrix(first, second, metric=OverlapMetric.IOS)

        np.testing.assert_allclose(overlaps, [[1.0, 0.5]])
        iou = box_overlap_matrix(first, second, metric=OverlapMetric.IOU)
        self.assertAlmostEqual(iou[0, 0], 4.0 / 100.0)

        result = box_overlap_matrix(
            np.array([[0, 0, 10, 10]]),
            np.array([[2, 2, 4, 4]]),
            metric="ios",
        )
        np.testing.assert_allclose(result, [[1.0]])

    def test_empty_inputs_return_correct_shapes(self) -> None:
        boxes = np.array([[0, 0, 10, 10]], dtype=np.float64)

        self.assertEqual(box_overlap_matrix([], []).shape, (0, 0))
        self.assertEqual(box_overlap_matrix([], boxes).shape, (0, 1))
        self.assertEqual(box_overlap_matrix(boxes, []).shape, (1, 0))
        self.assertEqual(
            box_overlap_matrix(np.zeros((0, 4)), np.zeros((3, 4))).shape,
            (0, 3),
        )

    def test_degenerate_inverted_and_nonfinite_boxes_have_zero_overlap(self) -> None:
        boxes = np.array(
            [
                [0, 0, 0, 10],
                [0, 0, 10, 10],
                [5, 5, 4, 8],
                [np.nan, 0, 10, 10],
                [0, 0, np.inf, 10],
            ],
            dtype=np.float64,
        )

        overlaps = box_overlap_matrix(boxes, boxes)

        self.assertTrue(np.all(np.isfinite(overlaps)))
        self.assertAlmostEqual(overlaps[1, 1], 1.0)

        for invalid_index in (0, 2, 3, 4):
            self.assertTrue(np.all(overlaps[invalid_index, :] == 0.0))
            self.assertTrue(np.all(overlaps[:, invalid_index] == 0.0))

    def test_inclusive_pixels_matches_image_iou_convention(self) -> None:
        pairs = [
            ((0, 0, 9, 9), (9, 9, 18, 18)),
            ((0, 0, 9, 9), (5, 5, 14, 14)),
            ((0, 0, 10, 10), (20, 20, 30, 30)),
        ]

        for first, second in pairs:
            with self.subTest(first=first, second=second):
                expected = intersection_over_union(first, second)
                inclusive = box_overlap_matrix([first], [second], inclusive_pixels=True)
                self.assertAlmostEqual(inclusive[0, 0], expected)

        half_open = box_overlap_matrix(
            [(0, 0, 9, 9)], [(9, 9, 18, 18)], inclusive_pixels=False
        )
        inclusive = box_overlap_matrix(
            [(0, 0, 9, 9)], [(9, 9, 18, 18)], inclusive_pixels=True
        )
        self.assertEqual(half_open[0, 0], 0.0)
        self.assertAlmostEqual(inclusive[0, 0], 1.0 / 199.0)

    def test_invalid_metric_raises(self) -> None:
        with self.assertRaises(ValueError):
            box_overlap_matrix([[0, 0, 1, 1]], [[0, 0, 1, 1]], metric="unknown")


class TestBoxNMS(unittest.TestCase):
    def test_suppresses_lower_score_overlapping_box(self) -> None:
        boxes = np.array(
            [
                [0, 0, 10, 10],
                [1, 1, 11, 11],
                [50, 50, 60, 60],
            ],
            dtype=np.float64,
        )
        scores = np.array([0.8, 0.9, 0.7])

        kept = box_nms(boxes, scores, iou_threshold=0.5)

        self.assertEqual(kept, [1, 2])

    def test_threshold_uses_strict_greater_than(self) -> None:
        boxes = np.array([[0, 0, 10, 10], [0, 0, 20, 10]], dtype=np.float64)
        scores = np.array([0.9, 0.8])

        self.assertEqual(box_nms(boxes, scores, iou_threshold=0.5), [0, 1])
        self.assertEqual(box_nms(boxes, scores, iou_threshold=0.49), [0])

    def test_class_aware_and_class_agnostic_modes(self) -> None:
        boxes = np.array([[0, 0, 10, 10], [0, 0, 10, 10]], dtype=np.float64)
        scores = np.array([0.9, 0.8])
        labels = ["person", "car"]

        self.assertEqual(
            box_nms(boxes, scores, labels=labels, iou_threshold=0.5), [0, 1]
        )
        self.assertEqual(
            box_nms(
                boxes,
                scores,
                labels=labels,
                iou_threshold=0.5,
                class_agnostic=True,
            ),
            [0],
        )
        self.assertEqual(box_nms(boxes, scores, iou_threshold=0.5), [0])

    def test_ties_are_deterministic_by_coordinates_then_index(self) -> None:
        boxes = np.array(
            [
                [5, 0, 15, 10],
                [0, 0, 10, 10],
                [0, 0, 10, 10],
            ],
            dtype=np.float64,
        )
        scores = np.array([0.9, 0.9, 0.9])

        first = box_nms(boxes, scores, iou_threshold=0.3)
        second = box_nms(boxes, scores, iou_threshold=0.3)

        self.assertEqual(first, [1])
        self.assertEqual(second, first)
        self.assertEqual(box_nms(boxes, scores, iou_threshold=0.4), [1, 0])

        duplicate_boxes = np.array([[0, 0, 10, 10], [0, 0, 10, 10]], dtype=np.float64)
        self.assertEqual(
            box_nms(duplicate_boxes, [0.9, 0.9], iou_threshold=0.5),
            [0],
        )

    def test_min_score_is_inclusive_and_nonfinite_scores_are_filtered(self) -> None:
        boxes = np.array(
            [
                [0, 0, 10, 10],
                [20, 20, 30, 30],
                [40, 40, 50, 50],
                [60, 60, 70, 70],
            ],
            dtype=np.float64,
        )
        scores = np.array([0.5, 0.4, 0.6, np.nan])

        kept = box_nms(boxes, scores, min_score=0.5)

        self.assertEqual(kept, [2, 0])

    def test_invalid_boxes_are_filtered_before_pairing(self) -> None:
        boxes = np.array(
            [
                [0, 0, 0, 10],
                [5, 5, 4, 8],
                [np.nan, 0, 10, 10],
                [0, 0, 10, 10],
                [0, 0, 10, 10],
                [40, 40, 50, 50],
            ],
            dtype=np.float64,
        )
        scores = np.array([1.0, 1.0, 1.0, 0.8, 0.9, 0.7])

        kept = box_nms(boxes, scores, iou_threshold=0.5)

        self.assertEqual(kept, [4, 5])

    def test_ios_metric_suppresses_contained_box(self) -> None:
        boxes = np.array([[0, 0, 20, 20], [5, 5, 10, 10]], dtype=np.float64)
        scores = np.array([0.9, 0.8])

        self.assertEqual(
            box_nms(boxes, scores, iou_threshold=0.5, metric=OverlapMetric.IOU),
            [0, 1],
        )
        self.assertEqual(
            box_nms(boxes, scores, iou_threshold=0.5, metric=OverlapMetric.IOS),
            [0],
        )

    def test_does_not_mutate_inputs(self) -> None:
        boxes = np.array([[0, 0, 10, 10], [1, 1, 11, 11]], dtype=np.float64)
        scores = np.array([0.9, 0.8])
        boxes_copy = boxes.copy()
        scores_copy = scores.copy()

        box_nms(boxes, scores)

        np.testing.assert_array_equal(boxes, boxes_copy)
        np.testing.assert_array_equal(scores, scores_copy)


class TestBoxMergeAndFusion(unittest.TestCase):
    def test_merge_outputs_union_box_score_and_seed_label(self) -> None:
        boxes = np.array(
            [
                [0, 0, 10, 10],
                [1, 1, 11, 11],
                [50, 50, 60, 60],
            ],
            dtype=np.float64,
        )
        scores = np.array([0.8, 0.9, 0.7])
        labels = ["person", "person", "car"]

        merged = box_merge(boxes, scores, labels=labels, iou_threshold=0.5)

        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0].box, (0.0, 0.0, 11.0, 11.0))
        self.assertAlmostEqual(merged[0].score, 0.9)
        self.assertEqual(merged[0].label, "person")
        self.assertEqual(merged[1].box, (50.0, 50.0, 60.0, 60.0))
        self.assertAlmostEqual(merged[1].score, 0.7)
        self.assertEqual(merged[1].label, "car")

    def test_merge_threshold_is_strict(self) -> None:
        boxes = np.array([[0, 0, 10, 10], [0, 0, 20, 10]], dtype=np.float64)
        scores = np.array([0.9, 0.8])

        self.assertEqual(len(box_merge(boxes, scores, iou_threshold=0.5)), 2)
        merged = box_merge(boxes, scores, iou_threshold=0.49)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].box, (0.0, 0.0, 20.0, 10.0))

    def test_merge_class_aware_and_class_agnostic(self) -> None:
        boxes = np.array([[0, 0, 10, 10], [0, 0, 10, 10]], dtype=np.float64)
        scores = np.array([0.9, 0.8])
        labels = ["person", "car"]

        class_aware = box_merge(boxes, scores, labels=labels)
        class_agnostic = box_merge(boxes, scores, labels=labels, class_agnostic=True)

        self.assertEqual(len(class_aware), 2)
        self.assertEqual(len(class_agnostic), 1)
        self.assertEqual(class_agnostic[0].label, "person")
        self.assertAlmostEqual(class_agnostic[0].score, 0.9)

    def test_merge_filters_scores_and_invalid_boxes(self) -> None:
        boxes = np.array(
            [
                [0, 0, 10, 10],
                [0, 0, 10, 10],
                [5, 5, 4, 8],
                [np.inf, 0, 10, 10],
                [30, 30, 40, 40],
            ],
            dtype=np.float64,
        )
        scores = np.array([0.4, 0.9, 1.0, 1.0, 0.8])

        merged = box_merge(boxes, scores, min_score=0.5)

        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0].box, (0.0, 0.0, 10.0, 10.0))
        self.assertAlmostEqual(merged[0].score, 0.9)
        self.assertEqual(merged[1].box, (30.0, 30.0, 40.0, 40.0))

    def test_merge_pixel_convention_is_explicit(self) -> None:
        boxes = np.array([[0, 0, 9, 9], [9, 9, 18, 18]], dtype=np.float64)
        scores = np.array([0.9, 0.8])

        half_open = box_merge(
            boxes,
            scores,
            iou_threshold=0.0,
            inclusive_pixels=False,
        )
        inclusive = box_merge(
            boxes,
            scores,
            iou_threshold=0.0,
            inclusive_pixels=True,
        )

        self.assertEqual(len(half_open), 2)
        self.assertEqual(len(inclusive), 1)
        self.assertEqual(inclusive[0].box, (0.0, 0.0, 18.0, 18.0))

    def test_weighted_fusion_uses_score_weighted_coordinates(self) -> None:
        boxes = np.array(
            [
                [0, 0, 10, 10],
                [2, 0, 12, 10],
                [50, 50, 60, 60],
            ],
            dtype=np.float64,
        )
        scores = np.array([0.8, 0.2, 0.5])
        labels = ["person", "person", "car"]

        fused = box_weighted_fusion(boxes, scores, labels=labels, iou_threshold=0.5)

        self.assertEqual(len(fused), 2)
        np.testing.assert_allclose(fused[0].box, (0.4, 0.0, 10.4, 10.0))
        self.assertAlmostEqual(fused[0].score, 0.8)
        self.assertEqual(fused[0].label, "person")
        self.assertEqual(fused[1].box, (50.0, 50.0, 60.0, 60.0))
        self.assertAlmostEqual(fused[1].score, 0.5)
        self.assertEqual(fused[1].label, "car")

    def test_weighted_fusion_handles_zero_weight_sum(self) -> None:
        boxes = np.array([[0, 0, 10, 10], [2, 0, 12, 10]], dtype=np.float64)
        scores = np.array([0.0, 0.0])

        fused = box_weighted_fusion(boxes, scores, iou_threshold=0.5)

        self.assertEqual(len(fused), 1)
        np.testing.assert_allclose(fused[0].box, (1.0, 0.0, 11.0, 10.0))
        self.assertEqual(fused[0].score, 0.0)

    def test_weighted_fusion_class_agnostic_uses_seed_label(self) -> None:
        boxes = np.array([[0, 0, 10, 10], [0, 0, 10, 10]], dtype=np.float64)
        scores = np.array([0.9, 0.8])
        labels = ["person", "car"]

        class_aware = box_weighted_fusion(boxes, scores, labels=labels)
        class_agnostic = box_weighted_fusion(
            boxes, scores, labels=labels, class_agnostic=True
        )

        self.assertEqual(len(class_aware), 2)
        self.assertEqual(len(class_agnostic), 1)
        self.assertEqual(class_agnostic[0].label, "person")
        np.testing.assert_allclose(class_agnostic[0].box, (0.0, 0.0, 10.0, 10.0))

    def test_merge_and_fusion_do_not_mutate_inputs(self) -> None:
        boxes = np.array([[0, 0, 10, 10], [1, 1, 11, 11]], dtype=np.float64)
        scores = np.array([0.9, 0.8])
        boxes_copy = boxes.copy()
        scores_copy = scores.copy()

        box_merge(boxes, scores)
        box_weighted_fusion(boxes, scores)

        np.testing.assert_array_equal(boxes, boxes_copy)
        np.testing.assert_array_equal(scores, scores_copy)


if __name__ == "__main__":
    unittest.main()
