"""Tracked target APIs."""

import datetime
import logging
import os
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from peewee import DoesNotExist

from myVision.api.auth import (
    allow_any_authenticated,
    get_allowed_cameras_for_filter,
    require_role,
)
from myVision.api.defs.request.tracked_target_body import (
    TrackedTargetCreateBody,
    TrackedTargetUpdateBody,
)
from myVision.api.defs.tags import Tags
from myVision.const import FACE_DIR
from myVision.models import TrackedTarget, TrackedTargetHit

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.tracked_targets])


def _now() -> datetime.datetime:
    """Return the current time in naive UTC, matching other model timestamps."""
    return datetime.datetime.now(datetime.UTC).replace(tzinfo=None)


def _timestamp(value: datetime.datetime | float) -> float:
    """Normalize a stored timestamp, which may be a datetime or epoch seconds."""
    if isinstance(value, (int, float)):
        return float(value)
    return value.timestamp()


def _serialize_target(target: TrackedTarget) -> dict:
    return {
        "id": target.id,
        "name": target.name,
        "kind": target.kind,
        "enabled": target.enabled,
        "cameras": target.cameras or [],
        "face_name": target.face_name,
        "plate_pattern": target.plate_pattern,
        "match_mode": target.match_mode,
        "match_distance": target.match_distance,
        "cooldown": target.cooldown,
        "notify": target.notify,
        "thumbnail_path": target.thumbnail_path,
        "notes": target.notes,
        "created_at": _timestamp(target.created_at),
        "updated_at": _timestamp(target.updated_at),
    }


def _serialize_hit(hit: TrackedTargetHit) -> dict:
    return {
        "id": hit.id,
        "target_id": hit.target_id,
        "camera": hit.camera,
        "event_id": hit.event_id,
        "object_id": hit.object_id,
        "kind": hit.kind,
        "value": hit.value,
        "score": hit.score,
        "snapshot_path": hit.snapshot_path,
        "timestamp": _timestamp(hit.timestamp),
    }


def _validate_cameras(request: Request, cameras: list[str]) -> None:
    configured = set(request.app.frigate_config.cameras.keys())
    unknown = sorted(set(cameras) - configured)

    if unknown:
        raise HTTPException(
            status_code=400, detail=f"Unknown cameras: {', '.join(unknown)}"
        )


def _validate_identity(
    kind: str, face_name: str | None, plate_pattern: str | None
) -> None:
    if kind == "face":
        if not face_name:
            raise HTTPException(
                status_code=400, detail="face_name is required for face targets"
            )

        if face_name.strip().lower() == "unknown":
            raise HTTPException(
                status_code=400, detail="Face name 'unknown' is reserved"
            )

        faces = set(os.listdir(FACE_DIR)) if os.path.isdir(FACE_DIR) else set()

        if face_name not in faces:
            raise HTTPException(
                status_code=400, detail=f"Face '{face_name}' does not exist"
            )

    if kind == "plate":
        if not plate_pattern or not plate_pattern.strip():
            raise HTTPException(
                status_code=400, detail="plate_pattern is required for plate targets"
            )


def _target_or_404(target_id: str) -> TrackedTarget:
    try:
        return TrackedTarget.get(TrackedTarget.id == target_id)
    except DoesNotExist:
        raise HTTPException(
            status_code=404, detail="Tracked target not found"
        ) from None


def _target_matches_scope(target: TrackedTarget, allowed_cameras: list[str]) -> bool:
    """A target with no camera list applies everywhere, otherwise scopes overlap."""
    return not target.cameras or bool(set(target.cameras) & set(allowed_cameras))


@router.get(
    "/tracked_targets",
    dependencies=[Depends(allow_any_authenticated())],
)
def get_tracked_targets(
    request: Request,
    enabled: bool | None = None,
    kind: str | None = None,
    camera: str | None = None,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
) -> JSONResponse:
    """List tracked targets, filtered to the caller's camera access."""
    query = TrackedTarget.select()

    if enabled is not None:
        query = query.where(TrackedTarget.enabled == enabled)

    if kind is not None:
        query = query.where(TrackedTarget.kind == kind)

    targets = [
        _serialize_target(target)
        for target in query.order_by(TrackedTarget.name)
        if _target_matches_scope(target, allowed_cameras)
        and (camera is None or not target.cameras or camera in target.cameras)
    ]

    return JSONResponse(content=targets)


