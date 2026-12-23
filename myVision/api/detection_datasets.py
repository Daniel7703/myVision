"""API endpoints for detection datasets, annotation and dataset export."""

from __future__ import annotations

import logging
import os
from typing import Any

from fastapi import APIRouter, Depends, File, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from peewee import DoesNotExist

from myVision.api.auth import require_role
from myVision.api.defs.request.detection_datasets_body import (
    AnnotationCreateBody,
    AnnotationUpdateBody,
    DatasetCreateBody,
    DatasetUpdateBody,
    DetectionCandidateBody,
    EventImageBody,
    ExportCreateBody,
    LabelCreateBody,
    LabelUpdateBody,
    PausedFrameImageBody,
    SegmentationCandidateBody,
    SequenceCreateBody,
    VersionCreateBody,
)
from myVision.api.defs.tags import Tags
from myVision.config import FrigateConfig
from myVision.config.detection_finetune import DetectionFinetuneConfig
from myVision.detection_dataset import candidates, export, sources, store
from myVision.detection_dataset.models import (
    METHOD_AUTO_DETECT,
    METHOD_MANUAL,
    METHOD_SEGMENTATION,
    Dataset,
    DatasetImage,
    DatasetVersion,
)
from myVision.detection_dataset.storage import (
    DatasetNotFound,
    DatasetStorageError,
)
from myVision.models import Event
from myVision.object_detection.lifecycle import ModelLifecycleError

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/detection-datasets",
    tags=[Tags.detection_datasets],
    dependencies=[Depends(require_role(["admin"]))],
)

UPLOAD_CHUNK_SIZE = 1024 * 1024

IMAGE_MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}


def _finetune_config(request: Request) -> DetectionFinetuneConfig:
    config: FrigateConfig = request.app.frigate_config
    return config.detection_finetune


def _error_response(error: DatasetStorageError) -> JSONResponse:
    content: dict[str, Any] = {
        "success": False,
        "message": str(error),
    }

    if error.details:
        content["details"] = error.details

    return JSONResponse(content=content, status_code=error.status_code)


def _success(content: dict[str, Any], status_code: int = 200) -> JSONResponse:
    return JSONResponse(content={"success": True, **content}, status_code=status_code)


def _dataset_summary(dataset: Dataset) -> dict[str, Any]:
    return {
        "dataset_id": dataset.dataset_id,
        "name": dataset.name,
        "description": dataset.description,
        "created_at": dataset.created_at,
        "updated_at": dataset.updated_at,
        "label_count": len(dataset.labels),
        "image_count": len(dataset.images),
        "annotation_count": dataset.annotation_count(),
        "sequence_count": len(dataset.sequences),
    }


def _version_summary(version: DatasetVersion) -> dict[str, Any]:
    return {
        "version_id": version.version_id,
        "dataset_id": version.dataset_id,
        "name": version.name,
        "created_at": version.created_at,
        "image_count": version.image_count,
        "annotation_count": version.annotation_count,
    }


def _image_summary(image: DatasetImage) -> dict[str, Any]:
    return {
        "image_id": image.image_id,
        "sha256": image.sha256,
        "width": image.width,
        "height": image.height,
        "byte_size": image.byte_size,
        "source": image.source.to_dict(),
        "annotation_method": image.annotation_method,
        "sequence_id": image.sequence_id,
        "created_at": image.created_at,
        "updated_at": image.updated_at,
        "annotations": [annotation.to_dict() for annotation in image.annotations],
    }


def _read_image_bytes(dataset_id: str, image_id: str) -> tuple[DatasetImage, bytes]:
    dataset = store.load_dataset(dataset_id)
    image = dataset.image_by_id(image_id)

    if image is None:
        raise DatasetNotFound(f"Image '{image_id}' was not found.")

    path = store.image_blob_path(image)

    if not os.path.isfile(path) or os.path.islink(path):
        raise DatasetStorageError(
            f"The stored copy of image '{image_id}' is missing.",
            status_code=404,
        )

    try:
        with open(path, "rb") as handle:
            return image, handle.read()
    except OSError as err:
        raise DatasetStorageError(
            f"The stored copy of image '{image_id}' could not be read.",
            status_code=500,
        ) from err


# ---- runtime configuration -------------------------------------------------


@router.get("/config")
def get_finetune_config(request: Request):
    """Return the dataset and training caps that are currently in effect."""
    return _success({"config": _finetune_config(request).to_runtime_dict()})


# ---- exports ---------------------------------------------------------------


