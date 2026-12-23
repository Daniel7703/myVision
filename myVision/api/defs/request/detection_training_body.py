"""Request bodies for the detection training API."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class TrainingJobCreateBody(BaseModel):
    """Submit a fine-tune job.

    The values are validated by the training package so that every rejection
    names the allowed range and the value that was submitted.
    """

    dataset_id: Any = Field(
        default=None, description="Dataset the training version belongs to."
    )
    version_id: Any = Field(
        default=None, description="Immutable dataset version to train on."
    )
    base_model: Any = Field(
        default=None, description="Identifier of the base model to fine-tune."
    )
    params: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Training parameters: epochs, batch_size, input_size, learning_rate "
            "and an optional device."
        ),
    )

    model_config = ConfigDict(extra="forbid")


class TrainingEvaluationCreateBody(BaseModel):
    """Evaluate the exported artifact of a finished job on its dataset version.

    The thresholds are validated by the training package so that a rejection
    names the allowed range and the value that was submitted.
    """

    confidence_threshold: Any = Field(
        default=0.5,
        description="Lowest score a prediction is evaluated at, between 0 and 1.",
    )
    iou_threshold: Any = Field(
        default=0.5,
        description="Intersection over union a match requires, between 0 and 1.",
    )

    model_config = ConfigDict(extra="forbid")
