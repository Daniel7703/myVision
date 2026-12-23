"""Thinking blocks for chat runs: the block model, its stream chunks, a
recorder and storage."""

import contextlib
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from peewee import fn
from playhouse.sqliteq import SqliteQueueDatabase

from myVision.models import ChatTraceBlock

logger = logging.getLogger(__name__)

# The fixed set of block kinds. Clients ignore or degrade blocks of any other
# kind, so the server only ever produces these.
TRACE_BLOCK_KINDS = (
    "plan",
    "step",
    "thought",
    "tool",
    "observation",
    "memory",
    "skill",
    "verify",
    "error",
)

TRACE_BLOCK_STATUSES = ("running", "complete", "failed")

# What an unknown kind degrades to, so a block from a newer agent never
# breaks a run or a client that only knows the fixed set.
FALLBACK_BLOCK_KIND = "thought"

# The chunk types that carry blocks in the chat response stream. The existing
# chunks keep their meaning; these three are additive.
TRACE_CHUNK_TYPES = ("trace", "trace_delta", "trace_end")


def _utc_now() -> datetime:
    """Return the current UTC time without a timezone, as the columns store it."""
    return datetime.now(UTC).replace(tzinfo=None)


def normalize_kind(kind: str) -> str:
    """Return a kind from the fixed set, degrading anything else.

    Args:
        kind: The kind as the caller produced it.

    Returns:
        The kind itself when it is part of TRACE_BLOCK_KINDS, otherwise
        FALLBACK_BLOCK_KIND.
    """
    return kind if kind in TRACE_BLOCK_KINDS else FALLBACK_BLOCK_KIND


def normalize_status(status: str, *, ended: bool = False) -> str:
    """Return a status from the fixed set, degrading anything else.

    Args:
        status: The status as the caller produced it.
        ended: Whether the block has ended, which decides the fallback.

    Returns:
        The status itself when it is part of TRACE_BLOCK_STATUSES, otherwise
        "complete" for an ended block and "running" for an open one.
    """
    if status in TRACE_BLOCK_STATUSES:
        return status

    return "complete" if ended else "running"


@dataclass
class TraceBlock:
    """One collapsible block of agent thinking."""

    id: str
    kind: str
    status: str
    started_at: datetime
    parent_id: str | None = None
    title: str | None = None
    ended_at: datetime | None = None
    content: str | None = None
    meta: dict[str, Any] | None = None


def new_block(
    kind: str,
    *,
    status: str = "running",
    title: str | None = None,
    parent_id: str | None = None,
    content: str | None = None,
    meta: dict[str, Any] | None = None,
    block_id: str | None = None,
) -> TraceBlock:
    """Return a new block of the given kind.

    Args:
        kind: One of TRACE_BLOCK_KINDS. An unknown kind degrades to
            FALLBACK_BLOCK_KIND.
        status: One of TRACE_BLOCK_STATUSES. An unknown status degrades to
            "running".
        title: Short label shown when the block is collapsed.
        parent_id: The block this one belongs under, when it is nested.
        content: Text the block already holds.
        meta: Structured details that are not part of the block text.
        block_id: The id to use instead of a generated one. A harness that
            reports its own block ids keeps them, so a block and the events
            that stream it can be matched.

    Returns:
        The new block.
    """
    return TraceBlock(
        id=block_id or uuid.uuid4().hex,
        kind=normalize_kind(kind),
        status=normalize_status(status),
        started_at=_utc_now(),
        parent_id=parent_id,
        title=title,
        content=content,
        meta=meta,
    )


def _iso(value: datetime | None) -> str | None:
    """Return a timestamp in the wire format the chat stream uses."""
    return value.isoformat() if value is not None else None


def block_payload(block: TraceBlock) -> dict[str, Any]:
    """Return the wire form of a block.

    Args:
        block: The block to serialize.

    Returns:
        Every field of the block, with timestamps as ISO 8601 strings.
    """
    return {
        "id": block.id,
        "kind": block.kind,
        "status": block.status,
        "started_at": _iso(block.started_at),
        "ended_at": _iso(block.ended_at),
        "parent_id": block.parent_id,
        "title": block.title,
        "content": block.content,
        "meta": block.meta,
    }