@router.get("/exports")
def list_dataset_exports(dataset_id: str | None = Query(default=None)):
    """List the stored dataset exports."""
    try:
        results = export.list_exports(dataset_id)
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"exports": [result.to_dict() for result in results]})


@router.get("/exports/{export_id}/download")
def download_dataset_export(export_id: str):
    """Download the archive of a stored dataset export."""
    try:
        path = export.export_archive_path(export_id)
    except DatasetStorageError as err:
        return _error_response(err)

    return FileResponse(
        path,
        media_type="application/zip",
        filename=f"dataset-export-{export_id}.zip",
    )


@router.delete("/exports/{export_id}")
def delete_dataset_export(export_id: str):
    """Delete a stored dataset export and release its space."""
    try:
        export.delete_export(export_id)
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"export_id": export_id})


# ---- datasets --------------------------------------------------------------


@router.get("")
def list_datasets():
    """List every dataset."""
    try:
        datasets = store.list_datasets()
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"datasets": [_dataset_summary(dataset) for dataset in datasets]})


@router.post("")
def create_dataset(request: Request, body: DatasetCreateBody):
    """Create an empty dataset."""
    config = _finetune_config(request)

    try:
        dataset = store.create_dataset(
            body.name, body.description, max_bytes=config.dataset_max_file_bytes
        )
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"dataset": dataset.to_dict()}, status_code=201)


@router.get("/{dataset_id}")
def get_dataset(dataset_id: str):
    """Return one dataset with its labels, images, annotations and sequences."""
    try:
        dataset = store.load_dataset(dataset_id)
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"dataset": dataset.to_dict()})


@router.patch("/{dataset_id}")
def update_dataset(request: Request, dataset_id: str, body: DatasetUpdateBody):
    """Rename a dataset or change its description."""
    config = _finetune_config(request)

    try:
        dataset = store.update_dataset(
            dataset_id,
            name=body.name,
            description=body.description,
            max_bytes=config.dataset_max_file_bytes,
        )
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"dataset": dataset.to_dict()})


@router.delete("/{dataset_id}")
def delete_dataset(dataset_id: str):
    """Delete a dataset, its annotations and the image copies only it uses."""
    try:
        store.delete_dataset(dataset_id)
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"dataset_id": dataset_id})


@router.get("/{dataset_id}/stats")
def get_dataset_stats(dataset_id: str):
    """Return the statistics of the editable dataset state."""
    try:
        dataset = store.load_dataset(dataset_id)
        stats = store.compute_stats(dataset)
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"stats": stats})


@router.get("/{dataset_id}/split")
def get_dataset_split(dataset_id: str, ratio: float = Query(default=0.8)):
    """Return the deterministic train and validation split of the editable state."""
    try:
        dataset = store.load_dataset(dataset_id)
        value = store.validate_split_ratio(ratio)
        assignment = store.assign_split(
            dataset.dataset_id, [image.image_id for image in dataset.images], value
        )
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"split": assignment})


# ---- labels ----------------------------------------------------------------


@router.post("/{dataset_id}/labels")
def create_label(request: Request, dataset_id: str, body: LabelCreateBody):
    """Add a label to a dataset."""
    config = _finetune_config(request)

    try:
        label = store.add_label(
            dataset_id, body.name, max_bytes=config.dataset_max_file_bytes
        )
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"label": label.to_dict()}, status_code=201)


@router.patch("/{dataset_id}/labels/{label_id}")
def update_label(
    request: Request, dataset_id: str, label_id: str, body: LabelUpdateBody
):
    """Rename a label and every annotation that references it."""
    config = _finetune_config(request)

    try:
        dataset = store.rename_label(
            dataset_id, label_id, body.name, max_bytes=config.dataset_max_file_bytes
        )
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"dataset": dataset.to_dict()})


@router.delete("/{dataset_id}/labels/{label_id}")
def delete_label(
    request: Request,
    dataset_id: str,
    label_id: str,
    migrate_to: str | None = Query(default=None),
):
    """Delete a label, refusing while annotations still reference it."""
    config = _finetune_config(request)

    try:
        dataset = store.delete_label(
            dataset_id,
            label_id,
            migrate_to=migrate_to,
            max_bytes=config.dataset_max_file_bytes,
        )
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"dataset": dataset.to_dict()})


# ---- images ----------------------------------------------------------------


