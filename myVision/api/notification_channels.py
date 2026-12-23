"""Admin-only APIs for notification channels.

Channel kinds, per-channel status and the unified action entry point are
admin-only. Credentials are never part of a response: the kind declarations
name credential fields without values, and the status reports delivery state
and readable reasons only.
"""

import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from myVision.api.auth import require_role
from myVision.api.defs.request.notification_channel_body import (
    ChannelActionBody,
    ChannelAttachmentBody,
)
from myVision.api.defs.tags import Tags
from myVision.notification_channels.actions import (
    AttachmentRequest,
    ChannelActionRequest,
)
from myVision.notification_channels.manager import NotificationChannelManager
from myVision.notification_channels.registry import list_kinds
from myVision.notification_channels.service import ChannelService

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.notifications])


def _channel_service(request: Request) -> ChannelService | None:
    """Return the channel layer of the running dispatcher, if it is attached."""
    dispatcher = getattr(request.app, "dispatcher", None)

    for comm in getattr(dispatcher, "comms", None) or []:
        if isinstance(comm, NotificationChannelManager):
            return comm.channel_service

    return None


def _attachment_request(
    attachment: ChannelAttachmentBody | None,
) -> AttachmentRequest | None:
    if attachment is None:
        return None

    return AttachmentRequest(
        kind=attachment.kind,
        camera=attachment.camera,
        review_thumb_path=attachment.review_thumb_path,
        review_id=attachment.review_id,
        event_id=attachment.event_id,
        uri=attachment.uri,
    )


@router.get(
    "/notification_channels/kinds", dependencies=[Depends(require_role(["admin"]))]
)
def get_notification_channel_kinds() -> JSONResponse:
    """Get what every registered channel kind declares."""
    return JSONResponse(content=[kind.as_dict() for kind in list_kinds()])


@router.get(
    "/notification_channels/status", dependencies=[Depends(require_role(["admin"]))]
)
def get_notification_channel_status(request: Request) -> JSONResponse:
    """Get availability, queue state and recent deliveries of every channel."""
    service = _channel_service(request)

    if service is None:
        return JSONResponse(content={})

    return JSONResponse(content=service.status())


@router.post(
    "/notification_channels/action", dependencies=[Depends(require_role(["admin"]))]
)
def post_notification_channel_action(
    request: Request, body: ChannelActionBody
) -> JSONResponse:
    """Submit one action to one channel.

    The action is only queued, so the response describes the submission. A
    rejected action answers with a readable reason and no send is attempted.
    """
    service = _channel_service(request)

    if service is None:
        return JSONResponse(
            content={
                "success": False,
                "message": "No notification channel is configured",
            },
            status_code=400,
        )

    action_request = ChannelActionRequest(
        channel=body.channel,
        action=body.action,
        target=body.target,
        text=body.text,
        attachment_request=_attachment_request(body.attachment),
        message_reference=body.message_reference,
        reaction=body.reaction,
        origin="admin",
        camera=body.attachment.camera if body.attachment is not None else None,
    )
    # the endpoint is admin-only, so the role that authorized the request is
    # the role the attachment access control is evaluated for
    result = service.submit(action_request, role="admin")

    content = {
        "success": result.accepted,
        "accepted": result.accepted,
        "state": result.state.value,
        "reason": result.reason,
        "delivery_id": result.delivery_id,
        "attempts": result.attempts,
        "message_reference": result.message_reference,
    }

    return JSONResponse(content=content, status_code=200 if result.accepted else 400)
