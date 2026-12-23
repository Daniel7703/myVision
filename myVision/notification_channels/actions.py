"""Unified channel action contract.

Every channel action, whether it comes from the notification pipeline or from
the admin entry point, is described by the same request and answered with the
same result.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class ChannelAction(str, Enum):
    """Actions a channel kind can declare support for."""

    send_text = "send_text"
    send_attachment = "send_attachment"
    reply = "reply"
    react = "react"


# Actions a notification route can select. Reply and react need a reference to
# a message this system already sent, so they are only reachable through the
# admin entry point.
PIPELINE_ACTIONS: frozenset[ChannelAction] = frozenset(
    {ChannelAction.send_text, ChannelAction.send_attachment}
)

# Attachment sources
ATTACHMENT_KIND_REVIEW_PATH = "review_path"
ATTACHMENT_KIND_REVIEW = "review"
ATTACHMENT_KIND_EVENT = "event"
ATTACHMENT_KIND_URI = "uri"


class DeliveryState(str, Enum):
    """Readable state of a single channel delivery."""

    queued = "queued"
    sent = "sent"
    retrying = "retrying"
    failed = "failed"


def attachment_format(filename: str) -> str:
    """Return the lowercase format (file extension) of an attachment name."""
    if "." not in filename:
        return ""

    return filename.rsplit(".", 1)[1].strip().lower()


@dataclass(frozen=True)
class AttachmentRequest:
    """A request to source an attachment from an existing media artifact.

    Attributes:
        kind: One of the ATTACHMENT_KIND_* constants.
        camera: Camera the artifact is expected to belong to, when known.
        review_thumb_path: Absolute path of a review thumbnail, for
            ATTACHMENT_KIND_REVIEW_PATH.
        review_id: Review id to look up, for ATTACHMENT_KIND_REVIEW.
        event_id: Event id whose thumbnail is used, for ATTACHMENT_KIND_EVENT.
        uri: Media URI such as /clips/review/thumb-camera-id.webp, for
            ATTACHMENT_KIND_URI.
    """

    kind: str
    camera: str | None = None
    review_thumb_path: str | None = None
    review_id: str | None = None
    event_id: str | None = None
    uri: str | None = None


@dataclass(frozen=True)
class MediaArtifact:
    """An existing media artifact that passed the media access control path.

    Attributes:
        uri: Canonical media URI the access control path was evaluated against.
        camera: Camera that owns the artifact.
        source: Readable description of where the artifact comes from.
        filename: File name used for format detection and for the upload.
        size: Size in bytes, known before the bytes are read for file artifacts.
        path: Filesystem path when the artifact is a file on disk.
        data: In-memory bytes when the artifact is not a file.
    """

    uri: str
    camera: str
    source: str
    filename: str
    size: int
    path: str | None = None
    data: bytes | None = None

    @property
    def format(self) -> str:
        return attachment_format(self.filename)


@dataclass(frozen=True)
class Attachment:
    """Attachment bytes that passed a channel's declared limits."""

    filename: str
    content_type: str
    data: bytes
    source: str

    @property
    def size(self) -> int:
        return len(self.data)

    @property
    def format(self) -> str:
        return attachment_format(self.filename)


@dataclass(frozen=True)
class ChannelActionRequest:
    """A single action for a single channel.

    Attributes:
        channel: Name of the configured channel instance.
        action: The action to perform.
        target: Destination inside the channel. Empty uses the channel default.
        text: Message text for send_text, send_attachment and reply.
        attachment: Ready attachment bytes for send_attachment and reply.
        attachment_request: Deferred attachment source, resolved and validated
            against the channel limits before the delivery is queued.
        message_reference: Token of a message this system sent to the channel,
            required for reply and react.
        reaction: Reaction to add, required for react.
        origin: "pipeline" for notifications, "admin" for the admin entry point.
        camera: Camera the notification came from, when there is one.
        event_type: Notification topic the request was built from.
    """

    channel: str
    action: ChannelAction
    target: str = ""
    text: str = ""
    attachment: Attachment | None = None
    attachment_request: AttachmentRequest | None = None
    message_reference: str | None = None
    reaction: str = ""
    origin: str = "pipeline"
    camera: str | None = None
    event_type: str | None = None


@dataclass(frozen=True)
class ChannelActionResult:
    """Outcome of submitting an action.

    Attributes:
        accepted: Whether the delivery was queued for sending.
        state: Readable delivery state at the time the result was built.
        reason: Readable reason when the action was rejected or failed.
        delivery_id: Identifier of the delivery record.
        attempts: Number of send attempts made so far.
        message_reference: Token that references the sent message.
    """

    accepted: bool
    state: DeliveryState
    reason: str | None = None
    delivery_id: str = ""
    attempts: int = 0
    message_reference: str | None = None
