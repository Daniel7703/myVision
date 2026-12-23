"""The openjiuwen driver behind the gateway contract.

The driver owns the four prebuilt agents, the checkpoint store and the state of
every run that is paused on an approval. Everything above it speaks the
contract: framework frames become contract events through `FrameMapper`, and no
framework name ever leaves this module.
"""

import asyncio
import hashlib
import inspect
import logging
import os
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx
from openjiuwen.core.foundation.llm import init_model
from openjiuwen.core.foundation.llm.schema.message import (
    AssistantMessage,
    SystemMessage,
    UserMessage,
)
from openjiuwen.core.foundation.tool import McpServerConfig
from openjiuwen.core.runner import Runner
from openjiuwen.core.session import InteractiveInput
from openjiuwen.core.session.agent import Session
from openjiuwen.core.session.checkpointer.checkpointer import (
    CheckpointerConfig,
    CheckpointerFactory,
)

from chat_harness import contract as c
from chat_harness import frames
from chat_harness.agents import (
    MCP_SERVER_NAME,
    MCP_TOOL_PREFIX,
    AgentInstance,
    build_instances,
)
from chat_harness.config import GatewaySettings
from chat_harness.frames import FrameMapper
from chat_harness.runs import RunError
from chat_harness.stub_model import build_stub_model

logger = logging.getLogger(__name__)

MCP_TIMEOUT = 15.0
MODEL_TIMEOUT = 60.0


@dataclass
class _Run:
    """What the driver holds for one run."""

    request: c.CreateRunRequest
    instance: AgentInstance
    mapper: FrameMapper = field(default_factory=FrameMapper)
    # call id -> the id the framework resumes the interrupt with, in call order
    pending: dict[str, str] = field(default_factory=dict)
    rounds: int = 0
    finished: bool = False


def _instance_key(request: c.CreateRunRequest) -> str:
    return f"{request.agent}:{request.mode}"


def _build_model(settings: GatewaySettings) -> Any:
    """Return the model every agent answers with.

    Args:
        settings: The gateway settings.

    Returns:
        The configured model, or the scripted one for a smoke run.

    Raises:
        RuntimeError: If no model is configured.
    """
    if settings.stub_model:
        return build_stub_model()

    missing = [
        name
        for name, value in (
            ("FRIGATE_HARNESS_MODEL_BASE_URL", settings.model_base_url),
            ("FRIGATE_HARNESS_MODEL_API_KEY", settings.model_api_key),
            ("FRIGATE_HARNESS_MODEL_NAME", settings.model_name),
        )
        if not value
    ]

    if missing:
        raise RuntimeError(f"The model is not configured: set {', '.join(missing)}")

    return _init_openai_model(
        base_url=settings.model_base_url,
        model_name=settings.model_name,
        api_key=settings.model_api_key,
        temperature=0.0,
        max_tokens=None,
        timeout_seconds=MODEL_TIMEOUT,
        max_retries=2,
    )


MODEL_CACHE_SIZE = 8


def _init_openai_model(
    *,
    base_url: str,
    model_name: str,
    api_key: str,
    temperature: float,
    max_tokens: int | None,
    timeout_seconds: float,
    max_retries: int,
) -> Any:
    """Build one OpenAI compatible model."""
    return init_model(
        provider="OpenAI",
        model_name=model_name,
        api_key=api_key,
        api_base=base_url,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout_seconds,
        max_retries=max_retries,
        verify_ssl=True,
    )


def _model_key(
    *,
    base_url: str,
    model_name: str,
    api_key: str,
    temperature: float,
    max_tokens: int | None,
    timeout_seconds: float,
    max_retries: int,
) -> str:
    """Return a cache key that never contains the API key."""
    digest = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
    return "|".join(
        (
            base_url,
            model_name,
            digest,
            f"{temperature:.4f}",
            str(max_tokens),
            f"{timeout_seconds:.4f}",
            str(max_retries),
        )
    )


def _runtime_values(
    runtime: c.RuntimeConfig | None,
) -> tuple[float, int | None, float, int]:
    """Return the runtime parameters, with the sidecar defaults."""
    if runtime is None:
        return 0.0, None, MODEL_TIMEOUT, 2

    return (
        float(runtime.temperature) if runtime.temperature is not None else 0.0,
        int(runtime.max_tokens) if runtime.max_tokens is not None else None,
        float(runtime.timeout_seconds)
        if runtime.timeout_seconds is not None
        else MODEL_TIMEOUT,
        int(runtime.max_retries) if runtime.max_retries is not None else 2,
    )


