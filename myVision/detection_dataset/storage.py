"""Controlled storage for detection datasets.

Every dataset file lives under one controlled root below the configuration
directory. The helpers here are the only place that turns a caller supplied
value into a path inside that root, so the traversal, absolute path and
symbolic link rules are enforced in one place.
"""

import hashlib
import os
import re
import shutil
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from myVision.const import CONFIG_DIR
from myVision.util.path import is_contained_in, sanitize_path_component

# Overridable so tests never touch the real configuration directory.
DATASET_DIR_ENV_VAR = "DETECTION_DATASET_DIR"

IMAGES_SUBDIR = "images"
DATASETS_SUBDIR = "datasets"
EXPORTS_SUBDIR = "exports"

DATASET_FILE = "dataset.json"
VERSIONS_SUBDIR = "versions"

ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")

# Only still images a browser can display are accepted for annotation.
ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
ALLOWED_IMAGE_CONTENT_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
}

READ_CHUNK_SIZE = 1024 * 1024


class DatasetStorageError(ValueError):
    """A dataset storage error that can be shown to the user."""

    status_code = 400

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)

        if status_code is not None:
            self.status_code = status_code

        self.details = details or {}


class DatasetNotFound(DatasetStorageError):
    status_code = 404


class DatasetConflict(DatasetStorageError):
    status_code = 409


class DatasetQuotaExceeded(DatasetStorageError):
    status_code = 413


def dataset_root() -> str:
    """The controlled root of the dataset storage."""
    override = os.environ.get(DATASET_DIR_ENV_VAR)

    if override:
        return os.path.abspath(override)

    return os.path.join(CONFIG_DIR, "detection_datasets")


def images_root() -> str:
    """Directory that holds content addressed image blobs."""
    return os.path.join(dataset_root(), IMAGES_SUBDIR)


def datasets_root() -> str:
    """Directory that holds one sub directory per dataset."""
    return os.path.join(dataset_root(), DATASETS_SUBDIR)


def exports_root() -> str:
    """Directory that holds dataset exports."""
    return os.path.join(dataset_root(), EXPORTS_SUBDIR)


def ensure_layout() -> str:
    """Create the controlled layout and return the root."""
    root = dataset_root()

    for directory in (root, images_root(), datasets_root(), exports_root()):
        try:
            os.makedirs(directory, exist_ok=True)
        except OSError as err:
            raise DatasetStorageError(
                "Unable to create the dataset storage directory.", status_code=500
            ) from err

    return root


def safe_child(base: str, *parts: str | None) -> str:
    """Join untrusted components beneath a trusted base directory.

    Args:
        base: Trusted directory the result must stay inside of
        parts: Untrusted values, each becoming exactly one path component

    Returns:
        The joined path inside base.

    Raises:
        DatasetStorageError: If a component is unusable or escapes base.
    """
    components: list[str] = []

    for part in parts:
        if part is None:
            raise DatasetStorageError("Invalid path component.")

        if os.path.isabs(part) or "/" in part or "\\" in part or part in (".", ".."):
            raise DatasetStorageError(
                "Invalid path: path separators, absolute paths and relative "
                "components are not allowed."
            )

        component = sanitize_path_component(part)

        if component is None or component != part:
            raise DatasetStorageError("Invalid path component.")

        components.append(component)

    joined = os.path.normpath(os.path.join(base, *components))

    if not is_contained_in(joined, os.path.normpath(base)):
        raise DatasetStorageError("Invalid path: it leaves the controlled directory.")

    return joined


def require_real_child(base: str, path: str) -> str:
    """Resolve a path that must still sit inside base after following links.

    Args:
        base: Trusted directory the resolved path must stay inside of
        path: Path produced by :func:`safe_child`

    Returns:
        The resolved real path.

    Raises:
        DatasetStorageError: If the path is a symbolic link or leaves base.
    """
    real_base = os.path.realpath(base)

    if os.path.islink(path):
        raise DatasetStorageError(
            "Symbolic links are not allowed in the dataset storage."
        )

    resolved = os.path.realpath(path)

    if not is_contained_in(resolved, real_base):
        raise DatasetStorageError(
            "The path leaves the controlled dataset storage directory."
        )

    return resolved


