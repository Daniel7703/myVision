"""Read, download and delete chat artifacts."""

import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from peewee import DoesNotExist
from starlette.concurrency import run_in_threadpool

from myVision.api.auth import allow_any_authenticated, get_allowed_cameras_for_filter
from myVision.api.defs.tags import Tags
from myVision.api.media import stream_event_clip
from myVision.chat_artifacts.lifecycle import (
    delete_artifact_record,
    purge_expired_for_conversation,
)
from myVision.chat_artifacts.status import resolve_artifact_status
from myVision.chat_artifacts.store import (
    ArtifactStorageError,
    resolve_stored_path,
)
from myVision.const import EXPORT_DIR
from myVision.models import ChatArtifact, ChatConversation, Event, Export

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.chat])


def _iso(value: datetime | None) -> str | None:
    """Return a stored timestamp as an ISO 8601 string."""
    return value.isoformat() if value is not None else None


def _roles(request: Request) -> list[str]:
    """Return the roles from the auth proxy header."""
    separator = request.app.frigate_config.proxy.separator
    header = request.headers.get("remote-role", "")
    return [role.strip() for role in header.split(separator) if role.strip()]


def _is_admin(request: Request) -> bool:
    return "admin" in _roles(request)


def _request_username(request: Request) -> str:
    username = request.headers.get("remote-user", "")
    if not username:
        raise HTTPException(status_code=401, detail="No authorization headers.")
    return username


def _conversation_for_access(
    request: Request, conversation_id: str
) -> ChatConversation:
    """Return a conversation the caller may access, otherwise raise 404."""
    is_admin = _is_admin(request)
    username = request.headers.get("remote-user", "")

    if not is_admin and not username:
        raise HTTPException(status_code=401, detail="No authorization headers.")

    query = ChatConversation.id == conversation_id
    if not is_admin:
        query = query & (ChatConversation.user == username)

    try:
        return ChatConversation.get(query)
    except DoesNotExist:
        raise HTTPException(status_code=404, detail="Conversation not found") from None


def _camera_access(artifact: ChatArtifact, allowed_cameras: list[str]) -> bool:
    """Return True when every camera on the artifact is allowed."""
    cameras = artifact.cameras or []
    if not cameras:
        return True
    return set(cameras).issubset(set(allowed_cameras))


def _artifact_for_access(
    request: Request,
    artifact_id: str,
    allowed_cameras: list[str],
) -> ChatArtifact:
    """Return an artifact the caller may access, otherwise raise 404."""
    artifact = ChatArtifact.get_or_none(ChatArtifact.id == artifact_id)
    if artifact is None:
        raise HTTPException(status_code=404, detail="Artifact not found")

    try:
        _conversation_for_access(request, artifact.conversation_id)
    except HTTPException:
        raise HTTPException(status_code=404, detail="Artifact not found") from None

    if not _camera_access(artifact, allowed_cameras):
        raise HTTPException(status_code=404, detail="Artifact not found")

    return artifact


def _is_expired(artifact: ChatArtifact) -> bool:
    if artifact.expires_at is None:
        return False
    return artifact.expires_at < datetime.utcnow()


def _serialize_artifact(artifact: ChatArtifact, status: str) -> dict[str, Any]:
    """Return an artifact summary without its storage path."""
    return {
        "id": artifact.id,
        "conversation_id": artifact.conversation_id,
        "message_id": artifact.message_id,
        "kind": artifact.kind,
        "name": artifact.name,
        "media_type": artifact.media_type,
        "size_bytes": artifact.size_bytes,
        "status": status,
        "created_at": _iso(artifact.created_at),
        "expires_at": _iso(artifact.expires_at),
        "preview": artifact.preview,
    }


def _video_path(artifact: ChatArtifact) -> Path | None:
    """Resolve the exported video path for a video artifact."""
    preview = artifact.preview or {}
    export_id = preview.get("export_id")
    if not export_id:
        return None

    export = Export.get_or_none(Export.id == export_id)
    if export is None or not export.video_path:
        return None

    try:
        path = Path(export.video_path).resolve()
        path.relative_to(Path(EXPORT_DIR).resolve())
    except (OSError, ValueError):
        return None

    return path if path.is_file() else None


