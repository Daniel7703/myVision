"""MCP tools that expose the agent memory store to a harness.

The tools are scoped by the run token: the user and the conversation in the
token decide which memories may be read, written or deleted, so a harness can
never reach another user's or another conversation's memories.

Nothing here logs a memory body or a run token. Only ids, the user and counts
are logged.
"""

import asyncio
import logging
from typing import Any

from myVision.api.agent_tokens import AgentRunClaims
from myVision.api.mcp_server import McpTool
from myVision.genai.agent_memory import AgentMemoryError, AgentMemoryStore

logger = logging.getLogger(__name__)

RECALL_MEMORY = "recall_memory"
SAVE_MEMORY = "save_memory"
DELETE_MEMORY = "delete_memory"

# Memories never touch cameras, events or config, so a harness may call these
# tools without asking the operator first.
MEMORY_TOOL_ANNOTATIONS = {"readOnlyHint": True}


def memory_scope(claims: AgentRunClaims) -> tuple[str, str]:
    """Return the user and conversation a token may use memories for.

    Args:
        claims: The validated run token claims.

    Returns:
        The user and the conversation id.

    Raises:
        AgentMemoryError: If the run was not bound to a conversation.
    """
    if not claims.conversation_id:
        raise AgentMemoryError(
            "This run is not bound to a conversation, so memories are unavailable."
        )

    return claims.user, claims.conversation_id


def build_memory_tools(store: AgentMemoryStore) -> list[McpTool]:
    """Build the memory tools for one store.

    Args:
        store: The memory store the tools read and write.

    Returns:
        The recall, save and delete tools.
    """

    async def recall(
        claims: AgentRunClaims, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            user, conversation_id = memory_scope(claims)
            entries = await asyncio.to_thread(
                store.recall,
                user=user,
                conversation_id=conversation_id,
                query=arguments.get("query"),
                limit=arguments.get("limit"),
            )
        except AgentMemoryError as err:
            logger.debug("Memory recall rejected for user %s: %s", claims.user, err)
            return {"error": str(err)}

        logger.debug(
            "Memory recall returned %s memories for user %s", len(entries), claims.user
        )

        return {"memories": [entry.as_dict() for entry in entries]}

    async def save(claims: AgentRunClaims, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            user, conversation_id = memory_scope(claims)
            entry = await asyncio.to_thread(
                store.save,
                user=user,
                conversation_id=conversation_id,
                content=arguments.get("content"),
            )
        except AgentMemoryError as err:
            logger.debug("Memory save rejected for user %s: %s", claims.user, err)
            return {"error": str(err)}

        logger.debug("Memory save stored %s for user %s", entry.id, claims.user)

        return {"id": entry.id, "saved": True}

    async def delete(
        claims: AgentRunClaims, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            user, conversation_id = memory_scope(claims)
            memory_id = arguments.get("memory_id")

            if memory_id is None:
                deleted = await asyncio.to_thread(
                    store.clear, user=user, conversation_id=conversation_id
                )
                return {"deleted": deleted}

            removed = await asyncio.to_thread(
                store.delete,
                user=user,
                conversation_id=conversation_id,
                memory_id=memory_id,
            )
        except AgentMemoryError as err:
            logger.debug("Memory delete rejected for user %s: %s", claims.user, err)
            return {"error": str(err)}

        if not removed:
            return {
                "error": "No memory with that id belongs to this user and conversation."
            }

        logger.debug("Memory delete removed %s for user %s", memory_id, claims.user)

        return {"deleted": 1, "id": memory_id}

    return [
        McpTool(
            name=RECALL_MEMORY,
            description=(
                "Search the memories saved for this user and conversation. "
                "Returns the matching memories with their similarity, or an "
                "empty list when nothing is related."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "What to look for in the saved memories.",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "How many memories to return at most.",
                    },
                },
                "required": ["query"],
            },
            handler=recall,
            annotations=MEMORY_TOOL_ANNOTATIONS,
        ),
        McpTool(
            name=SAVE_MEMORY,
            description=(
                "Save one note for this user and conversation so later runs can "
                "recall it. Memories never change cameras, events or config."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "content": {
                        "type": "string",
                        "description": "The note to remember for later.",
                    },
                },
                "required": ["content"],
            },
            handler=save,
            annotations=MEMORY_TOOL_ANNOTATIONS,
        ),
        McpTool(
            name=DELETE_MEMORY,
            description=(
                "Delete one saved memory of this user and conversation, or every "
                "memory of the conversation when no id is given."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "memory_id": {
                        "type": "string",
                        "description": (
                            "The memory to delete. Omit to delete every memory "
                            "of this conversation."
                        ),
                    },
                },
            },
            handler=delete,
            annotations=MEMORY_TOOL_ANNOTATIONS,
        ),
    ]
