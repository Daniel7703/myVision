"""The prebuilt agent instances behind the gateway.

Four instances are built once at startup: react and deep, each in a readonly and
a full permission mode. A run picks one of them and holds its lock for its whole
life, pauses included, so the MCP tools of the run and the paused framework
state stay exactly as the run left them.
"""

import asyncio
import httpx
import logging
import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from openjiuwen.core.foundation.llm.model import Model
from openjiuwen.core.foundation.llm.schema.message import UserMessage
from openjiuwen.core.foundation.tool import McpServerConfig
from openjiuwen.core.runner import Runner
from openjiuwen.core.session.stream.base import OutputSchema
from openjiuwen.core.single_agent import AgentCard
from openjiuwen.core.single_agent.agents.react_agent import (
    ReActAgent,
    ReActAgentConfig,
)
from openjiuwen.core.single_agent.interrupt import (
    InterruptKind,
    ToolCallInterruptRequest,
)
from openjiuwen.core.single_agent.prompts.builder import PromptSection
from openjiuwen.core.single_agent.rail.base import AgentRail
from openjiuwen.core.sys_operation import (
    OperationMode,
    SysOperation,
    SysOperationCard,
)
from openjiuwen.core.sys_operation.config import LocalWorkConfig
from openjiuwen.harness.cli.rails.tool_tracker import ToolTrackingRail
from openjiuwen.harness.factory import create_deep_agent
from openjiuwen.harness.rails.interrupt.interrupt_base import BaseInterruptRail
from openjiuwen.harness.rails.skills.skill_use_rail import SkillUseRail
from openjiuwen.harness.rails.sys_operation_rail import SysOperationRail
from openjiuwen.harness.tools.filesystem import ReadFileTool

from chat_harness import contract, frames
from chat_harness.config import GatewaySettings
from chat_harness.runs import RunError

logger = logging.getLogger(__name__)

# The card id is part of every checkpoint key, so it must never change: a run
# that paused before a restart resumes after it.
AGENT_CARD_ID = "frigate-gateway"
SYSOP_CARD_ID = "frigate-gateway-sysop"

MCP_SERVER_NAME = frames.DEFAULT_SERVER_NAME
MCP_TOOL_PREFIX = f"mcp_{MCP_SERVER_NAME}_"

# The framework asks for no timeout on a tool call by default, so a call on a
# connection that died (Frigate restarted between a pause and its resume) waits
# forever, and Frigate stops reading the event stream after 30 seconds of
# silence and cancels the run. A timeout is also not one of the transport errors
# the framework reconnects on, so the bound and the single retry live here.
TOOL_CALL_TIMEOUT = 15.0
RECONNECT_TIMEOUT = 5.0

# The per-run instructions sit between the identity section (10) and the skills
# section (90). The priority never changes: a builder with a priority registry
# refuses a section that switches priority.
SYSTEM_PROMPT_SECTION = "frigate_instructions"
SYSTEM_PROMPT_PRIORITY = 20

MAX_ITERATIONS = 12
AGENT_DESCRIPTION = (
    "The myVision 智能助手, answering questions about the cameras and events "
    "of a myVision NVR."
)

# A Frigate config root holds the JWT secret and the database. Mounting one into
# the sidecar would expose both to the agent, so it is refused.
CONFIG_ROOT_MARKERS = (".jwt_secret", "myVision.db", "frigate.db")

# Stands in for "no skill at all": the skill rail reads an empty set as "every
# skill", and no directory can be named after a NUL character.
NO_SKILL = "\x00"


def _refuse_config_root(path: str, label: str) -> None:
    """Raise when a directory is a Frigate config root.

    Args:
        path: The directory the operator configured.
        label: What the directory is, for the message.

    Raises:
        RuntimeError: If the directory holds a config root marker.
    """
    for marker in CONFIG_ROOT_MARKERS:
        if os.path.exists(os.path.join(path, marker)):
            raise RuntimeError(
                f"The {label} {path} is a Frigate config root: it holds {marker}. "
                "Mount a dedicated directory instead."
            )


