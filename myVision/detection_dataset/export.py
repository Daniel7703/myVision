"""Dataset version export in COCO, YOLO and VOC format.

An export is a self contained archive that only uses paths relative to the
archive root. Nothing outside the controlled dataset storage is read or
written, and the dataset itself is never modified.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import zipfile
from dataclasses import dataclass
from typing import Any
from xml.etree import ElementTree

from myVision.detection_dataset import storage, store
from myVision.detection_dataset.models import (
    DatasetImage,
    DatasetVersion,
    new_id,
    utc_now,
)
from myVision.detection_dataset.storage import (
    DatasetNotFound,
    DatasetQuotaExceeded,
    DatasetStorageError,
)

logger = logging.getLogger(__name__)

EXPORT_FORMATS = ("coco", "yolo", "voc")

IMAGES_DIR = "images"
LABELS_DIR = "labels"
ANNOTATIONS_DIR = "annotations"
SPLITS_DIR = "splits"

MANIFEST_FILE = "manifest.json"
COCO_FILE = f"{ANNOTATIONS_DIR}/instances.json"
CLASSES_FILE = "classes.txt"

# A fixed timestamp keeps the archive byte identical for identical content, so
# the recorded digest of an export does not change between two runs.
ARCHIVE_TIMESTAMP = (1980, 1, 1, 0, 0, 0)

EXPORT_MANIFEST_SUFFIX = ".json"
EXPORT_ARCHIVE_SUFFIX = ".zip"


@dataclass(frozen=True)
class ExportResult:
    """A dataset export that was written into the controlled storage."""

    export_id: str
    dataset_id: str
    version_id: str
    format: str
    created_at: str
    size: int
    sha256: str
    file_count: int
    image_count: int
    annotation_count: int
    classes: tuple[str, ...]
    split_ratio: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "export_id": self.export_id,
            "dataset_id": self.dataset_id,
            "version_id": self.version_id,
            "format": self.format,
            "created_at": self.created_at,
            "size": self.size,
            "sha256": self.sha256,
            "file_count": self.file_count,
            "image_count": self.image_count,
            "annotation_count": self.annotation_count,
            "classes": list(self.classes),
            "split_ratio": self.split_ratio,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ExportResult:
        classes = raw.get("classes")
        ratio = raw.get("split_ratio")
        return cls(
            export_id=str(raw.get("export_id") or ""),
            dataset_id=str(raw.get("dataset_id") or ""),
            version_id=str(raw.get("version_id") or ""),
            format=str(raw.get("format") or ""),
            created_at=str(raw.get("created_at") or ""),
            size=int(raw.get("size") or 0),
            sha256=str(raw.get("sha256") or ""),
            file_count=int(raw.get("file_count") or 0),
            image_count=int(raw.get("image_count") or 0),
            annotation_count=int(raw.get("annotation_count") or 0),
            classes=tuple(str(entry) for entry in classes)
            if isinstance(classes, list)
            else (),
            split_ratio=float(ratio) if isinstance(ratio, (int, float)) else None,
        )


def _image_file_name(image: DatasetImage) -> str:
    return f"{image.image_id}{image.extension}"


def _read_blob(image: DatasetImage) -> bytes:
    path = store.image_blob_path(image)

    if not os.path.isfile(path) or os.path.islink(path):
        raise DatasetStorageError(
            f"The stored copy of image '{image.image_id}' is missing, so the "
            "version cannot be exported."
        )

    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError as err:
        raise DatasetStorageError(
            f"The stored copy of image '{image.image_id}' could not be read."
        ) from err


def _class_index(version: DatasetVersion) -> dict[str, int]:
    """Return the export class order, which is the dataset label order."""
    return {label.label_id: index for index, label in enumerate(version.dataset.labels)}


def _annotation_rows(version: DatasetVersion) -> list[tuple[DatasetImage, str, int]]:
    """Return every annotation as ``(image, label name, class index)``."""
    names = {label.label_id: label.name for label in version.dataset.labels}
    indexes = _class_index(version)
    rows: list[tuple[DatasetImage, str, int]] = []

    for image in version.dataset.images:
        for annotation in image.annotations:
            if annotation.label_id not in names:
                raise DatasetStorageError(
                    f"An annotation of image '{image.image_id}' references a label "
                    "that is not part of this version."
                )

            rows.append(
                (image, names[annotation.label_id], indexes[annotation.label_id])
            )

    return rows


def _coco_entry(version: DatasetVersion, classes: list[str]) -> bytes:
    categories = [
        {"id": index + 1, "name": name, "supercategory": "object"}
        for index, name in enumerate(classes)
    ]
    images: list[dict[str, Any]] = []
    annotations: list[dict[str, Any]] = []

    for image_index, image in enumerate(version.dataset.images, start=1):
        images.append(
            {
                "id": image_index,
                "file_name": f"{IMAGES_DIR}/{_image_file_name(image)}",
                "width": image.width,
                "height": image.height,
            }
        )

    class_index_by_id = _class_index(version)
    annotation_id = 1

    for image_index, image in enumerate(version.dataset.images, start=1):
        for annotation in image.annotations:
            width = annotation.x2 - annotation.x1
            height = annotation.y2 - annotation.y1
            annotations.append(
                {
                    "id": annotation_id,
                    "image_id": image_index,
                    "category_id": class_index_by_id[annotation.label_id] + 1,
                    "bbox": [
                        round(annotation.x1, 4),
                        round(annotation.y1, 4),
                        round(width, 4),
                        round(height, 4),
                    ],
                    "area": round(width * height, 4),
                    "iscrowd": 0,
                    "segmentation": [],
                }
            )
            annotation_id += 1

    payload = {
        "info": {
            "description": "myVision dataset export",
            "version": version.version_id,
            "year": int(version.created_at[:4])
            if version.created_at[:4].isdigit()
            else 0,
            "contributor": "myVision",
            "date_created": version.created_at,
        },
        "licenses": [],
        "categories": categories,
        "images": images,
        "annotations": annotations,
    }

    return json.dumps(payload, indent=2, sort_keys=True).encode("utf-8") + b"\n"


def _yolo_label_entry(image: DatasetImage, class_index: dict[str, int]) -> bytes:
    lines: list[str] = []

    for annotation in image.annotations:
        if annotation.label_id not in class_index:
            raise DatasetStorageError(
                f"An annotation of image '{image.image_id}' references a label "
                "that is not part of this version."
            )

        center_x = (annotation.x1 + annotation.x2) / 2 / image.width
        center_y = (annotation.y1 + annotation.y2) / 2 / image.height
        width = (annotation.x2 - annotation.x1) / image.width
        height = (annotation.y2 - annotation.y1) / image.height
        lines.append(
            f"{class_index[annotation.label_id]} {center_x:.6f} {center_y:.6f} "
            f"{width:.6f} {height:.6f}"
        )

    if not lines:
        return b""

    return ("\n".join(lines) + "\n").encode("utf-8")


def _voc_entry(
    image: DatasetImage, class_index: dict[str, int], names: dict[str, str]
) -> bytes:
    root = ElementTree.Element("annotation")
    ElementTree.SubElement(root, "folder").text = IMAGES_DIR
    ElementTree.SubElement(root, "filename").text = _image_file_name(image)
    ElementTree.SubElement(
        root, "path"
    ).text = f"{IMAGES_DIR}/{_image_file_name(image)}"
    source = ElementTree.SubElement(root, "source")
    ElementTree.SubElement(source, "database").text = "myVision dataset export"
    size = ElementTree.SubElement(root, "size")
    ElementTree.SubElement(size, "width").text = str(image.width)
    ElementTree.SubElement(size, "height").text = str(image.height)
    ElementTree.SubElement(size, "depth").text = "3"

    for annotation in image.annotations:
        if annotation.label_id not in class_index:
            raise DatasetStorageError(
                f"An annotation of image '{image.image_id}' references a label "
                "that is not part of this version."
            )

        obj = ElementTree.SubElement(root, "object")
        ElementTree.SubElement(obj, "name").text = names[annotation.label_id]
        ElementTree.SubElement(obj, "pose").text = "Unspecified"
        ElementTree.SubElement(obj, "truncated").text = "0"
        ElementTree.SubElement(obj, "difficult").text = "0"
        box = ElementTree.SubElement(obj, "bndbox")
        ElementTree.SubElement(box, "xmin").text = str(int(round(annotation.x1)))
        ElementTree.SubElement(box, "ymin").text = str(int(round(annotation.y1)))
        ElementTree.SubElement(box, "xmax").text = str(int(round(annotation.x2)))
        ElementTree.SubElement(box, "ymax").text = str(int(round(annotation.y2)))

    payload: bytes = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)

    return payload + b"\n"


def build_export_entries(
    version: DatasetVersion,
    *,
    export_format: str,
    split_ratio: float | None = None,
) -> list[tuple[str, bytes]]:
    """Build the archive entries of a version export.

    Args:
        version: Frozen dataset version to export
        export_format: One of ``coco``, ``yolo`` or ``voc``
        split_ratio: Optional train ratio, which adds the split lists

    Returns:
        The ordered ``(archive path, content)`` pairs. Every archive path is
        relative to the archive root.

    Raises:
        DatasetStorageError: If the format is unknown or a blob is missing.
    """
    if export_format not in EXPORT_FORMATS:
        raise DatasetStorageError(
            f"Unsupported export format '{export_format}'. Supported formats are "
            f"{', '.join(EXPORT_FORMATS)}."
        )

    classes = [label.name for label in version.dataset.labels]
    class_index = _class_index(version)
    names = {label.label_id: label.name for label in version.dataset.labels}
    entries: list[tuple[str, bytes]] = []

    for image in version.dataset.images:
        entries.append((f"{IMAGES_DIR}/{_image_file_name(image)}", _read_blob(image)))

    if export_format == "coco":
        entries.append((COCO_FILE, _coco_entry(version, classes)))
    elif export_format == "yolo":
        entries.append((CLASSES_FILE, ("\n".join(classes) + "\n").encode("utf-8")))

        for image in version.dataset.images:
            stem = os.path.splitext(_image_file_name(image))[0]
            entries.append(
                (
                    f"{LABELS_DIR}/{stem}.txt",
                    _yolo_label_entry(image, class_index),
                )
            )
    else:
        for image in version.dataset.images:
            stem = os.path.splitext(_image_file_name(image))[0]
            entries.append(
                (
                    f"{ANNOTATIONS_DIR}/{stem}.xml",
                    _voc_entry(image, class_index, names),
                )
            )

    if split_ratio is not None:
        assignment = store.assign_split(
            version.version_id,
            [image.image_id for image in version.dataset.images],
            split_ratio,
        )
        train_ids = set(assignment["train"])
        train = [
            f"{IMAGES_DIR}/{_image_file_name(image)}"
            for image in version.dataset.images
            if image.image_id in train_ids
        ]
        val = [
            f"{IMAGES_DIR}/{_image_file_name(image)}"
            for image in version.dataset.images
            if image.image_id not in train_ids
        ]
        entries.append(
            (f"{SPLITS_DIR}/train.txt", ("\n".join(train) + "\n").encode("utf-8"))
        )
        entries.append(
            (f"{SPLITS_DIR}/val.txt", ("\n".join(val) + "\n").encode("utf-8"))
        )

    manifest = {
        "format": export_format,
        "dataset_id": version.dataset_id,
        "version_id": version.version_id,
        "version_name": version.name,
        "created_at": version.created_at,
        "classes": classes,
        "image_count": len(version.dataset.images),
        "annotation_count": version.dataset.annotation_count(),
        "split_ratio": split_ratio,
        "paths": "relative to the archive root",
    }
    entries.append(
        (
            MANIFEST_FILE,
            json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8") + b"\n",
        )
    )

    return entries


def _export_manifest_path(export_id: str) -> str:
    return storage.safe_child(
        storage.exports_root(), f"{export_id}{EXPORT_MANIFEST_SUFFIX}"
    )


def _export_archive_path(export_id: str) -> str:
    return storage.safe_child(
        storage.exports_root(), f"{export_id}{EXPORT_ARCHIVE_SUFFIX}"
    )


def export_version(
    version: DatasetVersion,
    *,
    export_format: str,
    max_bytes: int,
    split_ratio: float | None = None,
    export_id: str | None = None,
) -> ExportResult:
    """Write a version export into the controlled storage.

    The archive is written to a temporary file first and only moved into place
    once it is complete and within the size limit, so a refused export leaves
    no partial file behind.

    Args:
        version: Frozen dataset version to export
        export_format: One of ``coco``, ``yolo`` or ``voc``
        max_bytes: Maximum total size of the export
        split_ratio: Optional train ratio
        export_id: Optional identifier, generated when omitted

    Returns:
        The stored export.

    Raises:
        DatasetQuotaExceeded: If the export would exceed the size limit.
        DatasetStorageError: If the export cannot be built or written.
    """
    storage.ensure_layout()
    entries = build_export_entries(
        version, export_format=export_format, split_ratio=split_ratio
    )
    identifier = export_id or new_id()

    if not storage.ID_PATTERN.fullmatch(identifier):
        raise DatasetStorageError("Invalid export id.")

    payload_bytes = sum(len(content) for _name, content in entries)

    if payload_bytes > max_bytes:
        raise DatasetQuotaExceeded(
            f"The export would be {payload_bytes} bytes, which exceeds the export "
            f"limit of {max_bytes} bytes."
        )

    archive_path = _export_archive_path(identifier)
    manifest_path = _export_manifest_path(identifier)
    temp_path = ""

    try:
        descriptor, temp_path = tempfile.mkstemp(
            prefix=".export-", suffix=EXPORT_ARCHIVE_SUFFIX, dir=storage.exports_root()
        )
        os.close(descriptor)

        with zipfile.ZipFile(temp_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, content in entries:
                info = zipfile.ZipInfo(name, date_time=ARCHIVE_TIMESTAMP)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                archive.writestr(info, content)

        size = os.path.getsize(temp_path)

        if size > max_bytes:
            os.unlink(temp_path)
            temp_path = ""
            raise DatasetQuotaExceeded(
                f"The export is {size} bytes, which exceeds the export limit of "
                f"{max_bytes} bytes."
            )

        os.replace(temp_path, archive_path)
        temp_path = ""
    except DatasetStorageError:
        raise
    except (OSError, zipfile.BadZipFile) as err:
        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)

        raise DatasetStorageError(
            "The dataset export could not be written.", status_code=500
        ) from err

    result = ExportResult(
        export_id=identifier,
        dataset_id=version.dataset_id,
        version_id=version.version_id,
        format=export_format,
        created_at=utc_now(),
        size=size,
        sha256=storage.sha256_file(archive_path),
        file_count=len(entries),
        image_count=len(version.dataset.images),
        annotation_count=version.dataset.annotation_count(),
        classes=tuple(label.name for label in version.dataset.labels),
        split_ratio=split_ratio,
    )
    manifest_data = (
        json.dumps(result.to_dict(), indent=2, sort_keys=True).encode("utf-8") + b"\n"
    )

    try:
        storage.write_bytes_atomically(
            manifest_path, manifest_data, max_bytes=max(max_bytes, len(manifest_data))
        )
    except DatasetStorageError:
        storage.remove_file(archive_path)
        raise

    return result


def list_exports(dataset_id: str | None = None) -> list[ExportResult]:
    """Return the stored exports, newest first."""
    storage.ensure_layout()
    results: list[ExportResult] = []

    try:
        names = sorted(os.listdir(storage.exports_root()))
    except OSError:
        return results

    for name in names:
        if not name.endswith(EXPORT_MANIFEST_SUFFIX):
            continue

        export_id = name[: -len(EXPORT_MANIFEST_SUFFIX)]

        if not storage.ID_PATTERN.fullmatch(export_id):
            continue

        try:
            with open(
                os.path.join(storage.exports_root(), name), encoding="utf-8"
            ) as handle:
                result = ExportResult.from_dict(json.load(handle))
        except (OSError, ValueError):
            continue

        if dataset_id is not None and result.dataset_id != dataset_id:
            continue

        results.append(result)

    results.sort(key=lambda result: result.created_at, reverse=True)
    return results


def load_export(export_id: str) -> ExportResult:
    """Read the record of one stored export."""
    if not storage.ID_PATTERN.fullmatch(export_id or ""):
        raise DatasetStorageError("Invalid export id.")

    path = _export_manifest_path(export_id)

    if not os.path.isfile(path):
        raise DatasetNotFound(f"Export '{export_id}' was not found.")

    try:
        with open(path, encoding="utf-8") as handle:
            return ExportResult.from_dict(json.load(handle))
    except (OSError, ValueError) as err:
        raise DatasetStorageError(
            "The stored export record could not be read.", status_code=500
        ) from err


def export_archive_path(export_id: str) -> str:
    """Return the controlled path of an export archive."""
    result = load_export(export_id)
    path = _export_archive_path(result.export_id)

    if not os.path.isfile(path):
        raise DatasetNotFound(f"The archive of export '{export_id}' was not found.")

    return path


def delete_export(export_id: str) -> None:
    """Delete an export archive and its record."""
    result = load_export(export_id)
    storage.remove_file(_export_archive_path(result.export_id))
    storage.remove_file(_export_manifest_path(result.export_id))
