"""Attachment sourcing from existing media artifacts.

Attachments reuse the artifacts the existing notification and media paths
already produce: the review thumbnail file that Web Push links to and the
event thumbnail bytes the event API serves. Raw video frames are never read,
and every artifact passes the existing per-camera and per-role media access
control before its bytes are used.

Limits declared by a channel kind are checked before the bytes reach a
delivery. A rejected attachment is never truncated, degraded or replaced with
placeholder content.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from typing import Any

from myVision.api.media_auth import (
    MediaAuthResolution,
    check_camera_access,
    normalize_request_path,
    resolve_media_uri,
    split_request_uri,
)
from myVision.const import BASE_DIR
from myVision.notification_channels.actions import (
    ATTACHMENT_KIND_EVENT,
    ATTACHMENT_KIND_REVIEW,
    ATTACHMENT_KIND_REVIEW_PATH,
    ATTACHMENT_KIND_URI,
    Attachment,
    AttachmentRequest,
    MediaArtifact,
    attachment_format,
)
from myVision.notification_channels.errors import AttachmentError
from myVision.notification_channels.registry import AttachmentLimits
from myVision.util.path import is_contained_in

logger = logging.getLogger(__name__)

CONTENT_TYPES: dict[str, str] = {
    "gif": "image/gif",
    "jpeg": "image/jpeg",
    "jpg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
}

DEFAULT_CONTENT_TYPE = "application/octet-stream"

EventLoader = Callable[[str], Any]
ReviewLoader = Callable[[str], Any]


def _load_event(event_id: str) -> Any:
    from myVision.models import Event

    return Event.get_or_none(Event.id == event_id)


def _load_review(review_id: str) -> Any:
    from myVision.models import ReviewSegment

    return ReviewSegment.get_or_none(ReviewSegment.id == review_id)


def review_thumb_uri(thumb_path: str, base_dir: str = BASE_DIR) -> str:
    """Return the media URI of a review thumbnail.

    The URI is built exactly the way Web Push builds the image it links to, so
    the channel attachment and the existing notification point at the same
    artifact.
    """
    return thumb_path.replace(base_dir, "")


def _limits_text(limits: AttachmentLimits) -> str:
    formats = ", ".join(sorted(limits.formats)) or "none"
    return f"size limit {limits.max_size_bytes} bytes, supported formats: {formats}"


def validate_attachment_limits(
    filename: str,
    size: int,
    limits: AttachmentLimits,
    kind_name: str,
) -> None:
    """Check an attachment against the limits a channel kind declares.

    Args:
        filename: Name used for format detection and for the upload.
        size: Size of the attachment in bytes.
        limits: Limits the channel kind declares.
        kind_name: Name of the channel kind, used in the reason.

    Raises:
        AttachmentError: The format is not supported or the size is over the
            limit. The reason names the limits that were violated.
    """
    file_format = attachment_format(filename)

    if file_format not in limits.formats:
        raise AttachmentError(
            f"attachment '{filename}' has format '{file_format or 'unknown'}', which "
            f"channel kind '{kind_name}' does not support ({_limits_text(limits)})"
        )

    if size > limits.max_size_bytes:
        raise AttachmentError(
            f"attachment '{filename}' is {size} bytes, which exceeds the limit of "
            f"channel kind '{kind_name}' ({_limits_text(limits)})"
        )


def _read_artifact(artifact: MediaArtifact) -> bytes:
    if artifact.data is not None:
        return artifact.data

    if artifact.path is None:
        raise AttachmentError(
            f"attachment '{artifact.filename}' has no readable media artifact"
        )

    try:
        with open(artifact.path, "rb") as file:
            return file.read()
    except OSError as err:
        raise AttachmentError(
            f"attachment '{artifact.filename}' could not be read from the existing "
            f"media artifact: {err.strerror or type(err).__name__}"
        ) from err


def build_attachment(
    artifact: MediaArtifact,
    limits: AttachmentLimits,
    kind_name: str,
) -> Attachment:
    """Validate an authorized artifact against the channel limits and read it.

    Args:
        artifact: Artifact that already passed the media access control path.
        limits: Limits the channel kind declares.
        kind_name: Name of the channel kind, used in the reason.

    Returns:
        The attachment bytes, ready to be queued.

    Raises:
        AttachmentError: The artifact violates a declared limit or its bytes
            cannot be read. Nothing is sent in that case.
    """
    validate_attachment_limits(artifact.filename, artifact.size, limits, kind_name)
    data = _read_artifact(artifact)

    # the file can change between the size check and the read, so the declared
    # limit is enforced again on what would actually be sent
    validate_attachment_limits(artifact.filename, len(data), limits, kind_name)

    file_format = attachment_format(artifact.filename)
    return Attachment(
        filename=artifact.filename,
        content_type=CONTENT_TYPES.get(file_format, DEFAULT_CONTENT_TYPE),
        data=data,
        source=artifact.source,
    )


def check_attachment(
    attachment: Attachment,
    limits: AttachmentLimits,
    kind_name: str,
) -> Attachment:
    """Validate an attachment that already holds bytes against the limits.

    Args:
        attachment: Attachment built by an internal caller.
        limits: Limits the channel kind declares.
        kind_name: Name of the channel kind, used in the reason.

    Returns:
        The attachment unchanged.

    Raises:
        AttachmentError: The attachment violates a declared limit.
    """
    validate_attachment_limits(attachment.filename, attachment.size, limits, kind_name)
    return attachment


class AttachmentResolver:
    """Turn an attachment request into an authorized existing media artifact."""

    def __init__(
        self,
        config: Any,
        *,
        base_dir: str = BASE_DIR,
        event_loader: EventLoader | None = None,
        review_loader: ReviewLoader | None = None,
    ) -> None:
        """Create a resolver.

        Args:
            config: The running Frigate config, used by the media access
                control path.
            base_dir: Media root the artifacts live under.
            event_loader: Loads an event row by id. Injectable for tests.
            review_loader: Loads a review segment row by id. Injectable for
                tests.
        """
        self._config = config
        self._base_dir = base_dir
        self._event_loader = event_loader or _load_event
        self._review_loader = review_loader or _load_review

    def resolve(self, request: AttachmentRequest, *, role: str | None) -> MediaArtifact:
        """Return the artifact an attachment request names.

        Args:
            request: Which existing media artifact to use.
            role: Role the attachment is resolved for. None is the pipeline,
                which acts as the system principal.

        Returns:
            The authorized artifact.

        Raises:
            AttachmentError: The artifact does not exist, is not an existing
                media artifact, or does not pass the media access control path.
        """
        if request.kind == ATTACHMENT_KIND_REVIEW_PATH:
            return self._resolve_review_path(request, role)

        if request.kind == ATTACHMENT_KIND_REVIEW:
            return self._resolve_review(request, role)

        if request.kind == ATTACHMENT_KIND_EVENT:
            return self._resolve_event(request, role)

        if request.kind == ATTACHMENT_KIND_URI:
            return self._resolve_uri(request, role)

        raise AttachmentError(
            f"attachment source '{request.kind}' is not an existing media artifact; "
            "supported sources: review thumbnail file, review, event, media uri"
        )

    def _authorize_uri(
        self, uri: str, expected_camera: str | None, role: str | None
    ) -> str:
        """Run a media URI through the existing media access control path."""
        resolution, camera = resolve_media_uri(uri, self._config)

        if resolution is not MediaAuthResolution.CAMERA or camera is None:
            raise AttachmentError(
                f"media uri '{uri}' is not a camera media artifact the access control "
                "path recognizes, so no attachment can be produced"
            )

        if expected_camera is not None and camera != expected_camera:
            raise AttachmentError(
                f"media uri '{uri}' belongs to camera '{camera}', not to camera "
                f"'{expected_camera}'"
            )

        if role is not None and not check_camera_access(role, camera, self._config):
            raise AttachmentError(
                f"role '{role}' does not have access to camera '{camera}', so the "
                "attachment was not produced"
            )

        return camera

    def _authorize_camera(self, camera: str, role: str | None) -> None:
        """Apply the per-camera and per-role gate the event API applies."""
        if role is not None and not check_camera_access(role, camera, self._config):
            raise AttachmentError(
                f"role '{role}' does not have access to camera '{camera}', so the "
                "attachment was not produced"
            )

    def _resolve_review_path(
        self, request: AttachmentRequest, role: str | None
    ) -> MediaArtifact:
        path = request.review_thumb_path

        if not path:
            raise AttachmentError(
                "the review notification carries no thumbnail path, so no attachment "
                "can be produced"
            )

        if not is_contained_in(path, self._base_dir):
            raise AttachmentError(
                "the review thumbnail path is outside the media directory, so it "
                "cannot go through the media access control path"
            )

        uri = review_thumb_uri(path, self._base_dir)
        camera = self._authorize_uri(uri, request.camera, role)

        try:
            size = os.path.getsize(path)
        except OSError as err:
            raise AttachmentError(
                "the review thumbnail file could not be read from the existing media "
                f"artifact: {err.strerror or type(err).__name__}"
            ) from err

        return MediaArtifact(
            uri=uri,
            camera=camera,
            source="review thumbnail file",
            filename=os.path.basename(path),
            size=size,
            path=path,
        )

    def _resolve_review(
        self, request: AttachmentRequest, role: str | None
    ) -> MediaArtifact:
        if not request.review_id:
            raise AttachmentError("a review attachment requires a review id")

        review = self._review_loader(request.review_id)

        if review is None:
            raise AttachmentError(
                f"review '{request.review_id}' does not exist, so no attachment can "
                "be produced"
            )

        path = getattr(review, "thumb_path", None)

        if not path:
            raise AttachmentError(
                f"review '{request.review_id}' has no thumbnail file, so no "
                "attachment can be produced"
            )

        camera = getattr(review, "camera", None) or request.camera
        return self._resolve_review_path(
            AttachmentRequest(
                kind=ATTACHMENT_KIND_REVIEW_PATH,
                camera=camera,
                review_thumb_path=path,
            ),
            role,
        )

    def _resolve_event(
        self, request: AttachmentRequest, role: str | None
    ) -> MediaArtifact:
        if not request.event_id:
            raise AttachmentError("an event attachment requires an event id")

        event = self._event_loader(request.event_id)

        if event is None:
            raise AttachmentError(
                f"event '{request.event_id}' does not exist, so no attachment can be "
                "produced"
            )

        camera = getattr(event, "camera", None)

        if not camera:
            raise AttachmentError(
                f"event '{request.event_id}' has no camera, so the attachment cannot "
                "go through the media access control path"
            )

        if request.camera is not None and camera != request.camera:
            raise AttachmentError(
                f"event '{request.event_id}' belongs to camera '{camera}', not to "
                f"camera '{request.camera}'"
            )

        self._authorize_camera(camera, role)

        from myVision.util.file import get_event_thumbnail_bytes

        data = get_event_thumbnail_bytes(event)

        if not data:
            raise AttachmentError(
                f"event '{request.event_id}' has no thumbnail, so no attachment can "
                "be produced"
            )

        return MediaArtifact(
            uri=f"/api/events/{request.event_id}/thumbnail.webp",
            camera=camera,
            source="event thumbnail",
            filename=f"{request.event_id}.webp",
            size=len(data),
            data=data,
        )

    def _resolve_uri(
        self, request: AttachmentRequest, role: str | None
    ) -> MediaArtifact:
        if not request.uri:
            raise AttachmentError("a media uri attachment requires a uri")

        path = normalize_request_path(split_request_uri(request.uri)[0])
        camera = self._authorize_uri(path, request.camera, role)
        file_path = os.path.join(self._base_dir, path.lstrip("/"))

        if not is_contained_in(file_path, self._base_dir):
            raise AttachmentError(
                f"media uri '{request.uri}' does not resolve inside the media "
                "directory, so no attachment can be produced"
            )

        try:
            size = os.path.getsize(file_path)
        except OSError as err:
            raise AttachmentError(
                f"media uri '{request.uri}' could not be read from the existing media "
                f"artifact: {err.strerror or type(err).__name__}"
            ) from err

        return MediaArtifact(
            uri=path,
            camera=camera,
            source="media file",
            filename=os.path.basename(file_path),
            size=size,
            path=file_path,
        )
