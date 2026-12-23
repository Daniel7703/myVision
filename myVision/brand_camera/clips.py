"""On-demand event clip pull for brand cameras.

A clip a provider hands over is stored exactly like a recording export: the
video goes to the export directory under the path the export helpers build, a
thumbnail goes beside the other export thumbnails, and an ``Export`` record
ties both to the camera. Media sync, media reset and the per-camera media
authorization therefore treat a brand clip like any other export, and no new
media directory or download bypass exists.

A download that fails or is interrupted leaves nothing behind: the partial file
is removed and no record is written.
"""

from __future__ import annotations

import logging
import os
import random
import string
import subprocess
import time
from typing import Any

from fastapi import Request

from myVision.brand_camera.config import (
    account_credentials,
    ensure_capability,
    record_failure,
)
from myVision.brand_camera.errors import BrandCameraError, BrandCameraFailure
from myVision.brand_camera.providers import get_adapter
from myVision.brand_camera.registry import BrandCapability
from myVision.brand_camera.state import BrandCameraStateStore
from myVision.const import CLIPS_DIR, EXPORT_DIR
from myVision.models import Export

logger = logging.getLogger(__name__)

EXPORT_ID_TOKEN_LENGTH = 8
THUMBNAIL_TIMEOUT_SECONDS = 15
THUMBNAIL_WIDTH = 320
DEFAULT_FFMPEG_PATH = "ffmpeg"


def _export_id(camera: str) -> str:
    """Return an export identifier that fits the export record column."""
    token = "".join(
        random.choices(string.ascii_lowercase + string.digits, k=EXPORT_ID_TOKEN_LENGTH)
    )

    return f"{camera[:20]}_{token}"


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _save_thumbnail(export_id: str, video_path: str, ffmpeg_path: str) -> str:
    """Return the thumbnail path of a downloaded clip, or an empty string.

    A thumbnail is a convenience: a clip that cannot be thumbnailed is still a
    complete export, so a failure here never fails the pull.
    """
    thumb_path = os.path.join(CLIPS_DIR, "export", f"{export_id}.webp")

    try:
        os.makedirs(os.path.dirname(thumb_path), exist_ok=True)
        subprocess.run(
            [
                ffmpeg_path or DEFAULT_FFMPEG_PATH,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                video_path,
                "-frames:v",
                "1",
                "-vf",
                f"scale={THUMBNAIL_WIDTH}:-2",
                thumb_path,
            ],
            check=True,
            timeout=THUMBNAIL_TIMEOUT_SECONDS,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.SubprocessError):
        logger.debug("Could not build a thumbnail for brand clip %s", export_id)
        return ""

    return thumb_path if os.path.isfile(thumb_path) else ""


def fetch_event_clip(
    request: Request,
    store: BrandCameraStateStore,
    camera: str,
    clip_id: str,
    name: str | None = None,
) -> dict[str, Any]:
    """Download one event clip of a brand camera and register it as an export.

    Args:
        request: The request the pull belongs to.
        store: The binding store.
        camera: Name of the brand camera.
        clip_id: Identifier of the clip inside the account.
        name: Display name for the export. The provider name is used when it
            is not given.

    Returns:
        The registered export as a response payload.

    Raises:
        BrandCameraError: The camera is not a brand camera, the provider does
            not declare event clips, the interface is unavailable, or the
            download failed. No media file and no record stay behind then.
    """
    from myVision.record.export import export_video_path

    binding = store.get(camera)

    if binding is None:
        raise BrandCameraError(
            BrandCameraFailure.unknown_camera,
            f"Camera '{camera}' is not a brand camera",
        )

    config = request.app.frigate_config
    credentials = account_credentials(config, binding.account)
    ensure_capability(credentials.provider, BrandCapability.event_clips)
    adapter = get_adapter(credentials.provider)

    try:
        clip = adapter.event_clip(credentials, binding.device_id, clip_id)
    except BrandCameraError as error:
        record_failure(store, binding, error)
        raise

    export_id = _export_id(camera)
    export_name = (name or clip.name or f"{camera} {clip_id}").strip()
    video_path = export_video_path(export_name, export_id)
    partial_path = f"{video_path}.part"

    try:
        os.makedirs(os.path.dirname(video_path), exist_ok=True)
        adapter.download_event_clip(
            credentials, binding.device_id, clip_id, partial_path
        )
        os.replace(partial_path, video_path)
    except BrandCameraError as error:
        _remove(partial_path)
        _remove(video_path)
        record_failure(store, binding, error)
        raise
    except Exception as error:
        _remove(partial_path)
        _remove(video_path)
        logger.exception("Brand clip download failed for camera %s", camera)
        raise BrandCameraError(
            BrandCameraFailure.internal,
            "The clip download failed and nothing was stored",
        ) from error

    ffmpeg_path = getattr(
        getattr(config, "ffmpeg", None), "ffmpeg_path", DEFAULT_FFMPEG_PATH
    )
    thumb_path = _save_thumbnail(export_id, video_path, ffmpeg_path)
    started_at = clip.started_at or time.time()

    try:
        Export.insert(
            {
                Export.id: export_id,
                Export.camera: camera,
                Export.name: export_name,
                Export.date: started_at,
                Export.video_path: video_path,
                Export.thumb_path: thumb_path,
                Export.in_progress: False,
            }
        ).execute()
    except Exception as error:
        _remove(video_path)

        if thumb_path:
            _remove(thumb_path)

        logger.exception("Could not register the brand clip of camera %s", camera)
        raise BrandCameraError(
            BrandCameraFailure.internal,
            "The clip could not be registered and nothing was stored",
        ) from error

    return {
        "id": export_id,
        "camera": camera,
        "name": export_name,
        "video_path": video_path,
        "thumb_path": thumb_path,
        "date": started_at,
    }


__all__ = [
    "DEFAULT_FFMPEG_PATH",
    "EXPORT_DIR",
    "EXPORT_ID_TOKEN_LENGTH",
    "fetch_event_clip",
]
