from pydantic import BaseModel, Field

from myVision.notification_channels.actions import ChannelAction


class ChannelAttachmentBody(BaseModel):
    """Existing media artifact an admin action attaches."""

    kind: str = Field(
        title="Attachment source",
        description="Source of the attachment: review_path, review, event or uri.",
    )
    camera: str | None = Field(
        default=None,
        title="Camera",
        description="Camera the artifact is expected to belong to.",
    )
    review_thumb_path: str | None = Field(
        default=None,
        title="Review thumbnail path",
        description="Absolute path of a review thumbnail, for the review_path source.",
    )
    review_id: str | None = Field(
        default=None,
        title="Review id",
        description="Review whose thumbnail is used, for the review source.",
    )
    event_id: str | None = Field(
        default=None,
        title="Event id",
        description="Event whose thumbnail is used, for the event source.",
    )
    uri: str | None = Field(
        default=None,
        title="Media uri",
        description="Media uri such as /clips/review/thumb-camera-id.webp, for the uri source.",
    )


class ChannelActionBody(BaseModel):
    """One action for one channel, described by the unified action contract."""

    channel: str = Field(title="Channel", description="Name of a configured channel.")
    action: ChannelAction = Field(
        default=ChannelAction.send_text,
        title="Action",
        description="Action to perform: send_text, send_attachment, reply or react.",
    )
    target: str = Field(
        default="",
        title="Target",
        description="Destination inside the channel. Empty uses the channel default.",
    )
    text: str = Field(
        default="",
        title="Text",
        description="Message text for send_text, send_attachment and reply.",
    )
    attachment: ChannelAttachmentBody | None = Field(
        default=None,
        title="Attachment",
        description="Existing media artifact to attach, for send_attachment.",
    )
    message_reference: str | None = Field(
        default=None,
        title="Message reference",
        description="Reference of a message this system sent, for reply and react.",
    )
    reaction: str = Field(
        default="",
        title="Reaction",
        description="Reaction to add, for react.",
    )