@router.get(
    "/chat/artifacts",
    dependencies=[Depends(allow_any_authenticated())],
    summary="List chat artifacts",
    description="Returns the artifacts created in a conversation, oldest first.",
)
def list_artifacts(
    request: Request,
    conversation_id: str = Query(..., description="Conversation to list"),
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
) -> JSONResponse:
    """Return artifact summaries for one conversation."""
    _conversation_for_access(request, conversation_id)
    purge_expired_for_conversation(conversation_id)

    artifacts = (
        ChatArtifact.select()
        .where(ChatArtifact.conversation_id == conversation_id)
        .order_by(ChatArtifact.created_at)
    )

    return JSONResponse(
        content={
            "artifacts": [
                _serialize_artifact(
                    artifact,
                    resolve_artifact_status(artifact, request.app.frigate_config),
                )
                for artifact in artifacts
                if _camera_access(artifact, allowed_cameras)
            ]
        }
    )


def _resolve_artifact_content(
    request: Request,
    artifact_id: str,
    allowed_cameras: list[str],
    config: Any,
) -> tuple[ChatArtifact, str, Event | None, Path | None]:
    """Load artifact metadata and resolve blocking content checks."""
    artifact = _artifact_for_access(request, artifact_id, allowed_cameras)

    if _is_expired(artifact):
        purge_expired_for_conversation(artifact.conversation_id)
        raise HTTPException(status_code=404, detail="Artifact not found")

    status = resolve_artifact_status(artifact, config)

    if artifact.kind == "video":
        if status != "ready":
            return artifact, status, None, None

        preview = artifact.preview or {}
        if preview.get("source") == "event_clip":
            event_id = preview.get("event_id")
            event = Event.get_or_none(Event.id == event_id) if event_id else None
            if event is None or event.camera not in allowed_cameras:
                raise HTTPException(status_code=404, detail="Artifact not found")
            return artifact, status, event, None

        path = _video_path(artifact)
        if path is None:
            raise HTTPException(status_code=404, detail="Artifact not found")
        return artifact, status, None, path

    if status == "failed" or not artifact.storage_path:
        raise HTTPException(status_code=404, detail="Artifact not found")

    try:
        path = resolve_stored_path(artifact.storage_path)
    except ArtifactStorageError:
        raise HTTPException(status_code=404, detail="Artifact not found") from None

    if not path.is_file():
        raise HTTPException(status_code=404, detail="Artifact not found")

    return artifact, status, None, path


@router.get(
    "/chat/artifacts/{artifact_id}/content",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Read chat artifact content",
    description="Returns an artifact inline, or as an attachment with download=1.",
)
async def get_artifact_content(
    request: Request,
    artifact_id: str,
    download: bool = Query(False, description="Return the artifact as an attachment"),
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
) -> Any:
    """Return one artifact file with its registered media type."""
    artifact, status, event, path = await run_in_threadpool(
        _resolve_artifact_content,
        request,
        artifact_id,
        allowed_cameras,
        request.app.frigate_config,
    )
    disposition = "attachment" if download else "inline"
    headers = {"X-Content-Type-Options": "nosniff"}

    if artifact.kind == "video":
        if status != "ready":
            return JSONResponse(
                content={
                    "success": False,
                    "artifact_id": artifact.id,
                    "status": status,
                    "message": f"Artifact is {status}",
                },
                status_code=409,
                headers=headers,
            )

        if event is not None:
            response = await stream_event_clip(request, event)
            if not isinstance(response, StreamingResponse):
                raise HTTPException(status_code=404, detail="Artifact not found")

            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Content-Disposition"] = (
                f'{disposition}; filename="{artifact.name}"'
            )
            return response

        if path is None:
            raise HTTPException(status_code=404, detail="Artifact not found")

        return FileResponse(
            path,
            media_type=artifact.media_type or "video/mp4",
            filename=artifact.name,
            content_disposition_type=disposition,
            headers=headers,
        )

    if path is None:
        raise HTTPException(status_code=404, detail="Artifact not found")

    return FileResponse(
        path,
        media_type=artifact.media_type,
        filename=artifact.name,
        content_disposition_type=disposition,
        headers=headers,
    )


@router.delete(
    "/chat/artifacts/{artifact_id}",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Delete a chat artifact",
    description="Deletes an artifact and its file. Deleting a missing artifact succeeds.",
)
def delete_artifact(
    request: Request,
    artifact_id: str,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
) -> JSONResponse:
    """Delete one artifact, treating an already deleted artifact as success."""
    artifact = ChatArtifact.get_or_none(ChatArtifact.id == artifact_id)
    if artifact is None:
        return JSONResponse(content={"success": True})

    # An existing artifact that the caller may not access is not deleted. The
    # response is 404 rather than 403 so it does not reveal that it exists.
    _artifact_for_access(request, artifact_id, allowed_cameras)

    if not delete_artifact_record(artifact_id):
        # Another request removed it between the lookup and the delete.
        logger.debug("Chat artifact %s was already removed", artifact_id)

    return JSONResponse(content={"success": True})
