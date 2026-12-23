"""Expand persisted chat attachment references for model calls."""

import base64
from copy import deepcopy
from pathlib import Path
from typing import Any

from myVision.chat_attachments.media import (
    DEFAULT_VIDEO_FRAMES_PER_MINUTE,
    MAX_VIDEO_FRAMES,
)
from myVision.chat_attachments.registry import (
    AttachmentStorageError,
    attachment_content_path,
)
from myVision.models import ChatAttachment

ATTACHMENT_PART_TYPE = "attachment"


class AttachmentExpansionError(Exception):
    """An attachment cannot be prepared for a model call."""


def model_supports_vision(client: Any, model: str | None = None) -> bool:
    """Return whether the client can be expected to accept image input.

    A capability entry that explicitly says the selected model has no vision
    support is authoritative. When the selected model is an override without a
    capability entry, allow the request to proceed and let the provider report
    an error rather than rejecting a compatible service that omits metadata.
    """
    if client is None:
        return True

    capabilities: Any = {}
    list_capabilities = getattr(client, "list_model_capabilities", None)
    if callable(list_capabilities):
        try:
            capabilities = list_capabilities() or {}
        except Exception:
            capabilities = {}

    config = getattr(client, "genai_config", None)
    configured_model = getattr(config, "model", None)
    selected_model = model or configured_model

    if isinstance(capabilities, dict) and selected_model:
        entry = capabilities.get(selected_model)
        if isinstance(entry, dict) and isinstance(
            entry.get("supports_vision"), bool
        ):
            return entry["supports_vision"]

    if model and configured_model and model != configured_model:
        return True

    return bool(getattr(client, "supports_vision", True))


def _image_data_url(attachment: ChatAttachment, root: str | None = None) -> str:
    preview = attachment.preview if isinstance(attachment.preview, dict) else {}
    analysis_file = preview.get("analysis_file")
    media_type = attachment.media_type or "image/jpeg"
    path: Path | None = None

    if isinstance(analysis_file, str) and analysis_file:
        try:
            base = Path(attachment.storage_path).parent
            candidate = (base / analysis_file).resolve()
            if base.resolve() in candidate.parents and candidate.is_file():
                path = candidate
                media_type = "image/jpeg"
        except OSError:
            path = None

    if path is None:
        try:
            path = attachment_content_path(attachment, root=root)
        except AttachmentStorageError as err:
            raise AttachmentExpansionError(
                f"Attachment '{attachment.name}' is not available."
            ) from err

    try:
        data = path.read_bytes()
    except OSError as err:
        raise AttachmentExpansionError(
            f"Attachment '{attachment.name}' could not be read."
        ) from err

    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{media_type};base64,{encoded}"


def _video_metadata_text(attachment: ChatAttachment) -> str:
    preview = attachment.preview if isinstance(attachment.preview, dict) else {}
    duration = preview.get("duration")
    width = preview.get("width")
    height = preview.get("height")
    duration_text = (
        f"{duration:.2f}"
        if isinstance(duration, (int, float)) and not isinstance(duration, bool)
        else "unknown"
    )
    resolution = (
        f"{width}x{height}"
        if isinstance(width, int) and isinstance(height, int)
        else "unknown"
    )
    return (
        f"Video attachment '{attachment.name}' (attachment_id="
        f"'{attachment.id}', duration={duration_text}s, "
        f"resolution={resolution}). Use the get_video_attachment_frames tool "
        f"with attachment_id='{attachment.id}' to inspect its frames. Pass "
        "frame_count, interval_seconds, or start_seconds/end_seconds based on "
        "the user's instruction; if none is specified, use the default of "
        f"{DEFAULT_VIDEO_FRAMES_PER_MINUTE} frames per minute, with a maximum "
        f"of {MAX_VIDEO_FRAMES} frames."
    )


def expand_attachments_for_model(
    conversation: list[dict[str, Any]], *, root: str | None = None
) -> list[dict[str, Any]]:
    """Return a model-ready copy of a conversation with attachments expanded.

    The stored conversation keeps attachment references. Only the returned
    copy contains image data URLs and video metadata hints.
    """
    expanded = deepcopy(conversation)

    for message in expanded:
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue

        parts: list[Any] = []
        for part in content:
            if not (
                isinstance(part, dict)
                and part.get("type") == ATTACHMENT_PART_TYPE
            ):
                parts.append(part)
                continue

            attachment_id = part.get("attachment_id")
            if not isinstance(attachment_id, str) or not attachment_id:
                raise AttachmentExpansionError("Attachment reference is invalid.")

            attachment = ChatAttachment.get_or_none(ChatAttachment.id == attachment_id)
            if attachment is None:
                raise AttachmentExpansionError(
                    "An attachment in this message is no longer available."
                )

            if attachment.kind == "image":
                url = _image_data_url(attachment, root=root)
                parts.append({"type": "image_url", "image_url": {"url": url}})
            elif attachment.kind == "video":
                parts.append(
                    {"type": "text", "text": _video_metadata_text(attachment)}
                )
            else:
                raise AttachmentExpansionError("Unsupported attachment kind.")

        message["content"] = parts

    return expanded