def sha256_bytes(data: bytes) -> str:
    """Return the hex sha256 digest of a byte string."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str) -> str:
    """Return the hex sha256 digest of a file."""
    digest = hashlib.sha256()

    with open(path, "rb") as handle:
        while chunk := handle.read(READ_CHUNK_SIZE):
            digest.update(chunk)

    return digest.hexdigest()


def directory_size(path: str) -> int:
    """Return the total size of the regular files below a directory."""
    total = 0

    for current, _directories, files in os.walk(path):
        for name in files:
            candidate = os.path.join(current, name)

            try:
                if os.path.islink(candidate):
                    continue

                total += os.path.getsize(candidate)
            except OSError:
                continue

    return total


def check_quota(
    current_bytes: int, added_bytes: int, limit_bytes: int, label: str
) -> None:
    """Reject an operation that would push a directory past its quota.

    Args:
        current_bytes: Bytes currently used
        added_bytes: Bytes the operation would add
        limit_bytes: Configured maximum
        label: Human readable name of the limited resource

    Raises:
        DatasetQuotaExceeded: If the operation does not fit.
    """
    projected = current_bytes + added_bytes

    if projected > limit_bytes:
        raise DatasetQuotaExceeded(
            f"The {label} limit would be exceeded: {projected} bytes are needed "
            f"but the limit is {limit_bytes} bytes and {current_bytes} bytes are "
            "already in use."
        )


@dataclass(frozen=True)
class StoredFile:
    """A file that was written into the controlled storage."""

    path: str
    size: int
    sha256: str


def write_bytes_atomically(path: str, data: bytes, *, max_bytes: int) -> StoredFile:
    """Write bytes to a controlled path without ever leaving a partial file.

    Args:
        path: Destination path, already validated to sit inside the storage
        data: Bytes to write
        max_bytes: Single file size limit

    Returns:
        The stored file description.

    Raises:
        DatasetQuotaExceeded: If the file is larger than max_bytes.
        DatasetStorageError: If the file cannot be written.
    """
    size = len(data)

    if size > max_bytes:
        raise DatasetQuotaExceeded(
            f"The file is {size} bytes, which exceeds the single file limit of "
            f"{max_bytes} bytes."
        )

    parent = os.path.dirname(path)

    try:
        os.makedirs(parent, exist_ok=True)
    except OSError as err:
        raise DatasetStorageError(
            "Unable to create the dataset storage directory.", status_code=500
        ) from err

    handle = None
    temp_path = ""

    try:
        descriptor, temp_path = tempfile.mkstemp(prefix=".write-", dir=parent)
        handle = os.fdopen(descriptor, "wb")
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        handle = None
        os.replace(temp_path, path)
    except OSError as err:
        if handle is not None:
            handle.close()

        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)

        raise DatasetStorageError(
            "Unable to write into the dataset storage directory.", status_code=500
        ) from err

    return StoredFile(path=path, size=size, sha256=sha256_bytes(data))


def remove_tree(path: str) -> None:
    """Remove a directory inside the controlled storage, ignoring absence."""
    shutil.rmtree(path, ignore_errors=True)


def remove_file(path: str) -> None:
    """Remove a file inside the controlled storage, ignoring absence."""
    try:
        os.unlink(path)
    except FileNotFoundError:
        return
    except OSError as err:
        raise DatasetStorageError(
            "Unable to remove a file from the dataset storage.", status_code=500
        ) from err


def iter_child_directories(base: str) -> Iterable[str]:
    """Yield the real sub directories of a controlled directory."""
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return

    for name in names:
        if name.startswith("."):
            continue

        candidate = os.path.join(base, name)

        if os.path.isdir(candidate) and not os.path.islink(candidate):
            yield candidate
