"""Tests for the Frigate side of the chat agent harness contract."""

import asyncio
import json
import os
import tempfile
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi.responses import JSONResponse, StreamingResponse
from joserfc.jwk import OctKey
from peewee import SqliteDatabase
from peewee_migrate import Router

from myVision.api import agent_permissions, chat_harness
from myVision.api.agent_permissions import AlwaysAllowPolicy
from myVision.api.agent_tokens import validate_run_token
from myVision.api.chat import chat_completion
from myVision.api.chat_harness import (
    HarnessClient,
    HarnessRejected,
    HarnessUnavailable,
    RunRegistry,
    complete,
    get_run_registry,
    resolve_harness_settings,
)
from myVision.api.defs.request.chat_body import ChatCompletionRequest
from myVision.api.defs.request.chat_body import ChatMessage as WireMessage
from myVision.models import (
    ChatConversation,
    ChatMessage,
    ChatPendingApproval,
    ChatTraceBlock,
)

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"

SECRET = OctKey.import_key(b"a" * 64)
HARNESS_URL = "http://harness"

SYSTEM_MESSAGE = {"role": "system", "content": "you are frigate"}


def _harness_config(**kwargs) -> SimpleNamespace:
    """Return a config with a harness in it."""
    fields = {
        "enabled": True,
        "url": "http://harness:8080/",
        "agent": "deep",
        "mode": "full",
        "mcp_host": "127.0.0.1",
        "mcp_port": 5100,
    }
    fields.update(kwargs)
    return SimpleNamespace(chat=SimpleNamespace(harness=SimpleNamespace(**fields)))


class Disconnect:
    """Reports a disconnected client once it was asked often enough."""

    def __init__(self, after: int | None = None) -> None:
        self.after = after
        self.calls = 0

    async def __call__(self) -> bool:
        self.calls += 1
        return self.after is not None and self.calls > self.after


class FakeHarness:
    """A harness that answers the contract from canned events."""

    def __init__(self, events: list | None = None) -> None:
        self.events: list = list(events or [])
        self.resume_events: list = []
        self.requests: list[SimpleNamespace] = []
        self.observations: dict[str, dict] = {}
        self.probe_tools: list[str] = []
        self.connect_error = False
        self.create_error: tuple[int, str, str] | None = None
        self.summary_error: tuple[int, str, str] | None = None
        self.resume_error: tuple[int, str, str] | None = None
        self.events_error: tuple[int, str, str] | None = None
        self.fail_after: int | None = None
        self.transport = httpx.MockTransport(self._handle)

    @staticmethod
    def _error(status: int, code: str, message: str) -> httpx.Response:
        return httpx.Response(
            status, json={"error": {"code": code, "message": message}}
        )

    def summary(self, run_id: str = "run-1") -> dict:
        return {
            "run_id": run_id,
            "conversation_id": "conversation-1",
            "agent": "react",
            "mode": "readonly",
            "status": "awaiting_approval",
            "pending": [],
            "reason": None,
            "error": None,
            "last_seq": len(self.events),
        }

    async def _lines(self, after: int):
        sent = 0

        for index, event in enumerate(self.events):
            seq = index + 1

            if seq <= after:
                continue

            if self.fail_after is not None and sent >= self.fail_after:
                raise httpx.ReadTimeout("the harness went quiet")

            sent += 1

            if isinstance(event, str):
                yield (event + "\n").encode("utf-8")
                continue

            yield (json.dumps({"seq": seq, **event}) + "\n").encode("utf-8")

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if self.connect_error:
            raise httpx.ConnectError("no route to the harness", request=request)

        path = request.url.path
        parts = [part for part in path.split("/") if part]
        body = json.loads(request.content) if request.content else None
        self.requests.append(
            SimpleNamespace(
                method=request.method,
                path=path,
                params=dict(request.url.params),
                body=body,
            )
        )

        if parts == ["healthz"]:
            return httpx.Response(200, json={"status": "ready"})

        if parts == ["v1", "runs"] and request.method == "POST":
            if self.create_error is not None:
                return self._error(*self.create_error)

            return httpx.Response(201, json=self.summary())

        if len(parts) >= 3 and parts[:2] == ["v1", "runs"]:
            run_id = parts[2]

            if len(parts) == 3 and request.method == "GET":
                if self.summary_error is not None:
                    return self._error(*self.summary_error)

                return httpx.Response(200, json=self.summary(run_id))

            if len(parts) == 4 and parts[3] == "events":
                if self.events_error is not None:
                    return self._error(*self.events_error)

                after = int(request.url.params.get("after") or 0)

                return httpx.Response(
                    200,
                    content=self._lines(after),
                    headers={"content-type": "application/x-ndjson"},
                )

            if len(parts) == 4 and parts[3] == "resume":
                if self.resume_error is not None:
                    return self._error(*self.resume_error)

                registry = get_run_registry()
                self.observations["resume"] = {
                    "active": registry.is_active(run_id),
                    "approved": {
                        name: registry.is_tool_approved(run_id, name)
                        for name in self.probe_tools
                    },
                }
                self.events.extend(self.resume_events)

                return httpx.Response(202, json={"run_id": run_id})

            if len(parts) == 4 and parts[3] == "cancel":
                return httpx.Response(202, json={"run_id": run_id})

        return self._error(404, "not_found", f"unknown path {path}")

    def paths(self, method: str | None = None) -> list[str]:
        return [
            request.path
            for request in self.requests
            if method is None or request.method == method
        ]

    def requests_for(self, path: str) -> list[SimpleNamespace]:
        return [request for request in self.requests if request.path == path]


class ExplodingChatClient:
    """A built-in chat client that must not be reached."""

    def __init__(self) -> None:
        self.calls = 0

    def chat_with_tools(self, **kwargs):
        self.calls += 1
        raise AssertionError("the built-in loop answered the request")

    def chat_with_tools_stream(self, **kwargs):
        self.calls += 1
        raise AssertionError("the built-in loop answered the request")


