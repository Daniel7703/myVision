"""Create, bind and serialize uploaded chat media attachments."""

import logging
import os
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

from PIL import Image, UnidentifiedImageError

from myVision.chat_attachments.lifecycle import (
    attachment_in_flight,
    attachment_lifecycle_lock,
    pending_expires_at,
    purge_expired_pending,
)
from myVision.chat_attachments.media import (
    IMAGE_FORMATS,
    MAX_ATTACHMENTS_PER_MESSAGE,
    VIDEO_MAX_BYTES,
    MediaProcessingError,
    extract_video_thumbnail,
    prepare_image_analysis,
    validate_image_file,
    validate_video_file,
)
from myVision.chat_attachments.store import (
    AttachmentStorageError,
    attachment_dir,
    attachment_path,
    delete_attachment_dir,
    resolve_stored_path,
)
from myVision.models import ChatAttachment

logger = logging.getLogger(__name__)

_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
_UNSAFE_SUFFIXES = {".svg", ".exe", ".sh", ".js", ".html", ".php", ".py"}
_READ_CHUNK_BYTES = 1024 * 1024


class AttachmentError(Exception):
    """A chat attachment cannot be uploaded or used."""


class AttachmentBindingError(AttachmentError):
    """Attachment ids cannot be bound to a message."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def sanitize_attachment_name(filename: str | None) -> str:
    """Return a safe display filename without a directory part."""
    raw = (filename or "").replace("\\", "/")
    name = Path(raw).name
    cleaned = "".join(
        char for char in name if char.isprintable() and char not in "\r\n\t"
    ).strip()
    if not cleaned or cleaned in {".", ".."}:
        return "attachment"
    if len(cleaned) > 200:
        suffix = Path(cleaned).suffix[:20]
        stem = cleaned[: 200 - len(suffix)]
        cleaned = f"{stem}{suffix}"
    return cleaned


def _content_detection_name(filename: str) -> str:
    """Return a safe temporary suffix for content validation."""
    suffix = Path(filename).suffix.lower()
    if not suffix or len(suffix) > 12 or not suffix[1:].isalnum():
        return ""
    return suffix


def _looks_like_image(path: Path, filename: str, content_type: str | None) -> bool:
    try:
        with Image.open(path) as probe:
            return (probe.format or "").upper() in IMAGE_FORMATS
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        suffix = Path(filename).suffix.lower()
        if suffix in _IMAGE_SUFFIXES or suffix in _UNSAFE_SUFFIXES:
            return True
        return bool(content_type and content_type.lower().startswith("image/"))


def _stream_upload_to_temp(
    directory: Path,
    suffix: str,
    file_obj: BinaryIO,
) -> tuple[Path, int]:
    temp_path: str | None = None
    total = 0
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=directory, prefix=".upload-", suffix=suffix, delete=False
        ) as handle:
            temp_path = handle.name
            while True:
                chunk = file_obj.read(_READ_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > VIDEO_MAX_BYTES:
                    raise AttachmentError("Attachments must not exceed 300 MiB.")
                handle.write(chunk)
            handle.flush()
            os.fsync(handle.fileno())
    except AttachmentError:
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
        raise
    except OSError as err:
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
        raise AttachmentError("The attachment could not be stored.") from err

    if total == 0:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise AttachmentError("The attachment is empty.")

    return Path(temp_path), total


def _move_into_place(
    temp_path: Path,
    attachment_id: str,
    filename: str,
    root: Path | str | None,
) -> tuple[Path, int]:
    target = attachment_path(attachment_id, filename, root)
    try:
        os.chmod(temp_path, 0o644)
        os.replace(temp_path, target)
    except OSError as err:
        raise AttachmentError("The attachment could not be stored.") from err
    return target, target.stat().st_size


def create_attachment_from_upload(
    user: str,
    filename: str | None,
    content_type: str | None,
    file_obj: BinaryIO,
    *,
    root: Path | str | None = None,
    ffprobe_path: str | None = None,
    ffmpeg_path: str | None = None,
) -> ChatAttachment:
    """Validate one uploaded file and persist a pending ChatAttachment."""
    attachment_id = uuid.uuid4().hex
    with attachment_in_flight(attachment_id):
        return _create_attachment_from_upload(
            user,
            filename,
            content_type,
            file_obj,
            attachment_id=attachment_id,
            root=root,
            ffprobe_path=ffprobe_path,
            ffmpeg_path=ffmpeg_path,
        )


def _create_attachment_from_upload(
    user: str,
    filename: str | None,
    content_type: str | None,
    file_obj: BinaryIO,
    *,
    attachment_id: str,
    root: Path | str | None = None,
    ffprobe_path: str | None = None,
    ffmpeg_path: str | None = None,
) -> ChatAttachment:
    """Validate and persist one upload while its attachment id is protected."""
    purge_expired_pending(root=str(root) if root is not None else None)
    display_name = sanitize_attachment_name(filename)
    directory = attachment_dir(attachment_id, root)
    directory.mkdir(parents=True, exist_ok=True)

    temp_path: Path | None = None
    try:
        temp_path, upload_size = _stream_upload_to_temp(
            directory,
            _content_detection_name(display_name),
            file_obj,
        )

        if _looks_like_image(temp_path, display_name, content_type):
            info = validate_image_file(temp_path)
            source_path, size_bytes = _move_into_place(
                temp_path,
                attachment_id,
                f"source.{info.extension}",
                root,
            )
            temp_path = None
            analysis_path = prepare_image_analysis(
                str(source_path), attachment_id, root=root
            )
            kind = "image"
            media_type = info.media_type
            preview = {
                "width": info.width,
                "height": info.height,
                "analysis_file": Path(analysis_path).name,
            }
        else:
            video_info = validate_video_file(temp_path, ffprobe_path=ffprobe_path)
            source_path, size_bytes = _move_into_place(
                temp_path,
                attachment_id,
                f"source.{video_info.extension}",
                root,
            )
            temp_path = None
            thumb_path = extract_video_thumbnail(
                str(source_path),
                attachment_id,
                ffmpeg_path=ffmpeg_path,
                root=root,
            )
            kind = "video"
            media_type = video_info.media_type
            preview = {
                "duration": video_info.duration,
                "width": video_info.width,
                "height": video_info.height,
                "thumbnail_file": Path(thumb_path).name,
            }

        now = _now()
        attachment = ChatAttachment.create(
            id=attachment_id,
            user=user,
            conversation_id=None,
            message_id=None,
            kind=kind,
            name=display_name,
            media_type=media_type,
            storage_path=str(source_path),
            size_bytes=size_bytes,
            status="pending",
            preview=preview,
            created_at=now,
            expires_at=pending_expires_at(now),
        )
        return attachment
    except (MediaProcessingError, AttachmentStorageError, AttachmentError):
        if temp_path is not None:
            try:
                temp_path.unlink()
            except OSError:
                pass
        delete_attachment_dir(attachment_id, root)
        raise
    except Exception:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except OSError:
                pass
        delete_attachment_dir(attachment_id, root)
        raise


def serialize_attachment(attachment: ChatAttachment) -> dict[str, Any]:
    """Return a client-safe attachment summary without storage paths."""
    return {
        "id": attachment.id,
        "conversation_id": attachment.conversation_id,
        "message_id": attachment.message_id,
        "kind": attachment.kind,
        "name": attachment.name,
        "media_type": attachment.media_type,
        "size_bytes": attachment.size_bytes,
        "status": attachment.status,
        "preview": attachment.preview or {},
        "created_at": _iso(attachment.created_at),
        "expires_at": _iso(attachment.expires_at),
        "url": f"/chat/attachments/{attachment.id}/content",
    }


def attachment_content_path(
    attachment: ChatAttachment,
    *,
    root: Path | str | None = None,
) -> Path:
    """Resolve an attachment's source file path, rejecting missing files."""
    path = resolve_stored_path(attachment.storage_path, root)
    if not path.is_file():
        raise AttachmentStorageError("Attachment file not found")
    return path


