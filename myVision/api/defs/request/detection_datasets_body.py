"""Request bodies for the detection dataset and annotation API."""

from pydantic import BaseModel, ConfigDict, Field


class DatasetCreateBody(BaseModel):
    """Create an empty dataset."""

    name: str = Field(description="Display name of the dataset.")
    description: str = Field(
        default="", description="Optional description of the dataset."
    )

    model_config = ConfigDict(extra="forbid")


class DatasetUpdateBody(BaseModel):
    """Rename a dataset or change its description."""

    name: str | None = Field(default=None, description="New display name.")
    description: str | None = Field(default=None, description="New description.")

    model_config = ConfigDict(extra="forbid")


class LabelCreateBody(BaseModel):
    """Add a label to a dataset."""

    name: str = Field(description="Display name of the label.")

    model_config = ConfigDict(extra="forbid")


class LabelUpdateBody(BaseModel):
    """Rename a dataset label."""

    name: str = Field(description="New display name of the label.")

    model_config = ConfigDict(extra="forbid")


class PausedFrameImageBody(BaseModel):
    """Copy the main stream frame at a review playback pause point."""

    camera: str = Field(description="Camera the review playback was paused on.")
    frame_time: float = Field(description="Timestamp of the paused frame.")

    model_config = ConfigDict(extra="forbid")


class EventImageBody(BaseModel):
    """Copy the stored snapshot of an event."""

    event_id: str = Field(description="Identifier of the event.")

    model_config = ConfigDict(extra="forbid")


class AnnotationCreateBody(BaseModel):
    """Create a bounding box on an annotation image."""

    label_id: str = Field(description="Dataset label of the annotation.")
    x1: float = Field(description="Left edge in source pixels.")
    y1: float = Field(description="Top edge in source pixels.")
    x2: float = Field(description="Right edge in source pixels.")
    y2: float = Field(description="Bottom edge in source pixels.")
    source: str | None = Field(
        default=None,
        description="How the box was produced: 'manual', 'auto_detect' or 'segmentation'.",
    )
    corrected: bool = Field(
        default=False,
        description="Whether an administrator corrected an automatic candidate.",
    )

    model_config = ConfigDict(extra="forbid")


class AnnotationUpdateBody(BaseModel):
    """Adjust one annotation without touching the others of the same image."""

    label_id: str | None = Field(default=None, description="New dataset label.")
    x1: float | None = Field(default=None, description="Left edge in source pixels.")
    y1: float | None = Field(default=None, description="Top edge in source pixels.")
    x2: float | None = Field(default=None, description="Right edge in source pixels.")
    y2: float | None = Field(default=None, description="Bottom edge in source pixels.")
    corrected: bool | None = Field(
        default=None, description="Whether the annotation was corrected by hand."
    )

    model_config = ConfigDict(extra="forbid")


class SequenceCreateBody(BaseModel):
    """Group images into an ordered sequence."""

    name: str = Field(description="Display name of the sequence.")
    image_ids: list[str] = Field(description="Ordered member image ids.")
    camera: str | None = Field(default=None, description="Camera the images came from.")
    source_event_id: str | None = Field(
        default=None, description="Event the images came from."
    )
    start_time: float | None = Field(
        default=None, description="Start of the covered time range."
    )
    end_time: float | None = Field(
        default=None, description="End of the covered time range."
    )

    model_config = ConfigDict(extra="forbid")


class VersionCreateBody(BaseModel):
    """Freeze the current dataset state into an immutable version."""

    name: str = Field(description="Display name of the version.")

    model_config = ConfigDict(extra="forbid")


class ExportCreateBody(BaseModel):
    """Export a dataset version."""

    format: str = Field(description="Export format: 'coco', 'yolo' or 'voc'.")
    split_ratio: float | None = Field(
        default=None,
        description="Optional share of images assigned to the train set.",
    )

    model_config = ConfigDict(extra="forbid")


class DetectionCandidateBody(BaseModel):
    """Request automatic detection candidates for an annotation image."""

    labels: list[str] | None = Field(
        default=None,
        description="Labels to suggest. Every label of the running model when omitted.",
    )

    model_config = ConfigDict(extra="forbid")


class PromptPoint(BaseModel):
    """One prompt point in source pixels."""

    x: float = Field(description="Horizontal position in source pixels.")
    y: float = Field(description="Vertical position in source pixels.")

    model_config = ConfigDict(extra="forbid")


class PromptBox(BaseModel):
    """A box prompt in source pixels."""

    x1: float = Field(description="Left edge in source pixels.")
    y1: float = Field(description="Top edge in source pixels.")
    x2: float = Field(description="Right edge in source pixels.")
    y2: float = Field(description="Bottom edge in source pixels.")

    model_config = ConfigDict(extra="forbid")


class SegmentationCandidateBody(BaseModel):
    """Request prompt assisted segmentation candidates for an annotation image."""

    positive_points: list[PromptPoint] = Field(
        default_factory=list, description="Points that belong to the target."
    )
    negative_points: list[PromptPoint] = Field(
        default_factory=list, description="Points that do not belong to the target."
    )
    box: PromptBox | None = Field(default=None, description="Optional box prompt.")

    model_config = ConfigDict(extra="forbid")
