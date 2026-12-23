"""Client and adapter for the chat agent harness contract.

Frigate owns the contract. A run is created on the harness, its events are
turned back into the chat response stream, and a run that pauses on a write
tool call is resumed by run id and call id. When the harness cannot serve a
run the caller keeps using the built-in loop.

The helpers of `myVision.api.chat` are imported inside the functions that need
them: this module is imported by `chat`, and `mcp_server` imports `chat`.
"""

import asyncio
import json
import logging
import secrets
import threading
import uuid
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

import httpx
from fastapi.responses import JSONResponse, Response, StreamingResponse
from joserfc.jwk import OctKey

from myVision.api.agent_permissions import AlwaysAllowPolicy, normalize_mode
from myVision.api.agent_tokens import (
    READONLY_MODE,
    PermissionMode,
    create_run_token,
)
from myVision.api.defs.request.chat_body import ChatCompletionRequest
from myVision.api.defs.response.chat_response import (
    ChatCompletionResponse,
    ChatMessageResponse,
    ToolCallInvocation,
)
from myVision.chat_attachments.expansion import (
    AttachmentExpansionError,
    expand_attachments_for_model,
)
from myVision.genai.agent_skills import default_roots, discover_skills
from myVision.genai.trace_blocks import (
    TraceBlock,
    TraceRecorder,
    store_trace_blocks,
    trace_delta_chunk,
    trace_end_chunk,
    trace_start_chunk,
)
from myVision.models import ChatPendingApproval, ChatTraceBlock

logger = logging.getLogger(__name__)

DEFAULT_AGENT = "react"
DEFAULT_MODE: PermissionMode = READONLY_MODE
DEFAULT_MCP_HOST = "0.0.0.0"
DEFAULT_MCP_PORT = 5002
DEFAULT_MCP_PATH = "/mcp"

HARNESS_TIMEOUT = 30.0

# Contract events
RUN_STARTED = "run.started"
BLOCK_START = "block.start"
BLOCK_DELTA = "block.delta"
BLOCK_END = "block.end"
CONTENT_DELTA = "content.delta"
STATS = "stats"
APPROVAL_REQUIRED = "approval_required"
RUN_STATUS = "run.status"
RUN_TERMINAL = "run.terminal"

TERMINAL_COMPLETED = "completed"
TERMINAL_CANCELLED = "cancelled"

DECISION_APPROVE = "approve"
DECISION_DENY = "deny"

# Harness error codes that mean it cannot serve a run right now.
UNAVAILABLE_CODES = frozenset(
    {"not_ready", "too_many_runs", "instance_busy", "mcp_unavailable"}
)

NDJSON_MEDIA_TYPE = "application/x-ndjson"
STREAM_HEADERS = {"X-Accel-Buffering": "no"}

UNKNOWN_ANSWER = "The harness ended the run without an answer."

# Why a request was handed back to the built-in loop.
REASON_HARNESS_UNAVAILABLE = "harness_unavailable"
REASON_NO_IDENTITY = "no_identity"
REASON_NO_TOKEN = "no_token"
REASON_BUILTIN_PAUSE = "builtin_pause"

# What the client is told when the agent could not answer this request.
HARNESS_UNAVAILABLE_CODE = "harness_unavailable"
HARNESS_UNAVAILABLE_MESSAGE = (
    "Agent mode is unavailable, so this answer came from the built-in tool loop."
)


class HarnessError(Exception):
    """A harness request that did not work out."""


class HarnessUnavailable(HarnessError):
    """The harness cannot serve a run right now."""


class HarnessRejected(HarnessError):
    """The harness refused a request.

    Attributes:
        status_code: The status the harness answered with.
        code: The contract error code.
        message: The readable reason the harness gave.
    """

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(frozen=True)
class HarnessSettings:
    """Where the harness is and how runs are created on it."""

    url: str
    agent: str = DEFAULT_AGENT
    mode: PermissionMode = DEFAULT_MODE
    mcp_url: str = ""
    mcp_host: str = DEFAULT_MCP_HOST
    mcp_port: int = DEFAULT_MCP_PORT
    model: dict[str, Any] | None = None
    runtime: dict[str, Any] | None = None


@dataclass(frozen=True)
class PausedRun:
    """The write tool calls a conversation is paused on."""

    run_id: str | None
    calls: list[dict[str, Any]]


@dataclass
class Fallback:
    """Why a request went back to the built-in loop instead of the harness.

    Attributes:
        reason: One of the REASON_* codes, or an empty string when the harness
            answered the request itself.
    """

    reason: str = ""


def note_fallback(fallback: Fallback | None, reason: str) -> None:
    """Record why a request goes back to the built-in loop.

    Args:
        fallback: The fallback the caller passed to `complete`, if any.
        reason: One of the REASON_* codes.
    """
    if fallback is not None:
        fallback.reason = reason


@dataclass
class _RunState:
    """What one run accumulates while its events are translated."""

    run_id: str
    conversation_id: str
    recorder: TraceRecorder = field(default_factory=TraceRecorder)
    answer: str = ""
    awaiting: list[dict[str, Any]] = field(default_factory=list)
    finished: list[TraceBlock] = field(default_factory=list)
    stored: set[str] = field(default_factory=set)
    sent_artifacts: set[str] = field(default_factory=set)
    artifact_ids: list[str] = field(default_factory=list)
    cursor: int = 0
    status: str | None = None
    error: str | None = None
    stopped: bool = False
    request: Any = None


