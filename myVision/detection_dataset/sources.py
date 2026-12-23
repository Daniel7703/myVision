"""The three annotation image sources.

Every source only reads its origin and writes a copy into the controlled
dataset storage. Source recordings, event snapshots and uploaded files are
never modified, moved or deleted.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from typing import Any

import cv2
import numpy as np

from myVision.const import STREAM_TYPE_MAIN
from myVision.detection_dataset import store
from myVision.detection_dataset.models import (
    SOURCE_EVENT_SNAPSHOT,
    SOURCE_PAUSED_FRAME,
    SOURCE_UPLOAD,
    ImageSource,
)
from myVision.detection_dataset.storage import DatasetStorageError

logger = logging.getLogger(__name__)

MAX_IMAGE_PIXELS = 200_000_000


def read_image_size(data: bytes) -> tuple[int, int]:
    """Return the pixel size of encoded image bytes.

    Args:
        data: Encoded image bytes

    Returns:
        The width and height in pixels.

    Raises:
        DatasetStorageError: If the bytes are not a decodable image.
    """
    if not data:
        raise DatasetStorageError("The image source returned no data.")

    image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)

    if image is None:
        raise DatasetStorageError("The image source could not be decoded.")

    height, width = image.shape[:2]

    if width <= 0 or height <= 0:
        raise DatasetStorageError("The image dimensions could not be determined.")

    if width * height > MAX_IMAGE_PIXELS:
        raise DatasetStorageError("The image is too large to annotate.")

    return int(width), int(height)


def _extension_for_content_type(content_type: str | None, filename: str | None) -> str:
    if content_type:
        normalized = content_type.split(";", 1)[0].strip().lower()
        mapped = _CONTENT_TYPE_EXTENSIONS.get(normalized)

        if mapped is not None:
            return mapped

    if filename:
        extension = os.path.splitext(filename)[1].lower()

        if extension in {".jpg", ".jpeg"}:
            return ".jpg"

        if extension:
            return extension

    raise DatasetStorageError(
        "Unsupported image type. Upload a JPEG, PNG, WebP or BMP image."
    )


_CONTENT_TYPE_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
    "image/x-ms-bmp": ".bmp",
}


def add_paused_frame_image(
    dataset_id: str,
    *,
    camera_name: str,
    frame_time: float,
    ffmpeg_config: Any = None,
    frame_loader: Callable[[str, float], Any] | None = None,
    max_bytes: int,
    quota_bytes: int,
) -> Any:
    """Copy the main stream frame at a pause point into a dataset.

    Args:
        dataset_id: Dataset the image belongs to
        camera_name: Camera the review playback was paused on
        frame_time: Timestamp of the paused frame
        ffmpeg_config: FFmpeg settings used to extract the frame
        frame_loader: Optional loader override, used by tests
        max_bytes: Single file size limit
        quota_bytes: Total dataset storage quota

    Returns:
        The stored dataset image entry.

    Raises:
        DatasetStorageError: If the frame cannot be read or is not a main
            stream frame at its original resolution.
    """
    if frame_loader is None:
        if ffmpeg_config is None:
            raise DatasetStorageError(
                "The detection configuration is unavailable, so the paused frame "
                "cannot be read."
            )

        frame_loader = _recording_frame_loader(ffmpeg_config)

    try:
        frame = frame_loader(camera_name, frame_time)
    except DatasetStorageError:
        raise
    except Exception as err:
        raise DatasetStorageError(
            f"The paused frame at {frame_time} could not be read: {err}"
        ) from err

    if frame is None:
        raise DatasetStorageError(
            f"No recording frame is available for camera '{camera_name}' at "
            f"{frame_time}."
        )

    if getattr(frame, "stream_type", None) != STREAM_TYPE_MAIN:
        raise DatasetStorageError(
            f"The pause point at {frame_time} has no main stream frame, so no "
            "original resolution frame can be annotated."
        )

    data = getattr(frame, "data", b"")

    if not data:
        raise DatasetStorageError(
            f"The paused frame at {frame_time} could not be read."
        )

    extension = ".png" if data.startswith(b"\x89PNG") else ".jpg"
    width, height = read_image_size(data)

    return store.add_image(
        dataset_id,
        data=data,
        extension=extension,
        width=width,
        height=height,
        source=ImageSource(
            type=SOURCE_PAUSED_FRAME,
            camera=camera_name,
            timestamp=float(frame_time),
        ),
        max_bytes=max_bytes,
        quota_bytes=quota_bytes,
    )


def _recording_frame_loader(ffmpeg_config: Any) -> Callable[[str, float], Any]:
    """Build a loader that extracts a recording frame through the media API."""
    from myVision.api.media import get_recording_frame

    def load(camera_name: str, frame_time: float) -> Any:
        return get_recording_frame(ffmpeg_config, camera_name, frame_time, "png", None)

    return load


def add_event_snapshot_image(
    dataset_id: str,
    *,
    event: Any,
    max_bytes: int,
    quota_bytes: int,
) -> Any:
    """Copy the stored snapshot of an event into a dataset.

    Args:
        dataset_id: Dataset the image belongs to
        event: Event row whose snapshot is copied
        max_bytes: Single file size limit
        quota_bytes: Total dataset storage quota

    Returns:
        The stored dataset image entry.

    Raises:
        DatasetStorageError: If the event has no readable snapshot.
    """
    from myVision.util.file import get_event_snapshot_path

    path, _is_clean = get_event_snapshot_path(event)

    if path is None:
        raise DatasetStorageError(
            f"Event '{getattr(event, 'id', '')}' has no snapshot."
        )

    try:
        with open(path, "rb") as snapshot_file:
            data = snapshot_file.read()
    except OSError as err:
        raise DatasetStorageError(
            f"The snapshot of event '{getattr(event, 'id', '')}' could not be read."
        ) from err

    if not data:
        raise DatasetStorageError(
            f"The snapshot of event '{getattr(event, 'id', '')}' is empty."
        )

    extension = os.path.splitext(path)[1].lower()

    if extension == ".jpeg":
        extension = ".jpg"

    if extension not in {".jpg", ".png", ".webp", ".bmp"}:
        raise DatasetStorageError(
            f"The snapshot of event '{getattr(event, 'id', '')}' has an "
            "unsupported image type."
        )

    width, height = read_image_size(data)
    start_time = getattr(event, "start_time", None)

    return store.add_image(
        dataset_id,
        data=data,
        extension=extension,
        width=width,
        height=height,
        source=ImageSource(
            type=SOURCE_EVENT_SNAPSHOT,
            camera=getattr(event, "camera", None),
            event_id=getattr(event, "id", None),
            timestamp=float(start_time)
            if isinstance(start_time, (int, float))
            else None,
        ),
        max_bytes=max_bytes,
        quota_bytes=quota_bytes,
    )


def add_uploaded_image(
    dataset_id: str,
    *,
    filename: str | None,
    content_type: str | None,
    data: bytes,
    max_bytes: int,
    quota_bytes: int,
) -> Any:
    """Validate an uploaded image and store a copy in a dataset.

    Args:
        dataset_id: Dataset the image belongs to
        filename: Client supplied file name
        content_type: Client supplied content type
        data: Raw uploaded bytes
        max_bytes: Single file size limit
        quota_bytes: Total dataset storage quota

    Returns:
        The stored dataset image entry.

    Raises:
        DatasetStorageError: If the type is unsupported or the image cannot be
            decoded. Nothing is written when the request is refused.
    """
    extension = _extension_for_content_type(content_type, filename)

    if extension not in {".jpg", ".png", ".webp", ".bmp"}:
        raise DatasetStorageError(
            f"Unsupported image type '{extension}'. Upload a JPEG, PNG, WebP or "
            "BMP image."
        )

    width, height = read_image_size(data)

    return store.add_image(
        dataset_id,
        data=data,
        extension=extension,
        width=width,
        height=height,
        source=ImageSource(type=SOURCE_UPLOAD, upload_name=filename or None),
        max_bytes=max_bytes,
        quota_bytes=quota_bytes,
    )
