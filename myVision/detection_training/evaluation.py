"""Offline evaluation of a training artifact against a dataset version.

The predictions are produced by a separate process that runs the exported
artifact through the existing detector plugins, so an evaluation uses the same
post-processing semantics as the live detection pipeline. The dataset version
is only read, never written.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections.abc import Mapping
from typing import Any

from myVision.detection_dataset import store as dataset_store
from myVision.detection_dataset.models import DatasetImage, DatasetVersion
from myVision.detection_evaluation.metrics import evaluate_predictions
from myVision.detection_evaluation.models import (
    Box,
    EvaluationDataset,
    EvaluationInputError,
    GroundTruthBox,
    ImageRecord,
)
from myVision.detection_evaluation.predictions import load_predictions
from myVision.detection_evaluation.report import build_report, render_markdown
from myVision.detection_training.errors import TrainingError

logger = logging.getLogger(__name__)

EVALUATION_MODULE = "myVision.detection_training.evaluation"

DEFAULT_CONFIDENCE_THRESHOLD = 0.5
DEFAULT_IOU_THRESHOLD = 0.5
MIN_THRESHOLD = 0.0
MAX_THRESHOLD = 1.0

# The live pipeline keeps detections at or above this score, so the offline
# process keeps the same floor instead of inventing a second one.
DEFAULT_DETECTOR_THRESHOLD = 0.4

# The evaluation never runs on an accelerator a live detector may be using.
EVALUATION_DEVICE = "CPU"


class EvaluationRunError(RuntimeError):
    """The offline prediction process could not produce predictions."""


def validate_threshold(value: Any, name: str) -> float:
    """Return a usable evaluation threshold.

    Args:
        value: The submitted threshold
        name: Name of the threshold, used in the error message

    Returns:
        The threshold as a float.

    Raises:
        TrainingError: If the value is not a number inside the allowed range.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TrainingError(f"The {name} must be a number between 0 and 1.")

    threshold = float(value)

    if threshold < MIN_THRESHOLD or threshold > MAX_THRESHOLD:
        raise TrainingError(
            f"The {name} must be between {MIN_THRESHOLD} and {MAX_THRESHOLD}, "
            f"got {value}."
        )

    return threshold


def relative_image_path(image: DatasetImage) -> str:
    """Return the stable evaluation path of one dataset image."""
    blob = dataset_store.image_blob_path(image)

    return f"{image.image_id}{os.path.splitext(blob)[1].lower()}"


def build_evaluation_dataset(version: DatasetVersion) -> EvaluationDataset:
    """Build the ground truth of a frozen dataset version.

    Args:
        version: The immutable dataset version to read

    Returns:
        The dataset in the representation the evaluation core expects.

    Raises:
        TrainingError: If the version holds an unusable annotation.
    """
    labels = {label.label_id: label.name for label in version.dataset.labels}
    images: dict[str, ImageRecord] = {}
    ground_truths: list[GroundTruthBox] = []

    for image in version.dataset.images:
        path = relative_image_path(image)
        images[path] = ImageRecord(path=path, width=image.width, height=image.height)

        for annotation in image.annotations:
            label = labels.get(annotation.label_id)

            if label is None:
                continue

            try:
                box = Box(annotation.x1, annotation.y1, annotation.x2, annotation.y2)
            except ValueError as err:
                raise TrainingError(
                    f"The version '{version.version_id}' holds an unusable "
                    f"annotation of image '{image.image_id}': {err}"
                ) from err

            ground_truths.append(GroundTruthBox(image_path=path, label=label, box=box))

    return EvaluationDataset(
        classes=tuple(label.name for label in version.dataset.labels),
        images=images,
        ground_truths=tuple(ground_truths),
    )


