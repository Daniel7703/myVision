"""Load and validate YOLO and COCO detection datasets."""

from __future__ import annotations

import json
import math
from pathlib import Path, PurePosixPath
from typing import Any

import cv2

from myVision.detection_evaluation.models import (
    Box,
    EvaluationDataset,
    EvaluationInputError,
    GroundTruthBox,
    ImageRecord,
    ValidationIssue,
    is_real_number,
    normalize_relative_path,
)

IMAGE_SUFFIXES = {
    ".jpg",
    ".jpeg",
    ".png",
    ".bmp",
    ".webp",
    ".tif",
    ".tiff",
}
TOLERANCE = 1e-6


def _ground_truth_sort_key(
    ground_truth: GroundTruthBox,
) -> tuple[str, str, float, float, float, float]:
    box = ground_truth.box
    return (
        ground_truth.image_path,
        ground_truth.label,
        box.x1,
        box.y1,
        box.x2,
        box.y2,
    )


def _collect_files(root: Path) -> list[tuple[str, Path]]:
    items: list[tuple[str, Path]] = []
    for path in root.rglob("*"):
        if path.is_file():
            items.append((path.relative_to(root).as_posix(), path))
    items.sort(key=lambda item: item[0])
    return items


def _load_yolo_classes(classes_file: Path, issues: list[ValidationIssue]) -> list[str]:
    source = str(classes_file)
    if not classes_file.is_file():
        issues.append(
            ValidationIssue(source, "file", "class names file does not exist")
        )
        return []

    try:
        raw = classes_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        issues.append(
            ValidationIssue(source, "file", f"failed to read class names: {err}")
        )
        return []

    entries: list[tuple[int, str]] = []
    for line_no, line in enumerate(raw.splitlines(), start=1):
        stripped = line.strip()
        if stripped:
            entries.append((line_no, stripped))

    if not entries:
        issues.append(ValidationIssue(source, "classes", "class list is empty"))
        return []

    names: list[str] = []
    first_line_by_name: dict[str, int] = {}
    for line_no, name in entries:
        if name in first_line_by_name:
            issues.append(
                ValidationIssue(
                    source,
                    f"line {line_no}",
                    f"duplicate class name '{name}' "
                    f"(first defined on line {first_line_by_name[name]})",
                )
            )
        else:
            first_line_by_name[name] = line_no
        names.append(name)
    return names


