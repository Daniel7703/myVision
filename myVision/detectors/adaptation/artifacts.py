"""Storage, locking, publishing and invalidation of optimized artifacts.

Artifacts live under ``MODEL_CACHE_DIR/optimized/<fingerprint>/`` and nowhere
else, so the original model file and its directory are never written to. An
export is staged in a temporary directory, verified, and only then moved into
place, so a half-written artifact can never be mistaken for a cache hit.
"""

import json
import logging
import os
import re
import shutil
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from myVision.const import MODEL_CACHE_DIR
from myVision.detectors.adaptation.capabilities import BackendCapability
from myVision.util.file import FileLock
from myVision.util.path import (
    is_contained_in,
    safe_join,
    sanitize_contained_path,
)

logger = logging.getLogger(__name__)

OPTIMIZED_SUBDIR = "optimized"
IMPORTED_SUBDIR = "imported"
METADATA_FILE = "metadata.json"
LOCKS_SUBDIR = "locks"
STAGING_SUBDIR = ".staging"

# Tunables: both are safe to adjust without changing any specified behavior.
DEFAULT_MAX_TOTAL_BYTES = 10 * 1024 * 1024 * 1024
DEFAULT_LOCK_TIMEOUT_SECONDS = 60

# Seconds a staging directory may exist before it is treated as the leftover of
# an export that was abandoned. An export that ran out of time keeps running in
# its worker thread and can write into a staging directory that was already
# deleted, so the next export sweeps what such a worker left behind. Every
# export is bounded by a timeout far below this age.
DEFAULT_STALE_STAGING_SECONDS = 3600.0

