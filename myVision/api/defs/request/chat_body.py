"""Chat API request models."""

from typing import Any, Literal

from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    """A single message in a chat conversation."""

    role: str = Field(
        description="Message role: 'user', 'assistant', 'system', or 'tool'"
    )
    content: Any | None = Field(
        default=None,
        description=(
            "Message content. Usually a string, but may be a multimodal content "
            "list (e.g. text + image_url) or null for assistant turns that only "
            "request tool calls."
        ),
    )
    tool_call_id: str | None = Field(
        default=None, description="For tool messages, the ID of the tool call"
    )
    name: str | None = Field(
        default=None, description="For tool messages, the tool name"
    )
    tool_calls: list[dict[str, Any]] | None = Field(
        default=None,
        description=(
            "For assistant messages, the OpenAI-format tool calls the model "
            "requested. The server stores these for the conversation, so clients "
            "do not need to send them back."
        ),
    )


class ChatCompletionRequest(BaseModel):
    """Request for chat completion with tool calling."""

    conversation_id: str | None = Field(
        default=None,
        description=(
            "The conversation to continue. Omit it to start a new conversation; "
            "the response carries the id of the conversation that was created."
        ),
    )
    message: ChatMessage | None = Field(
        default=None,
        description=(
            "The new message to append to the conversation. Omit it only when "
            "resuming a conversation that is paused waiting for tool approvals."
        ),
    )
    max_tool_iterations: int = Field(
        default=5,
        ge=1,
        le=10,
        description="Maximum number of tool call iterations (default: 5)",
    )
    stream: bool = Field(
        default=False,
        description="If true, stream the final assistant response in the body as newline-delimited JSON.",
    )
    enable_thinking: bool | None = Field(
        default=None,
        description=(
            "Per-request thinking toggle. None means use the provider default. "
            "Ignored by providers that do not expose a per-request thinking switch."
        ),
    )
    tool_decisions: dict[str, Literal["approve", "reject"]] = Field(
        default_factory=dict,
        description=(
            "Decisions for tool calls that paused for approval, keyed by tool "
            "call ID. Send these with the conversation_id to resume the paused "
            "run; rejected calls are reported to the model as declined instead "
            "of being executed."
        ),
    )
    agent: Literal["react", "deep"] | None = Field(
        default=None,
        description=(
            "Which agent answers this request. None uses the agent configured "
            "for the harness."
        ),
    )
    mode: Literal["readonly", "full"] | None = Field(
        default=None,
        description=(
            "What this request may do: 'readonly' only offers read tools, "
            "'full' also offers write tools, which still pause for approval. "
            "None uses the mode configured for the harness."
        ),
    )
    model: str | None = Field(
        default=None,
        min_length=1,
        max_length=256,
        description=(
            "Model to use for this request. It must be one of the models the "
            "Generative AI provider with the chat role serves. None uses the "
            "model configured for that role."
        ),
    )
    attachment_ids: list[str] = Field(
        default_factory=list,
        description=(
            "Attachment ids uploaded for this user message, in display order."
        ),
    )
