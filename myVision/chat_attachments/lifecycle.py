"""Expiration and cleanup for chat attachment files."""

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from myVision.chat_attachments.store import (
    attachment_root,
    delete_attachment_dir,
)
from myVision.models import ChatAttachment

logger = logging.getLogger(__name__)

PENDING_TTL_HOURS = 24
ORPHAN_AGE_SECONDS = 24 * 60 * 60

_LIFECYCLE_LOCK = threading.RLock()
_ACTIVE_IDS_LOCK = threading.Lock()
_ACTIVE_IDS: dict[str, int] = {}


@contextmanager
def attachment_lifecycle_lock() -> Iterator[None]:
    """Serialize lifecycle mutations that inspect and delete the same files."""
    with _LIFECYCLE_LOCK:
        yield


@contextmanager
def attachment_in_flight(*attachment_ids: str) -> Iterator[None]:
    """Protect attachment ids from cleanup while upload or binding is running."""
    ids = [attachment_id for attachment_id in attachment_ids if attachment_id]
    if not ids:
        yield
        return
    with _ACTIVE_IDS_LOCK:
        for attachment_id in ids:
            _ACTIVE_IDS[attachment_id] = _ACTIVE_IDS.get(attachment_id, 0) + 1
    try:
        yield
    finally:
        with _ACTIVE_IDS_LOCK:
            for attachment_id in ids:
                count = _ACTIVE_IDS.get(attachment_id, 0)
                if count <= 1:
                    _ACTIVE_IDS.pop(attachment_id, None)
                else:
                    _ACTIVE_IDS[attachment_id] = count - 1


def _active_attachment_ids() -> set[str]:
    with _ACTIVE_IDS_LOCK:
        return set(_ACTIVE_IDS)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _model_is_bound() -> bool:
    database = ChatAttachment._meta.database
    if database is None:
        return False
    try:
        return ChatAttachment._meta.table_name in database.get_tables()
    except Exception:
        return False


def pending_expires_at(now: datetime | None = None) -> datetime:
    """Return the expiration time for a newly uploaded pending attachment."""
    return (now or _now()) + timedelta(hours=PENDING_TTL_HOURS)


def purge_expired_pending(
    *, root: str | None = None, now: datetime | None = None
) -> int:
    """Delete expired pending attachment rows and their files."""
    if not _model_is_bound():
        return 0

    cutoff = now or _now()
    with attachment_lifecycle_lock():
        attachments = list(
            ChatAttachment.select().where(
                (ChatAttachment.status == "pending")
                & (ChatAttachment.expires_at.is_null(False))
                & (ChatAttachment.expires_at < cutoff)
            )
        )
        if not attachments:
            return 0

        active = _active_attachment_ids()
        removed = 0
        for attachment in attachments:
            if attachment.id in active:
                continue
            try:
                ChatAttachment.delete().where(
                    ChatAttachment.id == attachment.id
                ).execute()
            except Exception:
                logger.exception(
                    "Failed to delete expired chat attachment record %s",
                    attachment.id,
                )
                continue
            try:
                delete_attachment_dir(attachment.id, root)
            except Exception:
                logger.exception(
                    "Failed to delete expired chat attachment files %s",
                    attachment.id,
                )
            removed += 1

        return removed


def purge_orphan_files(
    *,
    root: str | None = None,
    older_than_seconds: int = ORPHAN_AGE_SECONDS,
    now: float | None = None,
) -> int:
    """Delete attachment directories that no registry row references."""
    if not _model_is_bound():
        return 0

    base = attachment_root(root)
    if not base.exists():
        return 0

    cutoff = (now if now is not None else time.time()) - older_than_seconds
    removed = 0
    with attachment_lifecycle_lock():
        referenced = {
            attachment.id for attachment in ChatAttachment.select(ChatAttachment.id)
        }
        active = _active_attachment_ids()
        for directory in base.iterdir():
            if (
                not directory.is_dir()
                or directory.name in referenced
                or directory.name in active
            ):
                continue
            try:
                if directory.stat().st_mtime > cutoff:
                    continue
                if delete_attachment_dir(directory.name, root):
                    removed += 1
            except OSError:
                logger.exception(
                    "Failed to delete orphan chat attachment directory %s", directory
                )
            except Exception:
                logger.exception(
                    "Failed to inspect orphan chat attachment directory %s", directory
                )

    return removed


