"""Exposes the enabled process skills as ordinary chat tools.

A process skill reaches the agent as a read-only chat tool whose name is the
reserved `skill_` prefix followed by the skill name. The tool carries no
credentials and no camera channel: the only things a call hands to the skill are
the `input` argument and the parameter values an admin saved, and the only thing
the agent gets back is the output of the skill. A call that comes from the agent
never grants a file and never asks for a capability, so a skill cannot be used
to read a path the chat tools would refuse.

The `skill_` prefix is reserved: a name that would shadow a tool of the chat
registry is refused, so a process skill can never take over a chat tool.

Every call carries the parameter values an admin saved for the skill, read
again for each call so a saved value reaches the skill with the next request.
The runtime checks them against the declaration, so a value that no longer
matches is refused with a readable reason instead of reaching the skill.
"""

import asyncio
import logging
import re
from collections.abc import Mapping, Sequence
from typing import Any

from myVision.genai.agent_skills import Skill, SkillSet, default_roots, discover_skills
from myVision.genai.skill_parameter_store import (
    SkillParameterStoreError,
    read_parameter_values,
    store_root,
)
from myVision.genai.skill_runtime import (
    MAX_REASON_LENGTH,
    SkillRuntime,
    SkillRuntimeError,
    SkillState,
    SkillUnavailableError,
)
from myVision.genai.tool_registry import ToolSpec, build_tool_specs

logger = logging.getLogger(__name__)

PROCESS_SKILL_TOOL_PREFIX = "skill_"
TOOL_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# The names the chat registry already uses. A process skill tool may never take
# one of them, so a skill cannot shadow a chat tool.
CHAT_TOOL_NAMES = frozenset(spec.name for spec in build_tool_specs())

# The arguments a call uses to name cameras, and the values that mean "every
# camera the run may see". They mirror the gate of the MCP endpoint so a
# process skill tool call cannot name a camera outside the scope of its run.
CAMERA_ARGUMENTS = ("camera", "cameras")
WILDCARD_CAMERAS = frozenset({"all", "*"})

# The readable reasons a process skill is not available to a run.
RUNTIME_OFF_REASON = "The executable skill runtime is not enabled."
NAME_REASON = "The skill name cannot be used as a chat tool name."
NOT_ENABLED_REASON = "The skill is not in the list of enabled skills."
NOT_STARTED_REASON = "The skill has not been started."

# The readable reason a call cannot carry the saved parameters of a skill.
PARAMETERS_UNREADABLE_REASON = "The saved parameters of this skill could not be read."


def process_skill_tool_name(name: str) -> str | None:
    """Return the chat tool name of a process skill.

    Args:
        name: The name of the skill.

    Returns:
        The tool name, or None when the skill name cannot be part of a tool
        name a provider accepts or would shadow a tool of the chat registry.
    """
    candidate = f"{PROCESS_SKILL_TOOL_PREFIX}{name}"

    if not TOOL_NAME_PATTERN.fullmatch(candidate):
        return None

    return None if candidate in CHAT_TOOL_NAMES else candidate


def runtime_enabled(config: Any) -> bool:
    """Return whether the executable skill runtime is enabled.

    Args:
        config: The Frigate config, or None when it is not available.

    Returns:
        True when process skills may be started.
    """
    chat = getattr(config, "chat", None)
    skills = getattr(chat, "skills", None)
    runtime = getattr(skills, "runtime", None)

    return bool(getattr(runtime, "enabled", False))


def _wanted_names(config: Any) -> list[str] | None:
    """Return the skill names a run may use, or None when it may use every one.

    Args:
        config: The Frigate config, or None when it is not available.

    Returns:
        The configured names, or None when no name was configured.
    """
    chat = getattr(config, "chat", None)
    skills = getattr(chat, "skills", None)
    enabled = getattr(skills, "enabled", None)

    return [str(name) for name in enabled] if enabled else None


def enabled_process_skills(config: Any, found: SkillSet | None = None) -> list[Skill]:
    """Return the process skills a run may call as tools.

    Args:
        config: The Frigate config, or None when it is not available.
        found: A scan to filter, or None to scan the default roots.

    Returns:
        The process skills that are enabled and whose name can be a chat tool
        name, in the order they were found. Nothing when the runtime is off.
    """
    if not runtime_enabled(config):
        return []

    wanted = _wanted_names(config)
    skills = (
        found.skills
        if found is not None
        else discover_skills(default_roots(), enabled=wanted).skills
    )

    return [
        skill
        for skill in skills
        if skill.kind == "process"
        and (wanted is None or skill.name in wanted)
        and process_skill_tool_name(skill.name) is not None
    ]


