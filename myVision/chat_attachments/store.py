"""Store chat attachment files inside the configured attachment root.

Paths are built from server-generated identifiers only. Every path that comes
back from the database is checked against the attachment root before it is read
or deleted, so a tampered row cannot escape the directory.
"""

import logging
import os
import re
import shutil
import tempfile
from pathlib import Path

from myVision.const import CHAT_ATTACHMENTS_DIR

logger = logging.getLogger(__name__)

ATTACHMENT_ROOT = Path(CHAT_ATTACHMENTS_DIR)
_IDENTIFIER_PATTERN = re.compile(r"^[a-zA-Z0-9_-]+$")
_FILENAME_PATTERN = re.compile(r"^[a-zA-Z0-9_.-]+$")


class AttachmentStorageError(Exception):
    """A chat attachment path is invalid or cannot be written."""


def attachment_root(root: Path | str | None = None) -> Path:
    """Return the attachment root, resolving the configured default when omitted."""
    return Path(root) if root is not None else ATTACHMENT_ROOT


def _validate_identifier(value: str, label: str) -> str:
    if not value or not _IDENTIFIER_PATTERN.match(value):
        raise AttachmentStorageError(f"Invalid {label}")
    return value


def _validate_filename(filename: str) -> str:
    if (
        not filename
        or filename in {".", ".."}
        or filename.startswith(".")
        or not _FILENAME_PATTERN.match(filename)
        or ".." in filename
    ):
        raise AttachmentStorageError("Invalid attachment filename")
    return filename


def _inside(root: Path, path: Path) -> bool:
    """Return True when path resolves inside root, following symlinks."""
    try:
        root_resolved = root.resolve()
        path_resolved = path.resolve()
        path_resolved.relative_to(root_resolved)
        return True
    except (OSError, ValueError):
        return False


def attachment_dir(attachment_id: str, root: Path | str | None = None) -> Path:
    """Return the directory that holds one attachment's files."""
    base = attachment_root(root)
    _validate_identifier(attachment_id, "attachment id")
    directory = base / attachment_id
    if not _inside(base, directory):
        raise AttachmentStorageError("Attachment directory escapes the attachment root")
    return directory


def attachment_path(
    attachment_id: str,
    filename: str,
    root: Path | str | None = None,
) -> Path:
    """Return the storage path for a file inside one attachment directory."""
    directory = attachment_dir(attachment_id, root)
    filename = _validate_filename(filename)
    path = directory / filename
    if not _inside(directory, path):
        raise AttachmentStorageError("Attachment path escapes the attachment directory")
    return path


def write_attachment_file(
    attachment_id: str,
    filename: str,
    data: bytes,
    root: Path | str | None = None,
) -> tuple[str, int]:
    """Write an attachment file atomically and return its path and byte size."""
    path = attachment_path(attachment_id, filename, root)
    path.parent.mkdir(parents=True, exist_ok=True)

    temp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=path.parent, prefix=f".{filename}.", delete=False
        ) as handle:
            temp_path = handle.name
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_path, 0o644)
        os.replace(temp_path, path)
        temp_path = None
    except OSError as err:
        raise AttachmentStorageError("Failed to write attachment file") from err
    finally:
        if temp_path is not None:
            try:
                os.unlink(temp_path)
            except OSError:
                pass

    return str(path), len(data)


def resolve_stored_path(storage_path: str, root: Path | str | None = None) -> Path:
    """Resolve a stored attachment path and reject anything outside the root."""
    base = attachment_root(root)
    path = Path(storage_path)
    if not path.is_absolute():
        raise AttachmentStorageError("Attachment path must be absolute")
    if not _inside(base, path):
        raise AttachmentStorageError("Attachment path escapes the attachment root")
    return path


def read_attachment_file(
    storage_path: str,
    root: Path | str | None = None,
    max_bytes: int | None = None,
) -> bytes:
    """Read an attachment file after validating its path."""
    path = resolve_stored_path(storage_path, root)
    try:
        data = path.read_bytes()
    except OSError as err:
        raise AttachmentStorageError("Failed to read attachment file") from err
    if max_bytes is not None and len(data) > max_bytes:
        raise AttachmentStorageError("Attachment file is too large to read")
    return data


def delete_attachment_file(
    storage_path: str, root: Path | str | None = None
) -> bool:
    """Delete one attachment file, returning True when it no longer exists."""
    path = resolve_stored_path(storage_path, root)
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return True
    except OSError:
        logger.exception("Failed to delete chat attachment file %s", path)
        return False


def delete_attachment_dir(
    attachment_id: str, root: Path | str | None = None
) -> bool:
    """Delete an attachment directory, returning True when it no longer exists."""
    directory = attachment_dir(attachment_id, root)
    if not directory.exists():
        return True
    if not _inside(attachment_root(root), directory):
        raise AttachmentStorageError("Attachment directory escapes the attachment root")
    try:
        shutil.rmtree(directory)
        return True
    except FileNotFoundError:
        return True
    except OSError:
        logger.exception("Failed to delete chat attachment directory %s", directory)
        return False