def _error_text(result: Any) -> str:
    """Return a readable reason from a framework result object."""
    for name in ("error", "msg"):
        member = getattr(result, name, None)

        if callable(member):
            try:
                value = member()
            except Exception:
                continue

            if value:
                return str(value)

    return str(result)


class ApprovalRail(BaseInterruptRail):
    """Pause every write tool call until the operator decides.

    The tool names are replaced for every run, so the rail only ever pauses the
    write tools of the run that holds the instance.
    """

    interrupt_kind = InterruptKind.PERMISSION

    def __init__(self, tool_names: Iterable[str] | None = None) -> None:
        super().__init__(tool_names)

    def set_tools(self, names: Iterable[str]) -> None:
        """Replace the tool names this rail pauses on.

        Args:
            names: The model visible names of the tools that need an approval.
        """
        # The base class copies the collection it is given, so a per-run update
        # has to replace the attribute itself.
        self._tool_names = set(names)

    @staticmethod
    def _tool_args(ctx: Any, tool_call: Any) -> Any:
        """Return the arguments of the call as the framework carries them.

        The framework puts the arguments on the tool call as the raw JSON
        string of the model, and on the callback inputs as well. A call that
        arrives without them falls back to the inputs, so the approval card can
        always show what the tool would do.

        Args:
            ctx: The callback context of the tool call.
            tool_call: The call the model asked for, which may be None.

        Returns:
            The raw arguments, or None when neither place carries any.
        """
        arguments = getattr(tool_call, "arguments", None)
        if arguments is None:
            arguments = getattr(ctx.inputs, "tool_args", None)

        return arguments

    async def resolve_interrupt(
        self,
        ctx: Any,
        tool_call: Any,
        user_input: Any,
        auto_confirm_config: Any = None,
    ) -> Any:
        """Ask the operator about a write tool call, or apply the decision.

        Args:
            ctx: The callback context of the tool call.
            tool_call: The call the model asked for.
            user_input: The answer of the operator, or None on the first round.
            auto_confirm_config: Unused, kept for the base signature.

        Returns:
            The interrupt request on the first round, otherwise the decision.
        """
        tool_name = str(getattr(ctx.inputs, "tool_name", "") or "")

        if user_input is None:
            return self.interrupt(
                ToolCallInterruptRequest(
                    message=f"Approve the call to {tool_name}?",
                    tool_name=tool_name,
                    tool_call_id=str(getattr(tool_call, "id", "") or ""),
                    tool_args=self._tool_args(ctx, tool_call),
                    auto_confirm_key=tool_name,
                    ui_options=[
                        {"id": "allow", "label": "Allow"},
                        {"id": "deny", "label": "Deny"},
                    ],
                    metadata={"gateway": "frigate"},
                )
            )

        answer = user_input if isinstance(user_input, Mapping) else {}

        if answer.get("approved"):
            return self.approve()

        feedback = str(answer.get("feedback") or "").strip()
        return self.reject(
            tool_result=(
                f"The operator denied the call to {tool_name}. {feedback}"
            ).strip()
        )


class TaskIterationRail(AgentRail):
    """Report the boundaries of a task loop iteration as a contract frame.

    The framework only fires these hooks when the task loop of a deep agent is
    on, so on a plain run the rail stays quiet.
    """

    priority = 4

    async def before_task_iteration(self, ctx: Any) -> None:
        """Open the step of the iteration that is about to start."""
        await self._write(ctx, "before")

    async def after_task_iteration(self, ctx: Any) -> None:
        """Close the step of the iteration that just ended."""
        await self._write(ctx, "after")

    async def _write(self, ctx: Any, phase: str) -> None:
        session = getattr(ctx, "session", None)

        if session is None:
            return

        inputs = getattr(ctx, "inputs", None)
        await session.write_stream(
            OutputSchema(
                type=frames.TASK_ITERATION,
                # The index is required: a frame without one is dropped.
                index=0,
                payload={
                    "phase": phase,
                    "iteration": getattr(inputs, "iteration", None),
                    "query": getattr(inputs, "query", None),
                    "result": getattr(inputs, "result", None),
                },
            )
        )


