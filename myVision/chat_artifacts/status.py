"""Resolve and persist chat artifact status."""

import logging
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from peewee import Field

from myVision.models import ChatArtifact, Event, Export, Recordings
from myVision.util.recording_coverage import recording_overlap

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def event_clip_available(event: Event) -> bool:
    """Return True when recordings can produce the event's clip."""
    if not event.has_clip:
        return False

    end_ts = time.time() if event.end_time is None else event.end_time
    return (
        Recordings.select()
        .where(Recordings.camera == event.camera)
        # these columns are DateTimeFields holding unix timestamps, which the
        # peewee stubs type as datetime
        .where(recording_overlap(cast(float, event.start_time), cast(float, end_ts)))
        .exists()
    )


def _event_clip_status(artifact: ChatArtifact) -> str | None:
    """Resolve an event-clip artifact, or return None for other videos."""
    preview = artifact.preview or {}
    if preview.get("source") != "event_clip":
        return None

    event_id = preview.get("event_id")
    event = Event.get_or_none(Event.id == event_id) if event_id else None
    if event is None:
        return "failed"

    return "ready" if event_clip_available(event) else "failed"


def _export_for(artifact: ChatArtifact) -> Export | None:
    preview = artifact.preview or {}
    export_id = preview.get("export_id")
    if not export_id:
        return None

    return Export.get_or_none(Export.id == export_id)


def resolve_artifact_status(
    artifact: ChatArtifact,
    config: Any,
    *,
    now: datetime | None = None,
) -> str:
    """Return the current status and lazily persist status and size changes."""
    fields: list[Field[Any]] = []

    if artifact.kind == "video":
        event_clip_status = _event_clip_status(artifact)
        if event_clip_status is not None:
            status = event_clip_status
        else:
            export = _export_for(artifact)
            if export is not None:
                if export.in_progress:
                    status = "queued"
                elif export.video_path and Path(export.video_path).is_file():
                    status = "ready"
                    # A video artifact is registered before the export exists,
                    # so its size is filled in once the file is ready. The
                    # quota sum and the preview panel both read this field.
                    try:
                        size_bytes = Path(export.video_path).stat().st_size
                    except OSError:
                        size_bytes = artifact.size_bytes
                    if size_bytes > 0 and size_bytes != artifact.size_bytes:
                        artifact.size_bytes = size_bytes
                        fields.append(ChatArtifact.size_bytes)
                else:
                    status = "failed"
            else:
                timeout_minutes = config.chat.artifacts.video_pending_timeout_minutes
                # the column value is only known to be a datetime at runtime
                created_at: Any = artifact.created_at
                if isinstance(created_at, datetime):
                    deadline = created_at + timedelta(minutes=timeout_minutes)
                    status = "failed" if (now or _now()) > deadline else "queued"
                else:
                    status = "queued"
    elif artifact.status == "ready" and artifact.storage_path:
        if not Path(artifact.storage_path).exists():
            status = "failed"
        else:
            status = artifact.status
    else:
        status = artifact.status

    if status != artifact.status:
        artifact.status = status
        fields.append(ChatArtifact.status)

    if fields:
        artifact.save(only=fields)

    return status
