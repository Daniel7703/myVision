"""Matching, detection metrics, mAP, confusion matrices, and size buckets."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from myVision.detection_evaluation.models import (
    Box,
    EvaluationDataset,
    GroundTruthBox,
    PredictionBox,
    PredictionSet,
)

IOU_THRESHOLDS: tuple[float, ...] = tuple(
    round(0.5 + 0.05 * index, 2) for index in range(10)
)
IOU_INDEX_50 = IOU_THRESHOLDS.index(0.5)
IOU_INDEX_75 = IOU_THRESHOLDS.index(0.75)
SIZE_BUCKET_NAMES: tuple[str, ...] = ("small", "medium", "large")
SMALL_AREA_LIMIT = 32.0 * 32.0
MEDIUM_AREA_LIMIT = 96.0 * 96.0
BACKGROUND_LABEL = "background"
MAX_DETECTIONS_PER_IMAGE_PER_CLASS = 100
RECALL_POINTS = 101


@dataclass(frozen=True)
class ClassMetrics:
    """Precision, recall, F1, and counts for one class."""

    label: str
    true_positives: int
    false_positives: int
    false_negatives: int
    precision: float
    recall: float
    f1: float


@dataclass(frozen=True)
class MicroMetrics:
    """Micro-averaged metrics and aggregate counts."""

    precision: float
    recall: float
    f1: float
    true_positives: int
    false_positives: int
    false_negatives: int


@dataclass(frozen=True)
class MacroMetrics:
    """Macro-averaged metrics across active declared classes."""

    precision: float
    recall: float
    f1: float
    classes: tuple[str, ...]


@dataclass(frozen=True)
class ConfusionMatrix:
    """Confusion matrix with class rows/columns plus background."""

    row_labels: tuple[str, ...]
    column_labels: tuple[str, ...]
    matrix: tuple[tuple[int, ...], ...]


@dataclass(frozen=True)
class MatchPair:
    """A matched prediction and ground truth pair."""

    prediction: PredictionBox
    ground_truth: GroundTruthBox
    iou: float

    @property
    def same_class(self) -> bool:
        return self.prediction.label == self.ground_truth.label


@dataclass(frozen=True)
class ThresholdMatches:
    """Greedy matches at the configured confidence and IoU thresholds."""

    true_positives: tuple[MatchPair, ...]
    confusions: tuple[MatchPair, ...]
    unmatched_predictions: tuple[PredictionBox, ...]
    unmatched_ground_truths: tuple[GroundTruthBox, ...]


@dataclass(frozen=True)
class ClassAveragePrecision:
    """Per-class COCO-style average precision values."""

    label: str
    ground_truths: int
    ap_50: float
    ap_75: float
    ap_50_95: float


@dataclass(frozen=True)
class AveragePrecisionMetrics:
    """Per-class and mean COCO-style average precision."""

    map_50: float
    map_75: float
    map_50_95: float
    per_class: tuple[ClassAveragePrecision, ...]


@dataclass(frozen=True)
class SizeBucketMetrics:
    """Recall and false positives grouped by box area bucket."""

    name: str
    ground_truths: int
    true_positives: int
    false_negatives: int
    false_positives: int
    recall: float


@dataclass(frozen=True)
class MatchCounts:
    """Summary counts for the configured threshold evaluation."""

    ground_truths: int
    predictions_total: int
    predictions_evaluated: int
    true_positives: int
    false_positives: int
    false_negatives: int
    confusions: int


@dataclass(frozen=True)
class EvaluationResult:
    """Complete deterministic result of an offline evaluation."""

    classes: tuple[str, ...]
    confidence_threshold: float
    iou_threshold: float
    per_class: tuple[ClassMetrics, ...]
    micro: MicroMetrics
    macro: MacroMetrics
    confusion_matrix: ConfusionMatrix
    average_precision: AveragePrecisionMetrics
    size_buckets: tuple[SizeBucketMetrics, ...]
    matches: ThresholdMatches
    counts: MatchCounts


def _safe_divide(numerator: float, denominator: float) -> float:
    if denominator == 0:
        return 0.0
    return float(numerator) / float(denominator)


def _f1(precision: float, recall: float) -> float:
    if precision + recall == 0.0:
        return 0.0
    return 2.0 * precision * recall / (precision + recall)


def _mean_or_zero(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    return sum(values) / len(values)


def _validate_confidence_threshold(value: float) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError("confidence threshold must be a finite number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0.0 or numeric > 1.0:
        raise ValueError("confidence threshold must be within [0, 1]")
    return numeric


def _validate_iou_threshold(value: float) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError("IoU threshold must be a finite number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0.0 or numeric > 1.0:
        raise ValueError("IoU threshold must be within (0, 1]")
    return numeric


def _ground_truth_sort_key(
    ground_truth: GroundTruthBox,
) -> tuple[str, float, float, float, float]:
    box = ground_truth.box
    return (ground_truth.label, box.x1, box.y1, box.x2, box.y2)


def _prediction_order_key(
    prediction: PredictionBox,
) -> tuple[float, float, float, float, float, int]:
    box = prediction.box
    return (
        -prediction.score,
        box.x1,
        box.y1,
        box.x2,
        box.y2,
        prediction.index,
    )


def _global_prediction_order_key(
    prediction: PredictionBox,
) -> tuple[float, float, float, float, float, int, str]:
    box = prediction.box
    return (
        -prediction.score,
        box.x1,
        box.y1,
        box.x2,
        box.y2,
        prediction.index,
        prediction.image_path,
    )


def size_bucket_for_box(box: Box) -> str:
    """Classify a box by continuous pixel area into small, medium, or large."""
    area = box.area
    if area < SMALL_AREA_LIMIT:
        return "small"
    if area < MEDIUM_AREA_LIMIT:
        return "medium"
    return "large"


def _match_at_threshold(
    dataset: EvaluationDataset,
    filtered_by_image: dict[str, tuple[PredictionBox, ...]],
    iou_threshold: float,
) -> ThresholdMatches:
    true_positives: list[MatchPair] = []
    confusions: list[MatchPair] = []
    unmatched_predictions: list[PredictionBox] = []
    unmatched_ground_truths: list[GroundTruthBox] = []

    ground_truths_by_image: dict[str, list[GroundTruthBox]] = {}
    for ground_truth in dataset.ground_truths:
        ground_truths_by_image.setdefault(ground_truth.image_path, []).append(
            ground_truth
        )
    for path in ground_truths_by_image:
        ground_truths_by_image[path].sort(key=_ground_truth_sort_key)

    for image_path in sorted(dataset.images):
        predictions = sorted(
            filtered_by_image.get(image_path, ()),
            key=_prediction_order_key,
        )
        ground_truths = ground_truths_by_image.get(image_path, [])
        matched_ground_truths = [False] * len(ground_truths)

        for prediction in predictions:
            best_same_index = -1
            best_same_iou = -1.0
            for index, ground_truth in enumerate(ground_truths):
                if matched_ground_truths[index]:
                    continue
                if ground_truth.label != prediction.label:
                    continue
                iou = prediction.box.iou(ground_truth.box)
                if iou >= iou_threshold and iou > best_same_iou:
                    best_same_index = index
                    best_same_iou = iou

            if best_same_index != -1:
                matched_ground_truths[best_same_index] = True
                true_positives.append(
                    MatchPair(
                        prediction=prediction,
                        ground_truth=ground_truths[best_same_index],
                        iou=best_same_iou,
                    )
                )
                continue

            best_cross_index = -1
            best_cross_iou = -1.0
            for index, ground_truth in enumerate(ground_truths):
                if matched_ground_truths[index]:
                    continue
                if ground_truth.label == prediction.label:
                    continue
                iou = prediction.box.iou(ground_truth.box)
                if iou >= iou_threshold and iou > best_cross_iou:
                    best_cross_index = index
                    best_cross_iou = iou

            if best_cross_index != -1:
                matched_ground_truths[best_cross_index] = True
                confusions.append(
                    MatchPair(
                        prediction=prediction,
                        ground_truth=ground_truths[best_cross_index],
                        iou=best_cross_iou,
                    )
                )
            else:
                unmatched_predictions.append(prediction)

        for index, ground_truth in enumerate(ground_truths):
            if not matched_ground_truths[index]:
                unmatched_ground_truths.append(ground_truth)

    return ThresholdMatches(
        true_positives=tuple(true_positives),
        confusions=tuple(confusions),
        unmatched_predictions=tuple(unmatched_predictions),
        unmatched_ground_truths=tuple(unmatched_ground_truths),
    )


def _compute_ap_for_class(
    dataset: EvaluationDataset,
    detections_by_image: dict[str, tuple[PredictionBox, ...]],
    ground_truths_by_image: dict[str, tuple[GroundTruthBox, ...]],
    label: str,
    ground_truth_count: int,
    iou_threshold: float,
) -> float:
    if ground_truth_count == 0:
        return 0.0

    records: list[tuple[tuple[float, float, float, float, float, int, str], bool]] = []
    for image_path in sorted(dataset.images):
        image_ground_truths = [
            ground_truth
            for ground_truth in ground_truths_by_image.get(image_path, ())
            if ground_truth.label == label
        ]
        predictions = detections_by_image.get(image_path, ())
        if not predictions or not image_ground_truths:
            for prediction in predictions:
                records.append((_global_prediction_order_key(prediction), False))
            continue

        matched_ground_truths = [False] * len(image_ground_truths)
        for prediction in predictions:
            best_index = -1
            best_iou = -1.0
            for index, ground_truth in enumerate(image_ground_truths):
                if matched_ground_truths[index]:
                    continue
                iou = prediction.box.iou(ground_truth.box)
                if iou >= iou_threshold and iou > best_iou:
                    best_index = index
                    best_iou = iou
            is_true_positive = best_index != -1
            if is_true_positive:
                matched_ground_truths[best_index] = True
            records.append(
                (
                    _global_prediction_order_key(prediction),
                    is_true_positive,
                )
            )

    if not records:
        return 0.0

    records.sort(key=lambda item: item[0])
    precisions: list[float] = []
    recalls: list[float] = []
    cumulative_tp = 0
    cumulative_fp = 0
    for _, is_true_positive in records:
        if is_true_positive:
            cumulative_tp += 1
        else:
            cumulative_fp += 1
        recalls.append(cumulative_tp / ground_truth_count)
        precisions.append(cumulative_tp / (cumulative_tp + cumulative_fp))

    interpolated_sum = 0.0
    for point in range(RECALL_POINTS):
        recall_threshold = point / float(RECALL_POINTS - 1)
        best_precision = 0.0
        for recall, precision in zip(recalls, precisions):
            if recall + 1e-12 >= recall_threshold and precision > best_precision:
                best_precision = precision
        interpolated_sum += best_precision
    return interpolated_sum / float(RECALL_POINTS)


def _compute_average_precision(
    dataset: EvaluationDataset,
    filtered_by_image: dict[str, tuple[PredictionBox, ...]],
) -> AveragePrecisionMetrics:
    ground_truths_by_image_grouped = dataset.ground_truths_by_image()
    ground_truths_by_image: dict[str, tuple[GroundTruthBox, ...]] = {}
    for image_path in dataset.images:
        ground_truths_by_image[image_path] = tuple(
            sorted(
                ground_truths_by_image_grouped.get(image_path, ()),
                key=_ground_truth_sort_key,
            )
        )

    ground_truth_counts = {label: 0 for label in dataset.classes}
    for ground_truth in dataset.ground_truths:
        ground_truth_counts[ground_truth.label] += 1

    detections_by_class: dict[str, dict[str, tuple[PredictionBox, ...]]] = {
        label: {} for label in dataset.classes
    }
    for image_path in sorted(dataset.images):
        grouped: dict[str, list[PredictionBox]] = {}
        for prediction in filtered_by_image.get(image_path, ()):
            grouped.setdefault(prediction.label, []).append(prediction)
        for label in sorted(grouped):
            selected = sorted(grouped[label], key=_prediction_order_key)[
                :MAX_DETECTIONS_PER_IMAGE_PER_CLASS
            ]
            detections_by_class[label][image_path] = tuple(selected)

    per_class: list[ClassAveragePrecision] = []
    for label in dataset.classes:
        ground_truth_count = ground_truth_counts[label]
        ap_values = [
            _compute_ap_for_class(
                dataset,
                detections_by_class[label],
                ground_truths_by_image,
                label,
                ground_truth_count,
                iou_threshold,
            )
            for iou_threshold in IOU_THRESHOLDS
        ]
        per_class.append(
            ClassAveragePrecision(
                label=label,
                ground_truths=ground_truth_count,
                ap_50=ap_values[IOU_INDEX_50],
                ap_75=ap_values[IOU_INDEX_75],
                ap_50_95=_mean_or_zero(ap_values),
            )
        )

    with_ground_truth = [item for item in per_class if item.ground_truths > 0]
    return AveragePrecisionMetrics(
        map_50=_mean_or_zero([item.ap_50 for item in with_ground_truth]),
        map_75=_mean_or_zero([item.ap_75 for item in with_ground_truth]),
        map_50_95=_mean_or_zero([item.ap_50_95 for item in with_ground_truth]),
        per_class=tuple(per_class),
    )


def _compute_size_buckets(
    dataset: EvaluationDataset,
    matches: ThresholdMatches,
) -> tuple[SizeBucketMetrics, ...]:
    ground_truth_counts = {name: 0 for name in SIZE_BUCKET_NAMES}
    matched_counts = {name: 0 for name in SIZE_BUCKET_NAMES}
    false_positive_counts = {name: 0 for name in SIZE_BUCKET_NAMES}

    for ground_truth in dataset.ground_truths:
        ground_truth_counts[size_bucket_for_box(ground_truth.box)] += 1
    for pair in matches.true_positives:
        matched_counts[size_bucket_for_box(pair.ground_truth.box)] += 1
    for pair in matches.confusions:
        false_positive_counts[size_bucket_for_box(pair.prediction.box)] += 1
    for prediction in matches.unmatched_predictions:
        false_positive_counts[size_bucket_for_box(prediction.box)] += 1

    buckets: list[SizeBucketMetrics] = []
    for name in SIZE_BUCKET_NAMES:
        total = ground_truth_counts[name]
        matched = matched_counts[name]
        buckets.append(
            SizeBucketMetrics(
                name=name,
                ground_truths=total,
                true_positives=matched,
                false_negatives=total - matched,
                false_positives=false_positive_counts[name],
                recall=_safe_divide(matched, total),
            )
        )
    return tuple(buckets)


def _build_confusion_matrix(
    classes: tuple[str, ...],
    matches: ThresholdMatches,
) -> ConfusionMatrix:
    labels = classes + (BACKGROUND_LABEL,)
    class_index = {label: index for index, label in enumerate(classes)}
    background_index = len(classes)
    matrix = [[0 for _ in labels] for _ in labels]

    for pair in matches.true_positives:
        index = class_index[pair.prediction.label]
        matrix[index][index] += 1
    for pair in matches.confusions:
        row = class_index[pair.ground_truth.label]
        column = class_index[pair.prediction.label]
        matrix[row][column] += 1
    for ground_truth in matches.unmatched_ground_truths:
        row = class_index[ground_truth.label]
        matrix[row][background_index] += 1
    for prediction in matches.unmatched_predictions:
        column = class_index[prediction.label]
        matrix[background_index][column] += 1

    return ConfusionMatrix(
        row_labels=labels,
        column_labels=labels,
        matrix=tuple(tuple(row) for row in matrix),
    )


def evaluate_predictions(
    dataset: EvaluationDataset,
    predictions: PredictionSet,
    confidence_threshold: float = 0.5,
    iou_threshold: float = 0.5,
) -> EvaluationResult:
    """Evaluate validated predictions against a validated dataset."""
    confidence = _validate_confidence_threshold(confidence_threshold)
    iou = _validate_iou_threshold(iou_threshold)
    classes = tuple(dataset.classes)
    class_set = set(classes)

    for ground_truth in dataset.ground_truths:
        if ground_truth.label not in class_set:
            raise ValueError(
                f"ground truth label '{ground_truth.label}' is not a declared class"
            )
        if ground_truth.image_path not in dataset.images:
            raise ValueError(
                f"ground truth references unknown image '{ground_truth.image_path}'"
            )

    for image_path, image_predictions in predictions.predictions.items():
        if image_path not in dataset.images:
            raise ValueError(f"predictions reference unknown image '{image_path}'")
        for prediction in image_predictions:
            if prediction.label not in class_set:
                raise ValueError(
                    f"prediction label '{prediction.label}' is not a declared class"
                )
            if prediction.image_path != image_path:
                raise ValueError(
                    "prediction image path does not match its map key: "
                    f"'{prediction.image_path}' != '{image_path}'"
                )

    filtered_by_image: dict[str, tuple[PredictionBox, ...]] = {}
    evaluated_count = 0
    for image_path in sorted(dataset.images):
        filtered = tuple(
            prediction
            for prediction in predictions.for_image(image_path)
            if prediction.score >= confidence
        )
        filtered_by_image[image_path] = filtered
        evaluated_count += len(filtered)

    matches = _match_at_threshold(dataset, filtered_by_image, iou)

    true_positive_counts = {label: 0 for label in classes}
    false_positive_counts = {label: 0 for label in classes}
    false_negative_counts = {label: 0 for label in classes}

    for pair in matches.true_positives:
        true_positive_counts[pair.prediction.label] += 1
    for pair in matches.confusions:
        false_positive_counts[pair.prediction.label] += 1
        false_negative_counts[pair.ground_truth.label] += 1
    for prediction in matches.unmatched_predictions:
        false_positive_counts[prediction.label] += 1
    for ground_truth in matches.unmatched_ground_truths:
        false_negative_counts[ground_truth.label] += 1

    per_class: list[ClassMetrics] = []
    for label in classes:
        tp = true_positive_counts[label]
        fp = false_positive_counts[label]
        fn = false_negative_counts[label]
        precision = _safe_divide(tp, tp + fp)
        recall = _safe_divide(tp, tp + fn)
        per_class.append(
            ClassMetrics(
                label=label,
                true_positives=tp,
                false_positives=fp,
                false_negatives=fn,
                precision=precision,
                recall=recall,
                f1=_f1(precision, recall),
            )
        )

    total_tp = sum(true_positive_counts.values())
    total_fp = sum(false_positive_counts.values())
    total_fn = sum(false_negative_counts.values())
    micro_precision = _safe_divide(total_tp, total_tp + total_fp)
    micro_recall = _safe_divide(total_tp, total_tp + total_fn)
    micro = MicroMetrics(
        precision=micro_precision,
        recall=micro_recall,
        f1=_f1(micro_precision, micro_recall),
        true_positives=total_tp,
        false_positives=total_fp,
        false_negatives=total_fn,
    )

    active_classes = [
        label
        for label in classes
        if (
            true_positive_counts[label]
            + false_positive_counts[label]
            + false_negative_counts[label]
            > 0
        )
    ]
    active_metrics = [metric for metric in per_class if metric.label in active_classes]
    macro = MacroMetrics(
        precision=_mean_or_zero([metric.precision for metric in active_metrics]),
        recall=_mean_or_zero([metric.recall for metric in active_metrics]),
        f1=_mean_or_zero([metric.f1 for metric in active_metrics]),
        classes=tuple(active_classes),
    )

    confusion_matrix = _build_confusion_matrix(classes, matches)
    average_precision = _compute_average_precision(dataset, filtered_by_image)
    size_buckets = _compute_size_buckets(dataset, matches)
    counts = MatchCounts(
        ground_truths=len(dataset.ground_truths),
        predictions_total=predictions.total_count(),
        predictions_evaluated=evaluated_count,
        true_positives=len(matches.true_positives),
        false_positives=(len(matches.unmatched_predictions) + len(matches.confusions)),
        false_negatives=(
            len(matches.unmatched_ground_truths) + len(matches.confusions)
        ),
        confusions=len(matches.confusions),
    )

    return EvaluationResult(
        classes=classes,
        confidence_threshold=confidence,
        iou_threshold=iou,
        per_class=tuple(per_class),
        micro=micro,
        macro=macro,
        confusion_matrix=confusion_matrix,
        average_precision=average_precision,
        size_buckets=size_buckets,
        matches=matches,
        counts=counts,
    )