class ExtraUserMessageRail(AgentRail):
    """Fetch extra user messages produced by tools before the next model call."""

    priority = 30

    def __init__(self, *, client_factory: Callable[[], Any] | None = None) -> None:
        self._mcp_url: str | None = None
        self._run_token: str | None = None
        self._client_factory = client_factory

    def configure(self, mcp_url: str | None, run_token: str | None) -> None:
        self._mcp_url = mcp_url or None
        self._run_token = run_token or None

    def clear(self) -> None:
        self.configure(None, None)

    async def after_tool_call(self, ctx: Any) -> None:
        if not self._mcp_url or not self._run_token:
            return
        context = getattr(ctx, "context", None)
        if context is None:
            return
        for message in await self._take_extra_messages():
            content = message.get("content")
            if isinstance(content, (str, list)) and content:
                await context.add_messages(UserMessage(role="user", content=content))

    async def _take_extra_messages(self) -> list[dict[str, Any]]:
        if not self._mcp_url or not self._run_token:
            return []
        try:
            client = (
                self._client_factory()
                if self._client_factory is not None
                else httpx.AsyncClient(timeout=TOOL_CALL_TIMEOUT)
            )
            async with client as session:
                response = await session.post(
                    self._mcp_url,
                    json={
                        "jsonrpc": "2.0",
                        "id": "extra-user-messages",
                        "method": "frigate/take_extra_user_messages",
                        "params": {},
                    },
                    headers={
                        "Authorization": f"Bearer {self._run_token}",
                        "Accept": "application/json",
                    },
                )
        except Exception:
            logger.exception("Could not take extra user messages for the current run")
            return []
        if response.status_code != 200:
            logger.warning(
                "The extra user messages answered %s", response.status_code
            )
            return []
        try:
            payload = response.json()
        except Exception:
            logger.exception("The extra user messages were not valid JSON")
            return []
        result = payload.get("result") if isinstance(payload, dict) else None
        messages = result.get("messages") if isinstance(result, dict) else None
        if not isinstance(messages, list):
            return []
        return [message for message in messages if isinstance(message, dict)]


@dataclass
class AgentInstance:
    """One prebuilt agent, its approval rail and the lock a run holds."""

    key: str
    agent: Any
    approval: ApprovalRail
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    attached: str | None = None
    # The skill rails of the agent. A react agent keeps its rails in the process
    # wide callback framework, so they are remembered here instead of read back
    # from the agent.
    skill_rails: list[Any] = field(default_factory=list)
    extra_messages: ExtraUserMessageRail = field(
        default_factory=ExtraUserMessageRail
    )

    def set_system_prompt(self, text: str) -> None:
        """Apply the instructions of one run to the shared prompt builder.

        Args:
            text: The instructions of the run, or an empty string for none.
        """
        builder = getattr(self.agent, "system_prompt_builder", None)

        if builder is None:
            logger.warning("Agent %s has no prompt builder", self.key)
            return

        if not text:
            builder.remove_section(SYSTEM_PROMPT_SECTION)
            return

        builder.add_section(
            PromptSection(
                name=SYSTEM_PROMPT_SECTION,
                content={"cn": text, "en": text},
                priority=SYSTEM_PROMPT_PRIORITY,
            )
        )

    def set_enabled_skills(self, names: Sequence[str] | None) -> None:
        """Apply the skills one run may use.

        Args:
            names: The skill names of the run, or None for every mounted skill.
        """
        for rail in self.skill_rails:
            # The rail reads an empty set as "every skill", so a run that may
            # use none gets a name no directory can have.
            rail.enabled_skills = set() if names is None else set(names) or {NO_SKILL}
            # Drop what was scanned for the previous run, so this one sees the
            # skills as they are on disk now.
            rail.clear_skills()

    def configure_extra_messages(
        self, mcp_url: str | None, run_token: str | None
    ) -> None:
        """Set the MCP endpoint used to fetch tool-produced user messages."""
        self.extra_messages.configure(mcp_url, run_token)

    async def attach_mcp(self, config: McpServerConfig) -> None:
        """Give this agent the MCP tools of one run.

        Args:
            config: The MCP server of the run, carrying the run token.

        Raises:
            RunError: If the tools cannot be reached.
        """
        await self.detach_mcp()

        result = await Runner.resource_mgr.add_mcp_server(
            config, tag=self.agent.card.id
        )

        if not result.is_ok():
            raise RunError(
                503,
                "mcp_unavailable",
                f"The Frigate tools could not be reached: {_error_text(result)}",
            )

        self.agent.ability_manager.add(config)
        self.attached = config.server_id

        # A tool call that cannot answer must never stall the run: Frigate stops
        # reading the event stream after 30 seconds of silence and cancels it.
        bound_tool_calls()

    async def detach_mcp(self) -> None:
        """Take the MCP tools of the previous run away again."""
        self.extra_messages.clear()
        server_id = self.attached

        if server_id is None:
            return

        self.attached = None

        try:
            await Runner.resource_mgr.remove_mcp_server(
                server_id=server_id, ignore_exception=True
            )
        except Exception:
            logger.exception("The MCP server %s could not be removed", server_id)

        try:
            self.agent.ability_manager.remove(MCP_SERVER_NAME)
        except Exception:
            logger.exception("The MCP tools of %s could not be removed", self.key)

    async def close(self) -> None:
        """Release the tools and the framework resources of this instance."""
        await self.detach_mcp()

        try:
            await self.agent.aclose()
        except Exception:
            logger.exception("Agent %s could not be closed", self.key)