async def _create_checkpointer(checkpoint_dir: str) -> Any:
    """Return the checkpointer that keeps paused runs on the volume.

    Args:
        checkpoint_dir: The absolute directory the checkpoints live in.

    Returns:
        The checkpointer, also installed as the framework default.

    Raises:
        RuntimeError: If no checkpointer backend works.
    """
    os.makedirs(checkpoint_dir, exist_ok=True)
    db_path = os.path.join(checkpoint_dir, "checkpoints.db")

    for db_type in ("sqlite", "shelve"):
        try:
            checkpointer = await CheckpointerFactory.create(
                CheckpointerConfig(
                    type="persistence",
                    conf={"db_type": db_type, "db_path": db_path},
                )
            )
        except Exception:
            logger.warning("The %s checkpointer is unavailable", db_type, exc_info=True)
            continue

        CheckpointerFactory.set_default_checkpointer(checkpointer)
        return checkpointer

    raise RuntimeError("No checkpointer could be created")


async def _fetch_tool_annotations(
    mcp_url: str, run_token: str
) -> dict[str, bool | None]:
    """Return whether each tool of the MCP server says it only reads.

    The framework drops the tool annotations at its MCP boundary, so the
    gateway asks the endpoint itself.

    Args:
        mcp_url: The MCP endpoint of this run.
        run_token: The token that belongs to this run.

    Returns:
        The tool name and its `readOnlyHint`, which is None when absent.

    Raises:
        RunError: If the tools cannot be listed.
    """
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    headers = {"Authorization": f"Bearer {run_token}", "Accept": "application/json"}

    try:
        async with httpx.AsyncClient(timeout=MCP_TIMEOUT) as client:
            response = await client.post(mcp_url, json=body, headers=headers)
    except httpx.HTTPError as err:
        raise RunError(
            503, "mcp_unavailable", f"The Frigate tools could not be reached: {err}"
        ) from err

    if response.status_code != 200:
        raise RunError(
            503,
            "mcp_unavailable",
            f"The Frigate tools answered {response.status_code}.",
        )

    try:
        payload = response.json()
    except ValueError as err:
        raise RunError(
            503, "mcp_unavailable", "The Frigate tools did not answer with JSON."
        ) from err

    if not isinstance(payload, Mapping):
        raise RunError(
            503, "mcp_unavailable", "The Frigate tools did not answer with JSON."
        )

    tools = (payload.get("result") or {}).get("tools")

    if not isinstance(tools, list):
        raise RunError(
            503, "mcp_unavailable", "The Frigate tools did not list any tools."
        )

    annotations: dict[str, bool | None] = {}

    for tool in tools:
        if not isinstance(tool, Mapping):
            continue

        name = tool.get("name")

        if not isinstance(name, str) or not name:
            continue

        hint = (tool.get("annotations") or {}).get("readOnlyHint")
        annotations[name] = hint if isinstance(hint, bool) else None

    return annotations


def _write_tool_names(
    annotations: dict[str, bool | None],
    mode: str,
    auto_approve: list[str] | None = None,
) -> set[str]:
    """Return the model visible names of the tools that need an approval.

    Args:
        annotations: What each tool says about itself.
        mode: The permission mode of the run.
        auto_approve: The bare names of the tools the operator always allows.

    Returns:
        The names the approval rail has to pause on.
    """
    names: set[str] = set()
    allowed = set(auto_approve or ())

    for name, read_only in annotations.items():
        if read_only is True:
            continue

        if read_only is None and mode == "readonly":
            # Frigate only exposes read tools in this mode, so a tool that says
            # nothing about itself must not block a read-only run.
            continue

        if name in allowed:
            # The operator already allowed this tool, so the run must not stop
            # for a decision it does not need.
            continue

        names.add(f"{MCP_TOOL_PREFIX}{name}")

    return names


