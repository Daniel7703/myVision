"""Persistence helpers for chat conversations, messages, and approvals."""

import contextlib
import uuid
from datetime import UTC, datetime
from typing import Any

from peewee import fn
from playhouse.sqliteq import SqliteQueueDatabase

from myVision.chat_attachments.registry import bind_attachments_to_message
from myVision.models import (
    ChatConversation,
    ChatMessage,
    ChatPendingApproval,
    ChatTraceBlock,
)


def now() -> datetime:
    """Return the current UTC time without a timezone, as the columns store it."""
    return datetime.now(UTC).replace(tzinfo=None)


def iso(value: datetime | None) -> str | None:
    """Return a stored timestamp as an ISO 8601 string."""
    return value.isoformat() if value is not None else None


def chat_atomic() -> Any:
    """Return a transaction context for the database the chat tables use."""
    database = ChatConversation._meta.database

    if database is None:
        raise RuntimeError("Chat models are not bound to a database")

    if isinstance(database, SqliteQueueDatabase):
        # The queue database serializes writes on a single writer thread but
        # does not expose transaction context managers.
        return contextlib.nullcontext()

    return database.atomic()


def conversation_for_user(conversation_id: str, username: str) -> ChatConversation:
    """Return the conversation when the user owns it, otherwise raise DoesNotExist."""
    return ChatConversation.get(
        (ChatConversation.id == conversation_id) & (ChatConversation.user == username)
    )


def serialize_conversation(conversation: ChatConversation) -> dict[str, Any]:
    """Return a conversation as a JSON-serializable dict."""
    return {
        "id": conversation.id,
        "title": conversation.title,
        "frozen_at": iso(conversation.frozen_at),
        "created_at": iso(conversation.created_at),
        "updated_at": iso(conversation.updated_at),
    }


def serialize_message(message: ChatMessage) -> dict[str, Any]:
    """Return a stored message as a JSON-serializable dict."""
    return {
        "id": message.id,
        "seq": message.seq,
        "role": message.role,
        "content": message.content,
        "tool_calls": message.tool_calls,
        "tool_call_id": message.tool_call_id,
        "name": message.name,
        "created_at": iso(message.created_at),
    }


def serialize_trace_block(block: ChatTraceBlock) -> dict[str, Any]:
    """Return a stored trace block as a JSON-serializable dict."""
    return {
        "id": block.id,
        "message_id": block.message_id,
        "seq": block.seq,
        "kind": block.kind,
        "parent_id": block.parent_id,
        "title": block.title,
        "status": block.status,
        "started_at": iso(block.started_at),
        "ended_at": iso(block.ended_at),
        "content": block.content,
        "meta": block.meta,
    }


def serialize_pending_approval(approval: ChatPendingApproval) -> dict[str, Any]:
    """Return a paused write tool call as a JSON-serializable dict."""
    return {
        "id": approval.id,
        "run_id": approval.run_id,
        "call_id": approval.call_id,
        "tool_name": approval.tool_name,
        "arguments": approval.arguments,
        "status": approval.status,
        "created_at": iso(approval.created_at),
        "decided_at": iso(approval.decided_at),
    }


def stored_message_to_wire(message: ChatMessage) -> dict[str, Any]:
    """Return a stored message in the shape providers expect."""
    wire: dict[str, Any] = {
        "role": message.role,
        "content": message.content,
    }

    if message.tool_call_id is not None:
        wire["tool_call_id"] = message.tool_call_id

    if message.name is not None:
        wire["name"] = message.name

    if message.tool_calls is not None:
        wire["tool_calls"] = message.tool_calls

    return wire


def load_conversation_messages(conversation_id: str) -> list[dict[str, Any]]:
    """Return the stored transcript of a conversation in transcript order."""
    return [
        stored_message_to_wire(message)
        for message in ChatMessage.select()
        .where(ChatMessage.conversation_id == conversation_id)
        .order_by(ChatMessage.seq)
    ]