@router.post("/{dataset_id}/images/paused-frame")
def add_paused_frame_image(
    request: Request, dataset_id: str, body: PausedFrameImageBody
):
    """Copy the main stream frame at a review playback pause point."""
    config: FrigateConfig = request.app.frigate_config
    limits = config.detection_finetune

    if body.camera not in config.cameras:
        return JSONResponse(
            content={
                "success": False,
                "message": f"Camera '{body.camera}' is not configured.",
            },
            status_code=404,
        )

    try:
        image = sources.add_paused_frame_image(
            dataset_id,
            camera_name=body.camera,
            frame_time=body.frame_time,
            ffmpeg_config=config.ffmpeg,
            max_bytes=limits.dataset_max_file_bytes,
            quota_bytes=limits.dataset_max_bytes,
        )
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"image": _image_summary(image)}, status_code=201)


@router.post("/{dataset_id}/images/event")
def add_event_image(request: Request, dataset_id: str, body: EventImageBody):
    """Copy the stored snapshot of an event into a dataset."""
    limits = _finetune_config(request)

    try:
        event = Event.get(Event.id == body.event_id)
    except DoesNotExist:
        return JSONResponse(
            content={
                "success": False,
                "message": f"Event '{body.event_id}' was not found.",
            },
            status_code=404,
        )

    try:
        image = sources.add_event_snapshot_image(
            dataset_id,
            event=event,
            max_bytes=limits.dataset_max_file_bytes,
            quota_bytes=limits.dataset_max_bytes,
        )
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"image": _image_summary(image)}, status_code=201)


@router.post("/{dataset_id}/images/upload")
def upload_image(request: Request, dataset_id: str, file: UploadFile = File(...)):
    """Store a copy of an uploaded image in a dataset."""
    limits = _finetune_config(request)
    chunks: list[bytes] = []
    total = 0
    file.file.seek(0)

    while True:
        chunk = file.file.read(UPLOAD_CHUNK_SIZE)

        if not chunk:
            break

        total += len(chunk)

        if total > limits.dataset_max_file_bytes:
            return JSONResponse(
                content={
                    "success": False,
                    "message": (
                        f"The uploaded file exceeds the single file limit of "
                        f"{limits.dataset_max_file_bytes} bytes."
                    ),
                },
                status_code=413,
            )

        chunks.append(chunk)

    data = b"".join(chunks)

    if not data:
        return JSONResponse(
            content={
                "success": False,
                "message": "The uploaded file is empty.",
            },
            status_code=400,
        )

    try:
        image = sources.add_uploaded_image(
            dataset_id,
            filename=file.filename,
            content_type=file.content_type,
            data=data,
            max_bytes=limits.dataset_max_file_bytes,
            quota_bytes=limits.dataset_max_bytes,
        )
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"image": _image_summary(image)}, status_code=201)


@router.get("/{dataset_id}/images/{image_id}/content")
def get_image_content(dataset_id: str, image_id: str):
    """Return the stored copy of an annotation image."""
    try:
        image, data = _read_image_bytes(dataset_id, image_id)
    except DatasetStorageError as err:
        return _error_response(err)

    media_type = IMAGE_MEDIA_TYPES.get(image.extension, "application/octet-stream")

    return Response(content=data, media_type=media_type)


@router.delete("/{dataset_id}/images/{image_id}")
def delete_image(request: Request, dataset_id: str, image_id: str):
    """Remove an image entry, its annotations and its unused blob copy."""
    config = _finetune_config(request)

    try:
        dataset = store.delete_image(
            dataset_id, image_id, max_bytes=config.dataset_max_file_bytes
        )
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"dataset": dataset.to_dict()})


# ---- annotations -----------------------------------------------------------


@router.post("/{dataset_id}/images/{image_id}/annotations")
def create_annotation(
    request: Request, dataset_id: str, image_id: str, body: AnnotationCreateBody
):
    """Create a validated bounding box on an annotation image."""
    config = _finetune_config(request)
    source = body.source or METHOD_MANUAL

    if source not in (METHOD_MANUAL, METHOD_AUTO_DETECT, METHOD_SEGMENTATION):
        return JSONResponse(
            content={
                "success": False,
                "message": f"Unknown annotation source '{source}'.",
            },
            status_code=400,
        )

    try:
        annotation = store.add_annotation(
            dataset_id,
            image_id,
            label_id=body.label_id,
            box={
                "x1": body.x1,
                "y1": body.y1,
                "x2": body.x2,
                "y2": body.y2,
            },
            source=source,
            corrected=body.corrected,
            max_bytes=config.dataset_max_file_bytes,
        )
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"annotation": annotation.to_dict()}, status_code=201)