class HarnessTestCase(unittest.TestCase):
    """A migrated chat database and an isolated always-allow policy."""

    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.db_path = os.path.join(self._tempdir.name, "myVision.db")
        self.db = SqliteDatabase(self.db_path)
        self.addCleanup(self.db.close)
        Router(self.db, migrate_dir=MIGRATIONS_DIR).run()
        self.db.bind(
            [ChatConversation, ChatMessage, ChatTraceBlock, ChatPendingApproval]
        )

        policy_patcher = patch.object(
            agent_permissions, "CONFIG_DIR", self._tempdir.name
        )
        policy_patcher.start()
        self.addCleanup(policy_patcher.stop)

        get_run_registry().clear()
        self.addCleanup(get_run_registry().clear)

        self.now = datetime(2024, 1, 1, 12, 0, 0)
        self.conversation_id = "conversation-1"
        ChatConversation.create(
            id=self.conversation_id,
            user="alice",
            title=None,
            frozen_at=self.now,
            created_at=self.now,
            updated_at=self.now,
        )

    def _request(
        self,
        *,
        role: str | None = "admin",
        user: str = "alice",
        disconnect: Disconnect | None = None,
    ) -> SimpleNamespace:
        headers = {"remote-user": user}

        if role is not None:
            headers["remote-role"] = role

        return SimpleNamespace(
            app=SimpleNamespace(jwt_token=SECRET),
            headers=headers,
            is_disconnected=disconnect or Disconnect(),
        )

    @staticmethod
    def _settings(**kwargs) -> chat_harness.HarnessSettings:
        fields = {"url": HARNESS_URL, "mcp_url": "http://127.0.0.1:5002/mcp"}
        fields.update(kwargs)

        return chat_harness.HarnessSettings(**fields)

    def _pending(
        self,
        *,
        call_id: str = "call-1",
        run_id: str = "run-1",
        tool: str = "create_export",
        status: str = "pending",
    ) -> ChatPendingApproval:
        return ChatPendingApproval.create(
            id=uuid.uuid4().hex,
            conversation_id=self.conversation_id,
            run_id=run_id,
            call_id=call_id,
            tool_name=tool,
            arguments={"camera": "front_door"},
            status=status,
            created_at=self.now,
            decided_at=None,
        )

    def _complete(
        self,
        fake: FakeHarness,
        *,
        body: ChatCompletionRequest,
        conversation: list[dict] | None = None,
        request: SimpleNamespace | None = None,
        settings: chat_harness.HarnessSettings | None = None,
        cameras: list[str] | None = None,
    ):
        client = HarnessClient(HARNESS_URL, transport=fake.transport)

        with patch.object(chat_harness, "build_client", lambda _settings: client):
            return asyncio.run(
                complete(
                    request=request or self._request(),
                    body=body,
                    settings=settings or self._settings(),
                    conversation_id=self.conversation_id,
                    username="alice",
                    allowed_cameras=["front_door"] if cameras is None else cameras,
                    conversation=(
                        [dict(SYSTEM_MESSAGE)] if conversation is None else conversation
                    ),
                )
            )

    def _chunks(self, response) -> list[dict]:
        async def drain() -> list[dict]:
            chunks: list[dict] = []

            async for line in response.body_iterator:
                for part in line.split(b"\n"):
                    if part.strip():
                        chunks.append(json.loads(part))

            return chunks

        return asyncio.run(drain())

    @staticmethod
    def _payload(response) -> dict:
        return json.loads(response.body.decode("utf-8"))

    def _stored(self) -> list[ChatMessage]:
        return list(
            ChatMessage.select()
            .where(ChatMessage.conversation_id == self.conversation_id)
            .order_by(ChatMessage.seq)
        )

    def _blocks(self) -> list[ChatTraceBlock]:
        return list(
            ChatTraceBlock.select()
            .where(ChatTraceBlock.conversation_id == self.conversation_id)
            .order_by(ChatTraceBlock.seq)
        )

    def _approval(self, call_id: str = "call-1") -> ChatPendingApproval:
        return ChatPendingApproval.get(
            (ChatPendingApproval.conversation_id == self.conversation_id)
            & (ChatPendingApproval.call_id == call_id)
        )

    def _created(self, fake: FakeHarness) -> SimpleNamespace:
        created = fake.requests_for("/v1/runs")

        self.assertEqual(len(created), 1)

        return created[0]


class TestHarnessSettings(unittest.TestCase):
    def test_config_without_chat_returns_none(self) -> None:
        self.assertIsNone(resolve_harness_settings(SimpleNamespace()))

    def test_disabled_harness_returns_none(self) -> None:
        self.assertIsNone(resolve_harness_settings(_harness_config(enabled=False)))

    def test_enabled_harness_without_url_returns_none(self) -> None:
        self.assertIsNone(resolve_harness_settings(_harness_config(url="  ")))

    def test_defaults_are_filled_in(self) -> None:
        settings = resolve_harness_settings(
            _harness_config(agent="", mode=None, mcp_host="", mcp_port=0)
        )

        self.assertEqual(settings.url, "http://harness:8080")
        self.assertEqual(settings.agent, "react")
        self.assertEqual(settings.mode, "readonly")
        self.assertEqual(settings.mcp_host, "0.0.0.0")
        self.assertEqual(settings.mcp_port, 5002)
        self.assertEqual(settings.mcp_url, "http://127.0.0.1:5002/mcp")

    def test_unknown_mode_falls_back_to_readonly(self) -> None:
        settings = resolve_harness_settings(_harness_config(mode="wild"))

        self.assertEqual(settings.mode, "readonly")

    def test_configured_values_are_kept(self) -> None:
        settings = resolve_harness_settings(_harness_config())

        self.assertEqual(settings.agent, "deep")
        self.assertEqual(settings.mode, "full")
        self.assertEqual(settings.mcp_host, "127.0.0.1")
        self.assertEqual(settings.mcp_port, 5100)
        self.assertEqual(settings.mcp_url, "http://127.0.0.1:5100/mcp")

    def test_explicit_mcp_url_is_kept(self) -> None:
        settings = resolve_harness_settings(
            _harness_config(mcp_url="http://sidecar:9000/mcp")
        )

        self.assertEqual(settings.mcp_url, "http://sidecar:9000/mcp")

    def test_model_and_runtime_are_absent_by_default(self) -> None:
        settings = resolve_harness_settings(_harness_config())

        self.assertIsNone(settings.model)
        self.assertIsNone(settings.runtime)

    def test_an_explicit_model_is_used(self) -> None:
        model = {
            "base_url": "http://llm:8000/v1",
            "model": "qwen",
            "api_key": "secret",
        }
        settings = resolve_harness_settings(_harness_config(), model=model)

        self.assertEqual(settings.model, model)
        self.assertIsNone(settings.runtime)

    def test_deprecated_config_model_and_runtime_are_ignored(self) -> None:
        settings = resolve_harness_settings(
            _harness_config(
                model=SimpleNamespace(
                    base_url="http://llm:8000/v1/",
                    model="qwen",
                    api_key="secret",
                ),
                runtime=SimpleNamespace(
                    temperature=0.2,
                    max_tokens=128,
                    timeout_seconds=30.0,
                    max_retries=1,
                ),
            )
        )

        self.assertIsNone(settings.model)
        self.assertIsNone(settings.runtime)


