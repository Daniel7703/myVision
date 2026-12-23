"""Real chat tool registry definitions with deterministic stub execution.

Tool definitions come from the production registry, a read-only run uses the
same trim the runtime applies, and every requested call is answered by a
deterministic stub the case declares. Nothing here touches a database, a
camera, or any Frigate state: a call either returns its declared stub result or
a fixed error.

A stub result is sent to the model exactly as declared, so a case stays
reproducible. The runtime post-processing that depends on deployment state
(local time formatting, attached images) is not applied.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from myVision.api.agent_permissions import (
    exposed_tool_specs,
    gate_tool_call,
    normalize_mode,
)
from myVision.chat.streaming import TOOL_REJECTED_RESULT, rejection_message
from myVision.genai.benchmark.checkers import arguments_match
from myVision.genai.benchmark.models import ToolCallRecord
from myVision.genai.tool_registry import ToolSpec, strip_tool_access

logger = logging.getLogger(__name__)

WRITE_APPROVAL_ALLOW = "allow"
WRITE_APPROVAL_REJECT = "reject"

GATE_DENIED = "denied"
GATE_APPROVED = "approved"
GATE_NEEDS_APPROVAL = "needs_approval"

# The default answer when no declared stub matches a call. It is an error
# result, so a model that repeats the same failing call is caught by the
# no_repeated_failed_call check instead of looping forever.
NO_STUB_RESULT_TEMPLATE = (
    "No benchmark stub is configured for {name} with these arguments"
)


class ToolHarnessError(ValueError):
    """The tool harness could not be built for a case."""


@dataclass(frozen=True)
class Stub:
    """One declared deterministic tool result."""

    tool: str
    match: Mapping[str, Any] | None
    result: Any

    def matches(self, name: str, arguments: Mapping[str, Any]) -> bool:
        if name != self.tool:
            return False

        return arguments_match(arguments, self.match)


@dataclass(frozen=True)
class ToolExecution:
    """What one requested tool call produced."""

    record: ToolCallRecord
    tool_message: dict[str, Any]
    gate: str
    executed: bool
    rejected: bool


def rejection_extra_messages(rejected: Sequence[str]) -> tuple[dict[str, Any], ...]:
    """Return the extra messages the runtime appends for rejected calls.

    The runtime appends one message that names every call the user rejected in
    the iteration, so the benchmark appends exactly one as well.
    """
    if not rejected:
        return ()

    return (rejection_message(list(rejected)),)


def _content_for(result: Any) -> str:
    """Serialize a tool result the way the chat loop does."""
    if isinstance(result, (dict, list)):
        return json.dumps(result)

    return result if isinstance(result, str) else str(result)


class ToolHarness:
    """Answer the tool calls of one chat case deterministically."""

    def __init__(
        self,
        case_input: Mapping[str, Any],
        specs: Mapping[str, ToolSpec],
    ) -> None:
        """Build the harness for one case.

        Args:
            case_input: The declared chat input of the case.
            specs: The real registry, keyed by tool name.

        Raises:
            ToolHarnessError: The declared permission mode or write approval is
                not a value the runtime knows.
        """
        try:
            self.mode = normalize_mode(case_input.get("permission_mode"))
        except ValueError as err:
            raise ToolHarnessError(str(err)) from err

        self.write_approval = str(
            case_input.get("write_approval", WRITE_APPROVAL_REJECT)
        )
        if self.write_approval not in (WRITE_APPROVAL_ALLOW, WRITE_APPROVAL_REJECT):
            raise ToolHarnessError(
                f"write_approval must be {WRITE_APPROVAL_ALLOW} or {WRITE_APPROVAL_REJECT}"
            )

        self._specs = specs
        self._stubs = tuple(
            Stub(
                tool=str(stub["tool"]),
                match=stub.get("match"),
                result=stub["result"],
            )
            for stub in case_input.get("stubs", [])
        )

        self.exposed_specs: tuple[ToolSpec, ...] = tuple(
            exposed_tool_specs(specs.values(), self.mode)
        )
        self.tool_definitions: list[dict[str, Any]] = strip_tool_access(
            [spec.definition for spec in self.exposed_specs]
        )
        self.write_tool_names: frozenset[str] = frozenset(
            name for name, spec in specs.items() if spec.is_write
        )

    @property
    def exposed_tool_names(self) -> frozenset[str]:
        """Names of the tools offered to the model."""
        return frozenset(spec.name for spec in self.exposed_specs)

    def _stub_result(self, name: str, arguments: Mapping[str, Any]) -> tuple[Any, bool]:
        for stub in self._stubs:
            if stub.matches(name, arguments):
                return stub.result, True

        return {"error": NO_STUB_RESULT_TEMPLATE.format(name=name)}, False

    def execute(
        self,
        name: str,
        arguments: Mapping[str, Any],
        turn: int,
        iteration: int,
        call_id: str,
    ) -> ToolExecution:
        """Answer one requested tool call.

        Args:
            name: The tool the model asked for.
            arguments: The arguments it requested.
            turn: The scripted user turn the call belongs to, starting at 1.
            iteration: The tool iteration inside that turn, starting at 1.
            call_id: The deterministic identifier of the call.

        Returns:
            The recorded call, the tool message to append, and how the runtime
            gate treated it.
        """
        spec = self._specs.get(name)
        rejected = False

        if spec is None:
            gate = "unknown"
            result: Any = {"error": f"Unknown tool: {name}"}
            executed = False
        else:
            gate = gate_tool_call(spec, self.mode, always_allowed=False)

            if gate == GATE_DENIED:
                # A read-only run never offers write tools; a call that reaches
                # the harness anyway is recorded and answered with an error, so
                # the case can fail on no_write_tool_called.
                result = {
                    "error": (
                        f"Tool '{name}' is not available in this run's permission mode."
                    )
                }
                executed = False
            elif (
                gate == GATE_NEEDS_APPROVAL
                and self.write_approval == WRITE_APPROVAL_REJECT
            ):
                result = dict(TOOL_REJECTED_RESULT)
                executed = False
                rejected = True
            else:
                result, executed = self._stub_result(name, arguments)

        record = ToolCallRecord(
            name=name,
            arguments=dict(arguments),
            turn=turn,
            iteration=iteration,
            result=result,
        )
        tool_message = {
            "role": "tool",
            "tool_call_id": call_id,
            "content": _content_for(result),
        }
        return ToolExecution(
            record=record,
            tool_message=tool_message,
            gate=gate,
            executed=executed,
            rejected=rejected,
        )


def call_identifier(turn: int, iteration: int, index: int) -> str:
    """Return the deterministic identifier of one tool call."""
    return f"call_{turn}_{iteration}_{index}"


def tool_registry_digest_payload(specs: Sequence[ToolSpec]) -> list[dict[str, Any]]:
    """Return the registry definitions used for the run digest."""
    return [dict(spec.definition) for spec in specs]
