"""Streaming tool orchestration and approval helpers for chat."""

import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from myVision.api.agent_permissions import AlwaysAllowPolicy
from myVision.api.chat_util import format_events_with_local_time
from myVision.api.defs.request.chat_body import ChatCompletionRequest
from myVision.api.defs.response.chat_response import ToolCall
from myVision.genai.tool_images import split_tool_image
from myVision.genai.trace_blocks import TraceBlock, TraceRecorder
from myVision.genai.utils import parse_tool_calls_from_message

logger = logging.getLogger(__name__)

# Tool result recorded for a rejected write tool call. Providers require a
# result for every requested call; the user's intent is conveyed in a
# follow-up user message built by _rejection_message.
TOOL_REJECTED_RESULT: dict[str, str] = {"error": "user_rejected"}

ToolExecutor = Callable[
    [str, dict[str, Any], Any, list[str]],
    Awaitable[Any],
]


def pending_tool_calls_from_tail(
    conversation: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """Return the tool calls of a trailing assistant message, if any."""
    if not conversation:
        return None
    tail = conversation[-1]
    if tail.get("role") != "assistant" or not tail.get("tool_calls"):
        return None
    return parse_tool_calls_from_message(tail)


def with_server_ids(tool_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Give each model tool call a unique id."""
    return [{**tc, "id": uuid.uuid4().hex[:9]} for tc in tool_calls]


def always_allowed_tools(
    username: str,
    policy_factory: Callable[[], AlwaysAllowPolicy] = AlwaysAllowPolicy,
) -> set[str]:
    """Return the write tools this user always allows."""
    try:
        return set(policy_factory().allowed_tools(username))
    except (OSError, ValueError):
        logger.exception("The always allow policy could not be read")
        return set()


def tool_calls_awaiting_approval(
    pending_tool_calls: list[dict[str, Any]],
    body: ChatCompletionRequest,
    write_tools: set[str],
    always_allowed: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Return the write tool calls the user still has to decide on."""
    allowed = always_allowed or set()

    return [
        {
            "id": tc["id"],
            "name": tc["name"],
            "arguments": tc.get("arguments") or {},
        }
        for tc in pending_tool_calls
        if tc["name"] in write_tools
        and tc["name"] not in allowed
        and tc["id"] not in body.tool_decisions
    ]


def rejection_message(tool_names: list[str]) -> dict[str, Any]:
    """User message telling the model a rejected call should not proceed."""
    names = ", ".join(name.replace("_", " ") for name in tool_names)
    return {
        "role": "user",
        "content": [
            {
                "type": "text",
                "text": (
                    f"I do not want to proceed with the {names} call. Ask me for "
                    "clarification or suggest adjustments instead of running it."
                ),
            }
        ],
    }


async def execute_pending_tools(
    pending_tool_calls: list[dict[str, Any]],
    request: Any,
    allowed_cameras: list[str],
    executor: ToolExecutor,
    decisions: dict[str, str] | None = None,
    failed_calls: list[str] | None = None,
    timings: dict[str, int] | None = None,
) -> tuple[list[ToolCall], list[dict[str, Any]], list[dict[str, Any]]]:
    """Execute a list of tool calls, honoring user rejection decisions."""
    tool_calls_out: list[ToolCall] = []
    tool_results: list[dict[str, Any]] = []
    extra_messages: list[dict[str, Any]] = []
    rejected_tools: list[str] = []
    for tool_call in pending_tool_calls:
        tool_name = tool_call["name"]
        tool_args = tool_call.get("arguments") or {}
        tool_call_id = tool_call["id"]
        if decisions and decisions.get(tool_call_id) == "reject":
            logger.debug(
                "Tool %s (id: %s) was rejected by the user", tool_name, tool_call_id
            )
            rejected_tools.append(tool_name)
            rejected_content = json.dumps(TOOL_REJECTED_RESULT)
            tool_calls_out.append(
                ToolCall(name=tool_name, arguments=tool_args, response=rejected_content)
            )
            tool_results.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call_id,
                    "content": rejected_content,
                }
            )
            continue
        logger.debug(
            f"Executing tool: {tool_name} (id: {tool_call_id}) with arguments: {json.dumps(tool_args, indent=2)}"
        )
        started = time.perf_counter()
        try:
            tool_result = await executor(tool_name, tool_args, request, allowed_cameras)
            if isinstance(tool_result, dict) and tool_result.get("error"):
                logger.error(
                    "Tool call %s (id: %s) returned error: %s. Arguments: %s",
                    tool_name,
                    tool_call_id,
                    tool_result.get("error"),
                    json.dumps(tool_args),
                )
                if failed_calls is not None:
                    failed_calls.append(tool_call_id)
            if tool_name == "search_objects" and isinstance(tool_result, list):
                tool_result = format_events_with_local_time(tool_result)
                keys = {
                    "id",
                    "camera",
                    "label",
                    "zones",
                    "start_time_local",
                    "end_time_local",
                    "sub_label",
                    "event_count",
                }
                tool_result = [
                    {k: evt[k] for k in keys if k in evt}
                    for evt in tool_result
                    if isinstance(evt, dict)
                ]

            # Extract _image_url from tool results — images can only be sent
            # in user messages, not tool results
            tool_result, image_message = split_tool_image(tool_result)
            if image_message is not None:
                extra_messages.append(image_message)

            result_content = (
                json.dumps(tool_result)
                if isinstance(tool_result, (dict, list))
                else (tool_result if isinstance(tool_result, str) else str(tool_result))
            )
            tool_calls_out.append(
                ToolCall(name=tool_name, arguments=tool_args, response=result_content)
            )
            tool_results.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call_id,
                    "content": result_content,
                }
            )
        except Exception as e:
            logger.exception(
                "Error executing tool %s (id: %s): %s. Arguments: %s",
                tool_name,
                tool_call_id,
                e,
                json.dumps(tool_args),
            )
            if failed_calls is not None:
                failed_calls.append(tool_call_id)
            error_content = json.dumps({"error": f"Tool execution failed: {str(e)}"})
            tool_calls_out.append(
                ToolCall(name=tool_name, arguments=tool_args, response=error_content)
            )
            tool_results.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call_id,
                    "content": error_content,
                }
            )
        finally:
            if timings is not None:
                timings[tool_call_id] = int((time.perf_counter() - started) * 1000)
    if rejected_tools:
        extra_messages.append(rejection_message(rejected_tools))
    return (tool_calls_out, tool_results, extra_messages)


