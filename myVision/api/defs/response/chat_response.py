"""Chat API response models."""

from typing import Any

from pydantic import BaseModel, Field


class ToolCallInvocation(BaseModel):
    """A tool call requested by the LLM (before execution)."""

    id: str = Field(description="Unique identifier for this tool call")
    name: str = Field(description="Tool name to call")
    arguments: dict[str, Any] = Field(description="Arguments for the tool call")


class ChatMessageResponse(BaseModel):
    """A message in the chat response."""

    role: str = Field(description="Message role")
    content: str | None = Field(
        default=None, description="Message content (None if tool calls present)"
    )
    reasoning: str | None = Field(
        default=None,
        description="Separated reasoning/thinking trace if the model emitted one",
    )
    tool_calls: list[ToolCallInvocation] | None = Field(
        default=None, description="Tool calls if LLM wants to call tools"
    )


class ToolCall(BaseModel):
    """A tool that was executed during the completion, with its response."""

    name: str = Field(description="Tool name that was called")
    arguments: dict[str, Any] = Field(
        default_factory=dict, description="Arguments passed to the tool"
    )
    response: str = Field(
        default="",
        description="The response or result returned from the tool execution",
    )


class ChatNotice(BaseModel):
    """A readable notice about how an answer was produced."""

    code: str = Field(
        description="Stable identifier of the notice, for example 'harness_unavailable'"
    )
    message: str = Field(description="Human readable explanation of the notice")


class ChatCompletionResponse(BaseModel):
    """Response from chat completion."""

    conversation_id: str = Field(
        description=(
            "The conversation this completion belongs to. Send it back with the "
            "next message to continue the same conversation."
        )
    )
    message: ChatMessageResponse = Field(description="The assistant's message")
    finish_reason: str = Field(
        description="Reason generation stopped: 'stop', 'tool_calls', 'length', 'error'"
    )
    tool_iterations: int = Field(
        default=0, description="Number of tool call iterations performed"
    )
    tool_calls: list[ToolCall] = Field(
        default_factory=list,
        description="List of tool calls that were executed during this completion",
    )
    notice: ChatNotice | None = Field(
        default=None,
        description=(
            "Set when the answer did not come from the configured path, for "
            "example when the agent harness was unavailable and the built-in "
            "tool loop answered instead."
        ),
    )
    messages: list[dict[str, Any]] = Field(
        default_factory=list,
        description=(
            "The full conversation chain, including the system message, for "
            "rendering only. The server owns the conversation, so do not send "
            "this back; send the conversation_id and the new message instead."
        ),
    )