def _tool_definition(name: str, skill: Skill) -> dict[str, Any]:
    """Return the read-only chat tool of one process skill.

    Args:
        name: The tool name of the skill.
        skill: The validated skill.

    Returns:
        The tool definition, in the shape of the chat tool registry.
    """
    return {
        "type": "function",
        "access": "read",
        "function": {
            "name": name,
            "description": skill.description,
            "parameters": {
                "type": "object",
                "properties": {
                    "input": {
                        "type": "object",
                        "description": (
                            "The request the skill receives. The skill answers "
                            "with its own output and cannot read cameras, files "
                            "or the configuration."
                        ),
                    }
                },
                "required": [],
            },
        },
    }


def process_skill_tool_definitions(config: Any) -> list[dict[str, Any]]:
    """Return the chat tool definitions of the enabled process skills.

    Args:
        config: The Frigate config, or None when it is not available.

    Returns:
        One read-only tool per enabled process skill, in discovery order. A
        call can only hand a skill an `input` object, so the tool has no camera
        argument, no file argument and no way to name a path.
    """
    definitions: list[dict[str, Any]] = []

    for skill in enabled_process_skills(config):
        name = process_skill_tool_name(skill.name)

        if name is not None:
            definitions.append(_tool_definition(name, skill))

    return definitions


def process_skill_tool_specs(config: Any) -> list[ToolSpec]:
    """Return the registry entries of the enabled process skills.

    Args:
        config: The Frigate config, or None when it is not available.

    Returns:
        One read-only ToolSpec per enabled process skill, in discovery order.
    """
    return [
        ToolSpec(name=tool["function"]["name"], access="read", definition=tool)
        for tool in process_skill_tool_definitions(config)
    ]


def process_skill_unavailable_reason(
    config: Any, skill: Skill, tools: "ProcessSkillTools | None"
) -> str | None:
    """Return why a process skill cannot serve a call, or None when it can.

    Args:
        config: The Frigate config, or None when it is not available.
        skill: The validated process skill.
        tools: The tools of this Frigate instance, or None when it has none.

    Returns:
        The readable reason the skill is not available, or None when a call
        would reach the skill.
    """
    if not runtime_enabled(config):
        return RUNTIME_OFF_REASON

    if process_skill_tool_name(skill.name) is None:
        return NAME_REASON

    wanted = _wanted_names(config)

    if wanted is not None and skill.name not in wanted:
        return NOT_ENABLED_REASON

    state = tools.state(skill.name) if tools is not None else None

    if state is None:
        return NOT_STARTED_REASON

    if not state.available:
        return state.reason or "The skill is not available."

    return None


def _cameras_outside_scope(
    arguments: Mapping[str, Any], allowed: Sequence[str]
) -> list[str]:
    """Return the cameras a call names that the run does not allow.

    The MCP endpoint applies the same rule to every tool call, and a call that
    arrives through the built-in loop does not pass that gate, so the rule is
    applied here as well.

    Args:
        arguments: The arguments of the tool call.
        allowed: The cameras the run may touch.

    Returns:
        The camera names outside the scope of the run, in request order.
    """
    names: list[str] = []

    for key in CAMERA_ARGUMENTS:
        value = arguments.get(key)

        if isinstance(value, str):
            names.extend(part.strip() for part in value.split(",") if part.strip())
        elif isinstance(value, list):
            names.extend(
                part.strip() for part in value if isinstance(part, str) and part.strip()
            )

    return [
        name for name in names if name not in WILDCARD_CAMERAS and name not in allowed
    ]


def _tool_error(error: SkillRuntimeError) -> str:
    """Return the readable reason of a call the skill could not answer.

    Args:
        error: What the runtime raised.

    Returns:
        One line of bounded length, without a path, a value or a payload.
    """
    reason = " ".join(str(error).split())[:MAX_REASON_LENGTH]

    return f"The process skill could not answer: {reason}"


def _saved_parameters(skill: Skill) -> dict[str, Any]:
    """Return the saved parameter values a request carries for a skill.

    Args:
        skill: The validated process skill.

    Returns:
        The saved values of the parameters the skill declares. A value that was
        saved for a parameter the skill no longer declares is left out, so a
        manifest change cannot make every call fail.

    Raises:
        SkillParameterStoreError: If the store of the skill cannot be read.
    """
    saved = read_parameter_values(skill.name, root=store_root(skill))
    declared = {parameter.name for parameter in skill.parameters}
    values = {name: value for name, value in saved.items() if name in declared}

    if len(values) != len(saved):
        logger.debug(
            "The process skill %s has saved values for parameters it no longer declares",
            skill.name,
        )

    return values