@router.post(
    "/tracked_targets",
    dependencies=[Depends(require_role(["admin"]))],
)
def create_tracked_target(
    request: Request, body: TrackedTargetCreateBody
) -> JSONResponse:
    """Create a tracked target.

    Face targets must reference an existing face library collection. Plate
    targets carry their own pattern and are never written to camera config.
    """
    _validate_cameras(request, body.cameras)
    _validate_identity(body.kind, body.face_name, body.plate_pattern)

    now = _now()
    target = TrackedTarget.create(
        id=uuid.uuid4().hex,
        name=body.name,
        kind=body.kind,
        enabled=body.enabled,
        cameras=body.cameras,
        face_name=body.face_name if body.kind == "face" else None,
        plate_pattern=body.plate_pattern if body.kind == "plate" else None,
        match_mode=body.match_mode,
        match_distance=body.match_distance,
        cooldown=body.cooldown,
        notify=body.notify,
        notes=body.notes,
        created_at=now,
        updated_at=now,
    )

    return JSONResponse(status_code=201, content=_serialize_target(target))


@router.put(
    "/tracked_targets/{target_id}",
    dependencies=[Depends(require_role(["admin"]))],
)
def update_tracked_target(
    request: Request, target_id: str, body: TrackedTargetUpdateBody
) -> JSONResponse:
    """Update mutable fields of a tracked target."""
    target = _target_or_404(target_id)
    updates = body.model_dump(exclude_unset=True)

    if "cameras" in updates:
        _validate_cameras(request, updates["cameras"])

    if "plate_pattern" in updates and target.kind == "plate":
        if not updates["plate_pattern"] or not updates["plate_pattern"].strip():
            raise HTTPException(status_code=400, detail="plate_pattern cannot be empty")

    for field, value in updates.items():
        setattr(target, field, value)

    target.updated_at = _now()
    target.save()

    return JSONResponse(content=_serialize_target(target))


@router.delete(
    "/tracked_targets/{target_id}",
    dependencies=[Depends(require_role(["admin"]))],
)
def delete_tracked_target(target_id: str) -> JSONResponse:
    """Delete a tracked target and its hit history."""
    target = _target_or_404(target_id)

    TrackedTargetHit.delete().where(TrackedTargetHit.target_id == target.id).execute()
    target.delete_instance()

    return JSONResponse(content={"success": True, "message": "Tracked target deleted"})


@router.get(
    "/tracked_targets/hits",
    dependencies=[Depends(allow_any_authenticated())],
)
def get_tracked_target_hits(
    request: Request,
    target_id: str | None = None,
    camera: str | None = None,
    after: float | None = None,
    before: float | None = None,
    limit: int = 50,
    offset: int = 0,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
) -> JSONResponse:
    """List hits for cameras the caller may access, newest first."""
    if camera is not None and camera not in allowed_cameras:
        raise HTTPException(status_code=403, detail="Access denied to camera")

    query = TrackedTargetHit.select().where(TrackedTargetHit.camera << allowed_cameras)

    if target_id is not None:
        query = query.where(TrackedTargetHit.target_id == target_id)

    if camera is not None:
        query = query.where(TrackedTargetHit.camera == camera)

    if after is not None:
        query = query.where(
            TrackedTargetHit.timestamp
            >= datetime.datetime.fromtimestamp(after, tz=datetime.UTC).replace(
                tzinfo=None
            )
        )

    if before is not None:
        query = query.where(
            TrackedTargetHit.timestamp
            <= datetime.datetime.fromtimestamp(before, tz=datetime.UTC).replace(
                tzinfo=None
            )
        )

    total = query.count()
    hits = [
        _serialize_hit(hit)
        for hit in query.order_by(TrackedTargetHit.timestamp.desc())
        .limit(max(1, min(limit, 200)))
        .offset(max(0, offset))
    ]

    return JSONResponse(content={"hits": hits, "total": total})