def describe_model(path: str, model_format: str) -> dict[str, Any]:
    """Describe an exported model the way a detector plugin is configured.

    Args:
        path: Path of the exported model file
        model_format: Either 'onnx' or 'openvino'

    Returns:
        The input and output contract of the model.

    Raises:
        TrainingError: If the model cannot be inspected.
    """
    # Imported lazily so the prediction subprocess never imports the API.
    from myVision.api.detection_models import DetectionModelError, inspect_model

    try:
        inspection = inspect_model(path, model_format)
    except (DetectionModelError, OSError) as err:
        raise TrainingError(f"The exported model could not be read: {err}") from err

    return {
        "detector": model_format,
        "path": path,
        "model_type": inspection.model_type.value,
        "input_tensor": inspection.input_layout.value,
        "input_dtype": inspection.input_dtype.value,
        "input_pixel_format": inspection.input_pixel_format.value,
        "width": inspection.input_width,
        "height": inspection.input_height,
    }


def build_spec(
    *,
    job_id: str,
    report_id: str,
    model: Mapping[str, Any],
    version: DatasetVersion,
    threshold: float = DEFAULT_DETECTOR_THRESHOLD,
) -> dict[str, Any]:
    """Build the specification the prediction subprocess reads.

    Args:
        job_id: The job the artifact belongs to
        report_id: Identifier of the evaluation
        model: Model description produced by :func:`describe_model`
        version: The dataset version to predict on
        threshold: Lowest score the detector keeps

    Returns:
        The specification of one evaluation run.
    """
    images: list[dict[str, Any]] = []

    for image in version.dataset.images:
        blob = dataset_store.image_blob_path(image)

        if not os.path.isfile(blob) or os.path.islink(blob):
            raise TrainingError(
                f"The stored copy of image '{image.image_id}' is missing."
            )

        images.append(
            {
                "path": relative_image_path(image),
                "file": blob,
                "width": image.width,
                "height": image.height,
            }
        )

    return {
        "job_id": job_id,
        "report_id": report_id,
        "threshold": threshold,
        "model": dict(model),
        "images": images,
    }


def _create_detector(model: Mapping[str, Any]) -> Any:
    """Create the detector plugin that runs the exported model."""
    from myVision.detectors.detector_config import (
        InputDTypeEnum,
        InputTensorEnum,
        ModelConfig,
        ModelTypeEnum,
        PixelFormatEnum,
    )
    from myVision.detectors.detector_types import config_types
    from myVision.object_detection.base import LocalObjectDetector

    detector = str(model.get("detector") or "")
    config_class = config_types.get(detector)

    if config_class is None:
        raise EvaluationRunError(f"No detector plugin is available for '{detector}'.")

    model_config = ModelConfig(
        scene="evaluation",
        path=str(model["path"]),
        labelmap_path=str(model["labelmap_path"]),
        width=int(model["width"]),
        height=int(model["height"]),
        input_tensor=InputTensorEnum(str(model["input_tensor"])),
        input_dtype=InputDTypeEnum(str(model["input_dtype"])),
        input_pixel_format=PixelFormatEnum(str(model["input_pixel_format"])),
        model_type=ModelTypeEnum(str(model["model_type"])),
    )
    detector_config = config_class.model_validate(
        {
            "type": detector,
            "device": EVALUATION_DEVICE,
            "model": model_config.model_dump(),
        }
    )

    return LocalObjectDetector(detector_config, labels=str(model["labelmap_path"]))


def _prepare_tensor(frame: Any, model: Mapping[str, Any]) -> Any:
    """Resize one image the way the live pipeline prepares a region."""
    import cv2
    import numpy as np

    pixel_format = str(model.get("input_pixel_format") or "rgb")

    if pixel_format == "rgb":
        tensor = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    elif pixel_format == "bgr":
        tensor = frame
    else:
        raise EvaluationRunError(
            f"Stored images cannot be converted to the '{pixel_format}' input "
            "format of the exported model."
        )

    width = int(model["width"])
    height = int(model["height"])

    if tensor.shape[:2] != (height, width):
        tensor = cv2.resize(
            tensor, dsize=(width, height), interpolation=cv2.INTER_LINEAR
        )

    return np.expand_dims(tensor, axis=0)


