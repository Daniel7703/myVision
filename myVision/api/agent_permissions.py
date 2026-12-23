"""Permission mode gating and the server-side always-allow policy for agent runs.

Read-only runs never see write tools. Full permission runs expose them, but a
write tool call still pauses for approval unless the user has added that tool to
the server-side always-allow policy.
"""

import json
import logging
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal

from myVision.api.agent_tokens import FULL_MODE, READONLY_MODE, PermissionMode
from myVision.const import CONFIG_DIR
from myVision.genai.tool_registry import ToolSpec

logger = logging.getLogger(__name__)

ALWAYS_ALLOW_FILENAME = "chat_always_allow.json"

ToolCallGate = Literal["denied", "approved", "needs_approval"]


def normalize_mode(mode: str | None) -> PermissionMode:
    """Return a valid permission mode, defaulting to read-only.

    Args:
        mode: The requested mode, or None when the caller did not provide one.

    Returns:
        The validated permission mode.

    Raises:
        ValueError: If the mode is not a known permission mode.
    """
    if mode is None:
        return READONLY_MODE

    if mode == READONLY_MODE:
        return READONLY_MODE

    if mode == FULL_MODE:
        return FULL_MODE

    raise ValueError(f"Unknown permission mode: {mode}")


def is_tool_exposed(spec: ToolSpec, mode: PermissionMode) -> bool:
    """Return whether a tool is available in the given permission mode.

    Args:
        spec: The tool specification from the registry.
        mode: The permission mode of the run.

    Returns:
        True when the tool may be offered to the agent.
    """
    return mode == FULL_MODE or not spec.is_write


def exposed_tool_specs(
    specs: Iterable[ToolSpec], mode: PermissionMode
) -> list[ToolSpec]:
    """Return the tool specs that may be offered in the given permission mode.

    Args:
        specs: The tool specifications from the registry.
        mode: The permission mode of the run.

    Returns:
        The subset of specs allowed for the mode, in registry order.
    """
    return [spec for spec in specs if is_tool_exposed(spec, mode)]


def exposed_tool_definitions(
    tools: Iterable[dict[str, Any]], mode: PermissionMode
) -> list[dict[str, Any]]:
    """Return the OpenAI-format tool definitions allowed for the mode.

    Args:
        tools: Tool definitions that still carry the Frigate access field.
        mode: The permission mode of the run.

    Returns:
        The subset of definitions allowed for the mode, in input order.
    """
    if mode == FULL_MODE:
        return list(tools)

    return [tool for tool in tools if tool.get("access") != "write"]


def gate_tool_call(
    spec: ToolSpec,
    mode: PermissionMode,
    *,
    always_allowed: bool = False,
) -> ToolCallGate:
    """Decide how a tool call must be handled for the given permission mode.

    Args:
        spec: The tool specification from the registry.
        mode: The permission mode of the run.
        always_allowed: Whether the server-side policy auto-approves this tool.

    Returns:
        "denied" when the tool is not exposed in this mode, "approved" when it
        may run without asking the user, and "needs_approval" when the run must
        pause for a user decision.
    """
    if not is_tool_exposed(spec, mode):
        return "denied"

    if not spec.is_write:
        return "approved"

    if always_allowed:
        return "approved"

    return "needs_approval"


class AlwaysAllowPolicy:
    """Server-side record of the tools a user chose to always allow.

    The policy is stored as JSON so it survives restarts and can be read by
    every process that serves chat or MCP requests. Mutations are
    read-modify-write with an atomic replace, so a crash cannot leave a
    truncated file behind.
    """

    def __init__(self, path: Path | str | None = None) -> None:
        """Initialize the policy.

        Args:
            path: File that stores the policy. Defaults to a file in the
                Frigate config directory.
        """
        self._path = (
            Path(path) if path is not None else Path(CONFIG_DIR) / ALWAYS_ALLOW_FILENAME
        )

    @property
    def path(self) -> Path:
        """Return the file backing this policy."""
        return self._path

    def _load(self) -> dict[str, set[str]]:
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as err:
            logger.warning("Failed to read always allow policy %s: %s", self._path, err)
            return {}

        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("Always allow policy %s is not valid JSON", self._path)
            return {}

        users = data.get("users") if isinstance(data, dict) else None

        if not isinstance(users, dict):
            return {}

        entries: dict[str, set[str]] = {}
        for user, tools in users.items():
            if not isinstance(user, str) or not isinstance(tools, list):
                continue

            entries[user] = {
                tool for tool in tools if isinstance(tool, str) and tool != ""
            }

        return entries

    def _save(self, entries: dict[str, set[str]]) -> None:
        payload = {
            "users": {
                user: sorted(tools)
                for user, tools in sorted(entries.items())
                if len(tools) > 0
            }
        }
        temporary = self._path.with_suffix(self._path.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(temporary, self._path)

    @staticmethod
    def _validate(user: str, tool_name: str) -> None:
        if not user:
            raise ValueError("user must not be empty")

        if not tool_name:
            raise ValueError("tool_name must not be empty")

    def is_allowed(self, user: str, tool_name: str) -> bool:
        """Return whether the user always allows this tool.

        Args:
            user: The user the run belongs to.
            tool_name: The tool name from the registry.

        Returns:
            True when the tool is on the user's always-allow list.
        """
        self._validate(user, tool_name)
        return tool_name in self._load().get(user, set())

    def allow(self, user: str, tool_name: str) -> None:
        """Add a tool to the user's always-allow list.

        Args:
            user: The user the run belongs to.
            tool_name: The tool name from the registry.
        """
        self._validate(user, tool_name)
        entries = self._load()
        tools = entries.setdefault(user, set())

        if tool_name in tools:
            return

        tools.add(tool_name)
        self._save(entries)

    def revoke(self, user: str, tool_name: str) -> bool:
        """Remove a tool from the user's always-allow list.

        Args:
            user: The user the run belongs to.
            tool_name: The tool name from the registry.

        Returns:
            True when the tool was on the list and has been removed.
        """
        self._validate(user, tool_name)
        entries = self._load()
        tools = entries.get(user, set())

        if tool_name not in tools:
            return False

        tools.discard(tool_name)
        self._save(entries)
        return True

    def allowed_tools(self, user: str) -> list[str]:
        """Return the tools the user always allows, sorted by name.

        Args:
            user: The user the run belongs to.

        Returns:
            The always-allowed tool names for the user.
        """
        if not user:
            raise ValueError("user must not be empty")

        return sorted(self._load().get(user, set()))
