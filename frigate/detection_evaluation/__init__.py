"""Offline object detection evaluation toolkit."""

from frigate.detection_evaluation.dataset import load_coco_dataset, load_yolo_dataset
from frigate.detection_evaluation.metrics import EvaluationResult, evaluate_predictions
from frigate.detection_evaluation.models import (
    Box,
    EvaluationDataset,
    EvaluationInputError,
    GroundTruthBox,
    ImageRecord,
    PredictionBox,
    PredictionSet,
    ValidationIssue,
)
from frigate.detection_evaluation.predictions import load_predictions

__all__ = [
    "Box",
    "EvaluationDataset",
    "EvaluationInputError",
    "EvaluationResult",
    "GroundTruthBox",
    "ImageRecord",
    "PredictionBox",
    "PredictionSet",
    "ValidationIssue",
    "evaluate_predictions",
    "load_coco_dataset",
    "load_predictions",
    "load_yolo_dataset",
]