def tool_error_text(tool_results: list[dict[str, Any]], call_id: str) -> str | None:
    """Return the readable error of a tool call, when its result holds one."""
    for result in tool_results:
        if result.get("tool_call_id") != call_id:
            continue

        try:
            payload = json.loads(result.get("content") or "")
        except (TypeError, ValueError):
            return None

        error = payload.get("error") if isinstance(payload, dict) else None
        return error if isinstance(error, str) else None

    return None


def start_tool_blocks(
    recorder: TraceRecorder,
    pending_tool_calls: list[dict[str, Any]],
    decisions: dict[str, str],
) -> dict[str, TraceBlock]:
    """Start one running tool block per call that is about to run."""
    blocks: dict[str, TraceBlock] = {}

    for tool_call in pending_tool_calls:
        call_id = tool_call["id"]

        if decisions.get(call_id) == "reject":
            continue

        blocks[call_id] = recorder.start(
            "tool",
            title=tool_call["name"],
            meta={
                "call_id": call_id,
                "arguments": tool_call.get("arguments") or {},
            },
        )

    return blocks


def finish_tool_blocks(
    recorder: TraceRecorder,
    blocks: dict[str, TraceBlock],
    tool_results: list[dict[str, Any]],
    timings: dict[str, int],
    failed_calls: list[str],
) -> list[TraceBlock]:
    """Close every started tool block with its status and duration."""
    finished: list[TraceBlock] = []

    for call_id, block in blocks.items():
        duration_ms = timings.get(call_id, 0)

        if call_id in failed_calls:
            error = tool_error_text(tool_results, call_id)

            if error:
                recorder.append(block.id, error)

            finished.append(
                recorder.finish(
                    block.id,
                    status="failed",
                    meta={"duration_ms": duration_ms, "error": error},
                )
            )
        else:
            finished.append(
                recorder.finish(block.id, meta={"duration_ms": duration_ms})
            )

    return finished
