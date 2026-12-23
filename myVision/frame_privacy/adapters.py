"""Thin adapters the output surfaces call.

Each output surface hands a frame to one of these helpers before it encodes,
overlays, crops or scales it, and takes the frame that comes back. A surface
that is not selected never reaches the transform stage, so it stays exactly
as it is today.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import cv2
import numpy as np

from myVision.config.frame_privacy import VISION_MODEL_SURFACE, RegionModeEnum
from myVision.frame_privacy.regions import region_boxes
from myVision.frame_privacy.stage import (
    FramePrivacyStage,
    StageRegistry,
    SurfaceState,
    TransformResult,
)
from myVision.frame_privacy.status import (
    raise_degraded_notice,
    raise_untransformable_notice,
    report_status,
    resolve_degraded_notice,
)

if TYPE_CHECKING:
    from myVision.config import CameraConfig

logger = logging.getLogger(__name__)

__all__ = [
    "SurfaceRequest",
    "apply_transform",
    "mark_untransformable",
    "report_static",
    "report_whole_frame_product",
    "stage_for",
    "transform_bgr",
    "transform_encoded_for_model",
    "transform_frame_for_model",
    "transform_yuv",
]

_registry = StageRegistry()


@dataclass(frozen=True)
class SurfaceRequest:
    """Which component of which output surface a frame is produced for.

    Attributes:
        surface: Output surface, or an extension path
        component: The component of the surface
        on_demand: Whether this is a single frame that was asked for, which
            is always transformed regardless of the frame rate cap
    """

    surface: str
    component: str
    on_demand: bool = False


def stage_for(
    camera_config: CameraConfig,
    request: SurfaceRequest,
) -> FramePrivacyStage:
    """Return the stage of one component of one camera.

    Args:
        camera_config: The camera the frame belongs to
        request: The surface and component the frame is produced for

    Returns:
        The stage of this component
    """
    settings = camera_config.get_frame_privacy()

    return _registry.get(
        camera_config.name or "",
        request.surface,
        request.component,
        settings,
        on_demand=request.on_demand,
    )


def _regions_for(
    camera_config: CameraConfig,
    frame: np.ndarray,
    tracked_objects: Sequence[Mapping[str, Any]] | None,
    frame_time: float | None,
) -> list[Any] | None:
    """Return the regions of this frame, or None when none can be read."""
    settings = camera_config.get_frame_privacy()

    if settings.region_mode != RegionModeEnum.detections:
        return None

    if tracked_objects is None or frame_time is None:
        return None

    return region_boxes(
        tracked_objects,
        frame_time,
        settings.region_categories,
        settings.region_padding,
        (frame.shape[0], frame.shape[1]),
    )


def apply_transform(
    camera_config: CameraConfig,
    request: SurfaceRequest,
    frame: np.ndarray,
    tracked_objects: Sequence[Mapping[str, Any]] | None = None,
    frame_time: float | None = None,
) -> TransformResult | None:
    """Return what the stage did to a BGR frame.

    Args:
        camera_config: The camera the frame belongs to
        request: The surface and component the frame is produced for
        frame: The frame, before any overlay, crop or scale
        tracked_objects: Detections of this frame, when the path has them
        frame_time: Frame time of this frame

    Returns:
        The result of the stage, or None when this surface is not selected
    """
    if not camera_config.get_frame_privacy().applies_to(request.surface):
        return None

    stage = stage_for(camera_config, request)
    regions = _regions_for(camera_config, frame, tracked_objects, frame_time)

    return stage.apply(frame, regions)


def transform_bgr(
    camera_config: CameraConfig,
    request: SurfaceRequest,
    frame: np.ndarray,
    tracked_objects: Sequence[Mapping[str, Any]] | None = None,
    frame_time: float | None = None,
) -> np.ndarray:
    """Return the BGR frame this component has to output.

    Args:
        camera_config: The camera the frame belongs to
        request: The surface and component the frame is produced for
        frame: The frame, before any overlay, crop or scale
        tracked_objects: Detections of this frame, when the path has them
        frame_time: Frame time of this frame

    Returns:
        The transformed frame, or the input frame when the surface is not
        selected or the transform could not be applied
    """
    result = apply_transform(camera_config, request, frame, tracked_objects, frame_time)

    if result is None:
        return frame

    return result.frame


def transform_yuv(
    camera_config: CameraConfig,
    request: SurfaceRequest,
    frame: np.ndarray,
    tracked_objects: Sequence[Mapping[str, Any]] | None = None,
    frame_time: float | None = None,
) -> np.ndarray:
    """Return the I420 YUV frame this component has to output.

    Args:
        camera_config: The camera the frame belongs to
        request: The surface and component the frame is produced for
        frame: The I420 YUV frame, before any overlay, crop or scale
        tracked_objects: Detections of this frame, when the path has them
        frame_time: Frame time of this frame

    Returns:
        The transformed YUV frame, or the input frame when the surface is
        not selected or the transform could not be applied
    """
    if not camera_config.get_frame_privacy().applies_to(request.surface):
        return frame

    stage = stage_for(camera_config, request)
    frame_bgr = cv2.cvtColor(frame, cv2.COLOR_YUV2BGR_I420)
    regions = _regions_for(camera_config, frame_bgr, tracked_objects, frame_time)
    result = stage.apply(frame_bgr, regions)

    if not result.applied:
        # the frame that was not transformed is handed back untouched
        return frame

    return cv2.cvtColor(result.frame, cv2.COLOR_BGR2YUV_I420)


def transform_frame_for_model(
    camera_config: CameraConfig,
    component: str,
    frame: np.ndarray,
    tracked_objects: Sequence[Mapping[str, Any]] | None = None,
    frame_time: float | None = None,
) -> np.ndarray | None:
    """Return the frame a vision model may see.

    An image handed to a vision model leaves this system, so an image that
    could not be transformed is not sent at all. The caller skips that model
    request, which keeps every other output path available.

    Args:
        camera_config: The camera the frame belongs to
        component: The component that hands the frame to the model
        frame: The decoded frame, before it is encoded for the model
        tracked_objects: Detections of this frame, when the path has them
        frame_time: Frame time of this frame

    Returns:
        The frame to encode, or None when the frame must not leave this
        system because the transform could not be applied
    """
    result = apply_transform(
        camera_config,
        SurfaceRequest(VISION_MODEL_SURFACE, component, on_demand=True),
        frame,
        tracked_objects,
        frame_time,
    )

    if result is None:
        return frame

    if not result.applied:
        return None

    return result.frame


def transform_encoded_for_model(
    camera_config: CameraConfig,
    component: str,
    data: bytes,
    extension: str = ".jpg",
    quality: int | None = None,
) -> bytes | None:
    """Return encoded image bytes whose pixels a vision model may see.

    Args:
        camera_config: The camera the image belongs to
        component: The component that hands the image to the model
        data: The encoded image
        extension: Encoder extension of the returned image
        quality: JPEG quality of the returned image, when it is a JPEG

    Returns:
        The encoded image, or None when the image must not leave this system
        because it could not be decoded, transformed or encoded again
    """
    if not camera_config.get_frame_privacy().applies_to(VISION_MODEL_SURFACE):
        return data

    frame: np.ndarray | None = cv2.imdecode(
        np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR
    )

    if frame is None:
        report_static(
            camera_config,
            VISION_MODEL_SURFACE,
            component,
            SurfaceState.degraded,
            reason="the image handed to the model could not be decoded",
            on_demand=True,
        )
        return None

    transformed = transform_frame_for_model(camera_config, component, frame)

    if transformed is None:
        return None

    params = (
        [int(cv2.IMWRITE_JPEG_QUALITY), quality]
        if quality is not None and extension == ".jpg"
        else []
    )
    encoded, buffer = cv2.imencode(extension, transformed, params)

    if not encoded:
        report_static(
            camera_config,
            VISION_MODEL_SURFACE,
            component,
            SurfaceState.degraded,
            reason="the transformed image could not be encoded",
            on_demand=True,
        )
        return None

    return buffer.tobytes()


def report_static(
    camera_config: CameraConfig,
    surface: str,
    component: str,
    state: SurfaceState,
    reason: str | None = None,
    scope: str = "none",
    on_demand: bool = False,
) -> None:
    """Report what a path that transforms outside the stage actually did.

    Args:
        camera_config: The camera the product belongs to
        surface: Output surface, or an extension path
        component: The component of the surface
        state: What the path actually did
        reason: Readable reason when nothing was transformed
        scope: What was transformed: full_frame, regions or none
        on_demand: Whether the product is a single frame
    """
    settings = camera_config.get_frame_privacy()

    report_status(
        {
            "camera": camera_config.name or "",
            "surface": surface,
            "component": component,
            "state": state.value,
            "transformed": state == SurfaceState.applied,
            "reason": reason,
            "scope": scope,
            "kind": settings.kind,
            "on_demand": on_demand,
            "transformed_frames": 0,
            "reused_frames": 0,
            "skipped_frames": 0,
            "transform_fps": 0.0,
            "updated_at": None,
        }
    )

    if state == SurfaceState.degraded and reason:
        raise_degraded_notice(camera_config.name or "", surface, component, reason)
    elif state == SurfaceState.applied:
        resolve_degraded_notice(camera_config.name or "")

    if state == SurfaceState.untransformable and reason:
        raise_untransformable_notice(
            camera_config.name or "", surface, component, reason
        )


def mark_untransformable(
    camera_config: CameraConfig,
    surface: str,
    component: str,
    reason: str,
) -> None:
    """Record that a component of a surface never passes the stage.

    Args:
        camera_config: The camera the component belongs to
        surface: Output surface
        component: The component of the surface
        reason: Readable reason the component cannot be transformed
    """
    report_static(
        camera_config,
        surface,
        component,
        SurfaceState.untransformable,
        reason=reason,
    )


def report_whole_frame_product(
    camera_config: CameraConfig,
    surface: str,
    component: str,
    on_demand: bool = False,
) -> None:
    """Report what an ffmpeg produced product of a camera actually got.

    Args:
        camera_config: The camera the product belongs to
        surface: Output surface, or an extension path
        component: The component of the surface
        on_demand: Whether the product is a single frame
    """
    from myVision.frame_privacy.ffmpeg import resolve_whole_frame_filter
    from myVision.frame_privacy.kinds import get_kind

    settings = camera_config.get_frame_privacy()

    if not settings.applies_to(surface):
        return

    filter_expr, reason = resolve_whole_frame_filter(settings)

    if filter_expr is not None:
        report_static(
            camera_config,
            surface,
            component,
            SurfaceState.applied,
            scope="full_frame",
            on_demand=on_demand,
        )
        return

    spec = get_kind(settings.kind)
    state = (
        SurfaceState.untransformable
        if spec is None or spec.ffmpeg_filter is None
        else SurfaceState.degraded
    )
    report_static(
        camera_config,
        surface,
        component,
        state,
        reason=reason,
        on_demand=on_demand,
    )
