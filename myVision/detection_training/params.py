"""Validation of the training parameters of a fine-tune job."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from myVision.detection_training.errors import TrainingValidationError
from myVision.detection_training.models import DEFAULT_DEVICE

MIN_EPOCHS = 1
MAX_EPOCHS = 1000
MIN_BATCH_SIZE = 1
MAX_BATCH_SIZE = 256
MIN_INPUT_SIZE = 32
MAX_INPUT_SIZE = 2048
INPUT_SIZE_STRIDE = 32
MIN_LEARNING_RATE = 1e-6
MAX_LEARNING_RATE = 1.0

PARAMETER_NAMES = ("epochs", "batch_size", "input_size", "learning_rate")

PARAMETER_RANGES: dict[str, dict[str, float | int]] = {
    "epochs": {"min": MIN_EPOCHS, "max": MAX_EPOCHS},
    "batch_size": {"min": MIN_BATCH_SIZE, "max": MAX_BATCH_SIZE},
    "input_size": {
        "min": MIN_INPUT_SIZE,
        "max": MAX_INPUT_SIZE,
        "stride": INPUT_SIZE_STRIDE,
    },
    "learning_rate": {"min": MIN_LEARNING_RATE, "max": MAX_LEARNING_RATE},
}


@dataclass(frozen=True)
class TrainingParams:
    """The validated training parameters of one job."""

    epochs: int
    batch_size: int
    input_size: int
    learning_rate: float
    device: str = DEFAULT_DEVICE

    def to_dict(self) -> dict[str, Any]:
        return {
            "epochs": self.epochs,
            "batch_size": self.batch_size,
            "input_size": self.input_size,
            "learning_rate": self.learning_rate,
            "device": self.device,
        }


def _require_int(
    name: str,
    value: Any,
    minimum: int,
    maximum: int,
    *,
    stride: int = 1,
) -> int:
    """Validate a whole number parameter inside its allowed range."""
    allowed = f"{name} must be a whole number between {minimum} and {maximum}"

    if value is None:
        raise TrainingValidationError(f"{name} is required. {allowed}.")

    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or float(value) != int(value)
    ):
        raise TrainingValidationError(f"{allowed}, but {value!r} was submitted.")

    number = int(value)

    if not minimum <= number <= maximum:
        raise TrainingValidationError(f"{allowed}, but {number} was submitted.")

    if stride > 1 and number % stride:
        raise TrainingValidationError(
            f"{allowed} and a multiple of {stride}, but {number} was submitted."
        )

    return number


def _require_float(name: str, value: Any, minimum: float, maximum: float) -> float:
    """Validate a real number parameter inside its allowed range."""
    allowed = f"{name} must be a number between {minimum} and {maximum}"

    if value is None:
        raise TrainingValidationError(f"{name} is required. {allowed}.")

    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
    ):
        raise TrainingValidationError(f"{allowed}, but {value!r} was submitted.")

    number = float(value)

    if not minimum <= number <= maximum:
        raise TrainingValidationError(f"{allowed}, but {number} was submitted.")

    return number


def _require_device(value: Any, allowed_devices: Sequence[str]) -> str:
    """Validate the requested device against the configured device list."""
    device = value if isinstance(value, str) and value.strip() else DEFAULT_DEVICE
    allowed = sorted(
        {
            DEFAULT_DEVICE,
            *(
                entry
                for entry in allowed_devices
                if isinstance(entry, str) and entry.strip()
            ),
        }
    )

    if device not in allowed:
        raise TrainingValidationError(
            f"device must be one of {', '.join(allowed)}, but {device!r} was submitted."
        )

    return device


def validate_params(
    raw: Mapping[str, Any], allowed_devices: Sequence[str]
) -> TrainingParams:
    """Validate submitted training parameters.

    Args:
        raw: The submitted values, keyed by parameter name
        allowed_devices: Accelerator devices the configuration allows

    Returns:
        The validated parameters.

    Raises:
        TrainingValidationError: If a value is missing, unusable or outside its
            allowed range. The message names the allowed range and the value
            that was submitted.
    """
    return TrainingParams(
        epochs=_require_int("epochs", raw.get("epochs"), MIN_EPOCHS, MAX_EPOCHS),
        batch_size=_require_int(
            "batch_size", raw.get("batch_size"), MIN_BATCH_SIZE, MAX_BATCH_SIZE
        ),
        input_size=_require_int(
            "input_size",
            raw.get("input_size"),
            MIN_INPUT_SIZE,
            MAX_INPUT_SIZE,
            stride=INPUT_SIZE_STRIDE,
        ),
        learning_rate=_require_float(
            "learning_rate",
            raw.get("learning_rate"),
            MIN_LEARNING_RATE,
            MAX_LEARNING_RATE,
        ),
        device=_require_device(raw.get("device"), allowed_devices),
    )