def cleanup_on_startup(*, root: str | None = None) -> tuple[int, int]:
    """Purge expired pending attachments and stale orphan files."""
    expired = purge_expired_pending(root=root)
    orphans = purge_orphan_files(root=root)
    if expired or orphans:
        logger.info(
            "Cleaned up %s expired and %s orphan chat attachment files",
            expired,
            orphans,
        )
    return expired, orphans


class ChatAttachmentMaintenance:
    """Periodically purge expired pending attachments and orphan directories."""

    def __init__(
        self,
        interval_seconds: float,
        *,
        stop_event: threading.Event | None = None,
        root: str | Path | None = None,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be greater than 0")
        self.interval_seconds = float(interval_seconds)
        self._stop_event = stop_event if stop_event is not None else threading.Event()
        self._owns_stop_event = stop_event is None
        self.root = str(root) if root is not None else None
        self._thread: threading.Thread | None = None
        self._run_lock = threading.Lock()

    @property
    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def run_once(self) -> tuple[int, int]:
        """Run one cleanup cycle, isolating failures from the maintenance loop."""
        if not self._run_lock.acquire(blocking=False):
            logger.debug("Chat attachment maintenance already running; skipping cycle")
            return 0, 0
        try:
            expired = purge_expired_pending(root=self.root)
            orphans = purge_orphan_files(root=self.root)
            logger.info(
                "Chat attachment maintenance cleaned %s expired pending attachments and %s orphan directories",
                expired,
                orphans,
            )
            return expired, orphans
        except Exception:
            logger.exception(
                "Chat attachment maintenance failed; will retry next interval"
            )
            return 0, 0
        finally:
            self._run_lock.release()

    def _run(self) -> None:
        while not self._stop_event.is_set():
            if self._stop_event.wait(self.interval_seconds):
                break
            if self._stop_event.is_set():
                break
            self.run_once()
        logger.info("Chat attachment maintenance stopped")

    def start(self) -> None:
        if self.is_alive:
            return
        logger.info(
            "Starting chat attachment maintenance every %.0f seconds",
            self.interval_seconds,
        )
        self._thread = threading.Thread(
            target=self._run,
            name="chat-attachment-maintenance",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        if self._owns_stop_event:
            self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
            if thread.is_alive():
                logger.warning(
                    "Chat attachment maintenance did not stop within %.1fs", timeout
                )


def delete_conversation_attachment_records(conversation_id: str) -> list[str]:
    """Delete attachment rows for a conversation and return their ids.

    Files are removed by the caller after the surrounding transaction commits.
    """
    if not _model_is_bound():
        return []

    with attachment_lifecycle_lock():
        attachments = list(
            ChatAttachment.select().where(
                ChatAttachment.conversation_id == conversation_id
            )
        )
        if not attachments:
            return []

        ChatAttachment.delete().where(
            ChatAttachment.conversation_id == conversation_id
        ).execute()
        return [attachment.id for attachment in attachments]


def delete_attachment_files(
    attachment_ids: list[str], *, root: str | None = None
) -> None:
    """Remove attachment directories for the given ids."""
    for attachment_id in attachment_ids:
        try:
            delete_attachment_dir(attachment_id, root)
        except Exception:
            logger.exception("Failed to delete chat attachment %s", attachment_id)


def delete_conversation_attachments(
    conversation_id: str, *, root: str | None = None
) -> int:
    """Delete attachment rows and files for one conversation immediately."""
    attachment_ids = delete_conversation_attachment_records(conversation_id)
    delete_attachment_files(attachment_ids, root=root)
    return len(attachment_ids)