def append_messages(
    conversation_id: str,
    messages: list[dict[str, Any]],
    *,
    attachment_ids: list[str] | None = None,
    username: str | None = None,
) -> list[str]:
    """Append messages to the stored transcript of a conversation."""
    if not messages:
        return []

    created_at = now()
    message_ids: list[str] = []

    with chat_atomic():
        seq = (
            ChatMessage.select(fn.MAX(ChatMessage.seq))
            .where(ChatMessage.conversation_id == conversation_id)
            .scalar()
            or 0
        )

        for message in messages:
            seq += 1
            message_id = uuid.uuid4().hex
            ChatMessage.create(
                id=message_id,
                conversation_id=conversation_id,
                seq=seq,
                role=message["role"],
                content=message.get("content"),
                tool_calls=message.get("tool_calls"),
                tool_call_id=message.get("tool_call_id"),
                name=message.get("name"),
                created_at=created_at,
            )
            message_ids.append(message_id)

        ChatConversation.update(updated_at=created_at).where(
            ChatConversation.id == conversation_id
        ).execute()

        if attachment_ids and message_ids:
            bind_attachments_to_message(
                conversation_id,
                message_ids[0],
                attachment_ids,
                username or "",
            )

    return message_ids


def tail_message_id(conversation_id: str) -> str | None:
    """Return the id of the last stored message of a conversation."""
    message = (
        ChatMessage.select()
        .where(ChatMessage.conversation_id == conversation_id)
        .order_by(ChatMessage.seq.desc())
        .first()
    )
    return message.id if message is not None else None


def stored_run_id(conversation_id: str, call_ids: list[str]) -> str | None:
    """Return the run the stored approvals of these tool calls belong to."""
    if not call_ids:
        return None

    approval = (
        ChatPendingApproval.select()
        .where(
            (ChatPendingApproval.conversation_id == conversation_id)
            & (ChatPendingApproval.call_id.in_(call_ids))
        )
        .order_by(ChatPendingApproval.created_at.desc())
        .first()
    )
    return approval.run_id if approval is not None else None


def store_pending_approvals(
    conversation_id: str,
    run_id: str,
    awaiting: list[dict[str, Any]],
) -> None:
    """Store the write tool calls a run paused on."""
    if not awaiting:
        return

    created_at = now()

    with chat_atomic():
        for call in awaiting:
            already_stored = (
                ChatPendingApproval.select()
                .where(
                    (ChatPendingApproval.conversation_id == conversation_id)
                    & (ChatPendingApproval.call_id == call["id"])
                )
                .exists()
            )

            if already_stored:
                continue

            ChatPendingApproval.create(
                id=uuid.uuid4().hex,
                conversation_id=conversation_id,
                run_id=run_id,
                call_id=call["id"],
                tool_name=call["name"],
                arguments=call.get("arguments") or {},
                status="pending",
                created_at=created_at,
                decided_at=None,
            )


def record_approval_decisions(
    conversation_id: str,
    statuses: dict[str, str],
) -> None:
    """Record the outcome of the stored approvals that were just decided."""
    if not statuses:
        return

    decided_at = now()

    with chat_atomic():
        for call_id, status in statuses.items():
            ChatPendingApproval.update(status=status, decided_at=decided_at).where(
                (ChatPendingApproval.conversation_id == conversation_id)
                & (ChatPendingApproval.call_id == call_id)
                & (ChatPendingApproval.status == "pending")
            ).execute()


def record_approval_failures(conversation_id: str, call_ids: list[str]) -> None:
    """Mark the stored approvals of tool calls that failed while running."""
    if not call_ids:
        return

    decided_at = now()

    with chat_atomic():
        for call_id in call_ids:
            ChatPendingApproval.update(status="failed", decided_at=decided_at).where(
                (ChatPendingApproval.conversation_id == conversation_id)
                & (ChatPendingApproval.call_id == call_id)
            ).execute()
