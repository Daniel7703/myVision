"""Shared data models, path helpers, and validation errors."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


def is_real_number(value: Any) -> bool:
    """Return whether a value is a finite real number and not a boolean."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def normalize_relative_path(raw: str) -> str:
    """Normalize a dataset-relative path to a safe POSIX-style string."""
    if not isinstance(raw, str):
        raise ValueError("path must be a string")
    if not raw or not raw.strip():
        raise ValueError("path must not be empty")

    text = raw.replace("\\", "/")
    if text.startswith("/") or (
        len(text) >= 2 and text[1] == ":" and text[0].isalpha()
    ):
        raise ValueError("path must be relative")

    parts: list[str] = []
    for part in text.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ValueError("path must not contain '..'")
        parts.append(part)
    if not parts:
        raise ValueError("path must not be empty")
    return "/".join(parts)


@dataclass(frozen=True)
class Box:
    """An axis-aligned pixel box in xyxy format."""

    x1: float
    y1: float
    x2: float
    y2: float

    def __post_init__(self) -> None:
        for name in ("x1", "y1", "x2", "y2"):
            value = getattr(self, name)
            if not is_real_number(value):
                raise ValueError(f"{name} must be a finite real number")
            object.__setattr__(self, name, float(value))
        if self.x2 <= self.x1:
            raise ValueError("box must satisfy x2 > x1")
        if self.y2 <= self.y1:
            raise ValueError("box must satisfy y2 > y1")

    @property
    def width(self) -> float:
        return self.x2 - self.x1

    @property
    def height(self) -> float:
        return self.y2 - self.y1

    @property
    def area(self) -> float:
        return self.width * self.height

    def iou(self, other: Box) -> float:
        """Compute intersection over union with another box."""
        inter_x1 = max(self.x1, other.x1)
        inter_y1 = max(self.y1, other.y1)
        inter_x2 = min(self.x2, other.x2)
        inter_y2 = min(self.y2, other.y2)
        inter_width = max(0.0, inter_x2 - inter_x1)
        inter_height = max(0.0, inter_y2 - inter_y1)
        intersection = inter_width * inter_height
        if intersection <= 0.0:
            return 0.0
        union = self.area + other.area - intersection
        if union <= 0.0:
            return 0.0
        return intersection / union

    def as_list(self) -> list[float]:
        return [self.x1, self.y1, self.x2, self.y2]


@dataclass(frozen=True)
class ImageRecord:
    """A dataset image identified by its normalized relative path."""

    path: str
    width: int
    height: int


@dataclass(frozen=True)
class GroundTruthBox:
    """A ground truth annotation in pixel coordinates."""

    image_path: str
    label: str
    box: Box


@dataclass(frozen=True)
class PredictionBox:
    """A prediction box in pixel coordinates."""

    image_path: str
    label: str
    score: float
    box: Box
    index: int = 0


@dataclass(frozen=True)
class EvaluationDataset:
    """A validated detection dataset in a unified representation."""

    classes: tuple[str, ...]
    images: Mapping[str, ImageRecord]
    ground_truths: tuple[GroundTruthBox, ...]

    def image_paths(self) -> tuple[str, ...]:
        return tuple(sorted(self.images))

    def ground_truths_by_image(self) -> dict[str, tuple[GroundTruthBox, ...]]:
        grouped: dict[str, list[GroundTruthBox]] = {}
        for ground_truth in self.ground_truths:
            grouped.setdefault(ground_truth.image_path, []).append(ground_truth)
        return {path: tuple(grouped[path]) for path in sorted(grouped)}


@dataclass(frozen=True)
class PredictionSet:
    """Validated predictions keyed by normalized dataset-relative image path."""

    predictions: Mapping[str, tuple[PredictionBox, ...]]

    def for_image(self, image_path: str) -> tuple[PredictionBox, ...]:
        return tuple(self.predictions.get(image_path, ()))

    def total_count(self) -> int:
        return sum(len(items) for items in self.predictions.values())


@dataclass(frozen=True)
class ValidationIssue:
    """A readable error tied to a source file and location."""

    source: str
    location: str
    message: str

    def __str__(self) -> str:
        if self.location:
            return f"{self.source}: {self.location}: {self.message}"
        return f"{self.source}: {self.message}"


class EvaluationInputError(ValueError):
    """Raised when one or more validation issues prevent evaluation."""

    def __init__(self, issues: Sequence[ValidationIssue]) -> None:
        self.issues = tuple(issues)
        if not self.issues:
            raise ValueError("at least one validation issue is required")
        super().__init__("\n".join(str(issue) for issue in self.issues))
