"""Create chat artifact records and their files."""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from myVision.chat_artifacts.quota import (
    ArtifactQuotaError,
    check_count_quota,
    check_quota,
    conversation_lock,
)
from myVision.chat_artifacts.store import (
    delete_artifact_file,
    write_artifact,
)
from myVision.models import ChatArtifact

logger = logging.getLogger(__name__)

MAX_ARTIFACT_BYTES = 20 * 1024 * 1024

ARTIFACT_KINDS = {
    "video",
    "image",
    "docx",
    "xlsx",
    "pdf",
    "markdown",
    "yaml",
    "json",
}


class ArtifactCreationError(Exception):
    """An artifact cannot be created."""


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _expires_at(ttl_days: int) -> datetime | None:
    if ttl_days <= 0:
        return None
    return _now() + timedelta(days=ttl_days)


def _validate_name(name: str) -> None:
    if not name or len(name) > 200:
        raise ArtifactCreationError("Invalid artifact name")


def register_video_artifact(
    conversation_id: str,
    name: str,
    export_id: str,
    *,
    config: Any,
    message_id: str | None = None,
    cameras: list[str] | None = None,
) -> ChatArtifact:
    """Register a queued video artifact without copying the export file."""
    if not getattr(config.chat.artifacts, "enabled", True):
        raise ArtifactCreationError("Chat artifacts are disabled")

    _validate_name(name)

    artifact_id = uuid.uuid4().hex
    created_at = _now()

    with conversation_lock(conversation_id):
        check_quota(
            conversation_id,
            0,
            config.chat.artifacts.max_per_conversation,
            config.chat.artifacts.max_total_mb,
        )
        return ChatArtifact.create(
            id=artifact_id,
            conversation_id=conversation_id,
            message_id=message_id,
            kind="video",
            name=name,
            media_type="video/mp4",
            storage_path="",
            size_bytes=0,
            status="queued",
            cameras=cameras or [],
            preview={"export_id": export_id},
            created_at=created_at,
            expires_at=_expires_at(config.chat.artifacts.ttl_days),
        )


def register_event_video_artifact(
    conversation_id: str,
    name: str,
    event_id: str,
    camera: str,
    *,
    config: Any,
    message_id: str | None = None,
) -> ChatArtifact:
    """Register a ready video artifact that references an event clip."""
    if not getattr(config.chat.artifacts, "enabled", True):
        raise ArtifactCreationError("Chat artifacts are disabled")

    _validate_name(name)

    artifact_id = uuid.uuid4().hex
    created_at = _now()

    with conversation_lock(conversation_id):
        check_count_quota(
            conversation_id,
            config.chat.artifacts.max_per_conversation,
        )
        return ChatArtifact.create(
            id=artifact_id,
            conversation_id=conversation_id,
            message_id=message_id,
            kind="video",
            name=name,
            media_type="video/mp4",
            storage_path="",
            size_bytes=0,
            status="ready",
            cameras=[camera],
            preview={
                "source": "event_clip",
                "event_id": event_id,
                "camera": camera,
            },
            created_at=created_at,
            expires_at=_expires_at(config.chat.artifacts.ttl_days),
        )


def store_artifact(
    conversation_id: str,
    kind: str,
    name: str,
    media_type: str,
    extension: str,
    data: bytes,
    *,
    config: Any,
    message_id: str | None = None,
    cameras: list[str] | None = None,
    preview: dict[str, Any] | None = None,
    status: str = "ready",
    root: str | None = None,
) -> ChatArtifact:
    """Write one artifact file and insert its registry row.

    The conversation lock serializes the quota check and the insert so
    concurrent creates cannot overshoot the quota. A failed insert removes the
    file so no untracked artifact is left behind.
    """
    if not getattr(config.chat.artifacts, "enabled", True):
        raise ArtifactCreationError("Chat artifacts are disabled")

    if kind not in ARTIFACT_KINDS:
        raise ArtifactCreationError("Unsupported artifact kind")

    _validate_name(name)

    if len(data) > MAX_ARTIFACT_BYTES:
        raise ArtifactCreationError("Artifact exceeds the single file size limit")

    artifact_id = uuid.uuid4().hex
    created_at = _now()
    expires_at = _expires_at(config.chat.artifacts.ttl_days)

    with conversation_lock(conversation_id):
        try:
            check_quota(
                conversation_id,
                len(data),
                config.chat.artifacts.max_per_conversation,
                config.chat.artifacts.max_total_mb,
            )
        except ArtifactQuotaError:
            raise

        storage_path, size_bytes = write_artifact(
            conversation_id, artifact_id, extension, data, root
        )

        try:
            return ChatArtifact.create(
                id=artifact_id,
                conversation_id=conversation_id,
                message_id=message_id,
                kind=kind,
                name=name,
                media_type=media_type,
                storage_path=storage_path,
                size_bytes=size_bytes,
                status=status,
                cameras=cameras or [],
                preview=preview,
                created_at=created_at,
                expires_at=expires_at,
            )
        except Exception:
            delete_artifact_file(storage_path, root)
            raise
