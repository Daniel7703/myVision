"""Deterministic bounding box overlap metrics and post-processing utilities."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, NamedTuple

import numpy as np

BoxInput = Sequence[Sequence[float]] | np.ndarray
ScoreInput = Sequence[float] | np.ndarray
LabelInput = Sequence[Any] | np.ndarray


class OverlapMetric(str, Enum):
    """Supported box overlap metrics."""

    IOU = "iou"
    IOS = "ios"


class OverlapResult(NamedTuple):
    """A deduplicated or fused box result."""

    box: tuple[float, float, float, float]
    score: float
    label: Any = None


@dataclass
class _Cluster:
    union_box: np.ndarray
    label: Any
    member_boxes: list[np.ndarray]
    member_scores: list[float]
    best_score: float


def _normalize_metric(metric: OverlapMetric | str) -> OverlapMetric:
    if isinstance(metric, OverlapMetric):
        return metric

    try:
        return OverlapMetric(metric.lower() if isinstance(metric, str) else metric)
    except ValueError as err:
        raise ValueError(f"Unsupported overlap metric: {metric!r}") from err


def _as_box_array(boxes: BoxInput) -> np.ndarray:
    array = np.asarray(boxes, dtype=np.float64)

    if array.size == 0:
        return np.empty((0, 4), dtype=np.float64)

    if array.ndim != 2 or array.shape[1] != 4:
        raise ValueError(f"Expected boxes shaped (n, 4), got {array.shape}")

    return array


def _as_score_array(scores: ScoreInput, count: int) -> np.ndarray:
    array = np.asarray(scores, dtype=np.float64)

    if array.ndim != 1 or array.shape[0] != count:
        raise ValueError(f"Expected {count} scores, got shape {array.shape}")

    return array


def _as_label_list(labels: LabelInput | None, count: int) -> list[Any] | None:
    if labels is None:
        return None

    label_list = list(labels)

    if len(label_list) != count:
        raise ValueError(f"Expected {count} labels, got {len(label_list)}")

    return label_list


def _box_areas(boxes: np.ndarray, inclusive_pixels: bool) -> np.ndarray:
    offset = 1.0 if inclusive_pixels else 0.0
    widths = np.maximum(0.0, boxes[:, 2] - boxes[:, 0] + offset)
    heights = np.maximum(0.0, boxes[:, 3] - boxes[:, 1] + offset)
    return widths * heights


def _valid_box_mask(boxes: np.ndarray, inclusive_pixels: bool) -> np.ndarray:
    if boxes.shape[0] == 0:
        return np.zeros(0, dtype=bool)

    finite = np.all(np.isfinite(boxes), axis=1)
    ordered = (boxes[:, 2] >= boxes[:, 0]) & (boxes[:, 3] >= boxes[:, 1])
    clean = np.where(finite[:, None], boxes, 0.0)
    positive_area = _box_areas(clean, inclusive_pixels) > 0.0
    return finite & ordered & positive_area


def box_overlap_matrix(
    first: BoxInput,
    second: BoxInput,
    metric: OverlapMetric | str = OverlapMetric.IOU,
    inclusive_pixels: bool = False,
) -> np.ndarray:
    """Compute pairwise overlaps between two groups of xyxy boxes.

    Args:
        first: First group of xyxy boxes, shaped ``(n, 4)``.
        second: Second group of xyxy boxes, shaped ``(m, 4)``.
        metric: ``OverlapMetric.IOU`` for intersection over union or
            ``OverlapMetric.IOS`` for intersection over the smaller box area.
        inclusive_pixels: When False, boxes use half-open pixel bounds. When
            True, width and height include both endpoints to match
            ``myVision.util.image.intersection_over_union``.

    Returns:
        A float64 array shaped ``(n, m)``. Empty, degenerate, inverted, or
        non-finite boxes produce zero overlap without non-finite values.
    """
    first_boxes = _as_box_array(first)
    second_boxes = _as_box_array(second)
    normalized_metric = _normalize_metric(metric)
    overlaps = np.zeros((first_boxes.shape[0], second_boxes.shape[0]), dtype=np.float64)

    if overlaps.size == 0:
        return overlaps

    first_valid = _valid_box_mask(first_boxes, inclusive_pixels)
    second_valid = _valid_box_mask(second_boxes, inclusive_pixels)

    if not np.any(first_valid) or not np.any(second_valid):
        return overlaps

    first_clean = np.where(first_valid[:, None], first_boxes, 0.0)
    second_clean = np.where(second_valid[:, None], second_boxes, 0.0)
    offset = 1.0 if inclusive_pixels else 0.0

    with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
        intersection_width = np.maximum(
            0.0,
            np.minimum(first_clean[:, None, 2], second_clean[None, :, 2])
            - np.maximum(first_clean[:, None, 0], second_clean[None, :, 0])
            + offset,
        )
        intersection_height = np.maximum(
            0.0,
            np.minimum(first_clean[:, None, 3], second_clean[None, :, 3])
            - np.maximum(first_clean[:, None, 1], second_clean[None, :, 1])
            + offset,
        )
        intersection_area = intersection_width * intersection_height
        first_area = _box_areas(first_clean, inclusive_pixels)[:, None]
        second_area = _box_areas(second_clean, inclusive_pixels)[None, :]

        if normalized_metric is OverlapMetric.IOU:
            denominator = first_area + second_area - intersection_area
        else:
            denominator = np.minimum(first_area, second_area)

        ratios = np.divide(
            intersection_area,
            denominator,
            out=np.zeros_like(intersection_area),
            where=denominator > 0.0,
        )
        ratios = np.where(np.isfinite(ratios), ratios, 0.0)
        valid_pairs = first_valid[:, None] & second_valid[None, :]
        return np.where(valid_pairs, ratios, 0.0)


def _ordered_valid_indices(
    boxes: np.ndarray,
    scores: np.ndarray,
    min_score: float | None,
    inclusive_pixels: bool,
) -> list[int]:
    valid = np.isfinite(scores) & _valid_box_mask(boxes, inclusive_pixels)

    if min_score is not None:
        valid &= scores >= float(min_score)

    indices = [int(index) for index in np.flatnonzero(valid)]
    indices.sort(
        key=lambda index: (
            -float(scores[index]),
            tuple(float(value) for value in boxes[index]),
            index,
        )
    )
    return indices


def box_nms(
    boxes: BoxInput,
    scores: ScoreInput,
    labels: LabelInput | None = None,
    iou_threshold: float = 0.5,
    metric: OverlapMetric | str = OverlapMetric.IOU,
    class_agnostic: bool = False,
    min_score: float | None = None,
    inclusive_pixels: bool = False,
) -> list[int]:
    """Apply deterministic hard non-maximum suppression.

    Boxes are processed by descending score, then ascending coordinates and
    original index. A box is suppressed only when its overlap with a kept box
    is strictly greater than ``iou_threshold``. Non-finite scores, boxes with
    non-finite or inverted coordinates, and degenerate zero-area boxes are
    filtered out before pairing.

    Args:
        boxes: Detections shaped ``(n, 4)`` in xyxy format.
        scores: Detection scores with length ``n``.
        labels: Optional comparable class identifiers with length ``n``.
        iou_threshold: Strict overlap threshold used for suppression.
        metric: Overlap metric to compare boxes with.
        class_agnostic: Ignore labels and suppress across classes when True.
        min_score: Optional inclusive minimum score threshold.
        inclusive_pixels: Use inclusive endpoint pixel areas when True.

    Returns:
        Kept original input indices in deterministic processing order.
    """
    box_array = _as_box_array(boxes)
    score_array = _as_score_array(scores, box_array.shape[0])
    label_list = _as_label_list(labels, box_array.shape[0])
    order = _ordered_valid_indices(box_array, score_array, min_score, inclusive_pixels)

    if not order:
        return []

    ordered_boxes = box_array[order]
    overlaps = box_overlap_matrix(
        ordered_boxes,
        ordered_boxes,
        metric=metric,
        inclusive_pixels=inclusive_pixels,
    )
    kept_positions: list[int] = []

    for position in range(len(order)):
        suppressed = False

        for kept_position in kept_positions:
            if (
                not class_agnostic
                and label_list is not None
                and label_list[order[position]] != label_list[order[kept_position]]
            ):
                continue

            if overlaps[position, kept_position] > iou_threshold:
                suppressed = True
                break

        if not suppressed:
            kept_positions.append(position)

    return [order[position] for position in kept_positions]


def _cluster_boxes(
    boxes: BoxInput,
    scores: ScoreInput,
    labels: LabelInput | None,
    iou_threshold: float,
    metric: OverlapMetric | str,
    class_agnostic: bool,
    min_score: float | None,
    inclusive_pixels: bool,
) -> list[_Cluster]:
    box_array = _as_box_array(boxes)
    score_array = _as_score_array(scores, box_array.shape[0])
    label_list = _as_label_list(labels, box_array.shape[0])
    order = _ordered_valid_indices(box_array, score_array, min_score, inclusive_pixels)
    normalized_metric = _normalize_metric(metric)
    clusters: list[_Cluster] = []

    for index in order:
        box = box_array[index]
        score = float(score_array[index])
        label = label_list[index] if label_list is not None else None
        matched = False

        if clusters:
            cluster_boxes = np.array(
                [cluster.union_box for cluster in clusters], dtype=np.float64
            )
            overlaps = box_overlap_matrix(
                box.reshape(1, 4),
                cluster_boxes,
                metric=normalized_metric,
                inclusive_pixels=inclusive_pixels,
            )[0]

            for cluster_index, cluster in enumerate(clusters):
                if (
                    not class_agnostic
                    and label_list is not None
                    and cluster.label != label
                ):
                    continue

                if overlaps[cluster_index] <= iou_threshold:
                    continue

                matched = True
                cluster.union_box = np.array(
                    [
                        min(cluster.union_box[0], box[0]),
                        min(cluster.union_box[1], box[1]),
                        max(cluster.union_box[2], box[2]),
                        max(cluster.union_box[3], box[3]),
                    ],
                    dtype=np.float64,
                )
                cluster.member_boxes.append(box.copy())
                cluster.member_scores.append(score)
                cluster.best_score = max(cluster.best_score, score)

        if not matched:
            clusters.append(
                _Cluster(
                    union_box=box.copy(),
                    label=label,
                    member_boxes=[box.copy()],
                    member_scores=[score],
                    best_score=score,
                )
            )

    return clusters


def _box_tuple(box: np.ndarray) -> tuple[float, float, float, float]:
    return (float(box[0]), float(box[1]), float(box[2]), float(box[3]))


def box_merge(
    boxes: BoxInput,
    scores: ScoreInput,
    labels: LabelInput | None = None,
    iou_threshold: float = 0.5,
    metric: OverlapMetric | str = OverlapMetric.IOU,
    class_agnostic: bool = False,
    min_score: float | None = None,
    inclusive_pixels: bool = False,
) -> list[OverlapResult]:
    """Merge overlapping boxes with NMS-free union clustering.

    Boxes are processed in deterministic score, coordinate, and index order.
    Each box joins every compatible existing cluster whose current union box
    overlaps it strictly more than ``iou_threshold``, otherwise it starts a
    new cluster. Cluster results contain the union box, the highest cluster
    score, and the seed label.

    Args:
        boxes: Detections shaped ``(n, 4)`` in xyxy format.
        scores: Detection scores with length ``n``.
        labels: Optional comparable class identifiers with length ``n``.
        iou_threshold: Strict overlap threshold used for cluster matching.
        metric: Overlap metric used to compare boxes with cluster unions.
        class_agnostic: Ignore labels and merge across classes when True.
        min_score: Optional inclusive minimum score threshold.
        inclusive_pixels: Use inclusive endpoint pixel areas when True.

    Returns:
        Merged results in deterministic cluster creation order.
    """
    clusters = _cluster_boxes(
        boxes,
        scores,
        labels,
        iou_threshold,
        metric,
        class_agnostic,
        min_score,
        inclusive_pixels,
    )
    return [
        OverlapResult(
            box=_box_tuple(cluster.union_box),
            score=cluster.best_score,
            label=cluster.label,
        )
        for cluster in clusters
    ]


def box_weighted_fusion(
    boxes: BoxInput,
    scores: ScoreInput,
    labels: LabelInput | None = None,
    iou_threshold: float = 0.5,
    metric: OverlapMetric | str = OverlapMetric.IOU,
    class_agnostic: bool = False,
    min_score: float | None = None,
    inclusive_pixels: bool = False,
) -> list[OverlapResult]:
    """Fuse overlapping boxes with score-weighted coordinate averaging.

    Cluster assignment follows the same union-box rules as ``box_merge``.
    Each cluster returns score-weighted average coordinates, the highest
    cluster score, and the seed label. If cluster scores sum to zero, member
    coordinates are averaged with equal weights.

    Args:
        boxes: Detections shaped ``(n, 4)`` in xyxy format.
        scores: Detection scores with length ``n``.
        labels: Optional comparable class identifiers with length ``n``.
        iou_threshold: Strict overlap threshold used for cluster matching.
        metric: Overlap metric used to compare boxes with cluster unions.
        class_agnostic: Ignore labels and fuse across classes when True.
        min_score: Optional inclusive minimum score threshold.
        inclusive_pixels: Use inclusive endpoint pixel areas when True.

    Returns:
        Fused results in deterministic cluster creation order.
    """
    clusters = _cluster_boxes(
        boxes,
        scores,
        labels,
        iou_threshold,
        metric,
        class_agnostic,
        min_score,
        inclusive_pixels,
    )
    results: list[OverlapResult] = []

    for cluster in clusters:
        member_boxes = np.asarray(cluster.member_boxes, dtype=np.float64)
        weights = np.asarray(cluster.member_scores, dtype=np.float64)
        weight_sum = float(weights.sum())

        if weight_sum != 0.0 and np.isfinite(weight_sum):
            fused_box = (member_boxes * weights[:, None]).sum(axis=0) / weight_sum
        else:
            fused_box = member_boxes.mean(axis=0)

        results.append(
            OverlapResult(
                box=_box_tuple(fused_box),
                score=cluster.best_score,
                label=cluster.label,
            )
        )

    return results