class TestRunRegistry(unittest.TestCase):
    def test_runs_and_approvals_are_tracked(self) -> None:
        registry = RunRegistry()
        registry.start("run-1", "conversation-1")

        self.assertTrue(registry.is_active("run-1"))
        self.assertEqual(registry.active_for_conversation("conversation-1"), "run-1")
        self.assertIsNone(registry.active_for_conversation("conversation-2"))
        self.assertFalse(registry.is_tool_approved("run-1", "create_export"))

        registry.approve_tool("run-1", "create_export")

        self.assertTrue(registry.is_tool_approved("run-1", "create_export"))
        self.assertFalse(registry.is_tool_approved("run-1", "set_camera_state"))

    def test_finish_forgets_the_run(self) -> None:
        registry = RunRegistry()
        registry.start("run-1", "conversation-1")
        registry.approve_tool("run-1", "create_export")
        registry.finish("run-1")

        self.assertFalse(registry.is_active("run-1"))
        self.assertIsNone(registry.active_for_conversation("conversation-1"))
        self.assertFalse(registry.is_tool_approved("run-1", "create_export"))

    def test_clear_forgets_everything(self) -> None:
        registry = RunRegistry()
        registry.start("run-1", "conversation-1")
        registry.start("run-2", "conversation-2")
        registry.clear()

        self.assertFalse(registry.is_active("run-1"))
        self.assertFalse(registry.is_active("run-2"))


class TestHarnessClient(unittest.TestCase):
    def _client(self, fake: FakeHarness) -> HarnessClient:
        return HarnessClient(HARNESS_URL, transport=fake.transport)

    def test_health_reports_readiness(self) -> None:
        async def run() -> dict:
            client = self._client(FakeHarness())

            try:
                return await client.health()
            finally:
                await client.aclose()

        self.assertEqual(asyncio.run(run()), {"status": "ready"})

    def test_refused_run_raises_rejected(self) -> None:
        fake = FakeHarness()
        fake.create_error = (422, "unknown_instance", "Unknown agent instance.")

        async def run() -> None:
            client = self._client(fake)

            try:
                await client.create_run({"run_id": "run-1"})
            finally:
                await client.aclose()

        with self.assertRaises(HarnessRejected) as raised:
            asyncio.run(run())

        self.assertEqual(raised.exception.status_code, 422)
        self.assertEqual(raised.exception.code, "unknown_instance")
        self.assertEqual(raised.exception.message, "Unknown agent instance.")

    def test_unavailable_run_raises_unavailable(self) -> None:
        fake = FakeHarness()
        fake.create_error = (503, "not_ready", "The harness is starting.")

        async def run() -> None:
            client = self._client(fake)

            try:
                await client.create_run({"run_id": "run-1"})
            finally:
                await client.aclose()

        with self.assertRaises(HarnessUnavailable):
            asyncio.run(run())

    def test_unreachable_harness_raises_unavailable(self) -> None:
        fake = FakeHarness()
        fake.connect_error = True

        async def run() -> None:
            client = self._client(fake)

            try:
                await client.health()
            finally:
                await client.aclose()

        with self.assertRaises(HarnessUnavailable):
            asyncio.run(run())

    def test_unknown_run_summary_is_rejected(self) -> None:
        fake = FakeHarness()
        fake.summary_error = (404, "unknown_run", "No such run.")

        async def run() -> None:
            client = self._client(fake)

            try:
                await client.summary("run-1")
            finally:
                await client.aclose()

        with self.assertRaises(HarnessRejected) as raised:
            asyncio.run(run())

        self.assertEqual(raised.exception.status_code, 404)

    def test_events_are_parsed_and_bad_lines_skipped(self) -> None:
        fake = FakeHarness(
            [
                {"type": "run.started"},
                "this is not json",
                "",
                {"type": "content.delta", "delta": "hi"},
            ]
        )

        async def run() -> list[dict]:
            client = self._client(fake)
            collected: list[dict] = []

            try:
                async for event in client.events("run-1", after=0):
                    collected.append(event)
            finally:
                await client.aclose()

            return collected

        events = asyncio.run(run())

        self.assertEqual(
            [event["type"] for event in events], ["run.started", "content.delta"]
        )
        self.assertEqual([event["seq"] for event in events], [1, 4])

    def test_events_after_a_cursor_skip_earlier_events(self) -> None:
        fake = FakeHarness([{"type": "run.started"}, {"type": "run.terminal"}])

        async def run() -> list[dict]:
            client = self._client(fake)
            collected: list[dict] = []

            try:
                async for event in client.events("run-1", after=1):
                    collected.append(event)
            finally:
                await client.aclose()

            return collected

        self.assertEqual([event["seq"] for event in asyncio.run(run())], [2])

    def test_interrupted_stream_raises_unavailable(self) -> None:
        fake = FakeHarness([{"type": "run.started"}, {"type": "run.terminal"}])
        fake.fail_after = 1

        async def run() -> None:
            client = self._client(fake)

            try:
                async for _ in client.events("run-1"):
                    pass
            finally:
                await client.aclose()

        with self.assertRaises(HarnessUnavailable):
            asyncio.run(run())

    def test_cancel_never_raises(self) -> None:
        fake = FakeHarness()
        fake.connect_error = True

        async def run() -> None:
            client = self._client(fake)

            try:
                await client.cancel("run-1")
            finally:
                await client.aclose()

        asyncio.run(run())


