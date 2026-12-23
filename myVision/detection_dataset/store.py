"""Editable dataset state, immutable versions, statistics and splits."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from myVision.detection_dataset import storage
from myVision.detection_dataset.models import (
    DEFAULT_SPLIT_RATIO,
    METHOD_UNKNOWN,
    VALID_ANNOTATION_SOURCES,
    Annotation,
    Dataset,
    DatasetImage,
    DatasetLabel,
    DatasetVersion,
    ImageSequence,
    ImageSource,
    is_real_number,
    new_id,
    utc_now,
)
from myVision.detection_dataset.storage import (
    DatasetConflict,
    DatasetNotFound,
    DatasetQuotaExceeded,
    DatasetStorageError,
)

logger = logging.getLogger(__name__)

MAX_NAME_LENGTH = 120
MAX_LABELS_PER_DATASET = 1000
MAX_IMAGES_PER_DATASET = 100_000
MAX_ANNOTATIONS_PER_IMAGE = 2000
MAX_SEQUENCES_PER_DATASET = 10_000

MIN_SPLIT_RATIO = 0.05
MAX_SPLIT_RATIO = 0.95

# Size buckets used by the annotation size distribution. The boundaries follow
# the small/medium/large convention of the offline evaluation metrics.
SIZE_BUCKET_BOUNDS = (
    (0.0, 32.0, "small"),
    (32.0, 96.0, "medium"),
    (96.0, None, "large"),
)


def _require_id(value: str | None, label: str) -> str:
    if not value or not storage.ID_PATTERN.fullmatch(value):
        raise DatasetStorageError(f"Invalid {label}.")

    return value


def _require_name(value: str | None, label: str) -> str:
    if not isinstance(value, str):
        raise DatasetStorageError(f"A {label} is required.")

    name = value.strip()

    if not name:
        raise DatasetStorageError(f"A {label} is required.")

    if len(name) > MAX_NAME_LENGTH:
        raise DatasetStorageError(
            f"The {label} must not be longer than {MAX_NAME_LENGTH} characters."
        )

    return name


def _dataset_dir(dataset_id: str) -> str:
    return storage.safe_child(
        storage.datasets_root(), _require_id(dataset_id, "dataset id")
    )


def _dataset_file(dataset_id: str) -> str:
    return os.path.join(_dataset_dir(dataset_id), storage.DATASET_FILE)


def _versions_dir(dataset_id: str) -> str:
    return os.path.join(_dataset_dir(dataset_id), storage.VERSIONS_SUBDIR)


def _version_file(dataset_id: str, version_id: str) -> str:
    return os.path.join(
        _versions_dir(dataset_id), f"{_require_id(version_id, 'version id')}.json"
    )


def _blob_path(sha256: str, extension: str) -> str:
    if not storage.SHA256_PATTERN.fullmatch(sha256):
        raise DatasetStorageError("Invalid image digest.")

    return storage.safe_child(storage.images_root(), f"{sha256}{extension}")


def _read_json(path: str) -> Any:
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError as err:
        raise DatasetNotFound("The requested dataset content does not exist.") from err
    except (OSError, ValueError) as err:
        raise DatasetStorageError(
            "The stored dataset content could not be read.", status_code=500
        ) from err


def _write_json(
    path: str, payload: Any, *, max_bytes: int, immutable: bool = False
) -> None:
    data = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8") + b"\n"
    storage.write_bytes_atomically(path, data, max_bytes=max_bytes)

    if immutable:
        # A frozen version must never be rewritten by a later edit.
        try:
            os.chmod(path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        except OSError:
            pass


def _save_dataset(dataset: Dataset, max_bytes: int) -> None:
    dataset.updated_at = utc_now()
    directory = _dataset_dir(dataset.dataset_id)

    try:
        os.makedirs(directory, exist_ok=True)
    except OSError as err:
        raise DatasetStorageError(
            "Unable to create the dataset directory.", status_code=500
        ) from err

    _write_json(
        _dataset_file(dataset.dataset_id), dataset.to_dict(), max_bytes=max_bytes
    )


def load_dataset(dataset_id: str) -> Dataset:
    """Read the editable state of a dataset.

    Args:
        dataset_id: Identifier of the dataset

    Returns:
        The stored dataset.

    Raises:
        DatasetStorageError: If the id is invalid or the file cannot be read.
        DatasetNotFound: If the dataset does not exist.
    """
    directory = _dataset_dir(dataset_id)

    if not os.path.isdir(directory):
        raise DatasetNotFound(f"Dataset '{dataset_id}' was not found.")

    storage.require_real_child(storage.datasets_root(), directory)
    dataset = Dataset.from_dict(_read_json(_dataset_file(dataset_id)))

    if dataset.dataset_id != dataset_id:
        raise DatasetNotFound(f"Dataset '{dataset_id}' was not found.")

    return dataset


def list_datasets() -> list[Dataset]:
    """Return every dataset, newest first."""
    storage.ensure_layout()
    datasets: list[Dataset] = []

    for directory in storage.iter_child_directories(storage.datasets_root()):
        dataset_id = os.path.basename(directory)

        if not storage.ID_PATTERN.fullmatch(dataset_id):
            continue

        try:
            datasets.append(load_dataset(dataset_id))
        except DatasetStorageError:
            continue

    datasets.sort(key=lambda dataset: dataset.created_at, reverse=True)
    return datasets


def create_dataset(name: str, description: str = "", *, max_bytes: int) -> Dataset:
    """Create a dataset with no images and no labels."""
    storage.ensure_layout()
    dataset = Dataset(
        dataset_id=new_id(),
        name=_require_name(name, "dataset name"),
        description=description.strip() if isinstance(description, str) else "",
    )
    _save_dataset(dataset, max_bytes)
    return dataset


def update_dataset(
    dataset_id: str,
    *,
    name: str | None = None,
    description: str | None = None,
    max_bytes: int,
) -> Dataset:
    """Rename a dataset or change its description."""
    dataset = load_dataset(dataset_id)

    if name is not None:
        dataset.name = _require_name(name, "dataset name")

    if description is not None:
        dataset.description = (
            description.strip() if isinstance(description, str) else ""
        )

    _save_dataset(dataset, max_bytes)
    return dataset


def referenced_digests(
    exclude_dataset_id: str | None = None,
) -> tuple[set[tuple[str, str]], bool]:
    """Return the ``(sha256, extension)`` blobs every dataset still references.

    Args:
        exclude_dataset_id: Dataset whose own references are left out

    Returns:
        The referenced blobs and whether every other dataset could be read. An
        unreadable dataset keeps the caller from deleting shared blobs, because
        the blobs it still owns cannot be told apart from the unused ones.
    """
    referenced: set[tuple[str, str]] = set()
    complete = True

    for directory in storage.iter_child_directories(storage.datasets_root()):
        dataset_id = os.path.basename(directory)

        if dataset_id == exclude_dataset_id:
            continue

        if not storage.ID_PATTERN.fullmatch(dataset_id):
            continue

        try:
            dataset = load_dataset(dataset_id)
        except DatasetStorageError:
            logger.warning(
                "Keeping dataset image blobs because dataset %s is unreadable",
                dataset_id,
            )
            complete = False
            continue

        for image in dataset.images:
            referenced.add((image.sha256, image.extension))

    return referenced, complete


def delete_dataset(dataset_id: str) -> None:
    """Delete a dataset, its annotations and the image copies only it uses.

    Source recordings, event snapshots and uploaded files are never touched.
    """
    dataset = load_dataset(dataset_id)
    keep, complete = referenced_digests(exclude_dataset_id=dataset_id)
    directory = _dataset_dir(dataset_id)

    storage.remove_tree(directory)

    if not complete:
        return

    for image in dataset.images:
        if (image.sha256, image.extension) in keep:
            continue

        blob = _blob_path(image.sha256, image.extension)

        if os.path.isfile(blob) and not os.path.islink(blob):
            storage.remove_file(blob)


# ---- labels ---------------------------------------------------------------


def add_label(dataset_id: str, name: str, *, max_bytes: int) -> DatasetLabel:
    """Add a label to a dataset."""
    dataset = load_dataset(dataset_id)
    label_name = _require_name(name, "label name")

    if any(label.name == label_name for label in dataset.labels):
        raise DatasetConflict(f"A label named '{label_name}' already exists.")

    if len(dataset.labels) >= MAX_LABELS_PER_DATASET:
        raise DatasetConflict(
            f"A dataset cannot hold more than {MAX_LABELS_PER_DATASET} labels."
        )

    label = DatasetLabel(name=label_name)
    dataset.labels.append(label)
    _save_dataset(dataset, max_bytes)
    return label


def _annotations_using_label(dataset: Dataset, label_id: str) -> list[Annotation]:
    return [
        annotation
        for image in dataset.images
        for annotation in image.annotations
        if annotation.label_id == label_id
    ]


def rename_label(
    dataset_id: str, label_id: str, name: str, *, max_bytes: int
) -> Dataset:
    """Rename a label and touch every annotation that references it."""
    dataset = load_dataset(dataset_id)
    label = dataset.label_by_id(_require_id(label_id, "label id"))

    if label is None:
        raise DatasetNotFound(f"Label '{label_id}' was not found.")

    label_name = _require_name(name, "label name")

    if any(
        other.name == label_name and other.label_id != label.label_id
        for other in dataset.labels
    ):
        raise DatasetConflict(f"A label named '{label_name}' already exists.")

    now = utc_now()
    label.name = label_name
    label.updated_at = now

    for annotation in _annotations_using_label(dataset, label.label_id):
        annotation.updated_at = now

    _save_dataset(dataset, max_bytes)
    return dataset


def delete_label(
    dataset_id: str,
    label_id: str,
    *,
    migrate_to: str | None = None,
    max_bytes: int,
) -> Dataset:
    """Delete a label, refusing while annotations still reference it.

    Args:
        dataset_id: Identifier of the dataset
        label_id: Label to delete
        migrate_to: Optional label the referencing annotations move to
        max_bytes: Single file limit for the manifest

    Raises:
        DatasetConflict: If annotations reference the label and no target was given.
    """
    dataset = load_dataset(dataset_id)
    label = dataset.label_by_id(_require_id(label_id, "label id"))

    if label is None:
        raise DatasetNotFound(f"Label '{label_id}' was not found.")

    references = _annotations_using_label(dataset, label.label_id)

    if references and migrate_to is None:
        raise DatasetConflict(
            f"Label '{label.name}' is still used by {len(references)} annotations. "
            "Migrate those annotations to another label first.",
            details={"annotation_count": len(references)},
        )

    if references:
        target = dataset.label_by_id(_require_id(migrate_to, "label id"))

        if target is None or target.label_id == label.label_id:
            raise DatasetNotFound(f"Label '{migrate_to}' was not found.")

        now = utc_now()

        for annotation in references:
            annotation.label_id = target.label_id
            annotation.updated_at = now

    dataset.labels = [
        entry for entry in dataset.labels if entry.label_id != label.label_id
    ]
    _save_dataset(dataset, max_bytes)
    return dataset


# ---- images ---------------------------------------------------------------


def add_image(
    dataset_id: str,
    *,
    data: bytes,
    extension: str,
    width: int,
    height: int,
    source: ImageSource,
    annotation_method: str = METHOD_UNKNOWN,
    max_bytes: int,
    quota_bytes: int,
) -> DatasetImage:
    """Store an image blob and append an image entry to a dataset.

    Args:
        dataset_id: Dataset the image belongs to
        data: Raw image bytes
        extension: Lowercase file extension including the dot
        width: Image width in pixels
        height: Image height in pixels
        source: Where the image came from
        annotation_method: How its annotations were produced
        max_bytes: Single file size limit
        quota_bytes: Total dataset storage quota

    Returns:
        The stored image entry.
    """
    if extension not in storage.ALLOWED_IMAGE_EXTENSIONS:
        allowed = ", ".join(sorted(storage.ALLOWED_IMAGE_EXTENSIONS))
        raise DatasetStorageError(
            f"Unsupported image type '{extension}'. Allowed types are {allowed}."
        )

    if width <= 0 or height <= 0:
        raise DatasetStorageError("The image dimensions could not be determined.")

    if len(data) > max_bytes:
        raise DatasetQuotaExceeded(
            f"The image is {len(data)} bytes, which exceeds the single file limit "
            f"of {max_bytes} bytes."
        )

    dataset = load_dataset(dataset_id)

    if len(dataset.images) >= MAX_IMAGES_PER_DATASET:
        raise DatasetConflict(
            f"A dataset cannot hold more than {MAX_IMAGES_PER_DATASET} images."
        )

    digest = storage.sha256_bytes(data)
    blob = _blob_path(digest, extension)
    current = storage.directory_size(storage.dataset_root())
    added = 0 if os.path.isfile(blob) else len(data)

    storage.check_quota(current, added, quota_bytes, "dataset storage")

    if added:
        storage.write_bytes_atomically(blob, data, max_bytes=max_bytes)

    image = DatasetImage(
        sha256=digest,
        extension=extension,
        width=width,
        height=height,
        byte_size=len(data),
        source=source,
        annotation_method=annotation_method,
    )
    dataset.images.append(image)
    _save_dataset(dataset, max_bytes)
    return image


def image_blob_path(image: DatasetImage) -> str:
    """Return the controlled path of the blob behind an image entry."""
    return _blob_path(image.sha256, image.extension)


def _require_image(dataset: Dataset, image_id: str) -> DatasetImage:
    image = dataset.image_by_id(_require_id(image_id, "image id"))

    if image is None:
        raise DatasetNotFound(f"Image '{image_id}' was not found.")

    return image


def delete_image(dataset_id: str, image_id: str, *, max_bytes: int) -> Dataset:
    """Remove an image entry, its annotations and its unused blob copy."""
    dataset = load_dataset(dataset_id)
    image = _require_image(dataset, image_id)

    dataset.images = [
        entry for entry in dataset.images if entry.image_id != image.image_id
    ]

    for sequence in dataset.sequences:
        sequence.image_ids = [
            entry for entry in sequence.image_ids if entry != image_id
        ]

    _save_dataset(dataset, max_bytes)

    if not any(
        other.sha256 == image.sha256 and other.extension == image.extension
        for other in dataset.images
    ):
        blob = _blob_path(image.sha256, image.extension)

        if os.path.isfile(blob) and not os.path.islink(blob):
            storage.remove_file(blob)

    return dataset


# ---- annotations ----------------------------------------------------------


def validate_box(
    box: Mapping[str, Any], width: int, height: int
) -> tuple[float, float, float, float]:
    """Validate a box against the image bounds and return its pixel coordinates.

    Raises:
        DatasetStorageError: If a coordinate is unusable, the box leaves the
            image or its area is zero.
    """
    values: list[float] = []

    for key in ("x1", "y1", "x2", "y2"):
        raw = box.get(key)

        if not is_real_number(raw):
            raise DatasetStorageError(f"Coordinate '{key}' must be a finite number.")

        values.append(float(raw))

    x1, y1, x2, y2 = values

    if x2 <= x1 or y2 <= y1:
        raise DatasetStorageError(
            "The bounding box has zero area: x2 must be greater than x1 and y2 "
            "must be greater than y1."
        )

    if x1 < 0 or y1 < 0 or x2 > width or y2 > height:
        raise DatasetStorageError(
            f"The bounding box leaves the image: it must stay inside "
            f"0,0,{width},{height}."
        )

    return x1, y1, x2, y2


def add_annotation(
    dataset_id: str,
    image_id: str,
    *,
    label_id: str | None,
    box: Mapping[str, Any],
    source: str = "manual",
    corrected: bool = False,
    max_bytes: int,
) -> Annotation:
    """Append a validated bounding box to an image."""
    dataset = load_dataset(dataset_id)
    image = _require_image(dataset, image_id)

    if not label_id:
        raise DatasetStorageError("A label is required for every annotation.")

    label = dataset.label_by_id(_require_id(label_id, "label id"))

    if label is None:
        raise DatasetNotFound(f"Label '{label_id}' was not found.")

    if len(image.annotations) >= MAX_ANNOTATIONS_PER_IMAGE:
        raise DatasetConflict(
            f"An image cannot hold more than {MAX_ANNOTATIONS_PER_IMAGE} annotations."
        )

    if source not in VALID_ANNOTATION_SOURCES:
        raise DatasetStorageError(f"Unknown annotation source '{source}'.")

    x1, y1, x2, y2 = validate_box(box, image.width, image.height)
    annotation = Annotation(
        label_id=label.label_id,
        x1=x1,
        y1=y1,
        x2=x2,
        y2=y2,
        source=source,
        corrected=bool(corrected),
    )
    image.annotations.append(annotation)
    image.updated_at = utc_now()
    _update_annotation_method(image)
    _save_dataset(dataset, max_bytes)
    return annotation


def _update_annotation_method(image: DatasetImage) -> None:
    """Derive how the annotations of an image were produced."""
    if not image.annotations:
        image.annotation_method = METHOD_UNKNOWN
        return

    sources = {annotation.source for annotation in image.annotations}

    if len(sources) == 1:
        image.annotation_method = next(iter(sources))
        return

    image.annotation_method = sorted(sources)[0]


def update_annotation(
    dataset_id: str,
    image_id: str,
    annotation_id: str,
    *,
    label_id: str | None = None,
    box: Mapping[str, Any] | None = None,
    corrected: bool | None = None,
    max_bytes: int,
) -> Annotation:
    """Adjust one annotation without touching the others of the same image."""
    dataset = load_dataset(dataset_id)
    image = _require_image(dataset, image_id)
    target = next(
        (
            annotation
            for annotation in image.annotations
            if annotation.annotation_id == _require_id(annotation_id, "annotation id")
        ),
        None,
    )

    if target is None:
        raise DatasetNotFound(f"Annotation '{annotation_id}' was not found.")

    if label_id is not None:
        label = dataset.label_by_id(_require_id(label_id, "label id"))

        if label is None:
            raise DatasetNotFound(f"Label '{label_id}' was not found.")

        target.label_id = label.label_id

    if box is not None:
        x1, y1, x2, y2 = validate_box(box, image.width, image.height)
        target.x1 = x1
        target.y1 = y1
        target.x2 = x2
        target.y2 = y2

    if corrected is not None:
        target.corrected = bool(corrected)

    target.updated_at = utc_now()
    image.updated_at = utc_now()
    _save_dataset(dataset, max_bytes)
    return target


def delete_annotation(
    dataset_id: str, image_id: str, annotation_id: str, *, max_bytes: int
) -> Dataset:
    """Delete one annotation without touching the others of the same image."""
    dataset = load_dataset(dataset_id)
    image = _require_image(dataset, image_id)
    remaining = [
        annotation
        for annotation in image.annotations
        if annotation.annotation_id != _require_id(annotation_id, "annotation id")
    ]

    if len(remaining) == len(image.annotations):
        raise DatasetNotFound(f"Annotation '{annotation_id}' was not found.")

    image.annotations = remaining
    image.updated_at = utc_now()
    _update_annotation_method(image)
    _save_dataset(dataset, max_bytes)
    return dataset


# ---- sequences ------------------------------------------------------------


def create_sequence(
    dataset_id: str,
    *,
    name: str,
    image_ids: Sequence[str],
    camera: str | None = None,
    source_event_id: str | None = None,
    start_time: float | None = None,
    end_time: float | None = None,
    max_bytes: int,
) -> ImageSequence:
    """Group images into an ordered sequence.

    Args:
        dataset_id: Dataset the sequence belongs to
        name: Display name of the sequence
        image_ids: Ordered member image ids
        camera: Camera the images came from
        source_event_id: Event the images came from
        start_time: Start of the covered time range
        end_time: End of the covered time range
        max_bytes: Single file limit for the manifest

    Returns:
        The stored sequence.
    """
    dataset = load_dataset(dataset_id)

    if len(dataset.sequences) >= MAX_SEQUENCES_PER_DATASET:
        raise DatasetConflict(
            f"A dataset cannot hold more than {MAX_SEQUENCES_PER_DATASET} sequences."
        )

    ordered: list[str] = []

    for image_id in image_ids:
        identifier = _require_id(image_id, "image id")

        if dataset.image_by_id(identifier) is None:
            raise DatasetNotFound(f"Image '{identifier}' was not found.")

        if identifier in ordered:
            raise DatasetStorageError("A sequence cannot list the same image twice.")

        ordered.append(identifier)

    if not ordered:
        raise DatasetStorageError("A sequence needs at least one image.")

    if start_time is not None and end_time is not None and end_time < start_time:
        raise DatasetStorageError(
            "The end of the time range must not be before its start."
        )

    sequence = ImageSequence(
        name=_require_name(name, "sequence name"),
        camera=camera,
        source_event_id=source_event_id,
        start_time=start_time,
        end_time=end_time,
        image_ids=ordered,
    )

    for image in dataset.images:
        if image.image_id in ordered:
            image.sequence_id = sequence.sequence_id

    dataset.sequences.append(sequence)
    _save_dataset(dataset, max_bytes)
    return sequence


def delete_sequence(dataset_id: str, sequence_id: str, *, max_bytes: int) -> Dataset:
    """Remove a sequence, its dataset image copies and their annotations."""
    dataset = load_dataset(dataset_id)
    sequence = dataset.sequence_by_id(_require_id(sequence_id, "sequence id"))

    if sequence is None:
        raise DatasetNotFound(f"Sequence '{sequence_id}' was not found.")

    members = set(sequence.image_ids)
    removed = [image for image in dataset.images if image.image_id in members]
    dataset.images = [
        image for image in dataset.images if image.image_id not in members
    ]
    dataset.sequences = [
        entry
        for entry in dataset.sequences
        if entry.sequence_id != sequence.sequence_id
    ]
    _save_dataset(dataset, max_bytes)

    for image in removed:
        if any(
            other.sha256 == image.sha256 and other.extension == image.extension
            for other in dataset.images
        ):
            continue

        blob = _blob_path(image.sha256, image.extension)

        if os.path.isfile(blob) and not os.path.islink(blob):
            storage.remove_file(blob)

    return dataset


# ---- versions -------------------------------------------------------------


def create_version(dataset_id: str, name: str, *, max_bytes: int) -> DatasetVersion:
    """Freeze the current state of a dataset into an immutable version."""
    dataset = load_dataset(dataset_id)
    directory = _versions_dir(dataset_id)

    try:
        os.makedirs(directory, exist_ok=True)
    except OSError as err:
        raise DatasetStorageError(
            "Unable to create the dataset version directory.", status_code=500
        ) from err

    version = DatasetVersion(
        dataset_id=dataset.dataset_id,
        name=_require_name(name, "version name"),
        image_count=len(dataset.images),
        annotation_count=dataset.annotation_count(),
        dataset=dataset,
    )
    path = _version_file(dataset_id, version.version_id)

    if os.path.exists(path):
        raise DatasetConflict("A version with this id already exists.")

    _write_json(path, version.to_dict(), max_bytes=max_bytes, immutable=True)
    return version


def list_versions(dataset_id: str) -> list[DatasetVersion]:
    """Return every version of a dataset, newest first."""
    load_dataset(dataset_id)
    directory = _versions_dir(dataset_id)

    if not os.path.isdir(directory):
        return []

    versions: list[DatasetVersion] = []

    for name in sorted(os.listdir(directory)):
        if not name.endswith(".json"):
            continue

        version_id = name[: -len(".json")]

        if not storage.ID_PATTERN.fullmatch(version_id):
            continue

        try:
            versions.append(load_version(dataset_id, version_id))
        except DatasetStorageError:
            continue

    versions.sort(key=lambda version: version.created_at, reverse=True)
    return versions


def load_version(dataset_id: str, version_id: str) -> DatasetVersion:
    """Read one immutable version of a dataset."""
    path = _version_file(dataset_id, version_id)

    if not os.path.isfile(path):
        raise DatasetNotFound(f"Version '{version_id}' was not found.")

    version = DatasetVersion.from_dict(_read_json(path))

    if version.version_id != version_id or version.dataset_id != dataset_id:
        raise DatasetNotFound(f"Version '{version_id}' was not found.")

    return version


def delete_version(dataset_id: str, version_id: str) -> None:
    """Delete a version manifest without touching the dataset images."""
    path = _version_file(dataset_id, version_id)

    if not os.path.isfile(path):
        raise DatasetNotFound(f"Version '{version_id}' was not found.")

    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass

    storage.remove_file(path)


# ---- statistics and split -------------------------------------------------


def _size_bucket(area: float) -> str:
    side = area**0.5

    for lower, upper, name in SIZE_BUCKET_BOUNDS:
        if upper is None:
            return name

        if lower <= side < upper:
            return name

    return SIZE_BUCKET_BOUNDS[-1][2]


def compute_stats(dataset: Dataset) -> dict[str, Any]:
    """Compute the deterministic statistics of a dataset state.

    Args:
        dataset: The dataset state, either the editable one or a frozen version

    Returns:
        Image and annotation counts, per label counts including labels with
        zero annotations, and the annotation size distribution.
    """
    per_label: dict[str, int] = {label.label_id: 0 for label in dataset.labels}
    size_buckets = {"small": 0, "medium": 0, "large": 0}
    annotation_count = 0
    annotated_images = 0

    for image in dataset.images:
        if image.annotations:
            annotated_images += 1

        for annotation in image.annotations:
            annotation_count += 1

            if annotation.label_id in per_label:
                per_label[annotation.label_id] += 1

            size_buckets[_size_bucket(annotation.area)] += 1

    labels = [
        {
            "label_id": label.label_id,
            "name": label.name,
            "annotation_count": per_label.get(label.label_id, 0),
        }
        for label in dataset.labels
    ]

    return {
        "image_count": len(dataset.images),
        "annotated_image_count": annotated_images,
        "annotation_count": annotation_count,
        "labels": labels,
        "size_distribution": size_buckets,
        "sequence_count": len(dataset.sequences),
    }


def validate_split_ratio(ratio: Any) -> float:
    """Validate a train ratio and return it as a float."""
    if not is_real_number(ratio):
        raise DatasetStorageError("The split ratio must be a finite number.")

    value = float(ratio)

    if not MIN_SPLIT_RATIO <= value <= MAX_SPLIT_RATIO:
        raise DatasetStorageError(
            f"The split ratio must be between {MIN_SPLIT_RATIO} and "
            f"{MAX_SPLIT_RATIO}, but {value} was submitted."
        )

    return value


def assign_split(
    split_key: str, image_ids: Iterable[str], ratio: float = DEFAULT_SPLIT_RATIO
) -> dict[str, Any]:
    """Assign image ids to the train and validation sets deterministically.

    The same key and the same image ids always produce the same assignment, so
    repeating a split on one version yields an identical result.

    Args:
        split_key: Stable key, normally the version id or the dataset id
        image_ids: Image ids to assign
        ratio: Share of images that goes to the train set

    Returns:
        A mapping with the submitted ``ratio`` and the ordered ``train`` and
        ``val`` id lists.
    """
    train: list[str] = []
    val: list[str] = []

    for image_id in sorted(image_ids):
        digest = hashlib.sha256(f"{split_key}:{image_id}".encode()).digest()
        position = int.from_bytes(digest[:8], "big") / float(1 << 64)

        if position < ratio:
            train.append(image_id)
        else:
            val.append(image_id)

    return {"ratio": ratio, "train": train, "val": val}


def version_stats(version: DatasetVersion) -> dict[str, Any]:
    """Return the statistics of a frozen version."""
    stats = compute_stats(version.dataset)
    stats["version_id"] = version.version_id
    stats["dataset_id"] = version.dataset_id
    return stats


def version_image_entries(version: DatasetVersion) -> list[dict[str, Any]]:
    """Return the per image provenance of a version, unknown values included."""
    entries: list[dict[str, Any]] = []

    for image in version.dataset.images:
        entries.append(
            {
                "image_id": image.image_id,
                "sha256": image.sha256,
                "width": image.width,
                "height": image.height,
                "sequence_id": image.sequence_id,
                "annotation_method": image.annotation_method or METHOD_UNKNOWN,
                "annotation_count": len(image.annotations),
                "source": image.source.to_dict(),
            }
        )

    return entries