class ProcessSkillTools:
    """Runs the process skill tool calls of one Frigate instance.

    A skill is started once per runtime: a skill that failed stays failed until
    the runtime is stopped, so a broken skill is never restarted behind the back
    of the caller. A skill that is no longer enabled is stopped.

    Attributes:
        runtime: The runtime that owns the skill processes.
    """

    def __init__(self, runtime: SkillRuntime | None = None) -> None:
        """Create the tools around a runtime that has started no process.

        Args:
            runtime: The runtime to drive, or None for one with default limits.
        """
        self.runtime = runtime or SkillRuntime()
        self._attempted: set[str] = set()

    def state(self, name: str) -> SkillState | None:
        """Return what the runtime knows about one process skill.

        Args:
            name: The skill name.

        Returns:
            The state of the skill, or None when the runtime never started it.
        """
        return self.runtime.state(name)

    def states(self) -> dict[str, SkillState]:
        """Return what the runtime knows about every process skill it started."""
        return self.runtime.states()

    async def reconcile(self, skills: Sequence[Skill]) -> None:
        """Start the enabled process skills and stop the ones that are not.

        Args:
            skills: The process skills that are enabled right now.
        """
        wanted = {skill.name for skill in skills}

        for name in list(self.runtime.states()):
            if name not in wanted:
                self._attempted.discard(name)
                await self.runtime.stop_skill(name)

        await asyncio.gather(*(self._ensure(skill) for skill in skills))

    async def call(
        self,
        tool_name: str,
        arguments: Mapping[str, Any],
        allowed_cameras: Sequence[str],
        config: Any,
    ) -> dict[str, Any] | None:
        """Run one process skill tool call.

        A call grants no file and asks for no capability: the skill receives the
        `input` argument, the values an admin saved for its parameters, and
        nothing else, so the agent cannot use a skill to read a path or to reach
        a capability the runtime did not negotiate.

        Args:
            tool_name: The tool the agent called.
            arguments: The arguments of the call.
            allowed_cameras: The cameras the run may touch.
            config: The Frigate config, or None when it is not available.

        Returns:
            The result of the tool, or None when the tool is not the tool of an
            enabled process skill.
        """
        skill = next(
            (
                entry
                for entry in enabled_process_skills(config)
                if process_skill_tool_name(entry.name) == tool_name
            ),
            None,
        )

        if skill is None:
            return None

        outside = _cameras_outside_scope(arguments, allowed_cameras)

        if outside:
            return {"error": f"Access denied to camera(s): {', '.join(outside)}."}

        await self._ensure(skill)

        try:
            parameters = _saved_parameters(skill)
        except SkillParameterStoreError as err:
            logger.warning(
                "The saved parameters of the process skill %s could not be read: %s",
                skill.name,
                err,
            )
            return {"error": PARAMETERS_UNREADABLE_REASON}

        try:
            result = await self.runtime.request(
                skill.name,
                payload=arguments.get("input"),
                parameters=parameters,
            )
        except SkillRuntimeError as err:
            logger.debug("The process skill %s did not answer a call", skill.name)
            return {"error": _tool_error(err)}

        return {"output": result.output}

    async def stop(self) -> None:
        """Stop every process skill and remove what the runtime created."""
        await self.runtime.stop()

    async def _ensure(self, skill: Skill) -> None:
        """Start a process skill once per runtime.

        Args:
            skill: The process skill to start.
        """
        if skill.name in self._attempted:
            return

        self._attempted.add(skill.name)

        try:
            await self.runtime.start_skill(skill)
        except SkillUnavailableError:
            # The runtime already logged why the skill stopped serving, and the
            # reason stays readable in the state of the skill.
            logger.debug("The process skill %s is not available", skill.name)


def tools_of(app: Any) -> ProcessSkillTools | None:
    """Return the process skill tools of an app, or None when it has none.

    Args:
        app: The Frigate app, or None when it is not available.

    Returns:
        The tools of this app, or None.
    """
    return getattr(app, "process_skill_tools", None)


async def reconcile_process_skill_tools(app: Any) -> None:
    """Start the enabled process skills of an app.

    Nothing happens while the executable skill runtime is off, so an instance
    that never enabled it starts no process and scans no skill.

    Args:
        app: The Frigate app.
    """
    config = getattr(app, "frigate_config", None)
    tools = tools_of(app)

    if tools is None or not runtime_enabled(config):
        return

    await tools.reconcile(enabled_process_skills(config))


async def stop_process_skill_tools(app: Any) -> None:
    """Stop every process skill of an app and remove what the runtime created.

    Args:
        app: The Frigate app.
    """
    tools = tools_of(app)

    if tools is not None:
        await tools.stop()