def trace_start_chunk(block: TraceBlock) -> dict[str, Any]:
    """Return the chunk that opens a block."""
    return {"type": "trace", "block": block_payload(block)}


def trace_delta_chunk(block_id: str, delta: str) -> dict[str, Any]:
    """Return the chunk that appends streamed text to an open block."""
    return {"type": "trace_delta", "block_id": block_id, "delta": delta}


def trace_end_chunk(block: TraceBlock) -> dict[str, Any]:
    """Return the chunk that closes a block with its final state."""
    return {"type": "trace_end", "block": block_payload(block)}


class TraceRecorder:
    """Collects the blocks of one run so they can be stored as they finish."""

    def __init__(self) -> None:
        self._blocks: dict[str, TraceBlock] = {}

    def start(
        self,
        kind: str,
        *,
        title: str | None = None,
        parent_id: str | None = None,
        meta: dict[str, Any] | None = None,
        block_id: str | None = None,
    ) -> TraceBlock:
        """Start a block of the given kind and return it.

        Args:
            kind: One of TRACE_BLOCK_KINDS. An unknown kind degrades to
                FALLBACK_BLOCK_KIND.
            title: Short label shown when the block is collapsed.
            parent_id: The block this one belongs under, when it is nested.
            meta: Structured details that are not part of the block text.
            block_id: The id to use instead of a generated one.

        Returns:
            The open block.
        """
        block = new_block(
            kind, title=title, parent_id=parent_id, meta=meta, block_id=block_id
        )
        self._blocks[block.id] = block
        return block

    def get(self, block_id: str) -> TraceBlock | None:
        """Return a block by id, or None when it was never started here."""
        return self._blocks.get(block_id)

    def append(self, block_id: str, delta: str) -> None:
        """Append streamed text to a block."""
        block = self._blocks[block_id]
        block.content = (block.content or "") + delta

    def finish(
        self,
        block_id: str,
        *,
        status: str = "complete",
        meta: dict[str, Any] | None = None,
    ) -> TraceBlock:
        """Close a block with its final status.

        Args:
            block_id: The block to close.
            status: One of TRACE_BLOCK_STATUSES. An unknown status degrades to
                "complete".
            meta: Details merged into the block metadata.

        Returns:
            The closed block.
        """
        block = self._blocks[block_id]
        block.status = normalize_status(status, ended=True)
        block.ended_at = _utc_now()

        if meta:
            block.meta = {**(block.meta or {}), **meta}

        return block

    def blocks(self) -> list[TraceBlock]:
        """Return every block started so far, in the order they were started."""
        return list(self._blocks.values())


def _atomic() -> Any:
    """Return a transaction context for the database the chat tables use."""
    database = ChatTraceBlock._meta.database

    if database is None:
        raise RuntimeError("Chat models are not bound to a database")

    if isinstance(database, SqliteQueueDatabase):
        # The queue database serializes writes on a single writer thread but
        # does not expose transaction context managers.
        return contextlib.nullcontext()

    return database.atomic()


def store_trace_blocks(
    conversation_id: str,
    blocks: list[TraceBlock],
    message_id: str | None = None,
) -> None:
    """Store blocks for a conversation, attaching them to a message.

    Args:
        conversation_id: The conversation the blocks belong to.
        blocks: The blocks to store, in the order they were produced.
        message_id: The stored message the blocks belong to, when it is known.
    """
    if not blocks:
        return

    with _atomic():
        seq = (
            ChatTraceBlock.select(fn.MAX(ChatTraceBlock.seq))
            .where(ChatTraceBlock.conversation_id == conversation_id)
            .scalar()
            or 0
        )

        for block in blocks:
            seq += 1
            ChatTraceBlock.create(
                id=block.id,
                conversation_id=conversation_id,
                message_id=message_id,
                seq=seq,
                kind=block.kind,
                parent_id=block.parent_id,
                title=block.title,
                status=block.status,
                started_at=block.started_at,
                ended_at=block.ended_at,
                content=block.content,
                meta=block.meta,
            )