def bound_tool_calls(timeout: float = TOOL_CALL_TIMEOUT) -> bool:
    """Put a timeout and one forced reconnect on every MCP tool call.

    The framework passes no timeout to a tool call by default and does not
    reconnect on one, so a call that can never be answered stalls the run until
    Frigate cancels it. The bound is installed on the client class once for the
    whole process, because every run of every instance uses the same client.

    Args:
        timeout: The seconds a tool call may take before it is retried.

    Returns:
        True when the bound is in place, False when the client class was not
        found. A run must never fail because the bound is missing.
    """
    try:
        from openjiuwen.core.foundation.tool.mcp.client.streamable_http_client import (
            StreamableHttpClient,
        )
    except Exception:
        logger.warning("The MCP client was not found, tool calls stay unbounded")
        return False

    if getattr(StreamableHttpClient, "_frigate_bounded", False):
        return True

    original = StreamableHttpClient.call_tool

    async def call_tool(self: Any, *args: Any, **kwargs: Any) -> Any:
        kwargs.setdefault("timeout", timeout)

        try:
            return await original(self, *args, **kwargs)
        except TimeoutError:
            logger.warning(
                "A tool call timed out after %s seconds, reconnecting once", timeout
            )
            await _reconnect(self)
            return await original(self, *args, **kwargs)

    StreamableHttpClient.call_tool = call_tool  # type: ignore[method-assign]
    StreamableHttpClient._frigate_bounded = True

    return True


async def _reconnect(client: Any, timeout: float = RECONNECT_TIMEOUT) -> None:
    """Reconnect one MCP client, and report why it could not be reconnected.

    Args:
        client: The MCP client whose connection stopped answering.
        timeout: The seconds the client may take to reconnect.

    Raises:
        Exception: Whatever the client raised while it reconnected.
    """
    reconnect = getattr(client, "reconnect", None)

    try:
        if reconnect is not None:
            await reconnect(timeout=timeout)
            return

        await client.disconnect(timeout=timeout)
        await client.connect(timeout=timeout)
    except Exception:
        logger.exception("The MCP client could not be reconnected")
        raise


def _sys_operation(
    sandbox_roots: Sequence[str],
    *,
    card_id: str = SYSOP_CARD_ID,
) -> SysOperation:
    """Register and return a system operation limited to the given roots.

    Args:
        sandbox_roots: The only directories the operation may touch.
        card_id: The resource id of the operation.

    Returns:
        The registered operation.

    Raises:
        RuntimeError: If the operation cannot be registered or read back.
    """
    card = SysOperationCard(
        id=card_id,
        mode=OperationMode.LOCAL,
        work_config=LocalWorkConfig(
            shell_allowlist=None,
            restrict_to_sandbox=True,
            sandbox_root=list(sandbox_roots),
        ),
    )
    result = Runner.resource_mgr.add_sys_operation(card)

    if not result.is_ok():
        raise RuntimeError(
            f"The system operation could not be built: {_error_text(result)}"
        )

    operation = Runner.resource_mgr.get_sys_operation(card.id)

    if operation is None:
        raise RuntimeError("The system operation could not be read back")

    return operation


