"""Chunk helpers for chat artifacts created while a turn is running."""

import json
from collections.abc import Iterable
from typing import Any, cast

from myVision.models import ChatArtifact


def artifact_payload(artifact: ChatArtifact) -> dict[str, Any]:
    """Return the small artifact summary sent to the chat client."""
    payload: dict[str, Any] = {
        "id": artifact.id,
        "name": artifact.name,
        "kind": artifact.kind,
        "status": artifact.status,
    }

    if artifact.message_id:
        payload["message_id"] = artifact.message_id

    return payload


def artifact_chunk(artifact: ChatArtifact) -> dict[str, Any]:
    """Return the chunk that announces a new artifact."""
    return artifact_chunk_from_payload(artifact_payload(artifact))


def artifact_chunk_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Return the chunk that announces an artifact payload."""
    return {"type": "artifact", "artifact": payload}


def _result_dict(result: Any) -> dict[str, Any] | None:
    """Return the tool result dict, unwrapping a tool message when needed.

    The inline chat loop keeps results as the tool message that is sent back to
    the model, while the MCP server keeps the raw tool result. Both shapes can
    create artifacts.
    """
    if not isinstance(result, dict):
        return None

    if result.get("role") == "tool":
        content = result.get("content")
        if not isinstance(content, str) or not content.strip():
            return None

        try:
            decoded = json.loads(content)
        except (TypeError, ValueError):
            return None

        return decoded if isinstance(decoded, dict) else None

    return result


def artifact_payload_from_result(result: Any) -> dict[str, Any] | None:
    """Return the chunk payload for a tool result that created an artifact.

    The export and report tools report the artifact they created in their
    result. Results that did not create an artifact return None.
    """
    result = _result_dict(result)
    if result is None:
        return None

    artifact_id = result.get("artifact_id")
    if not isinstance(artifact_id, str) or not artifact_id:
        return None

    name = result.get("artifact_name") or result.get("name")
    kind = result.get("artifact_kind") or result.get("kind")
    status = result.get("artifact_status") or result.get("status")

    if not isinstance(name, str) or not name:
        return None
    if not isinstance(kind, str) or not kind:
        return None
    if not isinstance(status, str) or not status:
        return None

    payload: dict[str, Any] = {
        "id": artifact_id,
        "name": name,
        "kind": kind,
        "status": status,
    }

    message_id = result.get("message_id")
    if isinstance(message_id, str) and message_id:
        payload["message_id"] = message_id

    return payload


def bind_artifacts_to_message(
    artifact_ids: Iterable[str], message_id: str | None
) -> int:
    """Attach unbound artifacts to the assistant message that answered them.

    Returns:
        The number of artifact rows that were updated.
    """
    if not message_id:
        return 0

    ids = [artifact_id for artifact_id in artifact_ids if artifact_id]
    if not ids:
        return 0

    return cast(
        int,
        ChatArtifact.update(message_id=message_id)
        .where((ChatArtifact.id.in_(ids)) & (ChatArtifact.message_id.is_null(True)))
        .execute(),
    )