def resolve_harness_settings(
    config: Any, model: dict[str, Any] | None = None
) -> HarnessSettings | None:
    """Return the harness settings of a config, when a harness is configured.

    Args:
        config: The Frigate config.
        model: OpenAI-compatible model settings to use for harness runs. None
            lets the sidecar use its environment model.

    Returns:
        The settings, or None when no harness is configured or enabled.
    """
    chat = getattr(config, "chat", None)
    harness = getattr(chat, "harness", None)

    if harness is None or not getattr(harness, "enabled", False):
        return None

    url = str(getattr(harness, "url", "") or "").strip()

    if not url:
        logger.warning("The chat harness is enabled without a url")
        return None

    try:
        mode = normalize_mode(getattr(harness, "mode", None))
    except ValueError:
        logger.warning("The chat harness permission mode is unknown, using readonly")
        mode = READONLY_MODE

    mcp_host = str(getattr(harness, "mcp_host", "") or DEFAULT_MCP_HOST)
    mcp_port = int(getattr(harness, "mcp_port", 0) or DEFAULT_MCP_PORT)
    mcp_url = str(getattr(harness, "mcp_url", "") or "").strip()

    if not mcp_url:
        # The harness reaches the tools through the MCP endpoint of this
        # process, which never listens on the internal port.
        mcp_url = f"http://127.0.0.1:{mcp_port}{DEFAULT_MCP_PATH}"

    return HarnessSettings(
        url=url.rstrip("/"),
        agent=str(getattr(harness, "agent", "") or DEFAULT_AGENT),
        mode=mode,
        mcp_url=mcp_url,
        mcp_host=mcp_host,
        mcp_port=mcp_port,
        model=model,
        runtime=None,
    )


def resolve_enabled_skills(config: Any) -> list[str]:
    """Return the names of the prompt skills a run may use.

    Frigate owns the skill format, so the roots are scanned here for every run:
    a skill that was added or removed is seen by the next run, and the names
    that reach the harness are the ones that passed validation.

    A process skill is carried by the executable skill runtime and reaches the
    agent as an ordinary chat tool instead, so its name is never sent to the
    harness and its body never enters the context of a run.

    Args:
        config: The Frigate config, or None when it is not available.

    Returns:
        The prompt skill names, a user skill shadowing a shipped skill of the
        same name.
    """
    chat = getattr(config, "chat", None)
    skills = getattr(chat, "skills", None)
    enabled = getattr(skills, "enabled", None)
    wanted = [str(name) for name in enabled] if enabled else None
    found = discover_skills(default_roots(), enabled=wanted)

    return [skill.name for skill in found.skills if skill.kind == "prompt"]


