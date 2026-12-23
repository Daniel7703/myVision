"""Store chat artifact files inside the configured artifact root.

Paths are built from server-generated identifiers only. Every path that comes
back from the database is checked against the artifact root before it is read
or deleted, so a tampered row cannot escape the directory.
"""

import logging
import os
import re
import tempfile
from pathlib import Path

from myVision.const import CHAT_ARTIFACTS_DIR

logger = logging.getLogger(__name__)

ARTIFACT_ROOT = Path(CHAT_ARTIFACTS_DIR)
_IDENTIFIER_PATTERN = re.compile(r"^[a-zA-Z0-9_-]+$")
_EXTENSION_PATTERN = re.compile(r"^[a-zA-Z0-9]{1,10}$")


class ArtifactStorageError(Exception):
    """A chat artifact path is invalid or cannot be written."""


def artifact_root(root: Path | str | None = None) -> Path:
    """Return the artifact root, resolving the configured default when omitted."""
    return Path(root) if root is not None else ARTIFACT_ROOT


def _validate_identifier(value: str, label: str) -> str:
    if not value or not _IDENTIFIER_PATTERN.match(value):
        raise ArtifactStorageError(f"Invalid {label}")
    return value


def _validate_extension(extension: str) -> str:
    extension = extension.lstrip(".")
    if not extension or not _EXTENSION_PATTERN.match(extension):
        raise ArtifactStorageError("Invalid artifact extension")
    return extension


def _inside(root: Path, path: Path) -> bool:
    """Return True when path resolves inside root, following symlinks."""
    try:
        root_resolved = root.resolve()
        path_resolved = path.resolve()
        path_resolved.relative_to(root_resolved)
        return True
    except (OSError, ValueError):
        return False


def artifact_dir(conversation_id: str, root: Path | str | None = None) -> Path:
    """Return the directory that holds one conversation's artifacts."""
    base = artifact_root(root)
    _validate_identifier(conversation_id, "conversation id")
    directory = base / conversation_id
    if not _inside(base, directory):
        raise ArtifactStorageError("Artifact directory escapes the artifact root")
    return directory


def artifact_path(
    conversation_id: str,
    artifact_id: str,
    extension: str,
    root: Path | str | None = None,
) -> Path:
    """Return the storage path for one artifact."""
    directory = artifact_dir(conversation_id, root)
    _validate_identifier(artifact_id, "artifact id")
    extension = _validate_extension(extension)
    path = directory / f"{artifact_id}.{extension}"
    if not _inside(directory, path):
        raise ArtifactStorageError("Artifact path escapes the conversation directory")
    return path


def write_artifact(
    conversation_id: str,
    artifact_id: str,
    extension: str,
    data: bytes,
    root: Path | str | None = None,
) -> tuple[str, int]:
    """Write an artifact atomically and return its path and byte size.

    The temporary file lives in the destination directory so os.replace stays
    atomic. A failure removes the temporary file and leaves no partial artifact.
    """
    path = artifact_path(conversation_id, artifact_id, extension, root)
    path.parent.mkdir(parents=True, exist_ok=True)

    temp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=path.parent, prefix=f".{artifact_id}.", delete=False
        ) as handle:
            temp_path = handle.name
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_path, 0o644)
        os.replace(temp_path, path)
        temp_path = None
    except OSError as err:
        raise ArtifactStorageError("Failed to write artifact file") from err
    finally:
        if temp_path is not None:
            try:
                os.unlink(temp_path)
            except OSError:
                pass

    return str(path), len(data)


def resolve_stored_path(storage_path: str, root: Path | str | None = None) -> Path:
    """Resolve a stored path and reject anything outside the artifact root."""
    base = artifact_root(root)
    path = Path(storage_path)
    if not path.is_absolute():
        raise ArtifactStorageError("Artifact path must be absolute")
    if not _inside(base, path):
        raise ArtifactStorageError("Artifact path escapes the artifact root")
    return path


def read_artifact(
    storage_path: str, root: Path | str | None = None, max_bytes: int | None = None
) -> bytes:
    """Read an artifact after validating its path against the artifact root."""
    path = resolve_stored_path(storage_path, root)
    try:
        data = path.read_bytes()
    except OSError as err:
        raise ArtifactStorageError("Failed to read artifact file") from err
    if max_bytes is not None and len(data) > max_bytes:
        raise ArtifactStorageError("Artifact file is too large to read")
    return data


def delete_artifact_file(storage_path: str, root: Path | str | None = None) -> bool:
    """Delete an artifact file, returning True when it no longer exists."""
    path = resolve_stored_path(storage_path, root)
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return True
    except OSError:
        logger.exception("Failed to delete chat artifact file %s", path)
        return False