def _content_text(content: Any) -> str:
    """Return the text parts of a message content value."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""

    texts: list[str] = []
    for part in content:
        if not isinstance(part, dict) or part.get("type") != "text":
            continue
        text = part.get("text")
        if isinstance(text, str) and text.strip():
            texts.append(text.strip())
    return "\n".join(texts)


def _content_images(content: Any) -> list[dict[str, Any]]:
    """Return image_url parts of a multimodal message content list."""
    if not isinstance(content, list):
        return []

    return [
        part
        for part in content
        if isinstance(part, dict) and part.get("type") == "image_url"
    ]


def _last_user_message(request: c.CreateRunRequest) -> str:
    """Return the text query of the last user message.

    Args:
        request: The run request.

    Returns:
        The text the agent answers.

    Raises:
        RunError: If the run carries no user message or no text and no image.
    """
    for message in reversed(request.messages):
        if message.role != "user":
            continue

        content = message.content
        if isinstance(content, str):
            return content

        text = _content_text(content)
        if text:
            return text
        if _content_images(content):
            return "Analyze the attached content."
        raise RunError(422, "empty_query", "The run carries no user message.")

    raise RunError(422, "empty_query", "The run carries no user message.")


def _to_message(message: c.RunMessage) -> Any:
    """Return one stored message as a framework message."""
    if message.role == "assistant":
        return AssistantMessage(role="assistant", content=message.content)

    if message.role == "system":
        return SystemMessage(role="system", content=message.content)

    if message.role == "tool":
        return UserMessage(
            role="user", content=f"Tool result: {_content_text(message.content)}"
        )

    return UserMessage(role="user", content=message.content)


def _history_messages(request: c.CreateRunRequest) -> list[Any]:
    """Return every message before the one the run answers.

    Current-message images are added as a user message before the text query
    because OpenJiuwen agents accept a string query but support multimodal
    user message content in the seeded conversation history.
    """
    messages = list(request.messages)
    last_user_index = next(
        (
            index
            for index in range(len(messages) - 1, -1, -1)
            if messages[index].role == "user"
        ),
        None,
    )
    if last_user_index is None:
        return []

    history = [_to_message(message) for message in messages[:last_user_index]]
    current_images = _content_images(messages[last_user_index].content)
    if current_images:
        history.append(
            UserMessage(
                role="user",
                content=[
                    {
                        "type": "text",
                        "text": "Images attached to the current user message.",
                    },
                    *current_images,
                ],
            )
        )
    return history


def _context_engine(agent: Any) -> Any:
    """Return the context engine of an agent, wherever it lives."""
    engine = getattr(agent, "context_engine", None)

    if engine is not None:
        return engine

    inner = getattr(agent, "_react_agent", None)
    return getattr(inner, "context_engine", None) if inner is not None else None


class OpenJiuwenDriver:
    """Runs the contract on the prebuilt openjiuwen agents."""

    def __init__(
        self,
        instances: dict[str, AgentInstance],
        checkpointer: Any,
        model: Any = None,
        settings: GatewaySettings | None = None,
    ) -> None:
        self._instances = instances
        self._checkpointer = checkpointer
        self._startup_model = model
        self._settings = settings
        self._models: OrderedDict[str, Any] = OrderedDict()
        self._runs: dict[str, _Run] = {}

    @classmethod
    async def create(cls, settings: GatewaySettings) -> "OpenJiuwenDriver":
        """Build the model, the checkpoint store and the agents.

        Args:
            settings: The gateway settings.

        Returns:
            The driver, ready to serve runs.
        """
        model = _build_model(settings)
        checkpointer = await _create_checkpointer(settings.checkpoint_dir)
        instances = await build_instances(settings, model)
        return cls(instances, checkpointer, model, settings)

    def _build_request_model(
        self, model: c.ModelConfig, runtime: c.RuntimeConfig | None
    ) -> Any:
        """Build or reuse the model an explicit run config describes."""
        temperature, max_tokens, timeout_seconds, max_retries = _runtime_values(runtime)
        key = _model_key(
            base_url=model.base_url,
            model_name=model.model,
            api_key=model.api_key,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
        )
        cached = self._models.get(key)

        if cached is not None:
            self._models.move_to_end(key)
            return cached

        try:
            built = _init_openai_model(
                base_url=model.base_url,
                model_name=model.model,
                api_key=model.api_key,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout_seconds=timeout_seconds,
                max_retries=max_retries,
            )
        except Exception as err:
            logger.exception("The run model could not be built")
            raise RunError(
                422,
                "model_invalid",
                "The run model could not be built; check the model settings.",
            ) from err

        self._models[key] = built
        self._models.move_to_end(key)

        while len(self._models) > MODEL_CACHE_SIZE:
            self._models.popitem(last=False)

        return built

    def _model_for_request(self, request: c.CreateRunRequest) -> Any:
        """Return the model a run should use.

        A run without model or runtime settings keeps the model the sidecar
        built from its environment. Runtime settings on their own rebuild the
        environment model with those parameters.
        """
        if request.model is None and request.runtime is None:
            return self._startup_model

        if request.model is not None:
            return self._build_request_model(request.model, request.runtime)

        settings = self._settings

        if (
            settings is None
            or settings.stub_model
            or not settings.model_base_url
            or not settings.model_api_key
            or not settings.model_name
        ):
            raise RunError(
                422,
                "model_not_configured",
                "The run sets runtime parameters but no model is configured.",
            )

        return self._build_request_model(
            c.ModelConfig(
                base_url=settings.model_base_url,
                model=settings.model_name,
                api_key=settings.model_api_key,
            ),
            request.runtime,
        )

    async def _apply_model(
        self, instance: AgentInstance, request: c.CreateRunRequest
    ) -> None:
        """Point the agent at the model this run asked for."""
        chosen = self._model_for_request(request)
        setter = getattr(instance.agent, "set_llm", None)

        if setter is None:
            if chosen is self._startup_model:
                return

            raise RunError(
                422,
                "model_unsupported",
                f"The {instance.key} agent cannot change models per run.",
            )

        result = setter(chosen)

        if inspect.isawaitable(result):
            await result

    async def probe_model(
        self, model: c.ModelConfig, runtime: c.RuntimeConfig | None
    ) -> dict[str, Any]:
        """Build a model for validation without creating a run."""
        started = time.perf_counter()
        self._build_request_model(model, runtime)
        latency_ms = round((time.perf_counter() - started) * 1000, 1)
        return {
            "success": True,
            "model": model.model,
            "latency_ms": latency_ms,
        }

    @property
    def ready(self) -> bool:
        return True

    @property
    def reason(self) -> str | None:
        return None

    @property
    def instances(self) -> tuple[str, ...]:
        return tuple(self._instances)

    def check(self, request: c.CreateRunRequest) -> None:
        """Refuse a run the gateway cannot serve right now.

        Args:
            request: The run Frigate asked for.

        Raises:
            RunError: If there is no such agent, or it is serving another run.
        """
        instance = self._instances.get(_instance_key(request))

        if instance is None:
            raise RunError(
                422,
                "unknown_instance",
                f"There is no {request.agent}/{request.mode} agent.",
            )

        if instance.lock.locked():
            raise RunError(
                503,
                "instance_busy",
                f"The {instance.key} agent is serving another run.",
            )

    async def start(self, request: c.CreateRunRequest) -> AsyncIterator[dict[str, Any]]:
        """Return the event stream of a new run."""
        query = _last_user_message(request)
        instance = self._instances.get(_instance_key(request))

        if instance is None:
            raise RunError(
                422,
                "unknown_instance",
                f"There is no {request.agent}/{request.mode} agent.",
            )

        if instance.lock.locked():
            raise RunError(
                503,
                "instance_busy",
                f"The {instance.key} agent is serving another run.",
            )

        await instance.lock.acquire()
        run = _Run(request=request, instance=instance)
        self._runs[request.run_id] = run

        try:
            await self._apply_model(instance, request)
            await self._prepare(run)
        except BaseException:
            await self._finish(run)
            raise

        async for event in self._round(run, {"query": query}):
            yield event

    async def resume(
        self, run_id: str, decisions: dict[str, bool]
    ) -> AsyncIterator[dict[str, Any]]:
        """Return the event stream that continues a paused run.

        Args:
            run_id: The run to continue.
            decisions: Whether each pending call id is approved.

        Raises:
            RunError: If the run is unknown or a call is not waiting.
        """
        run = self._runs.get(run_id)

        if run is None:
            raise RunError(404, "run_not_found", f"Run {run_id} is unknown.")

        answers = InteractiveInput()

        for call_id, approved in decisions.items():
            interrupt_id = run.pending.get(call_id)

            if interrupt_id is None:
                raise RunError(
                    409,
                    "call_not_pending",
                    f"Call {call_id} is not waiting for a decision.",
                )

            answers.answer(
                interrupt_id,
                {"approved": bool(approved), "feedback": "", "auto_confirm": False},
            )

        run.pending = {}
        # The instructions section survives a pause, but a framework that
        # reconfigures itself would drop it, so it is applied again.
        run.instance.set_system_prompt(run.request.system_prompt)

        async for event in self._round(run, {"query": answers}):
            yield event

    async def cancel(self, run_id: str) -> None:
        """Stop a run and release what it holds.

        Args:
            run_id: The run to stop.
        """
        run = self._runs.get(run_id)

        if run is None:
            return

        await self._finish(run)

    async def aclose(self) -> None:
        """Release every run and close the agents."""
        for run in list(self._runs.values()):
            await self._finish(run)

        for instance in self._instances.values():
            await instance.close()

    async def _prepare(self, run: _Run) -> None:
        """Apply the run to its instance: instructions first, then tools.

        Args:
            run: The run to prepare.

        Raises:
            RunError: If the run asks for tools it cannot get.
        """
        request = run.request
        instance = run.instance
        instance.set_system_prompt(request.system_prompt)
        instance.set_enabled_skills(request.enabled_skills)

        if not request.mcp_url:
            instance.configure_extra_messages(None, None)
            instance.approval.set_tools(())
            return

        if not request.run_token:
            raise RunError(
                422, "missing_run_token", "A run that gets tools needs a run token."
            )

        annotations = await _fetch_tool_annotations(request.mcp_url, request.run_token)
        instance.approval.set_tools(
            _write_tool_names(annotations, request.mode, request.auto_approve)
        )
        await instance.attach_mcp(
            McpServerConfig(
                # A new server id per run: registering the same id again keeps
                # the previous configuration, token included.
                server_id=f"run-{request.run_id}",
                server_name=MCP_SERVER_NAME,
                server_path=request.mcp_url,
                client_type="streamable-http",
                auth_headers={"Authorization": f"Bearer {request.run_token}"},
                include_image_content=False,
            )
        )
        instance.configure_extra_messages(request.mcp_url, request.run_token)

    async def _round(
        self, run: _Run, inputs: dict[str, Any]
    ) -> AsyncIterator[dict[str, Any]]:
        """Consume one round of the framework and publish its events.

        Args:
            run: The run the round belongs to.
            inputs: What the framework is invoked with.
        """
        agent = run.instance.agent
        session = Session(
            session_id=run.request.conversation_id,
            card=agent.card,
            checkpointer=self._checkpointer,
        )

        if run.rounds == 0:
            await self._seed_history(run, session)

        run.rounds += 1
        answer: dict[str, Any] = {}

        try:
            async for frame in Runner.run_agent_streaming(
                agent, inputs, session=session
            ):
                kind = frames.frame_type(frame)

                if kind == frames.ANSWER:
                    answer = frames.payload_dict(frame)
                    continue

                events = run.mapper.map(frame)

                if kind == frames.INTERACTION:
                    self._remember_approval(run, frame, events)

                for event in events:
                    yield event
        except asyncio.CancelledError:
            # The gateway cancels through cancel(), which cleans up.
            raise
        except Exception:
            await self._finish(run)
            raise

        if run.pending:
            # The run waits for a decision, so the instance, its tools and the
            # paused framework state all stay as they are.
            return

        events = run.mapper.close() + [run.mapper.terminal(answer)]
        # The gateway stops reading at the terminal event, so everything is
        # released before it is published.
        await self._finish(run)

        for event in events:
            yield event

    def _remember_approval(
        self, run: _Run, frame: Any, events: list[dict[str, Any]]
    ) -> None:
        """Record how to resume the interrupt this frame reports.

        Args:
            run: The run that paused.
            frame: The interaction frame.
            events: The events the frame produced.
        """
        call_id, value = frames.interaction_parts(frames.frame_payload(frame))
        interrupt_id = frames.interrupt_id(value, call_id)
        # A call without a tool call id still has to be answerable.
        call_id = call_id or interrupt_id
        run.pending[call_id] = interrupt_id

        for event in events:
            if event.get("type") == c.APPROVAL_REQUIRED:
                event["call_id"] = call_id

    async def _seed_history(self, run: _Run, session: Session) -> None:
        """Give a conversation the driver has not seen its earlier messages.

        A conversation that already has a checkpoint overwrites this, so it is
        only ever a starting point.

        Args:
            run: The run whose transcript is used.
            session: The session of the first round.
        """
        history = _history_messages(run.request)

        if not history:
            return

        engine = _context_engine(run.instance.agent)

        if engine is None:
            logger.warning("Agent %s has no context engine", run.instance.key)
            return

        await engine.create_context(session=session, history_messages=history)

    async def _finish(self, run: _Run) -> None:
        """Release everything one run holds. Safe to call more than once.

        Args:
            run: The run to release.
        """
        if run.finished:
            return

        # Set before the first await, so two callers cannot both clean up.
        run.finished = True
        self._runs.pop(run.request.run_id, None)
        run.pending = {}

        try:
            await run.instance.detach_mcp()
        except Exception:
            logger.exception(
                "The tools of run %s could not be removed", run.request.run_id
            )

        engine = _context_engine(run.instance.agent)

        if engine is not None:
            try:
                await engine.clear_context(session_id=run.request.conversation_id)
            except Exception:
                logger.exception(
                    "The context of run %s could not be cleared", run.request.run_id
                )

        if run.instance.lock.locked():
            try:
                run.instance.lock.release()
            except RuntimeError:
                logger.exception(
                    "The lock of run %s was already released", run.request.run_id
                )