class RunRegistry:
    """The runs the harness is serving and the tools they may call.

    The MCP endpoint answers in its own thread, so every read and write is
    guarded.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active: dict[str, str] = {}
        self._approved: dict[str, set[str]] = {}

    def start(self, run_id: str, conversation_id: str) -> None:
        """Record that a run is being served for a conversation."""
        with self._lock:
            self._active[run_id] = conversation_id
            self._approved.setdefault(run_id, set())

    def finish(self, run_id: str) -> None:
        """Record that a run is over, which also ends its token."""
        with self._lock:
            self._active.pop(run_id, None)
            self._approved.pop(run_id, None)

    def is_active(self, run_id: str) -> bool:
        """Return whether a run is still being served."""
        with self._lock:
            return run_id in self._active

    def active_for_conversation(self, conversation_id: str) -> str | None:
        """Return the run a conversation is being served by, if any."""
        with self._lock:
            for run_id, owner in self._active.items():
                if owner == conversation_id:
                    return run_id

            return None

    def approve_tool(self, run_id: str, tool_name: str) -> None:
        """Record that the operator approved a tool for a run."""
        with self._lock:
            self._approved.setdefault(run_id, set()).add(tool_name)

    def is_tool_approved(self, run_id: str, tool_name: str) -> bool:
        """Return whether a tool was approved for a run."""
        with self._lock:
            return tool_name in self._approved.get(run_id, set())

    def clear(self) -> None:
        """Forget every run."""
        with self._lock:
            self._active.clear()
            self._approved.clear()


_registry = RunRegistry()


def get_run_registry() -> RunRegistry:
    """Return the registry every harness run of this process shares."""
    return _registry


_fallback_key: OctKey | None = None
_fallback_lock = threading.Lock()


def token_key(app: Any) -> OctKey:
    """Return the key that signs and verifies run tokens.

    Args:
        app: The Frigate app the runs belong to.

    Returns:
        The key the app signs its tokens with, or a key that lives in this
        process when authentication is disabled.
    """
    global _fallback_key

    key = getattr(app, "jwt_token", None)

    if key is not None:
        return key

    with _fallback_lock:
        if _fallback_key is None:
            # Signing and verifying both happen here, so a key that never
            # leaves this process is enough.
            _fallback_key = OctKey.import_key(secrets.token_bytes(32))

        return _fallback_key


def paused_calls(conversation_id: str) -> PausedRun | None:
    """Return the approvals a conversation is paused on, when it is paused.

    A paused run leaves its approvals in the conversation table, which is what
    lets a refresh or a restart see them again. The registry says whether the
    run itself is still being served.

    Args:
        conversation_id: The conversation to look at.

    Returns:
        The paused run, or None when nothing is waiting for a decision.
    """
    rows = list(
        ChatPendingApproval.select()
        .where(
            (ChatPendingApproval.conversation_id == conversation_id)
            & (ChatPendingApproval.status == "pending")
        )
        .order_by(ChatPendingApproval.created_at)
    )

    if not rows:
        return None

    run_id = str(rows[-1].run_id or "") or None

    if run_id is None:
        run_id = get_run_registry().active_for_conversation(conversation_id)

    calls = [
        {
            "id": row.call_id,
            "name": row.tool_name,
            "arguments": row.arguments or {},
        }
        for row in rows
    ]

    return PausedRun(run_id=run_id, calls=calls)


def _fail(response: httpx.Response) -> None:
    """Raise the error a harness response describes."""
    code = ""
    message = f"The harness answered {response.status_code}."

    try:
        body = response.json()
    except ValueError:
        body = None

    if isinstance(body, Mapping):
        error = body.get("error")

        if isinstance(error, Mapping):
            code = str(error.get("code") or "")
            message = str(error.get("message") or message)

    if response.status_code >= 500 or code in UNAVAILABLE_CODES:
        raise HarnessUnavailable(message)

    raise HarnessRejected(response.status_code, code, message)


class HarnessClient:
    """Speaks the harness contract over HTTP."""

    def __init__(
        self,
        base_url: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = HARNESS_TIMEOUT,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url, transport=transport, timeout=timeout
        )

    async def aclose(self) -> None:
        """Close the connections of this client."""
        await self._client.aclose()

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            return await self._client.request(method, path, **kwargs)
        except httpx.HTTPError as err:
            raise HarnessUnavailable(
                f"The harness could not be reached: {err}"
            ) from err

    async def health(self) -> dict[str, Any]:
        """Return what the harness reports about itself.

        Returns:
            The readiness payload of the harness.

        Raises:
            HarnessUnavailable: If the harness is not ready or unreachable.
        """
        response = await self._request("GET", "/healthz")

        if response.status_code != 200:
            _fail(response)

        payload = response.json()

        return payload if isinstance(payload, dict) else {}

    async def probe_model(
        self, model: dict[str, Any], runtime: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Ask the harness to build and use a temporary model.

        Args:
            model: The base URL, model name, and API key to probe.
            runtime: Optional runtime parameters for the probe.

        Returns:
            The probe result, including the model name and latency.

        Raises:
            HarnessUnavailable: If the harness cannot serve the probe.
            HarnessRejected: If the harness refused the model.
        """
        response = await self._request(
            "POST",
            "/v1/model/probe",
            json={"model": model, "runtime": runtime},
        )

        if response.status_code != 200:
            _fail(response)

        payload = response.json()

        return payload if isinstance(payload, dict) else {}

    async def create_run(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Ask the harness to start a run.

        Args:
            payload: The run request.

        Returns:
            The summary of the new run.

        Raises:
            HarnessUnavailable: If the harness cannot serve the run.
            HarnessRejected: If the harness refused the run.
        """
        response = await self._request("POST", "/v1/runs", json=payload)

        if response.status_code not in (200, 201):
            _fail(response)

        summary = response.json()

        return summary if isinstance(summary, dict) else {}

    async def summary(self, run_id: str) -> dict[str, Any]:
        """Return what the harness knows about a run.

        Args:
            run_id: The run to read.

        Returns:
            The summary, which carries the sequence number of the newest event.

        Raises:
            HarnessUnavailable: If the harness cannot be reached.
            HarnessRejected: If the run is unknown.
        """
        response = await self._request("GET", f"/v1/runs/{run_id}")

        if response.status_code != 200:
            _fail(response)

        summary = response.json()

        return summary if isinstance(summary, dict) else {}

    async def resume(self, run_id: str, decisions: list[dict[str, str]]) -> None:
        """Answer every approval a run is paused on.

        Args:
            run_id: The run to continue.
            decisions: One `call_id` and `decision` pair per pending call.
        """
        response = await self._request(
            "POST", f"/v1/runs/{run_id}/resume", json={"decisions": decisions}
        )

        if response.status_code not in (200, 202):
            _fail(response)

    async def cancel(self, run_id: str) -> None:
        """Stop a run. A run that cannot be stopped is left alone."""
        try:
            response = await self._request("POST", f"/v1/runs/{run_id}/cancel")
        except HarnessError as err:
            logger.warning("Run %s could not be cancelled: %s", run_id, err)
            return

        if response.status_code not in (200, 202, 404):
            logger.warning(
                "Run %s could not be cancelled: the harness answered %s",
                run_id,
                response.status_code,
            )

    async def events(
        self, run_id: str, after: int = 0
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield the events of a run, starting after a sequence number.

        Args:
            run_id: The run to read.
            after: The last sequence number that was already read.

        Yields:
            One contract event at a time.

        Raises:
            HarnessUnavailable: If the harness cannot be read.
        """
        try:
            async with self._client.stream(
                "GET", f"/v1/runs/{run_id}/events", params={"after": after}
            ) as response:
                if response.status_code != 200:
                    await response.aread()
                    _fail(response)
                    return

                async for line in response.aiter_lines():
                    line = line.strip()

                    if not line:
                        continue

                    try:
                        event = json.loads(line)
                    except ValueError:
                        logger.warning("The harness sent a line that is not JSON")
                        continue

                    if isinstance(event, dict):
                        yield event
        except httpx.HTTPError as err:
            # The text of a transport error is often empty, so the type of the
            # error is what tells a timeout from a refused connection.
            raise HarnessUnavailable(
                f"The harness could not be read: {type(err).__name__}({err})"
            ) from err


def build_client(settings: HarnessSettings) -> HarnessClient:
    """Return a client for the configured harness."""
    return HarnessClient(settings.url)


def _encode(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload).encode("utf-8") + b"\n"


def _message_text(content: Any) -> str:
    """Return the text of a stored message, whatever shape it has."""
    if isinstance(content, str):
        return content

    if content is None:
        return ""

    return json.dumps(content, default=str)


def _auto_approve(username: str) -> list[str]:
    """Return the tools this user always allows."""
    try:
        return AlwaysAllowPolicy().allowed_tools(username)
    except Exception:
        logger.exception("The always allow policy could not be read")
        return []


def _run_settings(
    body: ChatCompletionRequest, settings: HarnessSettings
) -> HarnessSettings:
    """Return the settings of this run.

    The agent and the permission mode are run level choices, so a request may
    override what the configuration holds. Everything else, the harness URL and
    the MCP endpoint, stays as configured.

    Args:
        body: The parsed chat body.
        settings: What the configuration says.

    Returns:
        The settings the run is created with.
    """
    agent = body.agent or settings.agent
    mode = normalize_mode(body.mode) if body.mode else settings.mode

    if agent == settings.agent and mode == settings.mode:
        return settings

    return replace(settings, agent=agent, mode=mode)


def _run_payload(
    *,
    run_id: str,
    conversation_id: str,
    settings: HarnessSettings,
    run_token: str,
    conversation: list[dict[str, Any]],
    username: str,
    enabled_skills: list[str],
) -> dict[str, Any]:
    """Return the run request for a conversation."""
    system_prompt = ""
    messages: list[dict[str, Any]] = []

    for message in conversation:
        role = str(message.get("role") or "user")
        raw_content = message.get("content")
        if role == "system":
            content: Any = _message_text(raw_content)
        else:
            content = (
                raw_content
                if isinstance(raw_content, list)
                else _message_text(raw_content)
            )

        if role == "system" and not system_prompt and not messages:
            system_prompt = content
            continue

        if role not in ("user", "assistant", "tool", "system"):
            role = "user"

        messages.append({"role": role, "content": content})

    return {
        "run_id": run_id,
        "conversation_id": conversation_id,
        "agent": settings.agent,
        "mode": settings.mode,
        "mcp_url": settings.mcp_url,
        "run_token": run_token,
        "system_prompt": system_prompt,
        "messages": messages,
        "auto_approve": _auto_approve(username),
        "enabled_skills": enabled_skills,
        "model": settings.model,
        "runtime": settings.runtime,
    }


def _translate(event: dict[str, Any], state: _RunState) -> list[dict[str, Any]]:
    """Return the response chunks one contract event produces.

    Args:
        event: The contract event.
        state: What the run accumulated so far.

    Returns:
        The chunks to send, in order. An event the client does not see
        produces none.
    """
    kind = str(event.get("type") or "")

    if kind == BLOCK_START:
        return _block_start(event, state)

    if kind == BLOCK_DELTA:
        return _block_delta(event, state)

    if kind == BLOCK_END:
        return _block_end(event, state)

    if kind == CONTENT_DELTA:
        delta = event.get("delta")

        if not isinstance(delta, str) or not delta:
            return []

        state.answer += delta
        return [{"type": "content", "delta": delta}]

    if kind == STATS:
        usage = event.get("usage")
        return [{"type": "stats", **(usage if isinstance(usage, dict) else {})}]

    if kind == APPROVAL_REQUIRED:
        call_id = str(event.get("call_id") or "")
        tool = str(event.get("tool") or "")

        if not call_id or not tool:
            return []

        arguments = event.get("arguments")
        state.awaiting.append(
            {
                "id": call_id,
                "name": tool,
                "arguments": dict(arguments) if isinstance(arguments, Mapping) else {},
            }
        )
        return []

    if kind == RUN_TERMINAL:
        state.status = str(event.get("status") or "")
        error = event.get("error")
        state.error = str(error) if error else None
        return []

    return []


def _block_start(event: dict[str, Any], state: _RunState) -> list[dict[str, Any]]:
    """Open the block the harness reports."""
    block_id = str(event.get("block_id") or "")

    if not block_id or state.recorder.get(block_id) is not None:
        return []

    block = state.recorder.start(
        str(event.get("kind") or ""),
        title=event.get("title"),
        parent_id=event.get("parent_id"),
        meta=event.get("meta") or None,
        block_id=block_id,
    )

    return [trace_start_chunk(block)]


def _block_delta(event: dict[str, Any], state: _RunState) -> list[dict[str, Any]]:
    """Append text to an open block."""
    block_id = str(event.get("block_id") or "")
    delta = event.get("delta")
    block = state.recorder.get(block_id) if block_id else None

    if block is None or not isinstance(delta, str) or not delta:
        return []

    state.recorder.append(block_id, delta)
    chunks = [trace_delta_chunk(block_id, delta)]

    if block.kind == "thought":
        chunks.append({"type": "reasoning", "delta": delta})

    return chunks


def _block_end(event: dict[str, Any], state: _RunState) -> list[dict[str, Any]]:
    """Close an open block."""
    block_id = str(event.get("block_id") or "")

    if not block_id or state.recorder.get(block_id) is None:
        return []

    block = state.recorder.finish(
        block_id,
        status=str(event.get("status") or "complete"),
        meta=event.get("meta") or None,
    )
    state.finished.append(block)

    return [trace_end_chunk(block)]


def _new_blocks(conversation_id: str, blocks: list[TraceBlock]) -> list[TraceBlock]:
    """Return the blocks that are not stored yet.

    A block id is the primary key of a stored block, so a block the harness
    sent twice is dropped instead of failing the whole run.
    """
    ids = [block.id for block in blocks]
    known = {
        row.id
        for row in ChatTraceBlock.select(ChatTraceBlock.id).where(
            (ChatTraceBlock.conversation_id == conversation_id)
            & (ChatTraceBlock.id.in_(ids))
        )
    }

    return [block for block in blocks if block.id not in known]


def _attach_blocks(conversation_id: str, message_id: str) -> None:
    """Attach the blocks that have no message to the answer they produced.

    The blocks of a run are stored while the run streams, before the answer
    exists. Attaching them here keeps a resumed run in one piece: the blocks of
    the round that paused and the blocks of the round that answered end up on
    the same message.
    """
    ChatTraceBlock.update(message_id=message_id).where(
        (ChatTraceBlock.conversation_id == conversation_id)
        & (ChatTraceBlock.message_id.is_null())
    ).execute()


def _drain_artifacts(state: _RunState) -> list[dict[str, Any]]:
    """Return the artifact chunks the tools of a run produced since the last drain.

    The MCP server queues artifacts per run because the harness calls the tools
    over MCP. The queue is drained here, next to the events that triggered the
    calls, and an artifact is sent once per run even when a tool result is
    repeated.
    """
    from myVision.api.mcp_server import take_artifacts
    from myVision.genai.artifacts import artifact_chunk_from_payload

    chunks: list[dict[str, Any]] = []

    for payload in take_artifacts(state.run_id):
        artifact_id = payload.get("id") if isinstance(payload, dict) else None

        if not isinstance(artifact_id, str) or artifact_id in state.sent_artifacts:
            continue

        state.sent_artifacts.add(artifact_id)
        state.artifact_ids.append(artifact_id)
        chunks.append(artifact_chunk_from_payload(payload))

    return chunks


def _close_open_blocks(state: _RunState, status: str) -> list[dict[str, Any]]:
    """Close the blocks a run left open and return the chunks that close them."""
    chunks: list[dict[str, Any]] = []

    for block in state.recorder.blocks():
        if block.ended_at is not None:
            continue

        closed = state.recorder.finish(block.id, status=status)
        state.finished.append(closed)
        chunks.append(trace_end_chunk(closed))

    return chunks


async def _store_blocks(state: _RunState) -> None:
    """Store the blocks that closed since the last call."""
    blocks = [block for block in state.finished if block.id not in state.stored]
    state.finished = []

    if not blocks:
        return

    for block in blocks:
        state.stored.add(block.id)

    fresh = await asyncio.to_thread(_new_blocks, state.conversation_id, blocks)

    if fresh:
        await asyncio.to_thread(store_trace_blocks, state.conversation_id, fresh, None)


async def _rollback_trials(state: _RunState) -> None:
    """Roll back camera trials a finished run still owns."""
    from myVision.api.chat import _rollback_trials_for_run

    if state.request is not None:
        await asyncio.to_thread(_rollback_trials_for_run, state.request, state.run_id)


async def _stop(client: HarnessClient, registry: RunRegistry, state: _RunState) -> None:
    """Cancel a run that cannot continue and release what it holds."""
    from myVision.api.chat import _record_approval_failures
    from myVision.api.mcp_server import clear_artifacts

    state.stopped = True
    registry.finish(state.run_id)
    await client.cancel(state.run_id)
    clear_artifacts(state.run_id)
    await _rollback_trials(state)

    if state.awaiting:
        await asyncio.to_thread(
            _record_approval_failures,
            state.conversation_id,
            [call["id"] for call in state.awaiting],
        )


async def _events(
    client: HarnessClient,
    registry: RunRegistry,
    state: _RunState,
    request: Any,
) -> AsyncIterator[dict[str, Any]]:
    """Yield the chunks of one run, from its first event to its last.

    Args:
        client: The harness client.
        registry: The registry the run is recorded in.
        state: What the run accumulates.
        request: The chat request, used to notice a disconnected client.

    Yields:
        The chunks to send, in order.
    """
    try:
        for chunk in _drain_artifacts(state):
            yield chunk

        async for event in client.events(state.run_id, after=state.cursor):
            seq = event.get("seq")

            if isinstance(seq, int) and seq > state.cursor:
                state.cursor = seq

            if await request.is_disconnected():
                logger.debug("Client disconnected, stopping run %s", state.run_id)
                await _stop(client, registry, state)
                return

            for chunk in _translate(event, state):
                yield chunk

            for chunk in _drain_artifacts(state):
                yield chunk

            await _store_blocks(state)
    except BaseException:
        await _stop(client, registry, state)
        raise

    if state.awaiting:
        # The run waits for a decision and keeps its tools and its token.
        return

    if state.status is None:
        logger.warning("Run %s ended without a terminal event", state.run_id)
        await _stop(client, registry, state)
        return

    registry.finish(state.run_id)


async def _finish(
    state: _RunState, conversation: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Return the closing chunks of a run and store what it produced."""
    from myVision.api.chat import _append_messages, _store_pending_approvals
    from myVision.genai.artifacts import bind_artifacts_to_message

    if state.stopped:
        return []

    artifact_chunks = _drain_artifacts(state)

    if state.awaiting:
        await asyncio.to_thread(
            _store_pending_approvals,
            state.conversation_id,
            state.run_id,
            state.awaiting,
        )
        return artifact_chunks + [
            {"type": "messages", "messages": conversation},
            {"type": "approval_required", "tool_calls": state.awaiting},
            {"type": "done"},
        ]

    await _rollback_trials(state)
    closing = _close_open_blocks(
        state, "complete" if state.status == TERMINAL_COMPLETED else "failed"
    )
    await _store_blocks(state)

    if state.status == TERMINAL_COMPLETED:
        final = {"role": "assistant", "content": state.answer}
        message_ids = await asyncio.to_thread(
            _append_messages, state.conversation_id, [final]
        )

        if message_ids:
            await asyncio.to_thread(
                _attach_blocks, state.conversation_id, message_ids[0]
            )

            if state.artifact_ids:
                await asyncio.to_thread(
                    bind_artifacts_to_message, state.artifact_ids, message_ids[0]
                )

        return (
            closing
            + artifact_chunks
            + [
                {"type": "messages", "messages": conversation + [final]},
                {"type": "done"},
            ]
        )

    if state.status == TERMINAL_CANCELLED:
        return closing + artifact_chunks + [{"type": "done"}]

    return (
        closing
        + artifact_chunks
        + [
            {"type": "error", "error": state.error or UNKNOWN_ANSWER},
            {"type": "done"},
        ]
    )


async def _stream(
    client: HarnessClient,
    registry: RunRegistry,
    state: _RunState,
    request: Any,
    conversation: list[dict[str, Any]],
) -> AsyncIterator[bytes]:
    """Yield the response body of a streaming run."""
    try:
        yield _encode(
            {"type": "conversation", "conversation_id": state.conversation_id}
        )

        try:
            async for chunk in _events(client, registry, state, request):
                yield _encode(chunk)
        except HarnessError as err:
            logger.warning("Run %s failed: %s", state.run_id, err)
            yield _encode({"type": "error", "error": str(err)})
            yield _encode({"type": "done"})
            return

        for chunk in await _finish(state, conversation):
            yield _encode(chunk)
    finally:
        await client.aclose()


def _error(message: str, status_code: int) -> JSONResponse:
    """Return a readable error, as the other chat errors do."""
    return JSONResponse(content={"error": message}, status_code=status_code)


def _json(response: ChatCompletionResponse) -> JSONResponse:
    """Return a completion the way the built-in loop returns one."""
    return JSONResponse(content=response.model_dump())


async def _respond(
    client: HarnessClient,
    registry: RunRegistry,
    state: _RunState,
    request: Any,
    body: ChatCompletionRequest,
    conversation: list[dict[str, Any]],
) -> Response:
    """Return the response of a run that was accepted by the harness."""
    if body.stream:
        return StreamingResponse(
            _stream(client, registry, state, request, conversation),
            media_type=NDJSON_MEDIA_TYPE,
            headers=STREAM_HEADERS,
        )

    try:
        async for _ in _events(client, registry, state, request):
            pass

        await _finish(state, conversation)
    except HarnessError as err:
        logger.warning("Run %s failed: %s", state.run_id, err)
        return _error(f"The harness could not finish the run: {err}", 503)

    if state.awaiting:
        return _json(
            ChatCompletionResponse(
                conversation_id=state.conversation_id,
                message=ChatMessageResponse(
                    role="assistant",
                    content=None,
                    tool_calls=[ToolCallInvocation(**call) for call in state.awaiting],
                ),
                finish_reason="approval_required",
                messages=list(conversation),
            )
        )

    if state.status == TERMINAL_COMPLETED:
        final = {"role": "assistant", "content": state.answer}
        return _json(
            ChatCompletionResponse(
                conversation_id=state.conversation_id,
                message=ChatMessageResponse(role="assistant", content=state.answer),
                finish_reason="stop",
                messages=list(conversation) + [final],
            )
        )

    if state.status == TERMINAL_CANCELLED:
        return _json(
            ChatCompletionResponse(
                conversation_id=state.conversation_id,
                message=ChatMessageResponse(role="assistant", content=None),
                finish_reason="cancelled",
                messages=list(conversation),
            )
        )

    return JSONResponse(
        content={"error": state.error or UNKNOWN_ANSWER},
        status_code=502,
    )


async def _abandon(
    client: HarnessClient,
    registry: RunRegistry,
    *,
    request: Any,
    allowed_cameras: list[str],
    conversation_id: str,
    conversation: list[dict[str, Any]],
    paused: PausedRun,
) -> None:
    """Decline the approvals of a run the client moved on from."""
    from myVision.api.chat import (
        _append_messages,
        _execute_pending_tools,
        _pending_tool_calls_from_tail,
        _record_approval_decisions,
    )

    if paused.run_id:
        await client.cancel(paused.run_id)
        registry.finish(paused.run_id)

    statuses = {call["id"]: "rejected" for call in paused.calls}

    # A run of the built-in loop left its tool calls in the transcript, and a
    # transcript that ends with unanswered tool calls cannot be sent again.
    tail = _pending_tool_calls_from_tail(conversation)

    if tail:
        _declined, results, extra = await _execute_pending_tools(
            tail,
            request,
            allowed_cameras,
            decisions={call["id"]: "reject" for call in tail},
        )
        await asyncio.to_thread(_append_messages, conversation_id, results + extra)
        conversation.extend(results)
        conversation.extend(extra)
        statuses.update({call["id"]: "rejected" for call in tail})

    await asyncio.to_thread(_record_approval_decisions, conversation_id, statuses)


async def _resume(
    client: HarnessClient,
    registry: RunRegistry,
    *,
    body: ChatCompletionRequest,
    conversation_id: str,
    conversation: list[dict[str, Any]],
    paused: PausedRun,
    request: Any,
) -> Response:
    """Answer the approvals a run is paused on and continue it."""
    from myVision.api.chat import (
        _record_approval_decisions,
        _record_approval_failures,
    )

    run_id = paused.run_id
    call_ids = [call["id"] for call in paused.calls]

    if not run_id:
        await asyncio.to_thread(_record_approval_failures, conversation_id, call_ids)
        return _error(
            "The paused run is gone, so its approvals cannot be answered. "
            "Send a new message to start over.",
            409,
        )

    active = registry.active_for_conversation(conversation_id)

    if active is not None and active != run_id:
        return _error("This conversation already has a run in progress.", 409)

    decisions: list[dict[str, str]] = []
    statuses: dict[str, str] = {}

    for call in paused.calls:
        approved = body.tool_decisions.get(call["id"]) == "approve"
        decisions.append(
            {
                "call_id": call["id"],
                "decision": DECISION_APPROVE if approved else DECISION_DENY,
            }
        )
        statuses[call["id"]] = "approved" if approved else "rejected"

    # The run keeps its token and its approved tools while it continues, so
    # both are recorded before the harness is told to go on.
    registry.start(run_id, conversation_id)

    for call in paused.calls:
        if statuses[call["id"]] == "approved":
            registry.approve_tool(run_id, call["name"])

    try:
        # The events of the round that paused were already read, so the run
        # continues after the newest event the harness has.
        summary = await client.summary(run_id)
        cursor = int(summary.get("last_seq") or 0)
        await client.resume(run_id, decisions)
    except HarnessError as err:
        registry.finish(run_id)
        await asyncio.to_thread(_record_approval_failures, conversation_id, call_ids)
        logger.warning("Run %s could not be resumed: %s", run_id, err)
        return _error(
            f"The paused run could not be resumed: {err}",
            503 if isinstance(err, HarnessUnavailable) else 409,
        )

    await asyncio.to_thread(_record_approval_decisions, conversation_id, statuses)

    state = _RunState(
        run_id=run_id,
        conversation_id=conversation_id,
        cursor=cursor,
        request=request,
    )

    return await _respond(client, registry, state, request, body, conversation)


async def _start(
    client: HarnessClient,
    registry: RunRegistry,
    *,
    request: Any,
    body: ChatCompletionRequest,
    settings: HarnessSettings,
    conversation_id: str,
    username: str,
    role: str,
    cameras: list[str],
    conversation: list[dict[str, Any]],
    new_message: dict[str, Any] | None,
    attachment_ids: list[str] | None = None,
    fallback: Fallback | None = None,
) -> Response | None:
    """Create a run and return its response, or None to use the built-in loop."""
    from myVision.api.chat import _append_messages

    if registry.active_for_conversation(conversation_id) is not None:
        return _error("This conversation already has a run in progress.", 409)

    run_id = uuid.uuid4().hex
    run_settings = _run_settings(body, settings)

    try:
        run_token = create_run_token(
            token_key(request.app),
            run_id=run_id,
            user=username,
            role=role,
            cameras=cameras,
            mode=run_settings.mode,
            conversation_id=conversation_id,
        )
    except ValueError as err:
        logger.warning("A run token could not be issued: %s", err)
        note_fallback(fallback, REASON_NO_TOKEN)
        return None

    messages = conversation + [new_message] if new_message is not None else conversation
    try:
        messages_for_model = await asyncio.to_thread(
            expand_attachments_for_model, messages
        )
    except AttachmentExpansionError as err:
        return _error(str(err), 400)
    # The skill roots are scanned for every run, so a skill that was added or
    # removed is seen by the next run.
    enabled_skills = await asyncio.to_thread(
        resolve_enabled_skills, getattr(request.app, "frigate_config", None)
    )
    payload = _run_payload(
        run_id=run_id,
        conversation_id=conversation_id,
        settings=run_settings,
        run_token=run_token,
        conversation=messages_for_model,
        username=username,
        enabled_skills=enabled_skills,
    )
    registry.start(run_id, conversation_id)

    try:
        await client.create_run(payload)
    except HarnessUnavailable:
        # Nothing was stored yet, so the built-in loop can still answer this
        # request from the same transcript.
        registry.finish(run_id)
        raise
    except HarnessRejected as err:
        registry.finish(run_id)

        if new_message is not None:
            await asyncio.to_thread(
                _append_messages,
                conversation_id,
                [new_message],
                attachment_ids=attachment_ids,
                username=username,
            )
            conversation.append(new_message)

        logger.warning("The harness refused run %s: %s", run_id, err)
        return _error(
            err.message, err.status_code if 400 <= err.status_code < 500 else 502
        )

    if new_message is not None:
        await asyncio.to_thread(
            _append_messages,
            conversation_id,
            [new_message],
            attachment_ids=attachment_ids,
            username=username,
        )
        conversation.append(new_message)

    state = _RunState(
        run_id=run_id,
        conversation_id=conversation_id,
        request=request,
    )

    return await _respond(client, registry, state, request, body, conversation)


async def complete(
    *,
    request: Any,
    body: ChatCompletionRequest,
    settings: HarnessSettings,
    conversation_id: str,
    username: str,
    allowed_cameras: list[str],
    conversation: list[dict[str, Any]],
    new_message: dict[str, Any] | None = None,
    attachment_ids: list[str] | None = None,
    fallback: Fallback | None = None,
) -> Response | None:
    """Answer a chat request with the harness.

    Args:
        request: The chat request.
        body: The parsed chat body.
        settings: Where the harness is and how runs are created.
        conversation_id: The conversation the request belongs to.
        username: The user the run acts as.
        allowed_cameras: The cameras the run may touch.
        conversation: The stored transcript, system message first.
        fallback: Optional record of why the request went back to the built-in
            loop, so the caller can tell the client that agent mode was not
            used.

    Returns:
        The response to send, or None when the built-in loop should answer.
    """
    from myVision.api.chat import _pending_tool_calls_from_tail

    role = str(request.headers.get("remote-role") or "")
    cameras = list(dict.fromkeys(camera for camera in allowed_cameras if camera))

    if not role or not cameras:
        logger.info("The harness needs a role and a camera, using the built-in loop")
        note_fallback(fallback, REASON_NO_IDENTITY)
        return None

    if _pending_tool_calls_from_tail(conversation) is not None:
        # The built-in loop paused this conversation, so it is the one that
        # knows how to answer the approvals it stored.
        logger.info("The conversation was paused by the built-in loop, using it")
        note_fallback(fallback, REASON_BUILTIN_PAUSE)
        return None

    registry = get_run_registry()
    client = build_client(settings)
    response: Response | None = None

    try:
        paused = await asyncio.to_thread(paused_calls, conversation_id)

        if paused is not None:
            if body.message is None:
                response = await _resume(
                    client,
                    registry,
                    body=body,
                    conversation_id=conversation_id,
                    conversation=conversation,
                    paused=paused,
                    request=request,
                )

                return response

            await _abandon(
                client,
                registry,
                request=request,
                allowed_cameras=allowed_cameras,
                conversation_id=conversation_id,
                conversation=conversation,
                paused=paused,
            )

        if new_message is None and body.message is not None:
            new_message = {"role": "user", "content": body.message.content}
        response = await _start(
            client,
            registry,
            request=request,
            body=body,
            settings=settings,
            conversation_id=conversation_id,
            username=username,
            role=role,
            cameras=cameras,
            conversation=conversation,
            new_message=new_message,
            attachment_ids=attachment_ids,
            fallback=fallback,
        )

        return response
    except HarnessUnavailable as err:
        logger.warning("The harness is unavailable: %s", err)
        note_fallback(fallback, REASON_HARNESS_UNAVAILABLE)
        return None
    finally:
        # A live stream reads its events after this function returned, so it
        # closes the client itself once the stream is over.
        if not isinstance(response, StreamingResponse):
            await client.aclose()


def build_harness_mcp_app(frigate_app: Any) -> Any:
    """Return the MCP app that serves the tools of harness runs.

    Args:
        frigate_app: The Frigate app the tools run against.

    Returns:
        The MCP app.
    """
    from myVision.api.mcp_server import create_mcp_app

    registry = get_run_registry()

    return create_mcp_app(
        frigate_app,
        token_key(frigate_app),
        is_run_active=registry.is_active,
        always_allow=AlwaysAllowPolicy(),
        is_tool_approved=registry.is_tool_approved,
        memory_store=None,
    )


def start_mcp_endpoint(frigate_app: Any) -> threading.Thread | None:
    """Start the MCP endpoint the harness reaches the tools through.

    Args:
        frigate_app: The Frigate app the tools run against.

    Returns:
        The thread serving the endpoint, or None when no harness is configured
        or the endpoint is misconfigured.
    """
    from myVision.api.mcp_server import build_mcp_settings, create_mcp_server

    config = getattr(frigate_app, "frigate_config", None)
    settings = resolve_harness_settings(config)

    if settings is None:
        return None

    try:
        mcp_settings = build_mcp_settings(
            config, enabled=True, host=settings.mcp_host, port=settings.mcp_port
        )
    except ValueError:
        logger.exception("The chat MCP endpoint is misconfigured and was not started")
        return None

    server = create_mcp_server(build_harness_mcp_app(frigate_app), mcp_settings)
    thread = threading.Thread(target=server.run, name="chat-mcp", daemon=True)
    thread.start()
    logger.info(
        "The chat MCP endpoint is listening on %s:%s",
        mcp_settings.host,
        mcp_settings.port,
    )

    return thread
