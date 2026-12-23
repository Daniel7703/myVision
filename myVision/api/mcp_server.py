"""MCP server that exposes the chat tools and memory tools to an agent harness.

The endpoint speaks the streamable HTTP transport: one JSON-RPC request per
POST, answered with a single JSON response. It is a separate ASGI app so it can
listen on its own address and never on Frigate's internal port, which is
equivalent to full admin access.

Every request must carry the short-lived run token. The token decides which
tools are listed (permission mode), which cameras a tool may touch, and who the
tool runs as. Tools and their access levels come from the chat tool registry, so
the tool list endpoint, the built-in loop and this server cannot drift apart.
"""

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from joserfc.jwk import OctKey
from starlette.requests import Request as StarletteRequest

from myVision.api.agent_permissions import (
    AlwaysAllowPolicy,
    exposed_tool_specs,
    gate_tool_call,
)
from myVision.api.agent_tokens import AgentRunClaims, validate_run_token
from myVision.api.chat import _embeddings_language, _execute_tool_internal
from myVision.genai.prompts import get_attribute_classifications
from myVision.genai.skill_deployment import deployment_enabled
from myVision.genai.skill_tools import process_skill_tool_specs
from myVision.genai.tool_images import split_tool_image
from myVision.genai.tool_registry import ToolSpec, build_tool_specs

logger = logging.getLogger(__name__)

MCP_PATH = "/mcp"
MCP_PROTOCOL_VERSION = "2025-06-18"
MCP_SERVER_NAME = "frigate"
MCP_DEFAULT_HOST = "0.0.0.0"
MCP_DEFAULT_PORT = 5002

# A JSON-RPC method of this server that is deliberately not a tool, so it never
# shows up in the tools list: the harness drains the extra user messages that
# tools produced.
TAKE_EXTRA_USER_MESSAGES_METHOD = "frigate/take_extra_user_messages"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

# Camera arguments that mean "every camera the caller may see", so they are
# never treated as a request for a camera outside the token's scope.
WILDCARD_CAMERAS = frozenset({"all", "*"})


