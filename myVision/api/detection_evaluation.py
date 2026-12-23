"""API endpoints for offline detection evaluation."""

from __future__ import annotations

import base64
import math
import mimetypes
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import JSONResponse

from myVision.api.auth import require_role
from myVision.api.defs.tags import Tags
from myVision.detection_evaluation.dataset import (
    load_coco_dataset,
    load_yolo_dataset,
)
from myVision.detection_evaluation.metrics import evaluate_predictions
from myVision.detection_evaluation.models import (
    EvaluationInputError,
    ValidationIssue,
)
from myVision.detection_evaluation.predictions import load_predictions
from myVision.detection_evaluation.report import build_report, render_markdown
from myVision.detection_evaluation.visualization import generate_overlays

router = APIRouter(
    prefix="/detection-evaluation",
    tags=[Tags.detection_evaluation],
)

MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_CLASSES_BYTES = 2 * 1024 * 1024
MAX_EXTRACTED_BYTES = 1024 * 1024 * 1024
MAX_ARCHIVE_FILES = 10_000
UPLOAD_CHUNK_SIZE = 1024 * 1024
_ALLOWED_FORMATS = {"yolo", "coco"}


class EvaluationRequestError(Exception):
    """Raised when an uploaded evaluation request is invalid."""


def _error_response(issues: list[str], status_code: int = 400) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "success": False,
            "message": issues[0] if issues else "Evaluation failed",
            "issues": issues,
        },
    )


def _format_issues(issues: tuple[ValidationIssue, ...], root: Path) -> list[str]:
    formatted: list[str] = []
    root_str = str(root)
    for issue in issues:
        text = str(issue)
        if root_str in text:
            text = text.replace(root_str + "/", "").replace(root_str, ".")
        formatted.append(text)
    return formatted


def _save_upload(
    upload: UploadFile,
    destination: Path,
    max_bytes: int,
    label: str,
) -> None:
    upload.file.seek(0)
    total = 0
    with destination.open("wb") as output:
        while True:
            chunk = upload.file.read(UPLOAD_CHUNK_SIZE)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise EvaluationRequestError(
                    f"{label} exceeds the maximum size of "
                    f"{max_bytes // (1024 * 1024)} MiB"
                )
            output.write(chunk)
    if total == 0:
        raise EvaluationRequestError(f"{label} must not be empty")


