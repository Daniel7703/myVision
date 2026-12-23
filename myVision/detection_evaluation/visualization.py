"""OpenCV overlay rendering for prediction and ground truth review."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import cv2
import numpy as np

from myVision.detection_evaluation.metrics import EvaluationResult
from myVision.detection_evaluation.models import (
    Box,
    EvaluationDataset,
    normalize_relative_path,
)

OVERLAY_SUBDIR = "overlays"
TP_COLOR = (0, 200, 0)
FP_COLOR = (0, 0, 255)
FN_COLOR = (0, 215, 255)
CONFUSION_COLOR = (255, 0, 255)
FONT = cv2.FONT_HERSHEY_SIMPLEX
FONT_SCALE = 0.45
FONT_THICKNESS = 1
GT_THICKNESS = 2
PREDICTION_THICKNESS = 1


def _to_int_box(box: Box, width: int, height: int) -> tuple[int, int, int, int]:
    max_x = max(0, width - 1)
    max_y = max(0, height - 1)
    x1 = min(max(0, int(round(box.x1))), max_x)
    y1 = min(max(0, int(round(box.y1))), max_y)
    x2 = min(max(x1, int(round(box.x2))), max_x)
    y2 = min(max(y1, int(round(box.y2))), max_y)
    return x1, y1, x2, y2


def _draw_rectangle(
    image: np.ndarray,
    box: Box,
    color: tuple[int, int, int],
    thickness: int,
) -> None:
    height, width = image.shape[:2]
    x1, y1, x2, y2 = _to_int_box(box, width, height)
    cv2.rectangle(image, (x1, y1), (x2, y2), color, thickness)


def _draw_label(
    image: np.ndarray,
    text: str,
    x: int,
    y: int,
    color: tuple[int, int, int],
) -> None:
    height, width = image.shape[:2]
    (text_width, text_height), baseline = cv2.getTextSize(
        text, FONT, FONT_SCALE, FONT_THICKNESS
    )
    text_x = max(0, min(x, max(0, width - text_width - 1)))
    preferred_y = y - 4
    max_y = max(text_height + 1, height - baseline - 1)
    baseline_y = max(text_height + 1, min(preferred_y, max_y))
    cv2.putText(
        image,
        text,
        (text_x, baseline_y),
        FONT,
        FONT_SCALE,
        color,
        FONT_THICKNESS,
        cv2.LINE_AA,
    )


def draw_overlay(
    image: np.ndarray,
    image_path: str,
    result: EvaluationResult,
) -> np.ndarray:
    """Draw ground truth, predictions, and match status on a copy of image."""
    rendered = image.copy()

    true_positives = [
        pair
        for pair in result.matches.true_positives
        if pair.prediction.image_path == image_path
        and pair.ground_truth.image_path == image_path
    ]
    confusions = [
        pair
        for pair in result.matches.confusions
        if pair.prediction.image_path == image_path
        and pair.ground_truth.image_path == image_path
    ]
    unmatched_predictions = [
        prediction
        for prediction in result.matches.unmatched_predictions
        if prediction.image_path == image_path
    ]
    unmatched_ground_truths = [
        ground_truth
        for ground_truth in result.matches.unmatched_ground_truths
        if ground_truth.image_path == image_path
    ]

    for ground_truth in unmatched_ground_truths:
        _draw_rectangle(rendered, ground_truth.box, FN_COLOR, GT_THICKNESS)
        _draw_label(
            rendered,
            f"FN {ground_truth.label}",
            int(round(ground_truth.box.x1)),
            int(round(ground_truth.box.y1)),
            FN_COLOR,
        )

    for prediction in unmatched_predictions:
        _draw_rectangle(rendered, prediction.box, FP_COLOR, PREDICTION_THICKNESS)
        _draw_label(
            rendered,
            f"FP {prediction.label} {prediction.score:.2f}",
            int(round(prediction.box.x1)),
            int(round(prediction.box.y1)),
            FP_COLOR,
        )

    for pair in true_positives:
        ground_truth = pair.ground_truth
        prediction = pair.prediction
        _draw_rectangle(rendered, ground_truth.box, TP_COLOR, GT_THICKNESS)
        _draw_rectangle(rendered, prediction.box, TP_COLOR, PREDICTION_THICKNESS)
        _draw_label(
            rendered,
            f"TP {ground_truth.label} IoU {pair.iou:.2f} {prediction.score:.2f}",
            int(round(prediction.box.x1)),
            int(round(prediction.box.y1)),
            TP_COLOR,
        )

    for pair in confusions:
        ground_truth = pair.ground_truth
        prediction = pair.prediction
        _draw_rectangle(rendered, ground_truth.box, CONFUSION_COLOR, GT_THICKNESS)
        _draw_rectangle(
            rendered,
            prediction.box,
            CONFUSION_COLOR,
            PREDICTION_THICKNESS,
        )
        _draw_label(
            rendered,
            f"CONFUSION {ground_truth.label}->{prediction.label} "
            f"IoU {pair.iou:.2f} {prediction.score:.2f}",
            int(round(prediction.box.x1)),
            int(round(prediction.box.y1)),
            CONFUSION_COLOR,
        )

    return rendered


def generate_overlays(
    dataset: EvaluationDataset,
    result: EvaluationResult,
    images_dir: str | Path,
    output_dir: str | Path,
    image_paths: Sequence[str] | None = None,
) -> list[Path]:
    """Write overlay images into output_dir/overlays preserving structure."""
    images_root = Path(images_dir)
    overlays_root = Path(output_dir) / OVERLAY_SUBDIR

    if image_paths is None:
        selected_paths = list(dataset.image_paths())
    else:
        normalized_paths: set[str] = set()
        for raw_path in image_paths:
            try:
                normalized = normalize_relative_path(raw_path)
            except ValueError as err:
                raise ValueError(
                    f"invalid overlay image path '{raw_path}': {err}"
                ) from err
            if normalized not in dataset.images:
                raise ValueError(f"unknown overlay image path '{normalized}'")
            normalized_paths.add(normalized)
        selected_paths = sorted(normalized_paths)

    written: list[Path] = []
    for image_path in selected_paths:
        source_path = images_root / image_path
        if not source_path.is_file():
            raise FileNotFoundError(f"image file does not exist: '{source_path}'")
        image = cv2.imread(str(source_path))
        if image is None:
            raise ValueError(f"failed to read image '{source_path}'")

        rendered = draw_overlay(image, image_path, result)
        output_path = overlays_root / image_path
        if output_path.resolve() == source_path.resolve():
            raise ValueError(
                f"overlay output path must not overwrite source image '{source_path}'"
            )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        success = cv2.imwrite(str(output_path), rendered)
        if not success:
            raise OSError(f"failed to write overlay image '{output_path}'")
        written.append(output_path)
    return written