def _parse_yolo_label_file(
    label_path: Path,
    image_rel: str,
    width: int,
    height: int,
    class_names: list[str],
    issues: list[ValidationIssue],
) -> list[GroundTruthBox]:
    try:
        raw = label_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        issues.append(
            ValidationIssue(
                str(label_path), "file", f"failed to read label file: {err}"
            )
        )
        return []

    boxes: list[GroundTruthBox] = []
    for line_no, line in enumerate(raw.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue

        reasons: list[str] = []
        fields = stripped.split()
        if len(fields) != 5:
            issues.append(
                ValidationIssue(
                    str(label_path),
                    f"line {line_no}",
                    "expected 5 values: class_id center_x center_y width height",
                )
            )
            continue

        class_id: int | None = None
        try:
            class_id = int(fields[0])
        except ValueError:
            reasons.append(f"invalid class id '{fields[0]}'")

        if class_id is not None:
            if class_id < 0 or class_id >= len(class_names):
                reasons.append(
                    f"unknown class id {class_id} for {len(class_names)} classes"
                )

        values: list[float] | None = None
        try:
            values = [float(token) for token in fields[1:]]
        except ValueError:
            reasons.append("coordinates must be numeric")

        if values is not None:
            if not all(math.isfinite(value) for value in values):
                reasons.append("coordinates must be finite")
                values = None

        if values is not None:
            center_x, center_y, box_width, box_height = values
            if not (-TOLERANCE <= center_x <= 1.0 + TOLERANCE):
                reasons.append("center_x must be within [0, 1]")
            if not (-TOLERANCE <= center_y <= 1.0 + TOLERANCE):
                reasons.append("center_y must be within [0, 1]")
            if not (0.0 < box_width <= 1.0 + TOLERANCE):
                reasons.append("width must be within (0, 1]")
            if not (0.0 < box_height <= 1.0 + TOLERANCE):
                reasons.append("height must be within (0, 1]")

            x1_norm = center_x - box_width / 2.0
            y1_norm = center_y - box_height / 2.0
            x2_norm = center_x + box_width / 2.0
            y2_norm = center_y + box_height / 2.0
            if (
                x1_norm < -TOLERANCE
                or y1_norm < -TOLERANCE
                or x2_norm > 1.0 + TOLERANCE
                or y2_norm > 1.0 + TOLERANCE
            ):
                reasons.append("normalized box extends outside image bounds")

        if reasons:
            issues.append(
                ValidationIssue(
                    str(label_path),
                    f"line {line_no}",
                    "; ".join(reasons),
                )
            )
            continue
        if values is None or class_id is None:
            continue

        center_x, center_y, box_width, box_height = values
        x1_norm = min(max(center_x - box_width / 2.0, 0.0), 1.0)
        y1_norm = min(max(center_y - box_height / 2.0, 0.0), 1.0)
        x2_norm = min(max(center_x + box_width / 2.0, 0.0), 1.0)
        y2_norm = min(max(center_y + box_height / 2.0, 0.0), 1.0)
        x1 = x1_norm * width
        y1 = y1_norm * height
        x2 = x2_norm * width
        y2 = y2_norm * height
        if x2 <= x1 or y2 <= y1:
            issues.append(
                ValidationIssue(
                    str(label_path),
                    f"line {line_no}",
                    "box has zero area in pixel coordinates",
                )
            )
            continue
        box = Box(x1, y1, x2, y2)
        boxes.append(
            GroundTruthBox(
                image_path=image_rel,
                label=class_names[class_id],
                box=box,
            )
        )
    return boxes


def load_yolo_dataset(
    images_dir: str | Path,
    labels_dir: str | Path,
    classes_file: str | Path,
) -> EvaluationDataset:
    """Load a YOLO detection dataset and validate its images and labels."""
    images_root = Path(images_dir)
    labels_root = Path(labels_dir)
    classes_path = Path(classes_file)
    issues: list[ValidationIssue] = []

    class_names = _load_yolo_classes(classes_path, issues)
    if not images_root.is_dir():
        issues.append(
            ValidationIssue(
                str(images_root), "directory", "images directory does not exist"
            )
        )
    if not labels_root.is_dir():
        issues.append(
            ValidationIssue(
                str(labels_root), "directory", "labels directory does not exist"
            )
        )
    if issues:
        raise EvaluationInputError(issues)

    image_files = [
        (rel, path)
        for rel, path in _collect_files(images_root)
        if path.suffix.lower() in IMAGE_SUFFIXES
    ]
    label_files = [
        (rel, path)
        for rel, path in _collect_files(labels_root)
        if path.suffix.lower() == ".txt"
    ]

    image_rel_by_label_rel: dict[str, str] = {}
    for image_rel, _ in image_files:
        label_rel = PurePosixPath(image_rel).with_suffix(".txt").as_posix()
        if label_rel in image_rel_by_label_rel:
            issues.append(
                ValidationIssue(
                    str(labels_root / label_rel),
                    label_rel,
                    "multiple images share the same label file: "
                    f"'{image_rel_by_label_rel[label_rel]}' and '{image_rel}'",
                )
            )
        else:
            image_rel_by_label_rel[label_rel] = image_rel

    for label_rel, label_path in label_files:
        if label_rel not in image_rel_by_label_rel:
            issues.append(
                ValidationIssue(
                    str(label_path),
                    "image",
                    f"missing image for label file '{label_rel}'",
                )
            )

    image_records: dict[str, ImageRecord] = {}
    image_sizes: dict[str, tuple[int, int]] = {}
    for image_rel, image_path in image_files:
        # cv2.imread returns None when the file cannot be decoded, but the
        # bundled stub types the return value as a non-optional MatLike.
        image: cv2.typing.MatLike | None = cv2.imread(str(image_path))
        if image is None:
            issues.append(
                ValidationIssue(str(image_path), "image", "failed to read image file")
            )
            continue
        height, width = image.shape[:2]
        if width <= 0 or height <= 0:
            issues.append(
                ValidationIssue(
                    str(image_path), "image", "image has invalid dimensions"
                )
            )
            continue
        image_records[image_rel] = ImageRecord(
            path=image_rel, width=int(width), height=int(height)
        )
        image_sizes[image_rel] = (int(width), int(height))

    ground_truths: list[GroundTruthBox] = []
    for image_rel, _ in image_files:
        size = image_sizes.get(image_rel)
        if size is None:
            continue
        label_rel = PurePosixPath(image_rel).with_suffix(".txt").as_posix()
        label_path = labels_root / label_rel
        if not label_path.is_file():
            continue
        width, height = size
        ground_truths.extend(
            _parse_yolo_label_file(
                label_path,
                image_rel,
                width,
                height,
                class_names,
                issues,
            )
        )

    if issues:
        raise EvaluationInputError(issues)

    sorted_images = {
        image_rel: image_records[image_rel] for image_rel in sorted(image_records)
    }
    return EvaluationDataset(
        classes=tuple(sorted(class_names)),
        images=sorted_images,
        ground_truths=tuple(sorted(ground_truths, key=_ground_truth_sort_key)),
    )


def _parse_coco_dimension(value: Any) -> int | None:
    if not is_real_number(value):
        return None
    numeric = float(value)
    if numeric <= 0 or not numeric.is_integer():
        return None
    return int(numeric)


def load_coco_dataset(
    coco_json: str | Path,
    images_dir: str | Path,
) -> EvaluationDataset:
    """Load a COCO detection dataset and validate its annotations."""
    coco_path = Path(coco_json)
    images_root = Path(images_dir)
    source = str(coco_path)
    issues: list[ValidationIssue] = []

    if not coco_path.is_file():
        issues.append(
            ValidationIssue(source, "file", "COCO annotation file does not exist")
        )
    if not images_root.is_dir():
        issues.append(
            ValidationIssue(
                str(images_root), "directory", "images directory does not exist"
            )
        )
    if issues:
        raise EvaluationInputError(issues)

    try:
        raw = coco_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise EvaluationInputError(
            [ValidationIssue(source, "file", f"failed to read COCO JSON: {err}")]
        ) from err

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as err:
        raise EvaluationInputError(
            [
                ValidationIssue(
                    source,
                    f"line {err.lineno} column {err.colno}",
                    f"invalid JSON: {err.msg}",
                )
            ]
        ) from err

    if not isinstance(data, dict):
        raise EvaluationInputError(
            [ValidationIssue(source, "root", "COCO JSON must be an object")]
        )

    categories = data.get("categories")
    images = data.get("images")
    annotations = data.get("annotations")

    if not isinstance(categories, list):
        issues.append(
            ValidationIssue(source, "categories", "categories must be a non-empty list")
        )
        categories = []
    elif not categories:
        issues.append(ValidationIssue(source, "categories", "class list is empty"))

    if not isinstance(images, list):
        issues.append(ValidationIssue(source, "images", "images must be a list"))
        images = []

    if not isinstance(annotations, list):
        issues.append(
            ValidationIssue(source, "annotations", "annotations must be a list")
        )
        annotations = []

    category_by_id: dict[int, str] = {}
    category_name_first_index: dict[str, int] = {}
    for index, category in enumerate(categories):
        location = f"categories[{index}]"
        if not isinstance(category, dict):
            issues.append(
                ValidationIssue(source, location, "category must be an object")
            )
            continue

        category_id = category.get("id")
        name = category.get("name")
        reasons: list[str] = []

        if not isinstance(category_id, int) or isinstance(category_id, bool):
            reasons.append("category id must be an integer")

        if not isinstance(name, str) or not name.strip():
            reasons.append("category name must be a non-empty string")
            clean_name = None
        else:
            clean_name = name.strip()

        if reasons:
            issues.append(ValidationIssue(source, location, "; ".join(reasons)))
            continue

        assert isinstance(category_id, int)
        assert clean_name is not None
        if category_id in category_by_id:
            issues.append(
                ValidationIssue(
                    source,
                    location,
                    f"duplicate category id {category_id}",
                )
            )
            continue
        if clean_name in category_name_first_index:
            issues.append(
                ValidationIssue(
                    source,
                    location,
                    f"duplicate category name '{clean_name}' "
                    f"(first defined at categories"
                    f"[{category_name_first_index[clean_name]}])",
                )
            )
            continue
        category_name_first_index[clean_name] = index
        category_by_id[category_id] = clean_name

    image_records: dict[str, ImageRecord] = {}
    image_record_by_id: dict[int, ImageRecord] = {}
    image_path_first_index: dict[str, int] = {}
    image_id_first_index: dict[int, int] = {}

    for index, image in enumerate(images):
        location = f"images[{index}]"
        if not isinstance(image, dict):
            issues.append(ValidationIssue(source, location, "image must be an object"))
            continue

        image_id = image.get("id")
        file_name = image.get("file_name")
        width = _parse_coco_dimension(image.get("width"))
        height = _parse_coco_dimension(image.get("height"))
        image_reasons: list[str] = []

        if not isinstance(image_id, int) or isinstance(image_id, bool):
            image_reasons.append("image id must be an integer")
            image_id = None

        normalized_path: str | None = None
        if not isinstance(file_name, str):
            image_reasons.append("file_name must be a string")
        else:
            try:
                normalized_path = normalize_relative_path(file_name)
            except ValueError as err:
                image_reasons.append(f"invalid file_name: {err}")

        if width is None or height is None:
            image_reasons.append("width and height must be positive integers")

        if image_reasons:
            issues.append(ValidationIssue(source, location, "; ".join(image_reasons)))
            if image_id is not None:
                # Keep a placeholder marker so annotation errors are not
                # reported as unknown images when the id itself was valid.
                image_id_first_index.setdefault(image_id, index)
            continue

        assert image_id is not None
        assert normalized_path is not None
        assert width is not None and height is not None

        if image_id in image_id_first_index:
            issues.append(
                ValidationIssue(
                    source,
                    f"{location}.id",
                    f"duplicate image id {image_id} "
                    f"(first defined at images"
                    f"[{image_id_first_index[image_id]}])",
                )
            )
        else:
            image_id_first_index[image_id] = index

        duplicate_path = normalized_path in image_path_first_index
        if duplicate_path:
            issues.append(
                ValidationIssue(
                    source,
                    f"{location}.file_name",
                    f"duplicate image record for path '{normalized_path}' "
                    f"(first defined at images"
                    f"[{image_path_first_index[normalized_path]}])",
                )
            )
        else:
            image_path_first_index[normalized_path] = index

        image_file = images_root / normalized_path
        if not image_file.is_file():
            issues.append(
                ValidationIssue(
                    source,
                    f"{location}.file_name",
                    f"missing image file for path '{normalized_path}'",
                )
            )

        record = ImageRecord(path=normalized_path, width=width, height=height)
        if image_id not in image_record_by_id:
            image_record_by_id[image_id] = record
        if not duplicate_path:
            image_records[normalized_path] = record

    ground_truths: list[GroundTruthBox] = []
    for index, annotation in enumerate(annotations):
        location = f"annotations[{index}]"
        if not isinstance(annotation, dict):
            issues.append(
                ValidationIssue(source, location, "annotation must be an object")
            )
            continue

        image_id = annotation.get("image_id")
        category_id = annotation.get("category_id")
        bbox = annotation.get("bbox")
        annotation_reasons: list[str] = []

        annotation_path: str | None = None
        image_record: ImageRecord | None = None
        if not isinstance(image_id, int) or isinstance(image_id, bool):
            annotation_reasons.append("image_id must be an integer")
        elif image_id in image_record_by_id:
            image_record = image_record_by_id[image_id]
            annotation_path = image_record.path
        elif image_id in image_id_first_index:
            # The image entry exists but had field errors that were already
            # reported. Avoid adding a misleading missing-image error.
            pass
        else:
            annotation_reasons.append(f"references missing image id {image_id}")

        label: str | None = None
        if not isinstance(category_id, int) or isinstance(category_id, bool):
            annotation_reasons.append("category_id must be an integer")
        elif category_id not in category_by_id:
            annotation_reasons.append(f"unknown category_id {category_id}")
        else:
            label = category_by_id[category_id]

        coordinates: tuple[float, float, float, float] | None = None
        if not isinstance(bbox, list) or len(bbox) != 4:
            annotation_reasons.append("bbox must be a list of four numbers")
        elif not all(is_real_number(value) for value in bbox):
            annotation_reasons.append("bbox values must be finite numbers")
        else:
            x, y, box_width, box_height = (float(value) for value in bbox)
            coordinates = (x, y, box_width, box_height)
            if box_width <= 0.0 or box_height <= 0.0:
                annotation_reasons.append("bbox width and height must be positive")
            if x < -TOLERANCE or y < -TOLERANCE:
                annotation_reasons.append("bbox has negative coordinates")
            if image_record is not None:
                if (
                    x + box_width > image_record.width + TOLERANCE
                    or y + box_height > image_record.height + TOLERANCE
                ):
                    annotation_reasons.append(
                        "bbox extends outside image bounds "
                        f"({image_record.width}x{image_record.height})"
                    )

        if annotation_reasons:
            prefix = f"image '{annotation_path}': " if annotation_path else ""
            issues.append(
                ValidationIssue(
                    source, location, prefix + "; ".join(annotation_reasons)
                )
            )
            continue

        if image_record is None or label is None or coordinates is None:
            continue

        x, y, box_width, box_height = coordinates
        x1 = min(max(x, 0.0), float(image_record.width))
        y1 = min(max(y, 0.0), float(image_record.height))
        x2 = min(max(x + box_width, 0.0), float(image_record.width))
        y2 = min(max(y + box_height, 0.0), float(image_record.height))
        if x2 <= x1 or y2 <= y1:
            issues.append(
                ValidationIssue(
                    source,
                    location,
                    f"image '{image_record.path}': "
                    "bbox has zero area inside image bounds",
                )
            )
            continue
        ground_truths.append(
            GroundTruthBox(
                image_path=image_record.path,
                label=label,
                box=Box(x1, y1, x2, y2),
            )
        )

    if not category_by_id and not issues:
        issues.append(ValidationIssue(source, "categories", "class list is empty"))
    if issues:
        raise EvaluationInputError(issues)

    sorted_images = {path: image_records[path] for path in sorted(image_records)}
    return EvaluationDataset(
        classes=tuple(sorted(category_by_id.values())),
        images=sorted_images,
        ground_truths=tuple(sorted(ground_truths, key=_ground_truth_sort_key)),
    )