def validate_attachment_ids(
    username: str,
    attachment_ids: list[str],
    *,
    now: datetime | None = None,
) -> list[ChatAttachment]:
    """Validate attachment ids for binding to one new user message."""
    if not attachment_ids:
        return []
    if len(attachment_ids) > MAX_ATTACHMENTS_PER_MESSAGE:
        raise AttachmentBindingError(
            f"A message can include at most {MAX_ATTACHMENTS_PER_MESSAGE} attachments."
        )
    if len(set(attachment_ids)) != len(attachment_ids):
        raise AttachmentBindingError("Each attachment can only be included once.")

    rows = {
        row.id: row
        for row in ChatAttachment.select().where(ChatAttachment.id.in_(attachment_ids))
    }
    cutoff = now or _now()
    ordered: list[ChatAttachment] = []
    for attachment_id in attachment_ids:
        attachment = rows.get(attachment_id)
        if attachment is None or attachment.user != username:
            raise AttachmentBindingError("Attachment not found.", status_code=404)
        if (
            attachment.status != "pending"
            or attachment.conversation_id is not None
            or attachment.message_id is not None
        ):
            raise AttachmentBindingError("Attachment is not available for binding.")
        if attachment.expires_at is not None and attachment.expires_at < cutoff:
            purge_expired_pending(now=cutoff)
            raise AttachmentBindingError("Attachment has expired.")
        if attachment.kind not in {"image", "video"}:
            raise AttachmentBindingError("Unsupported attachment kind.")
        try:
            attachment_content_path(attachment)
        except AttachmentStorageError as err:
            raise AttachmentBindingError("Attachment file is missing.") from err
        ordered.append(attachment)
    return ordered


def build_user_message_content(
    content: Any,
    attachments: list[ChatAttachment],
) -> Any:
    """Persist user text plus attachment references in OpenAI-style parts."""
    if not attachments:
        return content

    parts: list[dict[str, Any]]
    if isinstance(content, list):
        parts = [part for part in content if isinstance(part, dict)]
    elif isinstance(content, str) and content:
        parts = [{"type": "text", "text": content}]
    else:
        parts = []

    for attachment in attachments:
        parts.append(
            {
                "type": "attachment",
                "attachment_id": attachment.id,
                "kind": attachment.kind,
                "name": attachment.name,
                "media_type": attachment.media_type,
                "size_bytes": attachment.size_bytes,
            }
        )
    return parts


def bind_attachments_to_message(
    conversation_id: str,
    message_id: str,
    attachment_ids: list[str],
    username: str,
) -> None:
    """Bind pending attachments to one stored user message."""
    if not attachment_ids:
        return
    with attachment_lifecycle_lock(), attachment_in_flight(*attachment_ids):
        updated = (
            ChatAttachment.update(
                conversation_id=conversation_id,
                message_id=message_id,
                status="bound",
                expires_at=None,
            )
            .where(
                (ChatAttachment.id.in_(attachment_ids))
                & (ChatAttachment.user == username)
                & (ChatAttachment.status == "pending")
                & (ChatAttachment.conversation_id.is_null(True))
                & (ChatAttachment.message_id.is_null(True))
            )
            .execute()
        )
    if updated != len(attachment_ids):
        raise AttachmentBindingError(
            "Attachment is not available for binding.", status_code=409
        )
