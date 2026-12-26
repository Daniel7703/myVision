"""Load and validate standardized prediction JSON files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from myVision.detection_evaluation.models import (
    Box,
    EvaluationDataset,
    EvaluationInputError,
    ImageRecord,
    PredictionBox,
    PredictionSet,
    ValidationIssue,
    is_real_number,
    normalize_relative_path,
)

TOLERANCE = 1e-6


def _validate_prediction(
    raw_prediction: Any,
    image_path: str,
    image_record: ImageRecord | None,
    dataset: EvaluationDataset,
) -> tuple[PredictionBox | None, list[str]]:
    if not isinstance(raw_prediction, dict):
        return None, ["prediction must be an object"]

    reasons: list[str] = []

    label = raw_prediction.get("label")
    if not isinstance(label, str):
        reasons.append("label must be a string")
    elif label not in dataset.classes:
        reasons.append(f"unknown label '{label}'")

    score_value: Any = raw_prediction.get("score")
    score: float | None = None
    if not is_real_number(score_value):
        reasons.append("score must be a finite number")
    else:
        score = float(score_value)
        if score < 0.0 or score > 1.0:
            reasons.append("score must be within [0, 1]")

    box_value = raw_prediction.get("box")
    coordinates: tuple[float, float, float, float] | None = None
    if not isinstance(box_value, list) or len(box_value) != 4:
        reasons.append("box must be a list of four numbers")
    elif not all(is_real_number(value) for value in box_value):
        reasons.append("box values must be finite numbers")
    else:
        x1, y1, x2, y2 = (float(value) for value in box_value)
        coordinates = (x1, y1, x2, y2)
        if x2 <= x1:
            reasons.append("box must satisfy x2 > x1")
        if y2 <= y1:
            reasons.append("box must satisfy y2 > y1")
        if x1 < -TOLERANCE or y1 < -TOLERANCE:
            reasons.append("box has negative coordinates")
        if image_record is not None:
            if (
                x2 > image_record.width + TOLERANCE
                or y2 > image_record.height + TOLERANCE
            ):
                reasons.append(
                    "box extends outside image bounds "
                    f"({image_record.width}x{image_record.height})"
                )

    if reasons or score is None or coordinates is None or not isinstance(label, str):
        return None, reasons

    x1, y1, x2, y2 = coordinates
    x1 = max(x1, 0.0)
    y1 = max(y1, 0.0)
    if image_record is not None:
        x1 = min(x1, float(image_record.width))
        y1 = min(y1, float(image_record.height))
        x2 = min(x2, float(image_record.width))
        y2 = min(y2, float(image_record.height))
    if x2 <= x1 or y2 <= y1:
        return None, ["box has zero area inside image bounds"]

    prediction = PredictionBox(
        image_path=image_path,
        label=label,
        score=score,
        box=Box(x1, y1, x2, y2),
        index=-1,
    )
    return prediction, []


def load_predictions(
    predictions_file: str | Path,
    dataset: EvaluationDataset,
) -> PredictionSet:
    """Load standardized prediction JSON and validate it against a dataset."""
    path = Path(predictions_file)
    source = str(path)

    if not path.is_file():
        raise EvaluationInputError(
            [ValidationIssue(source, "file", "prediction file does not exist")]
        )

    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise EvaluationInputError(
            [ValidationIssue(source, "file", f"failed to read predictions: {err}")]
        ) from err

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as err:
        raise EvaluationInputError(
            [
                ValidationIssue(
                    source,
                    f"line {err.lineno} column {err.colno}",
                    f"invalid JSON: {err.msg}",
                )
            ]
        ) from err

    if not isinstance(data, list):
        raise EvaluationInputError(
            [
                ValidationIssue(
                    source,
                    "root",
                    "predictions JSON must be a list of image entries",
                )
            ]
        )

    issues: list[ValidationIssue] = []
    seen_images: set[str] = set()
    stored_predictions: dict[str, tuple[PredictionBox, ...]] = {}

    for entry_index, entry in enumerate(data):
        entry_location = f"[{entry_index}]"
        if not isinstance(entry, dict):
            issues.append(
                ValidationIssue(source, entry_location, "image entry must be an object")
            )
            continue

        raw_image = entry.get("image")
        normalized_path: str | None = None
        image_record: ImageRecord | None = None
        path_valid = True
        if not isinstance(raw_image, str):
            issues.append(
                ValidationIssue(
                    source,
                    f"{entry_location}.image",
                    "image must be a non-empty string path",
                )
            )
            path_valid = False
        else:
            try:
                normalized_path = normalize_relative_path(raw_image)
            except ValueError as err:
                issues.append(
                    ValidationIssue(
                        source,
                        f"{entry_location}.image",
                        f"invalid image path '{raw_image}': {err}",
                    )
                )
                path_valid = False
        if normalized_path is not None:
            if normalized_path not in dataset.images:
                issues.append(
                    ValidationIssue(
                        source,
                        f"{entry_location}.image",
                        f"unknown image path '{normalized_path}'",
                    )
                )
                path_valid = False
            else:
                image_record = dataset.images[normalized_path]
            if normalized_path in seen_images:
                issues.append(
                    ValidationIssue(
                        source,
                        f"{entry_location}.image",
                        f"duplicate prediction entry for image '{normalized_path}'",
                    )
                )
                path_valid = False
            seen_images.add(normalized_path)

        raw_predictions = entry.get("predictions")
        if not isinstance(raw_predictions, list):
            issues.append(
                ValidationIssue(
                    source,
                    f"{entry_location}.predictions",
                    "predictions must be a list",
                )
            )
            continue

        valid_predictions: list[PredictionBox] = []
        for prediction_index, raw_prediction in enumerate(raw_predictions):
            prediction_location = f"{entry_location}.predictions[{prediction_index}]"
            if normalized_path is None:
                if not isinstance(raw_prediction, dict):
                    issues.append(
                        ValidationIssue(
                            source, prediction_location, "prediction must be an object"
                        )
                    )
                    continue
                # Validate fields and basic geometry even when the image path
                # itself is invalid so all issues can be reported together.
                prediction, reasons = _validate_prediction(
                    raw_prediction,
                    "",
                    None,
                    dataset,
                )
            else:
                prediction, reasons = _validate_prediction(
                    raw_prediction,
                    normalized_path,
                    image_record,
                    dataset,
                )
            if reasons:
                prefix = (
                    f"image '{normalized_path}': "
                    if normalized_path is not None
                    else ""
                )
                issues.append(
                    ValidationIssue(
                        source,
                        prediction_location,
                        prefix + "; ".join(reasons),
                    )
                )
                continue
            if prediction is not None:
                valid_predictions.append(
                    PredictionBox(
                        image_path=prediction.image_path,
                        label=prediction.label,
                        score=prediction.score,
                        box=prediction.box,
                        index=prediction_index,
                    )
                )

        if path_valid and normalized_path is not None:
            stored_predictions[normalized_path] = tuple(valid_predictions)

    if issues:
        raise EvaluationInputError(issues)

    return PredictionSet(
        predictions={
            image_path: stored_predictions[image_path]
            for image_path in sorted(stored_predictions)
        }
    )