class RpcError(Exception):
    """A JSON-RPC error to answer the request with."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class McpServerSettings:
    """Where the MCP endpoint listens."""

    enabled: bool = False
    host: str = MCP_DEFAULT_HOST
    port: int = MCP_DEFAULT_PORT


def validate_mcp_port(port: int, *, internal_port: int) -> int:
    """Return the port, refusing anything that is not a usable, safe port.

    Args:
        port: The port the MCP endpoint would bind.
        internal_port: Frigate's internal port, which is equivalent to admin.

    Returns:
        The validated port.

    Raises:
        ValueError: If the port is out of range or is the internal port.
    """
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("The MCP port must be an integer between 1 and 65535")

    if port == internal_port:
        raise ValueError(
            "The MCP endpoint must not listen on myVision's internal port "
            f"({internal_port})"
        )

    return port


def build_mcp_settings(
    config: Any,
    *,
    enabled: bool = False,
    host: str = MCP_DEFAULT_HOST,
    port: int = MCP_DEFAULT_PORT,
) -> McpServerSettings:
    """Build the MCP settings, refusing a port that equals the internal port.

    Args:
        config: The Frigate config, used to read the internal port.
        enabled: Whether the endpoint should be started.
        host: The address to bind.
        port: The port to bind.

    Returns:
        The validated settings.

    Raises:
        ValueError: If the port is out of range or is the internal port.
    """
    internal_port = config.networking.listen.internal_port
    return McpServerSettings(
        enabled=enabled,
        host=host,
        port=validate_mcp_port(port, internal_port=internal_port),
    )


McpToolHandler = Callable[[AgentRunClaims, dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class McpTool:
    """A tool that is not part of the chat registry, such as a memory tool."""

    name: str
    description: str
    input_schema: dict[str, Any]
    handler: McpToolHandler
    annotations: dict[str, Any] | None = None

    def as_definition(self) -> dict[str, Any]:
        """Return the tool in the shape the MCP tools list uses."""
        definition: dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
        }

        if self.annotations:
            definition["annotations"] = self.annotations

        return definition


_EXTRA_TOOLS: dict[str, McpTool] = {}


def register_mcp_tool(tool: McpTool) -> None:
    """Register an extra MCP tool.

    Args:
        tool: The tool to expose. Memory tools are registered this way.
    """
    _EXTRA_TOOLS[tool.name] = tool


def unregister_mcp_tool(name: str) -> None:
    """Remove a previously registered extra tool.

    Args:
        name: The name the tool was registered under.
    """
    _EXTRA_TOOLS.pop(name, None)


def get_mcp_tool(name: str) -> McpTool | None:
    """Return the extra tool registered under this name, if any.

    Args:
        name: The tool name from the request.

    Returns:
        The registered tool, or None.
    """
    return _EXTRA_TOOLS.get(name)


def extra_mcp_tools() -> list[McpTool]:
    """Return every registered extra tool, in registration order."""
    return list(_EXTRA_TOOLS.values())


_PENDING_USER_MESSAGES: dict[str, list[dict[str, Any]]] = {}


def enqueue_extra_user_message(run_id: str, message: dict[str, Any]) -> None:
    """Queue an extra user message for a run.

    Args:
        run_id: The run the message belongs to.
        message: The user message, already in chat message shape.
    """
    _PENDING_USER_MESSAGES.setdefault(run_id, []).append(message)


def take_extra_user_messages(run_id: str) -> list[dict[str, Any]]:
    """Return the queued extra user messages of a run and clear the queue.

    Args:
        run_id: The run to drain.

    Returns:
        The queued messages in the order the tools produced them.
    """
    return _PENDING_USER_MESSAGES.pop(run_id, [])


def clear_extra_user_messages(run_id: str) -> None:
    """Drop the queued extra user messages of a run.

    Args:
        run_id: The run to forget, for example once it has ended.
    """
    _PENDING_USER_MESSAGES.pop(run_id, None)


_PENDING_ARTIFACTS: dict[str, list[dict[str, Any]]] = {}


def enqueue_artifact(run_id: str, artifact: dict[str, Any]) -> None:
    """Queue an artifact announcement for a run.

    Args:
        run_id: The run the artifact belongs to.
        artifact: The artifact summary in chunk payload shape.
    """
    _PENDING_ARTIFACTS.setdefault(run_id, []).append(artifact)


def take_artifacts(run_id: str) -> list[dict[str, Any]]:
    """Return the queued artifact announcements of a run and clear the queue.

    Args:
        run_id: The run to drain.

    Returns:
        The queued artifact summaries in the order the tools produced them.
    """
    return _PENDING_ARTIFACTS.pop(run_id, [])


def clear_artifacts(run_id: str) -> None:
    """Drop the queued artifact announcements of a run.

    Args:
        run_id: The run to forget, for example once it has ended.
    """
    _PENDING_ARTIFACTS.pop(run_id, None)


def bearer_token(headers: Any) -> str | None:
    """Return the bearer token of a request, or None when there is none.

    Args:
        headers: The request headers.

    Returns:
        The token, or None when the header is missing or not a bearer token.
    """
    scheme, _, token = (headers.get("authorization") or "").partition(" ")

    if scheme.lower() != "bearer" or not token.strip():
        return None

    return token.strip()


def requested_cameras(arguments: dict[str, Any]) -> list[str]:
    """Return the camera names a tool call asks for.

    Args:
        arguments: The tool call arguments.

    Returns:
        Every camera name found in the `camera` and `cameras` arguments.
    """
    names: list[str] = []

    for key in ("camera", "cameras"):
        value = arguments.get(key)

        if isinstance(value, str):
            names.extend(part.strip() for part in value.split(",") if part.strip())
        elif isinstance(value, list):
            names.extend(
                part.strip() for part in value if isinstance(part, str) and part.strip()
            )

    return names


def cameras_outside_scope(
    arguments: dict[str, Any], allowed: tuple[str, ...] | list[str]
) -> list[str]:
    """Return the cameras a call asks for that the token does not allow.

    Args:
        arguments: The tool call arguments.
        allowed: The cameras the run token allows.

    Returns:
        The camera names outside the token's scope, in request order.
    """
    return [
        name
        for name in requested_cameras(arguments)
        if name not in WILDCARD_CAMERAS and name not in allowed
    ]


def mcp_tool_definition(spec: ToolSpec) -> dict[str, Any]:
    """Return a registry tool in the shape the MCP tools list uses.

    Args:
        spec: The tool specification from the chat registry.

    Returns:
        The MCP tool definition, annotated with whether it only reads. A
        harness that honors the annotation pauses on every other tool.
    """
    function = spec.definition["function"]
    return {
        "name": spec.name,
        "description": function.get("description", ""),
        "inputSchema": function.get("parameters", {"type": "object", "properties": {}}),
        "annotations": {"readOnlyHint": not spec.is_write},
    }


def tool_result(result: Any) -> dict[str, Any]:
    """Wrap a tool result in the MCP tools/call result shape.

    Args:
        result: What the tool returned.

    Returns:
        The MCP result, flagged as an error when the tool reported one.
    """
    payload = result if isinstance(result, dict) else {"result": result}
    return {
        "content": [{"type": "text", "text": json.dumps(payload, default=str)}],
        "isError": bool(payload.get("error")),
    }


def _synthetic_request(frigate_app: Any, claims: AgentRunClaims) -> StarletteRequest:
    """Build the request the chat tools run against for this run token."""
    scope: dict[str, Any] = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": MCP_PATH,
        "raw_path": MCP_PATH.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"remote-user", claims.user.encode()),
            (b"remote-role", claims.role.encode()),
        ],
        "app": frigate_app,
        "client": None,
        "server": None,
    }

    if claims.conversation_id or claims.run_id:
        scope["state"] = {
            "conversation_id": claims.conversation_id,
            "run_id": claims.run_id,
        }

    return StarletteRequest(scope)


def _rpc_error(request_id: Any, code: int, message: str) -> JSONResponse:
    return JSONResponse(
        content={
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": code, "message": message},
        }
    )


def create_mcp_app(
    frigate_app: Any,
    token_key: OctKey | None,
    *,
    is_run_active: Callable[[str], bool] | None = None,
    always_allow: AlwaysAllowPolicy | None = None,
    is_tool_approved: Callable[[str, str], bool] | None = None,
    memory_store: Any | None = None,
) -> FastAPI:
    """Build the MCP endpoint as its own ASGI app.

    Args:
        frigate_app: The Frigate app the chat tools read their config from.
        token_key: The key run tokens are signed with.
        is_run_active: Optional check that rejects tokens of finished runs.
        always_allow: Optional server-side always-allow policy.
        is_tool_approved: Optional check that reports whether the operator
            already approved this tool in this run. A harness only calls a
            write tool after an approval, so an approved call must not be
            refused a second time here.
        memory_store: Optional `AgentMemoryStore`. When given, the memory tools
            are exposed in every permission mode.

    Returns:
        The MCP app. It only serves `POST /mcp` and trusts nothing but the
        run token, so it never needs Frigate's proxy auth.
    """
    app = FastAPI(debug=False, docs_url=None, redoc_url=None, openapi_url=None)

    memory_tools: list[McpTool] = []

    if memory_store is not None:
        # imported here because the tool builder needs McpTool from this module
        from myVision.api.agent_memory_tools import build_memory_tools

        memory_tools = build_memory_tools(memory_store)

    def tool_specs() -> list[ToolSpec]:
        config = frigate_app.frigate_config
        specs = build_tool_specs(
            semantic_search_enabled=bool(
                getattr(config.semantic_search, "enabled", False)
            ),
            attribute_classifications=get_attribute_classifications(config),
            embeddings_language=_embeddings_language(config),
            skill_deployment_enabled=deployment_enabled(config),
        )

        # A process skill is an ordinary read-only tool, so the permission mode
        # and the approval gate treat it like every other read tool.
        return specs + process_skill_tool_specs(config)

    async def call_tool(
        params: dict[str, Any], claims: AgentRunClaims
    ) -> dict[str, Any]:
        name = params.get("name")
        arguments = params.get("arguments") or {}

        if not isinstance(name, str) or not name:
            raise RpcError(INVALID_PARAMS, "A tool name is required.")

        if not isinstance(arguments, dict):
            raise RpcError(INVALID_PARAMS, "Tool arguments must be an object.")

        extra = next((tool for tool in memory_tools if tool.name == name), None)
        if extra is None:
            extra = get_mcp_tool(name)
        if extra is not None:
            return tool_result(await extra.handler(claims, arguments))

        spec = next((spec for spec in tool_specs() if spec.name == name), None)
        if spec is None:
            raise RpcError(INVALID_PARAMS, f"Unknown tool: {name}")

        gate = gate_tool_call(
            spec,
            claims.mode,
            always_allowed=bool(
                always_allow is not None and always_allow.is_allowed(claims.user, name)
            )
            or bool(
                is_tool_approved is not None and is_tool_approved(claims.run_id, name)
            ),
        )

        if gate == "denied":
            raise RpcError(
                INVALID_PARAMS,
                f"Tool '{name}' is not available in this run's permission mode.",
            )

        if gate == "needs_approval":
            return tool_result(
                {"error": f"Tool '{name}' requires user approval before it can run."}
            )

        outside = cameras_outside_scope(arguments, claims.cameras)
        if outside:
            raise RpcError(
                INVALID_PARAMS,
                "Access denied to camera(s): "
                f"{', '.join(outside)}. Allowed: {', '.join(claims.cameras)}",
            )

        result = await _execute_tool_internal(
            name,
            arguments,
            _synthetic_request(frigate_app, claims),
            list(claims.cameras),
        )

        # An image cannot travel in a tool result, so it leaves the result and
        # waits for the adapter to send it to the harness as a user message.
        result, image_message = split_tool_image(result)
        if image_message is not None:
            enqueue_extra_user_message(claims.run_id, image_message)

        from myVision.genai.artifacts import artifact_payload_from_result

        artifact = artifact_payload_from_result(result)
        if artifact is not None:
            enqueue_artifact(claims.run_id, artifact)

        return tool_result(result)

    async def dispatch(
        method: str, params: dict[str, Any], claims: AgentRunClaims
    ) -> dict[str, Any]:
        if method == "initialize":
            return {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": MCP_SERVER_NAME, "version": "1"},
            }

        if method == "ping":
            return {}

        if method == "tools/list":
            tools = [
                mcp_tool_definition(spec)
                for spec in exposed_tool_specs(tool_specs(), claims.mode)
            ]
            # memory tools never change Frigate state, so both modes get them
            tools.extend(tool.as_definition() for tool in memory_tools)
            tools.extend(tool.as_definition() for tool in extra_mcp_tools())
            return {"tools": tools}

        if method == "tools/call":
            return await call_tool(params, claims)

        if method == TAKE_EXTRA_USER_MESSAGES_METHOD:
            # Not a tool: the harness asks for the user messages a tool
            # produced, such as an image that cannot travel in a tool result.
            return {"messages": take_extra_user_messages(claims.run_id)}

        raise RpcError(METHOD_NOT_FOUND, f"Unknown method: {method}")

    @app.post(MCP_PATH)
    async def handle(request: Request) -> Response:
        token = bearer_token(request.headers)
        claims = (
            validate_run_token(token, token_key, is_run_active=is_run_active)
            if token is not None and token_key is not None
            else None
        )

        if claims is None:
            return JSONResponse(
                status_code=401,
                content={
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {
                        "code": INVALID_REQUEST,
                        "message": "A valid run token is required.",
                    },
                },
            )

        try:
            payload = await request.json()
        except (json.JSONDecodeError, ValueError):
            return _rpc_error(None, PARSE_ERROR, "The request body is not valid JSON.")

        if not isinstance(payload, dict):
            return _rpc_error(
                None, INVALID_REQUEST, "The request must be a JSON-RPC object."
            )

        request_id = payload.get("id")
        method = payload.get("method")
        params = payload.get("params") or {}

        if not isinstance(method, str) or not isinstance(params, dict):
            return _rpc_error(
                request_id, INVALID_REQUEST, "Malformed JSON-RPC request."
            )

        # Notifications carry no id and expect no response body.
        if request_id is None:
            return Response(status_code=202)

        try:
            result = await dispatch(method, params, claims)
        except RpcError as err:
            return _rpc_error(request_id, err.code, err.message)
        except Exception:
            logger.exception("MCP request %s failed", method)
            return _rpc_error(request_id, INTERNAL_ERROR, "The MCP request failed.")

        return JSONResponse(
            content={"jsonrpc": "2.0", "id": request_id, "result": result}
        )

    return app


def create_mcp_server(app: FastAPI, settings: McpServerSettings) -> uvicorn.Server:
    """Return the uvicorn server that serves the MCP app on its own address.

    Args:
        app: The MCP app from `create_mcp_app`.
        settings: The validated settings, which never carry the internal port.

    Returns:
        The server, ready to be served.
    """
    return uvicorn.Server(
        uvicorn.Config(
            app,
            host=settings.host,
            port=settings.port,
            log_level="error",
        )
    )
