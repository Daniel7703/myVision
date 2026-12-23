"""Expiration and cleanup for chat artifacts."""

import logging
import time
from datetime import UTC, datetime

from myVision.chat_artifacts.store import artifact_root, delete_artifact_file
from myVision.models import ChatArtifact

logger = logging.getLogger(__name__)

ORPHAN_AGE_SECONDS = 24 * 60 * 60


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def purge_expired_for_conversation(
    conversation_id: str, *, root: str | None = None, now: datetime | None = None
) -> int:
    """Delete expired artifact rows and files for one conversation."""
    cutoff = now or _now()
    artifacts = list(
        ChatArtifact.select().where(
            (ChatArtifact.conversation_id == conversation_id)
            & (ChatArtifact.expires_at.is_null(False))
            & (ChatArtifact.expires_at < cutoff)
        )
    )
    if not artifacts:
        return 0

    ChatArtifact.delete().where(
        ChatArtifact.id.in_([artifact.id for artifact in artifacts])
    ).execute()

    for artifact in artifacts:
        if not artifact.storage_path:
            continue
        delete_artifact_file(artifact.storage_path, root)

    return len(artifacts)


def purge_expired(*, root: str | None = None, now: datetime | None = None) -> int:
    """Delete every expired artifact row and file."""
    cutoff = now or _now()
    artifacts = list(
        ChatArtifact.select().where(
            (ChatArtifact.expires_at.is_null(False))
            & (ChatArtifact.expires_at < cutoff)
        )
    )
    if not artifacts:
        return 0

    ChatArtifact.delete().where(
        ChatArtifact.id.in_([artifact.id for artifact in artifacts])
    ).execute()

    for artifact in artifacts:
        if not artifact.storage_path:
            continue
        delete_artifact_file(artifact.storage_path, root)

    return len(artifacts)


def purge_orphan_files(
    *,
    root: str | None = None,
    older_than_seconds: int = ORPHAN_AGE_SECONDS,
    now: float | None = None,
) -> int:
    """Delete files under the artifact root that no registry row references."""
    base = artifact_root(root)
    if not base.exists():
        return 0

    cutoff = (now if now is not None else time.time()) - older_than_seconds
    referenced = {
        row.storage_path
        for row in ChatArtifact.select(ChatArtifact.storage_path).where(
            ChatArtifact.storage_path != ""
        )
    }

    removed = 0
    for path in base.rglob("*"):
        if not path.is_file():
            continue
        try:
            if path.stat().st_mtime > cutoff:
                continue
        except OSError:
            continue
        if str(path) in referenced:
            continue
        try:
            path.unlink()
            removed += 1
        except OSError:
            logger.exception("Failed to delete orphan chat artifact file %s", path)

    for directory in sorted(
        base.rglob("*"), key=lambda item: len(item.parts), reverse=True
    ):
        if not directory.is_dir():
            continue
        try:
            if directory.stat().st_mtime > cutoff:
                continue
            directory.rmdir()
        except OSError:
            pass

    return removed


def cleanup_on_startup(*, root: str | None = None) -> tuple[int, int]:
    """Purge expired artifacts and stale orphan files."""
    expired = purge_expired(root=root)
    orphans = purge_orphan_files(root=root)
    if expired or orphans:
        logger.info(
            "Cleaned up %s expired and %s orphan chat artifact files",
            expired,
            orphans,
        )
    return expired, orphans


def delete_artifact_record(artifact_id: str, *, root: str | None = None) -> bool:
    """Delete one artifact row and its file, returning False when absent."""
    artifact = ChatArtifact.get_or_none(ChatArtifact.id == artifact_id)
    if artifact is None:
        return False

    ChatArtifact.delete().where(ChatArtifact.id == artifact_id).execute()
    if artifact.storage_path:
        delete_artifact_file(artifact.storage_path, root)
    return True


def delete_conversation_artifact_records(conversation_id: str) -> list[str]:
    """Delete artifact rows for a conversation and return their file paths.

    Files are removed by the caller after the surrounding transaction commits.
    """
    artifacts = list(
        ChatArtifact.select().where(ChatArtifact.conversation_id == conversation_id)
    )
    if not artifacts:
        return []

    ChatArtifact.delete().where(
        ChatArtifact.conversation_id == conversation_id
    ).execute()
    return [artifact.storage_path for artifact in artifacts if artifact.storage_path]