@router.patch("/{dataset_id}/images/{image_id}/annotations/{annotation_id}")
def update_annotation(
    request: Request,
    dataset_id: str,
    image_id: str,
    annotation_id: str,
    body: AnnotationUpdateBody,
):
    """Adjust one annotation without touching the others of the same image."""
    config = _finetune_config(request)
    box: dict[str, Any] | None = None

    if any(value is not None for value in (body.x1, body.y1, body.x2, body.y2)):
        if None in (body.x1, body.y1, body.x2, body.y2):
            return JSONResponse(
                content={
                    "success": False,
                    "message": (
                        "A box update needs all four coordinates: x1, y1, x2 and y2."
                    ),
                },
                status_code=400,
            )

        box = {
            "x1": body.x1,
            "y1": body.y1,
            "x2": body.x2,
            "y2": body.y2,
        }

    try:
        annotation = store.update_annotation(
            dataset_id,
            image_id,
            annotation_id,
            label_id=body.label_id,
            box=box,
            corrected=body.corrected,
            max_bytes=config.dataset_max_file_bytes,
        )
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"annotation": annotation.to_dict()})


@router.delete("/{dataset_id}/images/{image_id}/annotations/{annotation_id}")
def delete_annotation(
    request: Request, dataset_id: str, image_id: str, annotation_id: str
):
    """Delete one annotation without touching the others of the same image."""
    config = _finetune_config(request)

    try:
        dataset = store.delete_annotation(
            dataset_id, image_id, annotation_id, max_bytes=config.dataset_max_file_bytes
        )
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"dataset": dataset.to_dict()})


# ---- unconfirmed candidates ------------------------------------------------


@router.post("/{dataset_id}/images/{image_id}/candidates/detect")
def request_detection_candidates(
    request: Request,
    dataset_id: str,
    image_id: str,
    body: DetectionCandidateBody | None = None,
):
    """Return unconfirmed automatic detection candidates for an image.

    Nothing is written: a candidate only becomes an annotation when an
    administrator confirms it through the annotation endpoints.
    """
    try:
        _image, data = _read_image_bytes(dataset_id, image_id)
        decoded = candidates.decode_image(data)
    except DatasetStorageError as err:
        return _error_response(err)

    config: FrigateConfig = request.app.frigate_config
    model_config = config.model_for_camera(_image.source.camera or "")
    lifecycle = getattr(request.app, "model_lifecycle", None)
    detection_queue = None

    if lifecycle is not None:
        try:
            if lifecycle.get_state(model_config.scene) == "running":
                detection_queue = lifecycle.detection_queues.get(model_config.scene)
        except ModelLifecycleError:
            detection_queue = None

    result = candidates.generate_detection_candidates(
        decoded,
        detection_queue=detection_queue,
        model_config=model_config if detection_queue is not None else None,
        labels=body.labels if body is not None else None,
    )

    return _success(result.to_dict())


@router.post("/{dataset_id}/images/{image_id}/candidates/segment")
def request_segmentation_candidates(
    dataset_id: str, image_id: str, body: SegmentationCandidateBody
):
    """Return unconfirmed prompt assisted segmentation candidates.

    Nothing is written: a candidate only becomes an annotation when an
    administrator confirms it through the annotation endpoints.
    """
    try:
        _image, data = _read_image_bytes(dataset_id, image_id)
        decoded = candidates.decode_image(data)
    except DatasetStorageError as err:
        return _error_response(err)

    prompts = candidates.PromptSet(
        positive_points=tuple((point.x, point.y) for point in body.positive_points),
        negative_points=tuple((point.x, point.y) for point in body.negative_points),
        box=(
            (body.box.x1, body.box.y1, body.box.x2, body.box.y2)
            if body.box is not None
            else None
        ),
    )
    result = candidates.generate_segmentation_candidates(decoded, prompts)

    return _success(result.to_dict())


# ---- sequences -------------------------------------------------------------


@router.post("/{dataset_id}/sequences")
def create_sequence(request: Request, dataset_id: str, body: SequenceCreateBody):
    """Group images into an ordered sequence."""
    config = _finetune_config(request)

    try:
        sequence = store.create_sequence(
            dataset_id,
            name=body.name,
            image_ids=body.image_ids,
            camera=body.camera,
            source_event_id=body.source_event_id,
            start_time=body.start_time,
            end_time=body.end_time,
            max_bytes=config.dataset_max_file_bytes,
        )
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"sequence": sequence.to_dict()}, status_code=201)