def _extract_zip(archive: Path, destination: Path, label: str) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    destination_root = destination.resolve()
    file_count = 0
    extracted_bytes = 0

    try:
        with zipfile.ZipFile(archive) as bundle:
            for info in bundle.infolist():
                if info.is_dir():
                    continue
                if info.flag_bits & 0x1:
                    raise EvaluationRequestError(f"{label} contains an encrypted entry")
                mode = (info.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise EvaluationRequestError(
                        f"{label} must not contain symbolic links"
                    )

                name = info.filename.replace("\\", "/")
                if not name or name.endswith("/"):
                    continue
                parts = PurePosixPath(name).parts
                if (
                    name.startswith("/")
                    or not parts
                    or parts[0].endswith(":")
                    or any(part in ("..", "") for part in parts)
                ):
                    raise EvaluationRequestError(
                        f"{label} contains an unsafe path: {info.filename}"
                    )
                if parts[0] == "__MACOSX" or parts[-1] == ".DS_Store":
                    continue

                file_count += 1
                if file_count > MAX_ARCHIVE_FILES:
                    raise EvaluationRequestError(f"{label} contains too many files")

                target = destination.joinpath(*parts)
                resolved_target = target.resolve()
                if (
                    destination_root not in resolved_target.parents
                    and resolved_target != destination_root
                ):
                    raise EvaluationRequestError(
                        f"{label} contains an unsafe path: {info.filename}"
                    )
                target.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(info) as source:
                    with target.open("wb") as output:
                        while True:
                            chunk = source.read(UPLOAD_CHUNK_SIZE)
                            if not chunk:
                                break
                            extracted_bytes += len(chunk)
                            if extracted_bytes > MAX_EXTRACTED_BYTES:
                                raise EvaluationRequestError(
                                    f"{label} exceeds the maximum extracted size"
                                )
                            output.write(chunk)
    except zipfile.BadZipFile as err:
        raise EvaluationRequestError(f"{label} is not a valid zip archive") from err
    except zipfile.LargeZipFile as err:
        raise EvaluationRequestError(f"{label} is too large") from err


def _resolve_root(base: Path, conventional_name: str) -> Path:
    preferred = base / conventional_name
    if preferred.is_dir():
        return preferred

    entries = [
        entry for entry in base.iterdir() if entry.name not in (".DS_Store", "__MACOSX")
    ]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return base


def _validate_thresholds(
    confidence_threshold: float, iou_threshold: float
) -> tuple[float, float]:
    if not math.isfinite(confidence_threshold) or not (
        0.0 <= confidence_threshold <= 1.0
    ):
        raise EvaluationRequestError(
            "confidence threshold must be a finite number within [0, 1]"
        )
    if not math.isfinite(iou_threshold) or not (0.0 < iou_threshold <= 1.0):
        raise EvaluationRequestError(
            "IoU threshold must be a finite number within (0, 1]"
        )
    return confidence_threshold, iou_threshold


def _require_upload(upload: UploadFile | None, label: str) -> UploadFile:
    if upload is None:
        raise EvaluationRequestError(f"{label} is required")
    return upload


@router.post(
    "/run",
    dependencies=[Depends(require_role(["admin"]))],
)
def run_detection_evaluation(
    dataset_format: Annotated[str, Form(alias="format")],
    images_zip: Annotated[UploadFile, File()],
    predictions: Annotated[UploadFile, File()],
    labels_zip: Annotated[UploadFile | None, File()] = None,
    classes_file: Annotated[UploadFile | None, File()] = None,
    annotations_file: Annotated[UploadFile | None, File()] = None,
    confidence_threshold: Annotated[float, Form()] = 0.5,
    iou_threshold: Annotated[float, Form()] = 0.5,
    generate_overlays_flag: Annotated[bool, Form(alias="generate_overlays")] = (False),
) -> JSONResponse:
    """Run offline detection evaluation on uploaded dataset artifacts."""
    normalized_format = dataset_format.strip().lower()
    if normalized_format not in _ALLOWED_FORMATS:
        return _error_response(["format must be either 'yolo' or 'coco'"])

    if normalized_format == "yolo":
        if labels_zip is None:
            return _error_response(["labels_zip is required for YOLO datasets"])
        if classes_file is None:
            return _error_response(["classes_file is required for YOLO datasets"])
    elif annotations_file is None:
        return _error_response(["annotations_file is required for COCO datasets"])

    try:
        confidence, iou = _validate_thresholds(confidence_threshold, iou_threshold)
    except EvaluationRequestError as err:
        return _error_response([str(err)])

    with tempfile.TemporaryDirectory(prefix="frigate-detection-eval-") as tmp:
        root = Path(tmp)
        try:
            images_dir = root / "images"
            predictions_path = root / "predictions.json"
            _save_upload(
                images_zip, root / "images.zip", MAX_ARCHIVE_BYTES, "images_zip"
            )
            _extract_zip(root / "images.zip", images_dir, "images_zip")
            _save_upload(
                predictions,
                predictions_path,
                MAX_JSON_BYTES,
                "predictions",
            )

            if normalized_format == "yolo":
                assert labels_zip is not None
                assert classes_file is not None
                labels_dir = root / "labels"
                classes_path = root / "classes.txt"
                _save_upload(
                    labels_zip,
                    root / "labels.zip",
                    MAX_ARCHIVE_BYTES,
                    "labels_zip",
                )
                _extract_zip(root / "labels.zip", labels_dir, "labels_zip")
                _save_upload(
                    classes_file,
                    classes_path,
                    MAX_CLASSES_BYTES,
                    "classes_file",
                )
                dataset = load_yolo_dataset(
                    _resolve_root(images_dir, "images"),
                    _resolve_root(labels_dir, "labels"),
                    classes_path,
                )
                images_root = _resolve_root(images_dir, "images")
            else:
                assert annotations_file is not None
                annotations_path = root / "annotations.json"
                _save_upload(
                    annotations_file,
                    annotations_path,
                    MAX_JSON_BYTES,
                    "annotations_file",
                )
                images_root = _resolve_root(images_dir, "images")
                dataset = load_coco_dataset(annotations_path, images_root)

            prediction_set = load_predictions(predictions_path, dataset)
            result = evaluate_predictions(
                dataset,
                prediction_set,
                confidence_threshold=confidence,
                iou_threshold=iou,
            )
            report = build_report(result)
            markdown = render_markdown(report)

            overlays: list[dict[str, str]] = []
            if generate_overlays_flag:
                output_dir = root / "output"
                generated = generate_overlays(
                    dataset,
                    result,
                    images_root,
                    output_dir,
                )
                for overlay_path in generated:
                    relative_path = overlay_path.relative_to(output_dir).as_posix()
                    content_type = (
                        mimetypes.guess_type(overlay_path.name)[0]
                        or "application/octet-stream"
                    )
                    overlays.append(
                        {
                            "path": relative_path,
                            "content_type": content_type,
                            "data_base64": base64.b64encode(
                                overlay_path.read_bytes()
                            ).decode("ascii"),
                        }
                    )
        except EvaluationInputError as err:
            return _error_response(_format_issues(err.issues, root))
        except EvaluationRequestError as err:
            return _error_response([str(err)])
        except (OSError, ValueError) as err:
            return _error_response([str(err)])

    return JSONResponse(
        content={
            "success": True,
            "report": report,
            "markdown": markdown,
            "overlays": overlays,
        }
    )
