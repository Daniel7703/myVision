"""Shared request schemas for the chat API."""

from typing import Any

from pydantic import BaseModel, Field

from myVision.jobs.vlm_watch import MAX_WATCH_MINUTES


class ToolExecuteRequest(BaseModel):
    """Request model for tool execution."""

    tool_name: str
    arguments: dict[str, Any]


class VLMMonitorRequest(BaseModel):
    """Request model for starting a VLM watch job."""

    camera: str
    condition: str
    max_duration_minutes: int = Field(default=60, ge=1, le=MAX_WATCH_MINUTES)
    labels: list[str] = []
    zones: list[str] = []


class ConversationCreateRequest(BaseModel):
    """Request model for creating a chat conversation."""

    title: str | None = Field(default=None, max_length=200)


class ConversationRenameRequest(BaseModel):
    """Request model for renaming a chat conversation."""

    title: str = Field(min_length=1, max_length=200)


class AlwaysAllowRequest(BaseModel):
    """Request model for always allowing one write tool."""

    tool: str = Field(min_length=1)