_FINGERPRINT_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class ArtifactError(RuntimeError):
    """Raised when an artifact cannot be stored or published."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def model_id_for_path(path: str | None) -> str | None:
    """The id of the imported asset a model file belongs to, if it is one.

    Imported assets live in ``MODEL_CACHE_DIR/imported/<model_id>/``, so the
    first directory below that root identifies the asset an artifact was built
    for.
    """
    if not path:
        return None

    root = os.path.join(MODEL_CACHE_DIR, IMPORTED_SUBDIR)

    try:
        relative = os.path.relpath(os.path.realpath(path), os.path.realpath(root))
    except (OSError, ValueError):
        return None

    parts = relative.split(os.sep)

    if len(parts) < 2 or parts[0] in (".", ".."):
        return None

    return parts[0]


def _directory_size(path: Path) -> int:
    total = 0

    for root, _dirs, files in os.walk(path):
        for name in files:
            file_path = os.path.join(root, name)

            try:
                total += os.path.getsize(file_path)
            except OSError:
                continue

    return total


@dataclass(frozen=True)
class StoredArtifact:
    """A published artifact and the metadata recorded with it."""

    fingerprint: str
    directory: Path
    artifact_path: Path
    metadata: dict[str, Any]


class ArtifactStore:
    """The ``optimized`` directory of the model cache."""

    def __init__(
        self,
        root: str | Path | None = None,
        *,
        max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
        lock_timeout: int = DEFAULT_LOCK_TIMEOUT_SECONDS,
    ) -> None:
        self.root = Path(
            root
            if root is not None
            else os.path.join(MODEL_CACHE_DIR, OPTIMIZED_SUBDIR)
        )
        self.max_total_bytes = max_total_bytes
        self.lock_timeout = lock_timeout

    # paths

    def artifact_dir(self, fingerprint: str) -> Path:
        """The directory one artifact is published into."""
        if not _FINGERPRINT_PATTERN.fullmatch(fingerprint):
            raise ArtifactError(f"'{fingerprint}' is not an artifact fingerprint")

        return self.root / fingerprint

    def artifact_file(
        self, fingerprint: str, capability: BackendCapability, source_path: str
    ) -> Path:
        """Where the artifact file of a backend sits inside its directory."""
        stem = os.path.splitext(os.path.basename(source_path))[0] or "model"
        name = f"{stem}{capability.artifact_extension}"
        relative = safe_join(capability.artifact_subdir, name)

        if relative is None:
            raise ArtifactError(
                f"'{capability.artifact_subdir}' is not a usable artifact subdirectory"
            )

        return self.artifact_dir(fingerprint) / relative

    def lock_path(self, fingerprint: str) -> Path:
        return self.root / LOCKS_SUBDIR / f"{fingerprint}.lock"

    def new_staging_dir(self, fingerprint: str) -> Path:
        """A private directory an export writes into before it is published."""
        self.sweep_staging()
        staging = (
            self.root
            / STAGING_SUBDIR
            / f"{fingerprint}-{os.getpid()}-{uuid.uuid4().hex}"
        )
        staging.mkdir(parents=True, exist_ok=True)
        return staging

    # metadata

    def read_metadata(self, fingerprint: str) -> dict[str, Any] | None:
        """The metadata of a published artifact, or None when unreadable."""
        metadata_path = self.artifact_dir(fingerprint) / METADATA_FILE

        try:
            with open(metadata_path, encoding="utf-8") as metadata_file:
                metadata = json.load(metadata_file)
        except (OSError, ValueError):
            return None

        return metadata if isinstance(metadata, dict) else None

    def validate(
        self,
        fingerprint: str,
        capability: BackendCapability,
        source_digest: str,
    ) -> tuple[StoredArtifact | None, str]:
        """Check that a published artifact may be used for this model.

        Args:
            fingerprint: The fingerprint the artifact must have been built for
            capability: The backend that must own the artifact
            source_digest: The digest of the original model the artifact must
                have been built from

        Returns:
            The stored artifact, or None and the reason it cannot be used
        """
        directory = self.artifact_dir(fingerprint)

        if not directory.is_dir() or directory.is_symlink():
            return None, "no artifact is cached for this model and backend"

        metadata = self.read_metadata(fingerprint)

        if metadata is None:
            return None, "the cached artifact has no readable metadata"

        if metadata.get("fingerprint") != fingerprint:
            return None, "the cached artifact was built for a different fingerprint"

        if metadata.get("backend") != capability.key:
            return (
                None,
                f"the cached artifact belongs to {metadata.get('backend')}, "
                f"not {capability.key}",
            )

        source = metadata.get("source_model")

        if not isinstance(source, dict) or source.get("digest") != source_digest:
            return None, "the cached artifact was built from different model content"

        verification = metadata.get("verification")

        if not isinstance(verification, dict) or verification.get("passed") is not True:
            return None, "the cached artifact did not pass equivalence verification"

        relative = str(metadata.get("artifact_file", ""))

        if not relative or os.path.isabs(relative):
            return None, "the cached artifact metadata names an unusable file"

        # the recorded name is relative to the artifact directory, so it is
        # joined onto it before the containment check
        contained = sanitize_contained_path(
            os.path.join(str(directory), relative), str(directory)
        )

        if contained is None:
            return None, "the cached artifact metadata names an unusable file"

        artifact_path = Path(contained)

        if not artifact_path.is_file():
            return None, "the cached artifact file is missing"

        return (
            StoredArtifact(
                fingerprint=fingerprint,
                directory=directory,
                artifact_path=artifact_path,
                metadata=metadata,
            ),
            "",
        )

    def touch(self, fingerprint: str) -> None:
        """Record that an artifact was just used, for last-used cleanup."""
        metadata = self.read_metadata(fingerprint)

        if metadata is None:
            return

        metadata["last_used_at"] = _now()

        try:
            self._write_metadata(self.artifact_dir(fingerprint), metadata)
        except OSError:
            logger.debug("Unable to update the last used time of %s", fingerprint)

    def _write_metadata(self, directory: Path, metadata: Mapping[str, Any]) -> None:
        temporary = directory / f"{METADATA_FILE}.tmp"

        with open(temporary, "w", encoding="utf-8") as metadata_file:
            json.dump(metadata, metadata_file, indent=2, sort_keys=True)
            metadata_file.flush()
            os.fsync(metadata_file.fileno())

        os.replace(temporary, directory / METADATA_FILE)

    # locking

    def acquire(self, fingerprint: str, timeout: int | None = None) -> FileLock | None:
        """Take the cross-process export lock, or None when the wait ran out."""
        lock = FileLock(
            self.lock_path(fingerprint),
            timeout=self.lock_timeout if timeout is None else timeout,
            poll_interval=0.5,
            stale_timeout=3600,
        )

        if lock.acquire():
            return lock

        return None

    # publishing

    def publish(
        self,
        fingerprint: str,
        staging: Path,
        artifact_path: Path,
        metadata: Mapping[str, Any],
    ) -> StoredArtifact:
        """Move a verified staging directory into place atomically.

        Args:
            fingerprint: The fingerprint the artifact was built for
            staging: The staging directory the export wrote into
            artifact_path: The artifact file inside the staging directory
            metadata: The metadata to record, which must already describe the
                artifact relative to the published directory

        Returns:
            The published artifact
        """
        if not artifact_path.is_file():
            raise ArtifactError(f"the export did not produce {artifact_path.name}")

        relative = os.path.relpath(artifact_path, staging)

        if not is_contained_in(os.path.join(str(staging), relative), str(staging)):
            raise ArtifactError("the artifact file is outside the staging directory")

        payload = dict(metadata)
        payload["artifact_file"] = relative
        payload["size_bytes"] = _directory_size(staging)
        payload.setdefault("created_at", _now())
        payload["last_used_at"] = _now()
        self._write_metadata(staging, payload)

        target = self.artifact_dir(fingerprint)

        if target.exists() or target.is_symlink():
            self.discard(fingerprint, reason="replacing a stale artifact")

        target.parent.mkdir(parents=True, exist_ok=True)

        try:
            os.replace(staging, target)
        except OSError as err:
            raise ArtifactError(f"unable to publish the artifact: {err}") from err

        return StoredArtifact(
            fingerprint=fingerprint,
            directory=target,
            artifact_path=target / relative,
            metadata=payload,
        )

    def discard(self, fingerprint: str, reason: str) -> None:
        """Delete a published artifact directory."""
        directory = self.artifact_dir(fingerprint)

        if not directory.exists() and not directory.is_symlink():
            return

        logger.info("Discarding optimized artifact %s: %s", fingerprint, reason)

        try:
            if directory.is_symlink() or directory.is_file():
                directory.unlink()
            else:
                shutil.rmtree(directory)
        except OSError:
            logger.exception("Unable to discard optimized artifact %s", fingerprint)

    def discard_staging(self, staging: Path) -> None:
        """Delete a staging directory, leaving nothing behind on failure."""
        try:
            shutil.rmtree(staging, ignore_errors=True)
        except OSError:
            logger.debug("Unable to remove the staging directory %s", staging)

    def sweep_staging(
        self, max_age_seconds: float = DEFAULT_STALE_STAGING_SECONDS
    ) -> list[str]:
        """Delete staging directories an abandoned export left behind.

        Args:
            max_age_seconds: How long a staging directory may exist before it
                is treated as the leftover of an export nobody waits for

        Returns:
            The names of the staging directories that were deleted
        """
        try:
            entries = list(os.scandir(self.root / STAGING_SUBDIR))
        except OSError:
            return []

        deadline = time.time() - max_age_seconds
        removed: list[str] = []

        for entry in entries:
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue

                if entry.stat().st_mtime > deadline:
                    continue
            except OSError:
                continue

            shutil.rmtree(entry.path, ignore_errors=True)
            removed.append(entry.name)

        if removed:
            logger.info("Removed %d abandoned export staging directories", len(removed))

        return removed

    # invalidation and cleanup

    def list_fingerprints(self) -> list[str]:
        """Every published artifact directory."""
        try:
            entries = os.listdir(self.root)
        except OSError:
            return []

        return sorted(
            entry
            for entry in entries
            if _FINGERPRINT_PATTERN.fullmatch(entry) and (self.root / entry).is_dir()
        )

    def find_for_source(
        self,
        *,
        source_path: str | None = None,
        source_digest: str | None = None,
        model_id: str | None = None,
    ) -> list[str]:
        """Fingerprints of artifacts built from a given original model."""
        matches: list[str] = []

        for fingerprint in self.list_fingerprints():
            metadata = self.read_metadata(fingerprint)

            if metadata is None:
                continue

            source = metadata.get("source_model")

            if not isinstance(source, dict):
                continue

            if model_id is not None and source.get("model_id") == model_id:
                matches.append(fingerprint)
                continue

            if (
                source_path is not None
                and source.get("path") == source_path
                and (source_digest is None or source.get("digest") == source_digest)
            ):
                matches.append(fingerprint)
                continue

            # model content identifies a model on its own, so a digest alone
            # selects the artifacts built from it when nothing else is named
            if (
                model_id is None
                and source_path is None
                and source_digest is not None
                and source.get("digest") == source_digest
            ):
                matches.append(fingerprint)

        return matches

    def remove_for_source(
        self,
        *,
        source_path: str | None = None,
        source_digest: str | None = None,
        model_id: str | None = None,
    ) -> list[str]:
        """Delete every artifact built from a given original model."""
        removed = self.find_for_source(
            source_path=source_path,
            source_digest=source_digest,
            model_id=model_id,
        )

        for fingerprint in removed:
            self.discard(fingerprint, reason="the original model was deleted")

        return removed

    def enforce_size_cap(self, protect: tuple[str, ...] = ()) -> list[str]:
        """Delete least recently used artifacts until the total fits the cap.

        Args:
            protect: Fingerprints that must not be evicted, such as the
                artifact that was just published

        Returns:
            The fingerprints that were evicted
        """
        entries: list[tuple[float, int, str]] = []

        for fingerprint in self.list_fingerprints():
            directory = self.artifact_dir(fingerprint)
            metadata = self.read_metadata(fingerprint) or {}
            last_used = metadata.get("last_used_at")

            try:
                timestamp = (
                    datetime.fromisoformat(last_used).timestamp()
                    if isinstance(last_used, str)
                    else directory.stat().st_mtime
                )
            except (ValueError, OSError):
                timestamp = time.time()

            entries.append((timestamp, _directory_size(directory), fingerprint))

        total = sum(size for _timestamp, size, _fingerprint in entries)

        if total <= self.max_total_bytes:
            return []

        evicted: list[str] = []

        for _timestamp, size, fingerprint in sorted(entries):
            if total <= self.max_total_bytes:
                break

            if fingerprint in protect:
                continue

            self.discard(fingerprint, reason="the optimized artifact cache is full")
            total -= size
            evicted.append(fingerprint)

        return evicted