def _to_predictions(
    detections: list[Any], width: int, height: int
) -> list[dict[str, Any]]:
    """Map normalized detector output onto the pixel coordinates of an image."""
    predictions: list[dict[str, Any]] = []

    for label, score, box in detections:
        y_min, x_min, y_max, x_max = (float(value) for value in box)
        x1 = min(max(x_min * width, 0.0), float(width))
        y1 = min(max(y_min * height, 0.0), float(height))
        x2 = min(max(x_max * width, 0.0), float(width))
        y2 = min(max(y_max * height, 0.0), float(height))

        if x2 <= x1 or y2 <= y1:
            continue

        predictions.append(
            {
                "label": str(label),
                "score": float(score),
                "box": [x1, y1, x2, y2],
            }
        )

    return predictions


def predict(
    spec: Mapping[str, Any], detector: Any | None = None
) -> list[dict[str, Any]]:
    """Predict every image of a specification.

    Args:
        spec: The specification produced by :func:`build_spec`
        detector: Detector to use, created from the specification when omitted

    Returns:
        The standardized predictions of every image.
    """
    import cv2

    model = spec.get("model")

    if not isinstance(model, Mapping):
        raise EvaluationRunError("The evaluation specification has no model.")

    images = spec.get("images")

    if not isinstance(images, list):
        raise EvaluationRunError("The evaluation specification has no images.")

    threshold = float(spec.get("threshold", DEFAULT_DETECTOR_THRESHOLD))

    if detector is None:
        detector = _create_detector(model)

    entries: list[dict[str, Any]] = []

    for image in images:
        if not isinstance(image, Mapping):
            raise EvaluationRunError("An image entry of the specification is unusable.")

        file_path = str(image.get("file") or "")
        frame = cv2.imread(file_path)

        if frame is None:
            raise EvaluationRunError(f"The image '{file_path}' could not be read.")

        tensor = _prepare_tensor(frame, model)
        detections = detector.detect(tensor, threshold)
        entries.append(
            {
                "image": str(image.get("path") or ""),
                "predictions": _to_predictions(
                    detections, int(image["width"]), int(image["height"])
                ),
            }
        )

    return entries


def run_evaluation(
    dataset: EvaluationDataset,
    predictions_path: str,
    *,
    confidence_threshold: float,
    iou_threshold: float,
) -> tuple[dict[str, Any], str]:
    """Score standardized predictions against the ground truth of a version.

    Args:
        dataset: The ground truth of the dataset version
        predictions_path: Path of the predictions the offline process wrote
        confidence_threshold: Lowest score a prediction is evaluated at
        iou_threshold: Intersection over union a match requires

    Returns:
        The report and its markdown rendering.

    Raises:
        TrainingError: If the predictions do not belong to the dataset.
    """
    try:
        prediction_set = load_predictions(predictions_path, dataset)
    except EvaluationInputError as err:
        issues = "; ".join(str(issue) for issue in err.issues[:5])
        raise TrainingError(
            f"The predictions of the exported model do not match the dataset "
            f"version: {issues}"
        ) from err

    result = evaluate_predictions(
        dataset,
        prediction_set,
        confidence_threshold=confidence_threshold,
        iou_threshold=iou_threshold,
    )
    report = build_report(result)

    return report, render_markdown(report)


def main(argv: list[str] | None = None) -> int:
    """Run one offline prediction pass.

    Args:
        argv: Command line arguments, defaulting to the process arguments

    Returns:
        The process exit code.
    """
    parser = argparse.ArgumentParser(description="Predict a dataset with an artifact")
    parser.add_argument("--spec", required=True, help="Path of the specification")
    parser.add_argument("--output", required=True, help="Path of the predictions")
    arguments = parser.parse_args(argv)

    try:
        with open(arguments.spec, encoding="utf-8") as handle:
            spec = json.load(handle)
    except (OSError, ValueError) as err:
        print(f"Unable to read the evaluation specification: {err}", file=sys.stderr)
        return 2

    if not isinstance(spec, dict):
        print("The evaluation specification must be an object.", file=sys.stderr)
        return 2

    try:
        entries = predict(spec)
    except Exception as err:  # noqa: BLE001 - the process reports any failure
        logger.exception("The evaluation run failed")
        print(f"The evaluation run failed: {err}", file=sys.stderr)
        return 1

    try:
        with open(arguments.output, "w", encoding="utf-8") as handle:
            json.dump(entries, handle, sort_keys=True)
    except OSError as err:
        print(f"Unable to write the predictions: {err}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
