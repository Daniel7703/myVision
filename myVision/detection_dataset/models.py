"""Data models of the detection dataset store."""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, TypeGuard

SOURCE_UNKNOWN = "unknown"
SOURCE_PAUSED_FRAME = "paused_frame"
SOURCE_EVENT_SNAPSHOT = "event_snapshot"
SOURCE_UPLOAD = "upload"

VALID_IMAGE_SOURCES = frozenset(
    {SOURCE_PAUSED_FRAME, SOURCE_EVENT_SNAPSHOT, SOURCE_UPLOAD}
)

METHOD_UNKNOWN = "unknown"
METHOD_MANUAL = "manual"
METHOD_AUTO_DETECT = "auto_detect"
METHOD_SEGMENTATION = "segmentation"

VALID_ANNOTATION_SOURCES = frozenset(
    {METHOD_MANUAL, METHOD_AUTO_DETECT, METHOD_SEGMENTATION}
)

DEFAULT_SPLIT_RATIO = 0.8


def utc_now() -> str:
    """Return the current UTC timestamp in ISO 8601 form."""
    return datetime.now(UTC).isoformat()


def new_id() -> str:
    """Return a new opaque identifier."""
    return uuid.uuid4().hex


def is_real_number(value: Any) -> TypeGuard[int | float]:
    """Return whether a value is a finite real number and not a boolean."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


@dataclass
class ImageSource:
    """Where an annotation image came from."""

    type: str = SOURCE_UNKNOWN
    camera: str | None = None
    event_id: str | None = None
    timestamp: float | None = None
    upload_name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "camera": self.camera,
            "event_id": self.event_id,
            "timestamp": self.timestamp,
            "upload_name": self.upload_name,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> ImageSource:
        """Build a source, degrading anything unreadable to the unknown type."""
        if not isinstance(raw, dict):
            return cls()

        source_type = raw.get("type")
        camera = raw.get("camera")
        event_id = raw.get("event_id")
        timestamp = raw.get("timestamp")
        upload_name = raw.get("upload_name")

        return cls(
            type=(
                source_type
                if isinstance(source_type, str) and source_type in VALID_IMAGE_SOURCES
                else SOURCE_UNKNOWN
            ),
            camera=camera if isinstance(camera, str) and camera else None,
            event_id=event_id if isinstance(event_id, str) and event_id else None,
            timestamp=(float(timestamp) if is_real_number(timestamp) else None),
            upload_name=(
                upload_name if isinstance(upload_name, str) and upload_name else None
            ),
        )


@dataclass
class Annotation:
    """A manual bounding box in source pixel coordinates."""

    annotation_id: str = field(default_factory=new_id)
    label_id: str = ""
    x1: float = 0.0
    y1: float = 0.0
    x2: float = 0.0
    y2: float = 0.0
    source: str = METHOD_MANUAL
    corrected: bool = False
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "annotation_id": self.annotation_id,
            "label_id": self.label_id,
            "x1": self.x1,
            "y1": self.y1,
            "x2": self.x2,
            "y2": self.y2,
            "source": self.source,
            "corrected": self.corrected,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Annotation:
        return cls(
            annotation_id=str(raw.get("annotation_id") or new_id()),
            label_id=str(raw.get("label_id") or ""),
            x1=float(raw.get("x1", 0.0)),
            y1=float(raw.get("y1", 0.0)),
            x2=float(raw.get("x2", 0.0)),
            y2=float(raw.get("y2", 0.0)),
            source=(
                str(raw.get("source"))
                if raw.get("source") in VALID_ANNOTATION_SOURCES
                else METHOD_MANUAL
            ),
            corrected=bool(raw.get("corrected", False)),
            created_at=str(raw.get("created_at") or utc_now()),
            updated_at=str(raw.get("updated_at") or utc_now()),
        )

    @property
    def width(self) -> float:
        return self.x2 - self.x1

    @property
    def height(self) -> float:
        return self.y2 - self.y1

    @property
    def area(self) -> float:
        return self.width * self.height


@dataclass
class DatasetImage:
    """One image inside a dataset with its annotations."""

    image_id: str = field(default_factory=new_id)
    sha256: str = ""
    extension: str = ".jpg"
    width: int = 0
    height: int = 0
    byte_size: int = 0
    source: ImageSource = field(default_factory=ImageSource)
    annotation_method: str = METHOD_UNKNOWN
    sequence_id: str | None = None
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)
    annotations: list[Annotation] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "image_id": self.image_id,
            "sha256": self.sha256,
            "extension": self.extension,
            "width": self.width,
            "height": self.height,
            "byte_size": self.byte_size,
            "source": self.source.to_dict(),
            "annotation_method": self.annotation_method,
            "sequence_id": self.sequence_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "annotations": [annotation.to_dict() for annotation in self.annotations],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> DatasetImage:
        method = raw.get("annotation_method")
        annotations_raw = raw.get("annotations")
        return cls(
            image_id=str(raw.get("image_id") or new_id()),
            sha256=str(raw.get("sha256") or ""),
            extension=str(raw.get("extension") or ".jpg"),
            width=int(raw.get("width") or 0),
            height=int(raw.get("height") or 0),
            byte_size=int(raw.get("byte_size") or 0),
            source=ImageSource.from_dict(raw.get("source")),
            annotation_method=(
                method
                if isinstance(method, str)
                and method in VALID_ANNOTATION_SOURCES | {METHOD_UNKNOWN}
                else METHOD_UNKNOWN
            ),
            sequence_id=(
                str(raw["sequence_id"])
                if isinstance(raw.get("sequence_id"), str)
                else None
            ),
            created_at=str(raw.get("created_at") or utc_now()),
            updated_at=str(raw.get("updated_at") or utc_now()),
            annotations=[
                Annotation.from_dict(entry)
                for entry in annotations_raw
                if isinstance(entry, dict)
            ]
            if isinstance(annotations_raw, list)
            else [],
        )


@dataclass
class DatasetLabel:
    """A label a dataset annotation can be assigned to."""

    label_id: str = field(default_factory=new_id)
    name: str = ""
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "label_id": self.label_id,
            "name": self.name,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> DatasetLabel:
        return cls(
            label_id=str(raw.get("label_id") or new_id()),
            name=str(raw.get("name") or ""),
            created_at=str(raw.get("created_at") or utc_now()),
            updated_at=str(raw.get("updated_at") or utc_now()),
        )


@dataclass
class ImageSequence:
    """An ordered group of images from the same event or time range."""

    sequence_id: str = field(default_factory=new_id)
    name: str = ""
    camera: str | None = None
    source_event_id: str | None = None
    start_time: float | None = None
    end_time: float | None = None
    image_ids: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequence_id": self.sequence_id,
            "name": self.name,
            "camera": self.camera,
            "source_event_id": self.source_event_id,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "image_ids": list(self.image_ids),
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ImageSequence:
        image_ids = raw.get("image_ids")
        return cls(
            sequence_id=str(raw.get("sequence_id") or new_id()),
            name=str(raw.get("name") or ""),
            camera=raw.get("camera") if isinstance(raw.get("camera"), str) else None,
            source_event_id=(
                raw.get("source_event_id")
                if isinstance(raw.get("source_event_id"), str)
                else None
            ),
            start_time=(
                float(raw["start_time"])
                if is_real_number(raw.get("start_time"))
                else None
            ),
            end_time=(
                float(raw["end_time"]) if is_real_number(raw.get("end_time")) else None
            ),
            image_ids=[str(entry) for entry in image_ids]
            if isinstance(image_ids, list)
            else [],
            created_at=str(raw.get("created_at") or utc_now()),
        )


@dataclass
class Dataset:
    """The editable state of one dataset."""

    dataset_id: str = field(default_factory=new_id)
    name: str = ""
    description: str = ""
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)
    labels: list[DatasetLabel] = field(default_factory=list)
    images: list[DatasetImage] = field(default_factory=list)
    sequences: list[ImageSequence] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dataset_id": self.dataset_id,
            "name": self.name,
            "description": self.description,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "labels": [label.to_dict() for label in self.labels],
            "images": [image.to_dict() for image in self.images],
            "sequences": [sequence.to_dict() for sequence in self.sequences],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Dataset:
        labels = raw.get("labels")
        images = raw.get("images")
        sequences = raw.get("sequences")

        return cls(
            dataset_id=str(raw.get("dataset_id") or new_id()),
            name=str(raw.get("name") or ""),
            description=str(raw.get("description") or ""),
            created_at=str(raw.get("created_at") or utc_now()),
            updated_at=str(raw.get("updated_at") or utc_now()),
            labels=[
                DatasetLabel.from_dict(entry)
                for entry in labels
                if isinstance(entry, dict)
            ]
            if isinstance(labels, list)
            else [],
            images=[
                DatasetImage.from_dict(entry)
                for entry in images
                if isinstance(entry, dict)
            ]
            if isinstance(images, list)
            else [],
            sequences=[
                ImageSequence.from_dict(entry)
                for entry in sequences
                if isinstance(entry, dict)
            ]
            if isinstance(sequences, list)
            else [],
        )

    def image_by_id(self, image_id: str) -> DatasetImage | None:
        for image in self.images:
            if image.image_id == image_id:
                return image
        return None

    def label_by_id(self, label_id: str) -> DatasetLabel | None:
        for label in self.labels:
            if label.label_id == label_id:
                return label
        return None

    def sequence_by_id(self, sequence_id: str) -> ImageSequence | None:
        for sequence in self.sequences:
            if sequence.sequence_id == sequence_id:
                return sequence
        return None

    def annotation_count(self) -> int:
        return sum(len(image.annotations) for image in self.images)


@dataclass
class DatasetVersion:
    """An immutable snapshot of a dataset."""

    version_id: str = field(default_factory=new_id)
    dataset_id: str = ""
    name: str = ""
    created_at: str = field(default_factory=utc_now)
    image_count: int = 0
    annotation_count: int = 0
    dataset: Dataset = field(default_factory=Dataset)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version_id": self.version_id,
            "dataset_id": self.dataset_id,
            "name": self.name,
            "created_at": self.created_at,
            "image_count": self.image_count,
            "annotation_count": self.annotation_count,
            "dataset": self.dataset.to_dict(),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> DatasetVersion:
        dataset_raw = raw.get("dataset")
        return cls(
            version_id=str(raw.get("version_id") or new_id()),
            dataset_id=str(raw.get("dataset_id") or ""),
            name=str(raw.get("name") or ""),
            created_at=str(raw.get("created_at") or utc_now()),
            image_count=int(raw.get("image_count") or 0),
            annotation_count=int(raw.get("annotation_count") or 0),
            dataset=(
                Dataset.from_dict(dataset_raw)
                if isinstance(dataset_raw, dict)
                else Dataset()
            ),
        )
