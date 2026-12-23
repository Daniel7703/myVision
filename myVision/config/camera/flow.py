"""Configuration for counting lines that measure people and vehicle flow."""

import math
from enum import Enum

from pydantic import Field, field_validator, model_validator

from myVision.config.base import FrigateBaseModel

__all__ = ["FlowAnchorEnum", "FlowCountingConfig", "FlowLineConfig"]


class FlowAnchorEnum(str, Enum):
    bottom_center = "bottom_center"
    center = "center"


class FlowLineConfig(FrigateBaseModel):
    name: str = Field(
        title="Line name",
        description="Unique name for this counting line on the camera. Used to store and query its counts.",
    )
    enabled: bool = Field(
        default=True,
        title="Enabled",
        description="Enable or disable counting for this line.",
    )
    coordinates: list[list[float]] = Field(
        title="Endpoints",
        description="Exactly two relative points (0 to 1) that define the line: [[x1, y1], [x2, y2]].",
    )
    labels: str | list[str] = Field(
        default_factory=lambda: ["person"],
        title="Labels",
        description="Object labels that are counted when they cross this line. An empty list counts every tracked label.",
    )
    forward: str = Field(
        default="in",
        title="Forward direction name",
        description="Name reported when an object crosses the line from the right side to the left side of the line direction.",
    )
    reverse: str = Field(
        default="out",
        title="Reverse direction name",
        description="Name reported when an object crosses the line in the opposite direction.",
    )
    anchor: FlowAnchorEnum = Field(
        default=FlowAnchorEnum.bottom_center,
        title="Anchor point",
        description="Point on the object box used for the crossing test. Bottom center suits people and vehicles on the ground.",
    )
    hysteresis: float = Field(
        default=0.02,
        ge=0.0,
        le=0.5,
        title="Hysteresis",
        description="Distance from the line, as a fraction of the frame's short side, that an object must clear before a side change is recorded. Suppresses jitter.",
    )
    cooldown: float = Field(
        default=2.0,
        ge=0.0,
        title="Cooldown seconds",
        description="Minimum seconds between two counts for the same object on the same line. Suppresses quick back-and-forth crossings.",
    )
    min_consecutive_frames: int = Field(
        default=2,
        ge=1,
        title="Minimum consecutive frames",
        description="Number of consecutive tracked frames on the new side required before a crossing is confirmed.",
    )
    max_absent_seconds: float = Field(
        default=2.0,
        ge=0.0,
        title="Maximum absent seconds",
        description="Seconds to retain crossing state when a tracked object is temporarily missing. Set to 0 to clear state immediately after a missing frame.",
    )

    @field_validator("max_absent_seconds")
    @classmethod
    def validate_max_absent_seconds(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("must be a finite number")
        return value

    @field_validator("name", "forward", "reverse")
    @classmethod
    def validate_non_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be empty")
        return value

    @field_validator("labels", mode="before")
    @classmethod
    def validate_labels(cls, value):
        if isinstance(value, str):
            value = value.strip()
            if not value:
                return []
            return [label.strip() for label in value.split(",") if label.strip()]
        return value

    @field_validator("coordinates")
    @classmethod
    def validate_coordinates(cls, value: list[list[float]]) -> list[list[float]]:
        if len(value) != 2:
            raise ValueError("must contain exactly two endpoints")

        for point in value:
            if len(point) != 2:
                raise ValueError("each endpoint must contain exactly two values")

            for coordinate in point:
                if coordinate < 0.0 or coordinate > 1.0:
                    raise ValueError("endpoint coordinates must be between 0 and 1")

        if value[0] == value[1]:
            raise ValueError("endpoints must not be identical")

        return value

    @model_validator(mode="after")
    def validate_direction_names(self) -> "FlowLineConfig":
        if self.forward == self.reverse:
            raise ValueError("forward and reverse direction names must differ")

        return self


class FlowCountingConfig(FrigateBaseModel):
    enabled: bool = Field(
        default=False,
        title="Enable flow counting",
        description="Enable crossing-line counting for this camera. Disabled by default and does not affect events, reviews, zones, or recordings.",
    )
    lines: list[FlowLineConfig] = Field(
        default_factory=list,
        title="Counting lines",
        description="Counting lines defined on this camera. Each line counts tracked objects that cross it.",
    )
    retention_days: int = Field(
        default=0,
        ge=0,
        title="Count retention days",
        description="Days to keep flow count records. Set to 0 to follow the camera's recording retention.",
    )

    @model_validator(mode="after")
    def validate_unique_line_names(self) -> "FlowCountingConfig":
        names = [line.name for line in self.lines]

        if len(names) != len(set(names)):
            raise ValueError("counting line names must be unique per camera")

        return self