def _skill_sys_operation(settings: GatewaySettings, owner_id: str) -> SysOperation:
    """Build the reader a skill rail uses for front matter and bodies.

    The skill rail is given its own operation rooted at the mounted skill
    directories, so it never needs the workspace operation and never exposes
    execution tools.

    Args:
        settings: The gateway settings, for the skill roots.
        owner_id: The id that keeps the operations of the instances apart.

    Returns:
        The registered operation.
    """
    return _sys_operation(
        list(settings.skills_dirs),
        card_id=f"{SYSOP_CARD_ID}-skills-{owner_id}",
    )


async def _initialize(agent: Any) -> None:
    """Run the lazy initialization of an agent, when it has one."""
    initializer = getattr(agent, "ensure_initialized", None)

    if callable(initializer):
        await initializer()


def _bind_deep_model_setter(agent: Any) -> None:
    """Let a deep agent take the model of each run.

    A deep agent has no public model setter, but it delegates every model call
    to its inner react agent. The run model is applied to that agent so a user
    can pick a model in chat without rebuilding the prebuilt instance.

    Args:
        agent: The deep agent built by the factory.
    """
    if callable(getattr(agent, "set_llm", None)):
        return

    def set_llm(model: Any) -> None:
        react_agent = getattr(agent, "_react_agent", None)
        setter = getattr(react_agent, "set_llm", None)

        if not callable(setter):
            raise RuntimeError("The deep agent has no model to replace")

        setter(model)
        config = getattr(agent, "_deep_config", None)

        if config is not None:
            config.model = model

    agent.set_llm = set_llm


async def _build_deep_agent(
    model: Model,
    settings: GatewaySettings,
    *,
    mode: str,
    workspace: str,
    operation: SysOperation,
    owner_id: str,
    approval: ApprovalRail,
    extra_messages: ExtraUserMessageRail,
) -> tuple[Any, Any]:
    """Build one deep agent instance.

    Args:
        model: The model the agent answers with.
        settings: The gateway settings, for the skills.
        mode: The permission mode, "readonly" or "full".
        workspace: The directory the agent may work in.
        operation: The shared system operation.
        owner_id: The id that keeps the tools of this instance apart.
        approval: The approval rail of this instance.

    Returns:
        The initialized agent and its skill rail.
    """
    full = mode == "full"
    skill_rail = SkillUseRail(
        skills_dir=list(settings.skills_dirs),
        skill_mode="auto_list",
        enabled_skills=list(settings.enabled_skills),
        include_tools=False,
    )
    skill_rail.set_sys_operation(_skill_sys_operation(settings, owner_id))
    skill_operation = skill_rail.sys_operation
    rails: list[Any] = [
        skill_rail,
        ToolTrackingRail(),
        approval,
        TaskIterationRail(),
        extra_messages,
    ]

    if full:
        # The rail brings the file tools, the shell and the code tool. The deep
        # agent hands it the shared system operation.
        rails.append(SysOperationRail(with_code_tool=True))

    agent = create_deep_agent(
        model,
        card=AgentCard(id=AGENT_CARD_ID, name="frigate", description=AGENT_DESCRIPTION),
        tool_owner_id=owner_id,
        language="en",
        workspace=workspace,
        max_iterations=MAX_ITERATIONS,
        # A readonly instance gets no shell and no code execution: the skill
        # rail is asked for its listing tools only, and the only tool handed in
        # is the file reader.
        enable_sys_operation=full,
        enable_task_planning=full,
        sys_operation=operation if full else None,
        tools=[] if full else [ReadFileTool(operation, "en", owner_id)],
        rails=rails,
    )
    # DeepAgent.register_rail hands every DeepAgentRail the workspace
    # operation. The skill rail must keep its own reader rooted at the skill
    # mounts instead.
    await _initialize(agent)
    skill_rail.set_sys_operation(skill_operation)
    _bind_deep_model_setter(agent)
    return agent, skill_rail


