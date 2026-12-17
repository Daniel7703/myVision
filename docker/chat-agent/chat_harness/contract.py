"""The harness contract: the request shapes Frigate sends and the events it
reads back.

The contract is defined by Frigate and does not mention any agent framework.
A harness may be reached over HTTP, stdio or anything else; only the adapter
on the Frigate side has to know. Every event carries a per-run `seq` so a
stream can be resumed from the last event that was read.
"""

from typing import Any, Literal

from pydantic import BaseModel, Field

# The event types a harness may emit. Frigate ignores unknown types so a newer
# harness never breaks an older Frigate.
RUN_STARTED = "run.started"
BLOCK_START = "block.start"
BLOCK_DELTA = "block.delta"
BLOCK_END = "block.end"
CONTENT_DELTA = "content.delta"
STATS = "stats"
APPROVAL_REQUIRED = "approval_required"
RUN_STATUS = "run.status"
RUN_TERMINAL = "run.terminal"

EVENT_TYPES = (
    RUN_STARTED,
    BLOCK_START,
    BLOCK_DELTA,
    BLOCK_END,
    CONTENT_DELTA,
    STATS,
    APPROVAL_REQUIRED,
    RUN_STATUS,
    RUN_TERMINAL,
)

# The block kinds, matching the kinds the chat stream already uses.
BLOCK_KINDS = (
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

# Run statuses. A run is quiescent when it stops producing events: it either
# waits for an approval decision or it has ended.
RUNNING = "running"
AWAITING_APPROVAL = "awaiting_approval"
COMPLETED = "completed"
CANCELLED = "cancelled"
FAILED = "failed"

TERMINAL_STATUSES = (COMPLETED, CANCELLED, FAILED)
QUIESCENT_STATUSES = (AWAITING_APPROVAL,) + TERMINAL_STATUSES

AGENT_TYPES = ("react", "deep")
PERMISSION_MODES = ("readonly", "full")

DECISION_APPROVE = "approve"
DECISION_DENY = "deny"
DECISIONS = (DECISION_APPROVE, DECISION_DENY)


class RunMessage(BaseModel):
    """One message of the conversation, as Frigate stored it."""

    role: Literal["user", "assistant", "tool", "system"]
    content: str | list[dict[str, Any]] = ""


class ModelConfig(BaseModel):
    """The OpenAI compatible model a run should use."""

    base_url: str = Field(min_length=1)
    model: str = Field(min_length=1)
    api_key: str = Field(min_length=1)


class RuntimeConfig(BaseModel):
    """The model runtime parameters a run should use."""

    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1, le=131072)
    timeout_seconds: float | None = Field(default=None, gt=0.0, le=600.0)
    max_retries: int | None = Field(default=None, ge=0, le=10)


class ModelProbeRequest(BaseModel):
    """A model to build for a probe, without creating a run."""

    model: ModelConfig
    runtime: RuntimeConfig | None = None


class CreateRunRequest(BaseModel):
    """A request to start one run."""

    run_id: str = Field(min_length=1)
    conversation_id: str = Field(min_length=1)
    agent: Literal["react", "deep"] = "react"
    mode: Literal["readonly", "full"] = "readonly"
    # A run without tools is allowed: the smoke run and any future harness
    # that brings its own tools both leave these unset.
    mcp_url: str | None = None
    run_token: str | None = None
    system_prompt: str = ""
    messages: list[RunMessage] = Field(default_factory=list)
    # Tools the operator always allows, so the approval rail never pauses on
    # them. The names are the bare Frigate tool names.
    auto_approve: list[str] = Field(default_factory=list)
    # The skills the run may use, as Frigate resolved them. None leaves every
    # mounted skill enabled, a list enables exactly these names.
    enabled_skills: list[str] | None = None
    # A model override for this run, and the runtime parameters to use when
    # building it. Both are optional so an older Frigate keeps the sidecar
    # environment model.
    model: ModelConfig | None = None
    runtime: RuntimeConfig | None = None


class Decision(BaseModel):
    """One decision on one of the approvals a run is paused on."""

    call_id: str = Field(min_length=1)
    decision: Literal["approve", "deny"]


class ResumeRequest(BaseModel):
    """The decisions on the approvals a run is paused on.

    One round may pause on several write tool calls at once, and the harness
    only continues when every one of them is answered, so the decisions are
    sent together.
    """

    decisions: list[Decision] = Field(min_length=1)


def run_started(run_id: str, agent: str, mode: str) -> dict[str, Any]:
    """Return the event that opens a run."""
    return {
        "type": RUN_STARTED,
        "run_id": run_id,
        "agent": agent,
        "mode": mode,
    }


def block_start(
    block_id: str,
    kind: str,
    *,
    title: str | None = None,
    parent_id: str | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the event that opens a thinking block."""
    return {
        "type": BLOCK_START,
        "block_id": block_id,
        "kind": kind,
        "title": title,
        "parent_id": parent_id,
        "meta": meta or {},
    }


def block_delta(block_id: str, delta: str) -> dict[str, Any]:
    """Return the event that appends text to an open block."""
    return {"type": BLOCK_DELTA, "block_id": block_id, "delta": delta}


def block_end(
    block_id: str,
    *,
    status: str = "complete",
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the event that closes a block."""
    return {
        "type": BLOCK_END,
        "block_id": block_id,
        "status": status,
        "meta": meta or {},
    }


def content_delta(delta: str) -> dict[str, Any]:
    """Return the event that appends text to the answer."""
    return {"type": CONTENT_DELTA, "delta": delta}


def stats(usage: dict[str, Any]) -> dict[str, Any]:
    """Return the event that reports token usage."""
    return {"type": STATS, "usage": usage}


def approval_required(
    call_id: str, tool: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    """Return the event that pauses a run for an approval decision."""
    return {
        "type": APPROVAL_REQUIRED,
        "call_id": call_id,
        "tool": tool,
        "arguments": arguments,
    }


def run_status(status: str, **extra: Any) -> dict[str, Any]:
    """Return the event that reports a non-terminal status change."""
    return {"type": RUN_STATUS, "status": status, **extra}


def run_terminal(
    status: str, *, reason: str | None = None, error: str | None = None
) -> dict[str, Any]:
    """Return the event that ends a run."""
    return {
        "type": RUN_TERMINAL,
        "status": status,
        "reason": reason,
        "error": error,
    }
