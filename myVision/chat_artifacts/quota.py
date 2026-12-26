"""Per-conversation quota checks and write serialization for chat artifacts."""

import logging
import threading
from typing import Any, cast

from peewee import fn

from myVision.models import ChatArtifact

logger = logging.getLogger(__name__)

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


class ArtifactQuotaError(Exception):
    """A conversation cannot store another artifact."""


def conversation_lock(conversation_id: str) -> threading.Lock:
    """Return the process-wide lock that serializes writes for a conversation."""
    with _locks_guard:
        lock = _locks.get(conversation_id)
        if lock is None:
            lock = threading.Lock()
            _locks[conversation_id] = lock
        return lock


def check_quota(
    conversation_id: str,
    incoming_bytes: int,
    max_per_conversation: int,
    max_total_mb: int,
) -> None:
    """Raise ArtifactQuotaError when one more artifact would exceed the quota."""
    # .dicts() yields mapping rows, which the peewee stubs do not model
    row = cast(
        dict[str, Any],
        (
            ChatArtifact.select(
                fn.COUNT(ChatArtifact.id).alias("count"),
                fn.COALESCE(fn.SUM(ChatArtifact.size_bytes), 0).alias("total"),
            )
            .where(ChatArtifact.conversation_id == conversation_id)
            .dicts()
            .get()
        ),
    )
    count = int(row["count"] or 0)
    total_bytes = int(row["total"] or 0)

    if count >= max_per_conversation:
        raise ArtifactQuotaError("Artifact count limit reached")

    if total_bytes + incoming_bytes > max_total_mb * 1024 * 1024:
        raise ArtifactQuotaError("Artifact size limit reached")


def check_count_quota(conversation_id: str, max_per_conversation: int) -> None:
    """Raise ArtifactQuotaError when too many artifacts already exist."""
    count = (
        ChatArtifact.select(fn.COUNT(ChatArtifact.id))
        .where(ChatArtifact.conversation_id == conversation_id)
        .scalar()
        or 0
    )

    if int(count) >= max_per_conversation:
        raise ArtifactQuotaError("Artifact count limit reached")