@router.get("/{dataset_id}/sequences/{sequence_id}")
def get_sequence(dataset_id: str, sequence_id: str):
    """Return a sequence with its members in their stored order."""
    try:
        dataset = store.load_dataset(dataset_id)
        sequence = dataset.sequence_by_id(sequence_id)
    except DatasetStorageError as err:
        return _error_response(err)

    if sequence is None:
        return JSONResponse(
            content={
                "success": False,
                "message": f"Sequence '{sequence_id}' was not found.",
            },
            status_code=404,
        )

    images = []

    for image_id in sequence.image_ids:
        image = dataset.image_by_id(image_id)

        if image is None:
            continue

        images.append(
            {
                "image_id": image.image_id,
                "width": image.width,
                "height": image.height,
                "annotation_count": len(image.annotations),
                "annotation_method": image.annotation_method,
                "source": image.source.to_dict(),
            }
        )

    return _success({"sequence": sequence.to_dict(), "images": images})


@router.delete("/{dataset_id}/sequences/{sequence_id}")
def delete_sequence(request: Request, dataset_id: str, sequence_id: str):
    """Remove a sequence, its dataset image copies and their annotations."""
    config = _finetune_config(request)

    try:
        dataset = store.delete_sequence(
            dataset_id, sequence_id, max_bytes=config.dataset_max_file_bytes
        )
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"dataset": dataset.to_dict()})


# ---- versions --------------------------------------------------------------


@router.post("/{dataset_id}/versions")
def create_version(request: Request, dataset_id: str, body: VersionCreateBody):
    """Freeze the current dataset state into an immutable version."""
    config = _finetune_config(request)

    try:
        version = store.create_version(
            dataset_id, body.name, max_bytes=config.dataset_max_file_bytes
        )
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"version": _version_summary(version)}, status_code=201)


@router.get("/{dataset_id}/versions")
def list_versions(dataset_id: str):
    """List the immutable versions of a dataset."""
    try:
        versions = store.list_versions(dataset_id)
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"versions": [_version_summary(version) for version in versions]})


@router.get("/{dataset_id}/versions/{version_id}")
def get_version(dataset_id: str, version_id: str):
    """Return one version with its statistics and per image provenance."""
    try:
        version = store.load_version(dataset_id, version_id)
        stats = store.version_stats(version)
        images = store.version_image_entries(version)
    except DatasetStorageError as err:
        return _error_response(err)

    return _success(
        {
            "version": _version_summary(version),
            "stats": stats,
            "images": images,
            "labels": [label.to_dict() for label in version.dataset.labels],
            "sequences": [sequence.to_dict() for sequence in version.dataset.sequences],
        }
    )


@router.get("/{dataset_id}/versions/{version_id}/stats")
def get_version_stats(dataset_id: str, version_id: str):
    """Return the statistics of one version."""
    try:
        version = store.load_version(dataset_id, version_id)
        stats = store.version_stats(version)
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"stats": stats})


@router.get("/{dataset_id}/versions/{version_id}/split")
def get_version_split(
    dataset_id: str, version_id: str, ratio: float = Query(default=0.8)
):
    """Return the deterministic train and validation split of one version."""
    try:
        version = store.load_version(dataset_id, version_id)
        value = store.validate_split_ratio(ratio)
        assignment = store.assign_split(
            version.version_id,
            [image.image_id for image in version.dataset.images],
            value,
        )
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"split": assignment})


@router.delete("/{dataset_id}/versions/{version_id}")
def delete_version(dataset_id: str, version_id: str):
    """Delete a version manifest without touching the dataset images."""
    try:
        store.delete_version(dataset_id, version_id)
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"version_id": version_id})


@router.post("/{dataset_id}/versions/{version_id}/exports")
def create_export(
    request: Request, dataset_id: str, version_id: str, body: ExportCreateBody
):
    """Export a dataset version in COCO, YOLO or VOC format."""
    limits = _finetune_config(request)

    try:
        version = store.load_version(dataset_id, version_id)
        ratio = (
            store.validate_split_ratio(body.split_ratio)
            if body.split_ratio is not None
            else None
        )
        result = export.export_version(
            version,
            export_format=body.format.strip().lower(),
            max_bytes=limits.export_max_bytes,
            split_ratio=ratio,
        )
    except DatasetStorageError as err:
        return _error_response(err)

    return _success({"export": result.to_dict()}, status_code=201)
