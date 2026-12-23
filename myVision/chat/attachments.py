"""Attachment upload and content access services for chat."""

import asyncio
from pathlib import Path
from typing import Any

from myVision.chat_attachments.lifecycle import purge_expired_pending
from myVision.chat_attachments.registry import (
    attachment_content_path,
    create_attachment_from_upload,
)
from myVision.chat_attachments.store import AttachmentStorageError
from myVision.models import ChatAttachment


class AttachmentNotFoundError(Exception):
    """The attachment does not exist or is not visible to the caller."""


async def store_pending_attachment(
    username: str,
    filename: str,
    content_type: str | None,
    file_obj: Any,
) -> ChatAttachment:
    """Store an uploaded attachment owned by the caller."""
    return await asyncio.to_thread(
        create_attachment_from_upload,
        username,
        filename,
        content_type,
        file_obj,
    )


async def load_attachment_content(
    attachment_id: str,
    username: str,
    is_admin: bool,
) -> tuple[ChatAttachment, Path]:
    """Return an attachment and its storage path when the caller may read it."""
    await asyncio.to_thread(purge_expired_pending)
    attachment = await asyncio.to_thread(
        ChatAttachment.get_or_none, ChatAttachment.id == attachment_id
    )

    if attachment is None or (attachment.user != username and not is_admin):
        raise AttachmentNotFoundError

    try:
        path = await asyncio.to_thread(attachment_content_path, attachment)
    except AttachmentStorageError:
        raise AttachmentNotFoundError from None

    return attachment, path