class TestHarnessAdapter(HarnessTestCase):
    def test_run_is_created_with_the_selected_model(self) -> None:
        fake = FakeHarness([{"type": "run.terminal", "status": "completed"}])
        model = {
            "base_url": "https://llm.example/v1",
            "model": "qwen-mini",
            "api_key": "secret",
        }

        self._complete(
            fake,
            body=ChatCompletionRequest(
                message=WireMessage(role="user", content="hi"),
                stream=False,
            ),
            settings=self._settings(model=model),
        )

        payload = self._created(fake).body
        self.assertEqual(payload["model"], model)
        self.assertIsNone(payload["runtime"])

    def test_run_is_created_with_the_transcript_and_a_run_token(self) -> None:
        fake = FakeHarness([{"type": "run.terminal", "status": "completed"}])

        response = self._complete(
            fake,
            body=ChatCompletionRequest(
                message=WireMessage(role="user", content="what happened?"),
                stream=False,
            ),
            conversation=[dict(SYSTEM_MESSAGE)],
        )

        self.assertEqual(self._payload(response)["finish_reason"], "stop")

        payload = self._created(fake).body
        self.assertEqual(payload["conversation_id"], self.conversation_id)
        self.assertEqual(payload["agent"], "react")
        self.assertEqual(payload["mode"], "readonly")
        self.assertEqual(payload["mcp_url"], "http://127.0.0.1:5002/mcp")
        self.assertEqual(payload["system_prompt"], "you are frigate")
        self.assertEqual(
            payload["messages"], [{"role": "user", "content": "what happened?"}]
        )
        self.assertEqual(payload["auto_approve"], [])
        self.assertIsNone(payload["model"])
        self.assertIsNone(payload["runtime"])

        claims = validate_run_token(
            payload["run_token"],
            SECRET,
            run_id=payload["run_id"],
            mode="readonly",
            camera="front_door",
        )

        self.assertIsNotNone(claims)
        self.assertEqual(claims.user, "alice")
        self.assertEqual(claims.role, "admin")
        self.assertEqual(claims.cameras, ("front_door",))
        self.assertEqual(claims.conversation_id, self.conversation_id)

        self.assertIsNone(
            validate_run_token(payload["run_token"], SECRET, run_id="another-run")
        )
        self.assertIsNone(
            validate_run_token(
                payload["run_token"],
                SECRET,
                run_id=payload["run_id"],
                is_run_active=lambda _run_id: False,
            )
        )

    def test_always_allowed_tools_are_sent_as_auto_approve(self) -> None:
        AlwaysAllowPolicy().allow("alice", "create_export")
        fake = FakeHarness([{"type": "run.terminal", "status": "completed"}])

        self._complete(
            fake,
            body=ChatCompletionRequest(
                message=WireMessage(role="user", content="export it"), stream=False
            ),
        )

        self.assertEqual(self._created(fake).body["auto_approve"], ["create_export"])

    def test_events_become_the_chat_stream(self) -> None:
        fake = FakeHarness(
            [
                {"type": "run.started", "run_id": "run-1", "agent": "react"},
                {
                    "type": "block.start",
                    "block_id": "block-1",
                    "kind": "plan",
                    "title": "Plan",
                },
                {"type": "block.delta", "block_id": "block-1", "delta": "step one"},
                {"type": "block.end", "block_id": "block-1", "status": "complete"},
                {"type": "block.start", "block_id": "block-2", "kind": "thought"},
                {"type": "block.delta", "block_id": "block-2", "delta": "thinking"},
                {"type": "block.end", "block_id": "block-2", "status": "complete"},
                {"type": "content.delta", "delta": "Hello "},
                {"type": "content.delta", "delta": "world"},
                {
                    "type": "stats",
                    "usage": {"prompt_tokens": 7, "completion_tokens": 3},
                },
                {"type": "run.terminal", "status": "completed"},
            ]
        )

        response = self._complete(
            fake,
            body=ChatCompletionRequest(
                message=WireMessage(role="user", content="hello"), stream=True
            ),
        )

        self.assertIsInstance(response, StreamingResponse)
        self.assertEqual(response.media_type, "application/x-ndjson")

        chunks = self._chunks(response)

        self.assertEqual(
            [chunk["type"] for chunk in chunks],
            [
                "conversation",
                "trace",
                "trace_delta",
                "trace_end",
                "trace",
                "trace_delta",
                "reasoning",
                "trace_end",
                "content",
                "content",
                "stats",
                "messages",
                "done",
            ],
        )
        self.assertEqual(chunks[0]["conversation_id"], self.conversation_id)
        self.assertEqual(chunks[2]["delta"], "step one")
        self.assertEqual(chunks[6]["delta"], "thinking")
        self.assertEqual(chunks[8]["delta"], "Hello ")
        self.assertEqual(chunks[10]["prompt_tokens"], 7)
        self.assertEqual(chunks[11]["messages"][-1]["content"], "Hello world")

        stored = self._stored()
        self.assertEqual([message.role for message in stored], ["user", "assistant"])
        self.assertEqual(stored[1].content, "Hello world")

        run_id = self._created(fake).body["run_id"]
        self.assertFalse(get_run_registry().is_active(run_id))

    def test_blocks_are_stored_on_the_answer(self) -> None:
        fake = FakeHarness(
            [
                {
                    "type": "block.start",
                    "block_id": "block-1",
                    "kind": "plan",
                    "title": "Plan",
                    "meta": {"steps": 2},
                },
                {"type": "block.delta", "block_id": "block-1", "delta": "step one"},
                {"type": "block.end", "block_id": "block-1", "status": "complete"},
                {"type": "content.delta", "delta": "done"},
                {"type": "run.terminal", "status": "completed"},
            ]
        )

        self._chunks(
            self._complete(
                fake,
                body=ChatCompletionRequest(
                    message=WireMessage(role="user", content="hello"), stream=True
                ),
            )
        )

        blocks = self._blocks()
        answer = self._stored()[-1]

        self.assertEqual([block.id for block in blocks], ["block-1"])
        self.assertEqual(blocks[0].kind, "plan")
        self.assertEqual(blocks[0].title, "Plan")
        self.assertEqual(blocks[0].status, "complete")
        self.assertEqual(blocks[0].content, "step one")
        self.assertEqual(blocks[0].meta, {"steps": 2})
        self.assertEqual(blocks[0].message_id, answer.id)

    def test_open_blocks_are_closed_when_the_run_ends(self) -> None:
        fake = FakeHarness(
            [
                {"type": "block.start", "block_id": "block-1", "kind": "tool"},
                {"type": "run.terminal", "status": "failed", "error": "boom"},
            ]
        )

        chunks = self._chunks(
            self._complete(
                fake,
                body=ChatCompletionRequest(
                    message=WireMessage(role="user", content="hello"), stream=True
                ),
            )
        )

        self.assertEqual(
            [chunk["type"] for chunk in chunks],
            ["conversation", "trace", "trace_end", "error", "done"],
        )
        self.assertEqual(chunks[2]["block"]["status"], "failed")
        self.assertEqual(chunks[3]["error"], "boom")
        self.assertEqual(self._blocks()[0].status, "failed")

    def test_non_streaming_run_returns_the_answer(self) -> None:
        fake = FakeHarness(
            [
                {"type": "content.delta", "delta": "Hello "},
                {"type": "content.delta", "delta": "world"},
                {"type": "run.terminal", "status": "completed"},
            ]
        )

        response = self._complete(
            fake,
            body=ChatCompletionRequest(
                message=WireMessage(role="user", content="hello"), stream=False
            ),
        )

        payload = self._payload(response)

        self.assertEqual(payload["conversation_id"], self.conversation_id)
        self.assertEqual(payload["finish_reason"], "stop")
        self.assertEqual(payload["message"]["content"], "Hello world")
        self.assertEqual(payload["messages"][-1]["role"], "assistant")

    def test_paused_run_stores_its_approvals(self) -> None:
        fake = FakeHarness(
            [
                {
                    "type": "block.start",
                    "block_id": "block-1",
                    "kind": "tool",
                    "title": "create_export",
                },
                {"type": "block.delta", "block_id": "block-1", "delta": "calling"},
                {"type": "block.end", "block_id": "block-1", "status": "complete"},
                {
                    "type": "approval_required",
                    "call_id": "call-1",
                    "tool": "create_export",
                    "arguments": {"camera": "front_door"},
                },
            ]
        )

        chunks = self._chunks(
            self._complete(
                fake,
                body=ChatCompletionRequest(
                    message=WireMessage(role="user", content="export it"), stream=True
                ),
            )
        )

        self.assertEqual(
            [chunk["type"] for chunk in chunks],
            [
                "conversation",
                "trace",
                "trace_delta",
                "trace_end",
                "messages",
                "approval_required",
                "done",
            ],
        )
        self.assertEqual(
            chunks[5]["tool_calls"],
            [
                {
                    "id": "call-1",
                    "name": "create_export",
                    "arguments": {"camera": "front_door"},
                }
            ],
        )

        run_id = self._created(fake).body["run_id"]
        approval = self._approval()

        self.assertEqual(approval.run_id, run_id)
        self.assertEqual(approval.tool_name, "create_export")
        self.assertEqual(approval.status, "pending")
        self.assertTrue(get_run_registry().is_active(run_id))
        self.assertNotIn("/v1/runs/" + run_id + "/cancel", fake.paths("POST"))

        # The run paused, so no answer was stored.
        self.assertEqual([message.role for message in self._stored()], ["user"])

    def test_non_streaming_pause_returns_approval_required(self) -> None:
        fake = FakeHarness(
            [
                {
                    "type": "approval_required",
                    "call_id": "call-1",
                    "tool": "create_export",
                    "arguments": {"camera": "front_door"},
                }
            ]
        )

        response = self._complete(
            fake,
            body=ChatCompletionRequest(
                message=WireMessage(role="user", content="export it"), stream=False
            ),
        )

        payload = self._payload(response)

        self.assertEqual(payload["finish_reason"], "approval_required")
        self.assertEqual(
            [call["id"] for call in payload["message"]["tool_calls"]], ["call-1"]
        )
        self.assertEqual(payload["message"]["tool_calls"][0]["name"], "create_export")
        self.assertEqual(self._approval().status, "pending")

    def test_paused_run_is_resumed_by_run_and_call_id(self) -> None:
        self._pending()
        fake = FakeHarness([{"type": "run.started"}, {"type": "approval_required"}])
        fake.probe_tools = ["create_export", "set_camera_state"]
        fake.resume_events = [
            {"type": "content.delta", "delta": "exported"},
            {"type": "run.terminal", "status": "completed"},
        ]

        chunks = self._chunks(
            self._complete(
                fake,
                body=ChatCompletionRequest(
                    tool_decisions={"call-1": "approve"}, stream=True
                ),
                conversation=[
                    dict(SYSTEM_MESSAGE),
                    {"role": "user", "content": "export it"},
                ],
            )
        )

        summary_requests = fake.requests_for("/v1/runs/run-1")
        self.assertEqual([request.method for request in summary_requests], ["GET"])
        self.assertEqual(summary_requests[0].body, None)

        resume_requests = fake.requests_for("/v1/runs/run-1/resume")
        self.assertEqual(len(resume_requests), 1)
        self.assertEqual(
            resume_requests[0].body,
            {"decisions": [{"call_id": "call-1", "decision": "approve"}]},
        )

        # The run keeps its token and its approved tool while it continues.
        self.assertEqual(
            fake.observations["resume"],
            {
                "active": True,
                "approved": {"create_export": True, "set_camera_state": False},
            },
        )

        # The round that paused is not read a second time.
        event_requests = fake.requests_for("/v1/runs/run-1/events")
        self.assertEqual(len(event_requests), 1)
        self.assertEqual(event_requests[0].params["after"], "2")

        self.assertEqual(
            [chunk["type"] for chunk in chunks],
            ["conversation", "content", "messages", "done"],
        )
        self.assertEqual(self._approval().status, "approved")
        self.assertFalse(get_run_registry().is_active("run-1"))
        self.assertEqual(self._stored()[-1].content, "exported")

    def test_rejected_call_is_denied(self) -> None:
        self._pending()
        fake = FakeHarness([{"type": "approval_required"}])
        fake.probe_tools = ["create_export"]
        fake.resume_events = [{"type": "run.terminal", "status": "completed"}]

        self._complete(
            fake,
            body=ChatCompletionRequest(
                tool_decisions={"call-1": "reject"}, stream=False
            ),
            conversation=[dict(SYSTEM_MESSAGE)],
        )

        self.assertEqual(
            fake.requests_for("/v1/runs/run-1/resume")[0].body,
            {"decisions": [{"call_id": "call-1", "decision": "deny"}]},
        )
        self.assertEqual(
            fake.observations["resume"],
            {"active": True, "approved": {"create_export": False}},
        )
        self.assertEqual(self._approval().status, "rejected")

    def test_paused_run_without_a_run_id_cannot_be_answered(self) -> None:
        self._pending(run_id="")
        fake = FakeHarness()

        response = self._complete(
            fake,
            body=ChatCompletionRequest(tool_decisions={"call-1": "approve"}),
        )

        self.assertIsInstance(response, JSONResponse)
        self.assertEqual(response.status_code, 409)
        self.assertIn(
            "Send a new message to start over.", self._payload(response)["error"]
        )
        self.assertEqual(self._approval().status, "failed")
        self.assertEqual(fake.requests, [])

    def test_unknown_paused_run_fails_the_approvals(self) -> None:
        self._pending()
        fake = FakeHarness()
        fake.summary_error = (404, "unknown_run", "No such run.")

        response = self._complete(
            fake,
            body=ChatCompletionRequest(tool_decisions={"call-1": "approve"}),
        )

        self.assertEqual(response.status_code, 409)
        self.assertIn("No such run.", self._payload(response)["error"])
        self.assertEqual(self._approval().status, "failed")
        self.assertFalse(get_run_registry().is_active("run-1"))

    def test_unreachable_harness_fails_the_approvals(self) -> None:
        self._pending()
        fake = FakeHarness()
        fake.connect_error = True

        response = self._complete(
            fake,
            body=ChatCompletionRequest(tool_decisions={"call-1": "approve"}),
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(self._approval().status, "failed")
        self.assertFalse(get_run_registry().is_active("run-1"))

    def test_new_message_abandons_the_paused_run(self) -> None:
        self._pending()
        get_run_registry().start("run-1", self.conversation_id)
        fake = FakeHarness(
            [
                {"type": "content.delta", "delta": "starting over"},
                {"type": "run.terminal", "status": "completed"},
            ]
        )

        chunks = self._chunks(
            self._complete(
                fake,
                body=ChatCompletionRequest(
                    message=WireMessage(role="user", content="never mind"), stream=True
                ),
                conversation=[
                    dict(SYSTEM_MESSAGE),
                    {"role": "user", "content": "export it"},
                ],
            )
        )

        self.assertIn("/v1/runs/run-1/cancel", fake.paths("POST"))
        self.assertFalse(get_run_registry().is_active("run-1"))
        self.assertEqual(self._approval().status, "rejected")

        created = self._created(fake).body
        self.assertNotEqual(created["run_id"], "run-1")
        self.assertEqual(
            created["messages"],
            [
                {"role": "user", "content": "export it"},
                {"role": "user", "content": "never mind"},
            ],
        )
        self.assertEqual(chunks[-1]["type"], "done")

    def test_client_disconnect_cancels_the_run(self) -> None:
        fake = FakeHarness(
            [
                {"type": "run.started"},
                {
                    "type": "approval_required",
                    "call_id": "call-1",
                    "tool": "create_export",
                },
                {"type": "run.terminal", "status": "completed"},
            ]
        )

        chunks = self._chunks(
            self._complete(
                fake,
                body=ChatCompletionRequest(
                    message=WireMessage(role="user", content="export it"), stream=True
                ),
                request=self._request(disconnect=Disconnect(after=2)),
            )
        )

        run_id = self._created(fake).body["run_id"]

        self.assertEqual([chunk["type"] for chunk in chunks], ["conversation"])
        self.assertIn(f"/v1/runs/{run_id}/cancel", fake.paths("POST"))
        self.assertFalse(get_run_registry().is_active(run_id))
        self.assertEqual([message.role for message in self._stored()], ["user"])

    def test_interrupted_resumed_run_is_cancelled(self) -> None:
        self._pending()
        fake = FakeHarness([{"type": "approval_required"}])
        fake.resume_events = [
            {"type": "content.delta", "delta": "half an answer"},
            {"type": "run.terminal", "status": "completed"},
        ]
        fake.fail_after = 1

        chunks = self._chunks(
            self._complete(
                fake,
                body=ChatCompletionRequest(
                    tool_decisions={"call-1": "approve"}, stream=True
                ),
            )
        )

        self.assertEqual(
            [chunk["type"] for chunk in chunks],
            ["conversation", "content", "error", "done"],
        )
        self.assertIn("/v1/runs/run-1/cancel", fake.paths("POST"))
        self.assertFalse(get_run_registry().is_active("run-1"))

        # The decision already reached the harness, so it stays on record.
        self.assertEqual(self._approval().status, "approved")
        self.assertEqual(self._stored(), [])

    def test_run_without_terminal_event_is_cancelled(self) -> None:
        fake = FakeHarness([{"type": "run.started"}])

        chunks = self._chunks(
            self._complete(
                fake,
                body=ChatCompletionRequest(
                    message=WireMessage(role="user", content="hello"), stream=True
                ),
            )
        )

        run_id = self._created(fake).body["run_id"]

        self.assertEqual([chunk["type"] for chunk in chunks], ["conversation"])
        self.assertIn(f"/v1/runs/{run_id}/cancel", fake.paths("POST"))
        self.assertFalse(get_run_registry().is_active(run_id))

    def test_failed_run_reports_its_error(self) -> None:
        fake = FakeHarness(
            [
                {"type": "content.delta", "delta": "partial"},
                {
                    "type": "run.terminal",
                    "status": "failed",
                    "error": "the model failed",
                },
            ]
        )

        chunks = self._chunks(
            self._complete(
                fake,
                body=ChatCompletionRequest(
                    message=WireMessage(role="user", content="hello"), stream=True
                ),
            )
        )

        self.assertEqual(
            [chunk["type"] for chunk in chunks],
            ["conversation", "content", "error", "done"],
        )
        self.assertEqual(chunks[2]["error"], "the model failed")
        self.assertEqual([message.role for message in self._stored()], ["user"])

    def test_failed_run_without_a_reason_is_still_readable(self) -> None:
        fake = FakeHarness([{"type": "run.terminal", "status": "failed"}])

        response = self._complete(
            fake,
            body=ChatCompletionRequest(
                message=WireMessage(role="user", content="hello"), stream=False
            ),
        )

        self.assertIsInstance(response, JSONResponse)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(
            self._payload(response)["error"],
            "The harness ended the run without an answer.",
        )

    def test_cancelled_run_ends_without_an_answer(self) -> None:
        fake = FakeHarness([{"type": "run.terminal", "status": "cancelled"}])

        response = self._complete(
            fake,
            body=ChatCompletionRequest(
                message=WireMessage(role="user", content="hello"), stream=False
            ),
        )

        payload = self._payload(response)

        self.assertEqual(payload["finish_reason"], "cancelled")
        self.assertIsNone(payload["message"]["content"])
        self.assertEqual([message.role for message in self._stored()], ["user"])

    def test_concurrent_run_for_a_conversation_is_refused(self) -> None:
        get_run_registry().start("run-1", self.conversation_id)
        fake = FakeHarness()

        response = self._complete(
            fake,
            body=ChatCompletionRequest(message=WireMessage(role="user", content="hi")),
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            self._payload(response)["error"],
            "This conversation already has a run in progress.",
        )
        self.assertEqual(fake.requests, [])

    def test_resume_is_refused_while_another_run_is_active(self) -> None:
        self._pending()
        get_run_registry().start("run-2", self.conversation_id)
        fake = FakeHarness()

        response = self._complete(
            fake,
            body=ChatCompletionRequest(tool_decisions={"call-1": "approve"}),
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(fake.requests, [])

    def test_unavailable_harness_falls_back_to_the_built_in_loop(self) -> None:
        fake = FakeHarness()
        fake.connect_error = True

        response = self._complete(
            fake,
            body=ChatCompletionRequest(message=WireMessage(role="user", content="hi")),
        )

        self.assertIsNone(response)
        self.assertEqual(self._stored(), [])
        self.assertIsNone(
            get_run_registry().active_for_conversation(self.conversation_id)
        )

    def test_not_ready_harness_falls_back_to_the_built_in_loop(self) -> None:
        fake = FakeHarness()
        fake.create_error = (503, "not_ready", "The harness is starting.")

        response = self._complete(
            fake,
            body=ChatCompletionRequest(message=WireMessage(role="user", content="hi")),
        )

        self.assertIsNone(response)
        self.assertEqual(self._stored(), [])

    def test_refused_run_answers_with_a_readable_error(self) -> None:
        fake = FakeHarness()
        fake.create_error = (422, "unknown_instance", "Unknown agent instance.")

        response = self._complete(
            fake,
            body=ChatCompletionRequest(message=WireMessage(role="user", content="hi")),
        )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(self._payload(response)["error"], "Unknown agent instance.")
        # The message is kept so the client can ask again without losing it.
        self.assertEqual([message.content for message in self._stored()], ["hi"])
        self.assertIsNone(
            get_run_registry().active_for_conversation(self.conversation_id)
        )

    def test_built_in_loop_pause_uses_the_built_in_loop(self) -> None:
        fake = FakeHarness()

        response = self._complete(
            fake,
            body=ChatCompletionRequest(tool_decisions={"call-1": "approve"}),
            conversation=[
                dict(SYSTEM_MESSAGE),
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "type": "function",
                            "function": {
                                "name": "create_export",
                                "arguments": "{}",
                            },
                        }
                    ],
                },
            ],
        )

        self.assertIsNone(response)
        self.assertEqual(fake.requests, [])

    def test_missing_role_uses_the_built_in_loop(self) -> None:
        fake = FakeHarness()

        response = self._complete(
            fake,
            body=ChatCompletionRequest(message=WireMessage(role="user", content="hi")),
            request=self._request(role=None),
        )

        self.assertIsNone(response)
        self.assertEqual(fake.requests, [])

    def test_without_cameras_uses_the_built_in_loop(self) -> None:
        fake = FakeHarness()

        response = self._complete(
            fake,
            body=ChatCompletionRequest(message=WireMessage(role="user", content="hi")),
            cameras=[],
        )

        self.assertIsNone(response)
        self.assertEqual(fake.requests, [])

    def test_chat_completion_delegates_to_the_harness(self) -> None:
        class ExplodingChatClient:
            """A built-in chat client that must not be reached."""

            def __init__(self) -> None:
                self.calls = 0

            def chat_with_tools(self, **kwargs):
                self.calls += 1
                raise AssertionError("the built-in loop answered the request")

        client = ExplodingChatClient()
        fake = FakeHarness(
            [
                {"type": "content.delta", "delta": "hi there"},
                {"type": "run.terminal", "status": "completed"},
            ]
        )
        harness_client = HarnessClient(HARNESS_URL, transport=fake.transport)
        request = SimpleNamespace(
            app=SimpleNamespace(
                genai_manager=SimpleNamespace(
                    chat_client=client,
                    chat_model_override=lambda model: None,
                ),
                jwt_token=SECRET,
                frigate_config=SimpleNamespace(
                    cameras={},
                    semantic_search=SimpleNamespace(enabled=False, model="other"),
                    classification=SimpleNamespace(custom={}),
                    chat=SimpleNamespace(
                        harness=SimpleNamespace(
                            enabled=True,
                            url=HARNESS_URL,
                            agent="react",
                            mode="readonly",
                            mcp_host="127.0.0.1",
                            mcp_port=5002,
                        )
                    ),
                ),
            ),
            headers={"remote-user": "alice", "remote-role": "admin"},
            is_disconnected=Disconnect(),
        )

        with patch.object(
            chat_harness, "build_client", lambda _settings: harness_client
        ):
            response = asyncio.run(
                chat_completion(
                    request,
                    ChatCompletionRequest(
                        message=WireMessage(role="user", content="hello"), stream=True
                    ),
                    ["front_door"],
                )
            )

        self.assertIsInstance(response, StreamingResponse)
        self.assertEqual(client.calls, 0)

        chunks = self._chunks(response)
        self.assertEqual(chunks[0]["type"], "conversation")
        self.assertEqual(chunks[-1]["type"], "done")

        conversation_id = chunks[0]["conversation_id"]

        payload = self._created(fake).body
        self.assertTrue(payload["system_prompt"])
        self.assertEqual(payload["messages"], [{"role": "user", "content": "hello"}])
        self.assertEqual(payload["conversation_id"], conversation_id)

        stored = list(
            ChatMessage.select()
            .where(ChatMessage.conversation_id == conversation_id)
            .order_by(ChatMessage.seq)
        )

        self.assertEqual([message.role for message in stored], ["user", "assistant"])

    def _endpoint_request(
        self, client, *, role: str | None = "admin"
    ) -> SimpleNamespace:
        """Return a request that reaches the chat completion endpoint."""
        headers = {"remote-user": "alice"}

        if role is not None:
            headers["remote-role"] = role

        return SimpleNamespace(
            app=SimpleNamespace(
                genai_manager=SimpleNamespace(
                    chat_client=client,
                    chat_model_override=lambda model: None,
                ),
                jwt_token=SECRET,
                frigate_config=SimpleNamespace(
                    cameras={},
                    semantic_search=SimpleNamespace(enabled=False, model="other"),
                    classification=SimpleNamespace(custom={}),
                    chat=SimpleNamespace(
                        harness=SimpleNamespace(
                            enabled=True,
                            url=HARNESS_URL,
                            agent="react",
                            mode="full",
                            mcp_host="127.0.0.1",
                            mcp_port=5100,
                        )
                    ),
                ),
            ),
            headers=headers,
            is_disconnected=Disconnect(),
        )

    def test_a_harness_pause_is_resumed_without_a_message(self) -> None:
        self._pending()
        fake = FakeHarness([{"type": "run.started"}, {"type": "approval_required"}])
        fake.probe_tools = ["create_export"]
        fake.resume_events = [
            {"type": "content.delta", "delta": "exported"},
            {"type": "run.terminal", "status": "completed"},
        ]
        harness_client = HarnessClient(HARNESS_URL, transport=fake.transport)
        client = ExplodingChatClient()

        with patch.object(
            chat_harness, "build_client", lambda _settings: harness_client
        ):
            response = asyncio.run(
                chat_completion(
                    self._endpoint_request(client),
                    ChatCompletionRequest(
                        conversation_id=self.conversation_id,
                        tool_decisions={"call-1": "approve"},
                        stream=True,
                    ),
                    ["front_door"],
                )
            )

        self.assertIsInstance(response, StreamingResponse)

        resume_requests = fake.requests_for("/v1/runs/run-1/resume")
        self.assertEqual(len(resume_requests), 1)
        self.assertEqual(
            resume_requests[0].body,
            {"decisions": [{"call_id": "call-1", "decision": "approve"}]},
        )
        self.assertEqual(self._approval().status, "approved")
        self.assertEqual(client.calls, 0)
        self.assertEqual(
            [chunk["type"] for chunk in self._chunks(response)],
            ["conversation", "content", "messages", "done"],
        )

    def test_a_message_is_still_required_without_a_pause(self) -> None:
        fake = FakeHarness()
        harness_client = HarnessClient(HARNESS_URL, transport=fake.transport)

        with patch.object(
            chat_harness, "build_client", lambda _settings: harness_client
        ):
            response = asyncio.run(
                chat_completion(
                    self._endpoint_request(ExplodingChatClient()),
                    ChatCompletionRequest(conversation_id=self.conversation_id),
                    ["front_door"],
                )
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("A message is required", self._payload(response)["error"])
        self.assertEqual(fake.requests, [])

    def test_a_pause_the_harness_cannot_answer_makes_no_model_call(self) -> None:
        self._pending()
        fake = FakeHarness()
        harness_client = HarnessClient(HARNESS_URL, transport=fake.transport)
        client = ExplodingChatClient()

        with patch.object(
            chat_harness, "build_client", lambda _settings: harness_client
        ):
            response = asyncio.run(
                chat_completion(
                    self._endpoint_request(client, role=None),
                    ChatCompletionRequest(
                        conversation_id=self.conversation_id,
                        tool_decisions={"call-1": "approve"},
                    ),
                    ["front_door"],
                )
            )

        self.assertEqual(response.status_code, 503)
        self.assertIn("could not be resumed", self._payload(response)["error"])
        self.assertEqual(client.calls, 0)
        self.assertEqual(fake.requests, [])
        # The run stays paused, so the client can answer it once the harness
        # can be reached again.
        self.assertEqual(self._approval().status, "pending")


    def test_multimodal_user_content_is_preserved(self) -> None:
        content = [
            {"type": "text", "text": "what is this?"},
            {
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64,abc"},
            },
        ]
        fake = FakeHarness([{"type": "run.terminal", "status": "completed"}])
        response = self._complete(
            fake,
            body=ChatCompletionRequest(
                message=WireMessage(role="user", content=content),
                stream=False,
            ),
            conversation=[dict(SYSTEM_MESSAGE)],
        )
        self.assertEqual(self._payload(response)["finish_reason"], "stop")
        payload = self._created(fake).body
        self.assertEqual(payload["system_prompt"], "you are frigate")
        self.assertEqual(
            payload["messages"],
            [{"role": "user", "content": content}],
        )


if __name__ == "__main__":
    unittest.main()
