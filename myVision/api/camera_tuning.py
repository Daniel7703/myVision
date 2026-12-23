"""Apply camera tuning patches created by the chat agent."""

import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from myVision.api.auth import get_allowed_cameras_for_filter, require_role
from myVision.api.chat_artifacts import _artifact_for_access
from myVision.api.config_write import apply_config_set
from myVision.api.defs.request.app_body import AppConfigSetBody
from myVision.api.defs.tags import Tags
from myVision.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateTopic,
)
from myVision.genai.camera_tuning import (
    CameraTuningError,
    build_camera_config_data,
    read_camera_tunable_value,
    restart_fields_for_changes,
    validate_camera_changes,
)
from myVision.models import ChatArtifact

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.chat])


def _error(message: str, status_code: int, **extra: Any) -> JSONResponse:
    """Return a failed apply response."""
    return JSONResponse(
        content={"success": False, "message": message, **extra},
        status_code=status_code,
    )


def _publish_camera_sections(request: Request, camera: str, sections: set[str]) -> None:
    """Publish updated camera settings to the other processes."""
    publisher = getattr(request.app, "config_publisher", None)
    if publisher is None:
        return

    camera_config = request.app.frigate_config.cameras.get(camera)
    if camera_config is None:
        return

    for field in ("detect", "motion", "objects", "review"):
        if field not in sections:
            continue
        settings = getattr(camera_config, field, None)
        if settings is None:
            continue
        publisher.publish_update(
            CameraConfigUpdateTopic(CameraConfigUpdateEnum[field], camera),
            settings,
        )

    if "detect" in sections:
        if camera_config.motion is not None:
            publisher.publish_update(
                CameraConfigUpdateTopic(CameraConfigUpdateEnum.motion, camera),
                camera_config.motion,
            )
        publisher.publish_update(
            CameraConfigUpdateTopic(CameraConfigUpdateEnum.objects, camera),
            camera_config.objects,
        )
        if camera_config.zones:
            publisher.publish_update(
                CameraConfigUpdateTopic(CameraConfigUpdateEnum.zones, camera),
                camera_config.zones,
            )
        publisher.publish_update(
            CameraConfigUpdateTopic(CameraConfigUpdateEnum.refresh, camera),
            camera_config,
        )


def _patch_changes(
    preview: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    """Return the requested changes and their preview rows, when valid."""
    rows = preview.get("changes")
    if not isinstance(rows, list) or not rows:
        return None

    changes: dict[str, Any] = {}
    valid_rows: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            return None

        path = row.get("path")
        if not isinstance(path, str) or not path or path in changes:
            return None

        changes[path] = row.get("after")
        valid_rows.append(row)

    return changes, valid_rows


@router.post(
    "/camera_tuning/patches/{artifact_id}/apply",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Apply a camera tuning patch",
    description=(
        "Validate a camera tuning patch against the current configuration, back "
        "up config.yml, write the change, and mark the patch as applied."
    ),
)
def apply_camera_tuning_patch(
    request: Request,
    artifact_id: str,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
) -> JSONResponse:
    """Apply one pending camera tuning patch to the configuration."""
    artifact = _artifact_for_access(request, artifact_id, allowed_cameras)
    preview = artifact.preview or {}

    if artifact.kind != "yaml" or preview.get("category") != "config_patch":
        raise HTTPException(status_code=404, detail="Artifact not found")

    if preview.get("status") == "applied":
        return _error("This patch has already been applied.", 409)

    camera = preview.get("camera")
    if not isinstance(camera, str) or not camera:
        raise HTTPException(status_code=404, detail="Artifact not found")

    if camera not in allowed_cameras:
        raise HTTPException(status_code=404, detail="Artifact not found")

    if artifact.cameras and camera not in artifact.cameras:
        raise HTTPException(status_code=404, detail="Artifact not found")

    camera_config = request.app.frigate_config.cameras.get(camera)
    if camera_config is None:
        raise HTTPException(status_code=404, detail="Artifact not found")

    parsed = _patch_changes(preview)
    if parsed is None:
        return _error("This patch does not contain valid changes.", 400)

    changes, rows = parsed

    try:
        validated = validate_camera_changes(camera_config, changes)
    except CameraTuningError as err:
        return _error(str(err), 400)

    drift = []
    for row in rows:
        path = row["path"]
        current = read_camera_tunable_value(camera_config, path)
        if current != row.get("before"):
            drift.append(
                {
                    "path": path,
                    "expected": row.get("before"),
                    "current": current,
                }
            )

    if drift:
        return _error(
            "The camera configuration changed since this patch was created.",
            409,
            drift=drift,
        )

    restart_fields = restart_fields_for_changes(validated)
    body = AppConfigSetBody(
        config_data=build_camera_config_data(camera, validated),
        requires_restart=1 if restart_fields else 0,
    )
    backup_paths: list[str] = []
    response = apply_config_set(request, body, backup=True, backup_out=backup_paths)

    if response.status_code != 200:
        return response

    if not restart_fields:
        sections = {path.split(".", 1)[0] for path in validated}
        _publish_camera_sections(request, camera, sections)

    applied_at = datetime.now(UTC).isoformat()
    backup_path = backup_paths[0] if backup_paths else None
    artifact.preview = {
        **preview,
        "status": "applied",
        "applied_at": applied_at,
        "backup_path": backup_path,
        "requires_restart": bool(restart_fields),
        "restart_fields": restart_fields,
    }
    artifact.save(only=[ChatArtifact.preview])

    return JSONResponse(
        content={
            "success": True,
            "artifact_id": artifact.id,
            "status": "applied",
            "applied_at": applied_at,
            "backup_path": backup_path,
            "requires_restart": bool(restart_fields),
            "restart_fields": restart_fields,
        }
    )