async def _build_react_agent(
    model: Model,
    settings: GatewaySettings,
    *,
    mode: str,
    operation: SysOperation,
    owner_id: str,
    approval: ApprovalRail,
    extra_messages: ExtraUserMessageRail,
) -> tuple[Any, Any]:
    """Build one react agent instance.

    Args:
        model: The model the agent answers with.
        settings: The gateway settings, for the skills.
        mode: The permission mode, "readonly" or "full".
        operation: The shared system operation.
        owner_id: The id that keeps the tools of this instance apart.
        approval: The approval rail of this instance.

    Returns:
        The initialized agent and its skill rail.
    """
    agent = ReActAgent(
        AgentCard(id=AGENT_CARD_ID, name="frigate", description=AGENT_DESCRIPTION)
    )
    agent.configure(ReActAgentConfig(max_iterations=MAX_ITERATIONS))
    agent.set_llm(model)
    skill_rail = SkillUseRail(
        skills_dir=list(settings.skills_dirs),
        skill_mode="auto_list",
        enabled_skills=list(settings.enabled_skills),
        include_tools=False,
    )
    skill_rail.set_sys_operation(_skill_sys_operation(settings, owner_id))
    skill_operation = skill_rail.sys_operation
    rails: list[Any] = [skill_rail, ToolTrackingRail(), approval, extra_messages]

    if mode == "full":
        # Only a full instance may execute: the rail brings the file tools, the
        # shell and the code tool. Nothing hands a react agent a system
        # operation, so the rail is given the shared one.
        sysop_rail = SysOperationRail(with_code_tool=True)
        sysop_rail.set_sys_operation(operation)
        rails.append(sysop_rail)
    else:
        read_file = ReadFileTool(operation, "en", owner_id)
        agent.ability_manager.add_ability(read_file.card, read_file)

    for rail in rails:
        await agent.register_rail(rail)

    await _initialize(agent)
    skill_rail.set_sys_operation(skill_operation)
    return agent, skill_rail


async def build_instances(
    settings: GatewaySettings, model: Model
) -> dict[str, AgentInstance]:
    """Build the four prebuilt agents of the gateway.

    Args:
        settings: The gateway settings, for the skills and the workspace.
        model: The model every instance answers with.

    Returns:
        The instances, keyed by `agent:mode`.

    Raises:
        RuntimeError: If a configured directory is a Frigate config root.
    """
    _refuse_config_root(settings.checkpoint_dir, "checkpoint directory")

    for skills_dir in settings.skills_dirs:
        _refuse_config_root(skills_dir, "skills directory")

    workspace_root = os.path.join(settings.checkpoint_dir, "workspace")
    os.makedirs(workspace_root, exist_ok=True)

    for skills_dir in settings.skills_dirs:
        os.makedirs(skills_dir, exist_ok=True)

    operation = _sys_operation([workspace_root])
    instances: dict[str, AgentInstance] = {}

    for agent_type in contract.AGENT_TYPES:
        for mode in contract.PERMISSION_MODES:
            key = f"{agent_type}:{mode}"
            slug = key.replace(":", "-")
            workspace = os.path.join(workspace_root, slug)
            os.makedirs(workspace, exist_ok=True)
            owner_id = f"{AGENT_CARD_ID}-{slug}"
            approval = ApprovalRail()
            extra_messages = ExtraUserMessageRail()

            if agent_type == "deep":
                agent, skill_rail = await _build_deep_agent(
                    model,
                    settings,
                    mode=mode,
                    workspace=workspace,
                    operation=operation,
                    owner_id=owner_id,
                    approval=approval,
                    extra_messages=extra_messages,
                )
            else:
                agent, skill_rail = await _build_react_agent(
                    model,
                    settings,
                    mode=mode,
                    operation=operation,
                    owner_id=owner_id,
                    approval=approval,
                    extra_messages=extra_messages,
                )

            instances[key] = AgentInstance(
                key=key,
                agent=agent,
                approval=approval,
                skill_rails=[skill_rail],
                extra_messages=extra_messages,
            )
            logger.info("Built the %s agent", key)

    return instances
