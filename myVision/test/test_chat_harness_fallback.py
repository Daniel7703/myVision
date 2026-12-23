"""Tests for the chat harness configuration and the fallback to the built-in loop."""

import asyncio
import json
import os
import tempfile
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
from joserfc.jwk import OctKey
from peewee import SqliteDatabase
from peewee_migrate import Router
from pydantic import ValidationError

from myVision.api import agent_permissions, chat_harness
from myVision.api.chat import _append_messages, chat_completion
from myVision.api.chat_harness import (
    HarnessClient,
    complete,
    get_run_registry,
    resolve_harness_settings,
)
from myVision.api.defs.request.chat_body import ChatCompletionRequest
from myVision.api.defs.request.chat_body import ChatMessage as WireMessage
from myVision.config.chat import ChatConfig, ChatHarnessConfig
from myVision.config.config import FrigateConfig
from myVision.models import (
    ChatConversation,
    ChatMessage,
    ChatPendingApproval,
    ChatTraceBlock,
)

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"
TRANSLATIONS = (
    Path(__file__).resolve().parents[2]
    / "web"
    / "public"
    / "locales"
    / "en"
    / "config"
    / "global.json"
)

SECRET = OctKey.import_key(b"a" * 64)
HARNESS_URL = "http://harness"

SYSTEM_MESSAGE = {"role": "system", "content": "you are frigate"}


class FakeHarness:
    """A harness that refuses a run, cannot be reached, or answers from events."""

    def __init__(self, events: list[dict] | None = None) -> None:
        self.events: list[dict] = list(events or [])
        self.requests: list[SimpleNamespace] = []
        self.connect_error = False
        self.create_error: tuple[int, str, str] | None = None
        self.transport = httpx.MockTransport(self._handle)

    async def _lines(self, after: int):
        for index, event in enumerate(self.events):
            seq = index + 1

            if seq <= after:
                continue

            yield (json.dumps({"seq": seq, **event}) + "\n").encode("utf-8")

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if self.connect_error:
            raise httpx.ConnectError("no route to the harness", request=request)

        path = request.url.path
        parts = [part for part in path.split("/") if part]
        self.requests.append(SimpleNamespace(method=request.method, path=path))

        if parts == ["v1", "runs"] and request.method == "POST":
            if self.create_error is not None:
                status, code, message = self.create_error
                return httpx.Response(
                    status, json={"error": {"code": code, "message": message}}
                )

            return httpx.Response(
                201,
                json={
                    "run_id": "run-1",
                    "conversation_id": "conversation-1",
                    "status": "running",
                    "pending": [],
                    "last_seq": 0,
                },
            )

        if len(parts) == 4 and parts[:2] == ["v1", "runs"]:
            if parts[3] == "events":
                after = int(request.url.params.get("after") or 0)

                return httpx.Response(
                    200,
                    content=self._lines(after),
                    headers={"content-type": "application/x-ndjson"},
                )

            if parts[3] == "cancel":
                return httpx.Response(202, json={"run_id": parts[2]})

        return httpx.Response(
            404, json={"error": {"code": "not_found", "message": path}}
        )

    def paths(self) -> list[str]:
        return [request.path for request in self.requests]


class FakeChatClient:
    """A chat client without streaming that replays canned responses."""

    def __init__(self, responses: list[dict] | None = None) -> None:
        self.responses = list(responses or [])
        self.calls: list[dict] = []

    def chat_with_tools(self, **kwargs) -> dict:
        self.calls.append(kwargs)

        if not self.responses:
            raise AssertionError("chat client was called more often than expected")

        return self.responses.pop(0)


class FakeStreamChatClient:
    """A chat client that replays canned stream events."""

    def __init__(self, batches: list[list[tuple[str, Any]]]) -> None:
        self.batches = list(batches)
        self.calls: list[dict] = []

    async def chat_with_tools_stream(self, **kwargs):
        self.calls.append(kwargs)

        if not self.batches:
            raise AssertionError("chat client was called more often than expected")

        for event in self.batches.pop(0):
            yield event


class TestChatHarnessConfig(unittest.TestCase):
    """The configuration that points chat at the harness."""

    def test_defaults_are_a_disabled_readonly_react_agent(self) -> None:
        harness = ChatHarnessConfig()

        self.assertFalse(harness.enabled)
        self.assertEqual(harness.url, "")
        self.assertEqual(harness.agent, "react")
        self.assertEqual(harness.mode, "readonly")
        self.assertEqual(harness.mcp_host, "0.0.0.0")
        self.assertEqual(harness.mcp_port, 5002)
        self.assertEqual(harness.mcp_url, "")

    def test_frigate_config_declares_the_chat_section(self) -> None:
        field = FrigateConfig.model_fields["chat"]
        default = field.get_default(call_default_factory=True)

        self.assertIs(field.annotation, ChatConfig)
        self.assertEqual(field.title, "Chat")
        self.assertTrue(field.description)
        self.assertIsInstance(default, ChatConfig)
        self.assertFalse(default.harness.enabled)

    def test_an_enabled_harness_needs_a_url(self) -> None:
        with self.assertRaises(ValidationError):
            ChatHarnessConfig(enabled=True)

        with self.assertRaises(ValidationError):
            ChatHarnessConfig(enabled=True, url="   ")

    def test_an_enabled_harness_needs_an_http_url(self) -> None:
        with self.assertRaises(ValidationError):
            ChatHarnessConfig(enabled=True, url="chat-agent:8000")

        self.assertEqual(
            ChatHarnessConfig(enabled=True, url="https://chat-agent:8000").url,
            "https://chat-agent:8000",
        )

    def test_a_disabled_harness_is_not_validated(self) -> None:
        self.assertEqual(
            ChatHarnessConfig(url="chat-agent:8000").url, "chat-agent:8000"
        )

    def test_an_unknown_agent_or_mode_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            ChatHarnessConfig(agent="planner")

        with self.assertRaises(ValidationError):
            ChatHarnessConfig(mode="admin")

    def test_the_mcp_port_must_be_a_port(self) -> None:
        with self.assertRaises(ValidationError):
            ChatHarnessConfig(mcp_port=0)

        with self.assertRaises(ValidationError):
            ChatHarnessConfig(mcp_port=70000)

        self.assertEqual(ChatHarnessConfig(mcp_port=5100).mcp_port, 5100)

    def test_the_mcp_url_must_be_an_http_url(self) -> None:
        with self.assertRaises(ValidationError):
            ChatHarnessConfig(
                enabled=True, url="http://harness:8000", mcp_url="mcp:5002"
            )

    def test_settings_are_read_from_the_config_model(self) -> None:
        config = SimpleNamespace(
            chat=ChatConfig(
                harness={
                    "enabled": True,
                    "url": "http://chat-agent:8000/",
                    "agent": "deep",
                    "mode": "full",
                    "mcp_port": 5100,
                }
            )
        )
        settings = resolve_harness_settings(config)

        self.assertIsNotNone(settings)
        self.assertEqual(settings.url, "http://chat-agent:8000")
        self.assertEqual(settings.agent, "deep")
        self.assertEqual(settings.mode, "full")
        self.assertEqual(settings.mcp_port, 5100)
        self.assertEqual(settings.mcp_url, "http://127.0.0.1:5100/mcp")

    def test_a_disabled_harness_resolves_to_nothing(self) -> None:
        self.assertIsNone(resolve_harness_settings(SimpleNamespace(chat=ChatConfig())))
        self.assertIsNone(resolve_harness_settings(SimpleNamespace()))

    def test_generated_translations_match_the_model(self) -> None:
        translations = json.loads(TRANSLATIONS.read_text(encoding="utf-8"))
        chat = translations["chat"]
        chat_field = FrigateConfig.model_fields["chat"]
        harness_field = ChatConfig.model_fields["harness"]

        self.assertEqual(chat["label"], chat_field.title)
        self.assertEqual(chat["description"], chat_field.description)
        self.assertEqual(chat["harness"]["label"], harness_field.title)
        self.assertEqual(chat["harness"]["description"], harness_field.description)

        for name, field in ChatHarnessConfig.model_fields.items():
            self.assertEqual(chat["harness"][name]["label"], field.title)
            self.assertEqual(chat["harness"][name]["description"], field.description)


class FallbackTestCase(unittest.TestCase):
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

    @staticmethod
    def _config(harness: dict | None = None) -> SimpleNamespace:
        config = SimpleNamespace(
            cameras={},
            semantic_search=SimpleNamespace(enabled=False, model="other"),
            classification=SimpleNamespace(custom={}),
        )

        if harness is not None:
            config.chat = SimpleNamespace(harness=SimpleNamespace(**harness))

        return config

    def _request(
        self,
        *,
        client: Any,
        harness: dict | None = None,
        role: str | None = "admin",
    ) -> SimpleNamespace:
        async def is_disconnected() -> bool:
            return False

        headers = {"remote-user": "alice"}

        if role is not None:
            headers["remote-role"] = role

        return SimpleNamespace(
            app=SimpleNamespace(
                jwt_token=SECRET,
                genai_manager=SimpleNamespace(
                    chat_client=client,
                    chat_model_override=lambda model: None,
                ),
                frigate_config=self._config(harness),
            ),
            headers=headers,
            is_disconnected=is_disconnected,
        )

    def _run(
        self,
        *,
        client: Any,
        body: ChatCompletionRequest,
        fake: FakeHarness | None = None,
        harness: dict | None = None,
        role: str | None = "admin",
        cameras: list[str] | None = None,
    ):
        request = self._request(client=client, harness=harness, role=role)
        allowed = ["front_door"] if cameras is None else cameras

        if fake is None:
            return asyncio.run(chat_completion(request, body, allowed))

        harness_client = HarnessClient(HARNESS_URL, transport=fake.transport)

        with patch.object(
            chat_harness, "build_client", lambda _settings: harness_client
        ):
            return asyncio.run(chat_completion(request, body, allowed))

    @staticmethod
    def _chunks(response) -> list[dict]:
        async def drain() -> list[dict]:
            return [
                json.loads(raw.decode("utf-8")) async for raw in response.body_iterator
            ]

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


class TestFallbackToBuiltinLoop(FallbackTestCase):
    """Chat keeps working when the harness cannot answer a request."""

    def _harness(self) -> dict:
        return {"enabled": True, "url": HARNESS_URL}

    def test_an_unreachable_harness_still_answers_and_says_so(self) -> None:
        fake = FakeHarness()
        fake.connect_error = True
        client = FakeChatClient([{"content": "Hi", "finish_reason": "stop"}])
        response = self._run(
            client=client,
            body=ChatCompletionRequest(
                conversation_id=self.conversation_id,
                message=WireMessage(role="user", content="hello"),
            ),
            fake=fake,
            harness=self._harness(),
        )
        payload = self._payload(response)

        self.assertEqual(
            payload["notice"],
            {
                "code": "harness_unavailable",
                "message": chat_harness.HARNESS_UNAVAILABLE_MESSAGE,
            },
        )
        self.assertEqual(payload["message"]["content"], "Hi")
        self.assertEqual(payload["finish_reason"], "stop")
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(
            [message.role for message in self._stored()],
            [
                "user",
                "assistant",
            ],
        )

    def test_a_harness_that_is_not_ready_still_answers_and_says_so(self) -> None:
        fake = FakeHarness()
        fake.create_error = (503, "not_ready", "still starting")
        client = FakeChatClient([{"content": "Hi", "finish_reason": "stop"}])
        response = self._run(
            client=client,
            body=ChatCompletionRequest(
                conversation_id=self.conversation_id,
                message=WireMessage(role="user", content="hello"),
            ),
            fake=fake,
            harness=self._harness(),
        )
        payload = self._payload(response)

        self.assertEqual(payload["notice"]["code"], "harness_unavailable")
        self.assertEqual(payload["message"]["content"], "Hi")
        self.assertEqual(fake.paths(), ["/v1/runs"])

    def test_a_stream_marks_the_fallback_before_the_answer(self) -> None:
        fake = FakeHarness()
        fake.connect_error = True
        client = FakeStreamChatClient(
            [
                [
                    ("content_delta", "Hi"),
                    ("message", {"content": "Hi", "finish_reason": "stop"}),
                ]
            ]
        )
        response = self._run(
            client=client,
            body=ChatCompletionRequest(
                conversation_id=self.conversation_id,
                message=WireMessage(role="user", content="hello"),
                stream=True,
            ),
            fake=fake,
            harness=self._harness(),
        )
        chunks = self._chunks(response)
        types = [chunk["type"] for chunk in chunks]

        self.assertEqual(types[0], "conversation")
        self.assertEqual(types[1], "notice")
        self.assertEqual(chunks[1]["code"], "harness_unavailable")
        self.assertEqual(chunks[1]["message"], chat_harness.HARNESS_UNAVAILABLE_MESSAGE)
        self.assertIn("content", types)
        self.assertEqual(types[-1], "done")

    def test_a_client_without_streaming_also_gets_the_notice(self) -> None:
        fake = FakeHarness()
        fake.connect_error = True
        client = FakeChatClient([{"content": "Hi", "finish_reason": "stop"}])
        response = self._run(
            client=client,
            body=ChatCompletionRequest(
                conversation_id=self.conversation_id,
                message=WireMessage(role="user", content="hello"),
                stream=True,
            ),
            fake=fake,
            harness=self._harness(),
        )
        chunks = self._chunks(response)

        self.assertEqual(chunks[0]["type"], "conversation")
        self.assertEqual(chunks[1]["type"], "notice")
        self.assertEqual(chunks[1]["code"], "harness_unavailable")

    def test_chat_without_a_harness_carries_no_notice(self) -> None:
        client = FakeChatClient([{"content": "Hi", "finish_reason": "stop"}])
        response = self._run(
            client=client,
            body=ChatCompletionRequest(
                conversation_id=self.conversation_id,
                message=WireMessage(role="user", content="hello"),
            ),
        )
        payload = self._payload(response)

        self.assertIsNone(payload["notice"])
        self.assertEqual(payload["message"]["content"], "Hi")

    def test_a_harness_answer_carries_no_notice(self) -> None:
        fake = FakeHarness(
            [
                {"type": "content.delta", "delta": "Hi"},
                {"type": "run.terminal", "status": "completed"},
            ]
        )
        client = FakeChatClient()
        response = self._run(
            client=client,
            body=ChatCompletionRequest(
                conversation_id=self.conversation_id,
                message=WireMessage(role="user", content="hello"),
            ),
            fake=fake,
            harness=self._harness(),
        )
        payload = self._payload(response)

        self.assertIsNone(payload["notice"])
        self.assertEqual(payload["message"]["content"], "Hi")
        self.assertEqual(payload["finish_reason"], "stop")
        self.assertEqual(client.calls, [])

    def test_a_refused_run_is_not_a_fallback(self) -> None:
        fake = FakeHarness()
        fake.create_error = (422, "invalid_request", "unknown agent")
        client = FakeChatClient()
        response = self._run(
            client=client,
            body=ChatCompletionRequest(
                conversation_id=self.conversation_id,
                message=WireMessage(role="user", content="hello"),
            ),
            fake=fake,
            harness=self._harness(),
        )
        payload = self._payload(response)

        self.assertEqual(payload["error"], "unknown agent")
        self.assertNotIn("notice", payload)
        self.assertEqual(client.calls, [])
        self.assertEqual([message.role for message in self._stored()], ["user"])

    def test_a_run_without_a_role_falls_back_and_says_so(self) -> None:
        fake = FakeHarness()
        client = FakeChatClient([{"content": "Hi", "finish_reason": "stop"}])
        response = self._run(
            client=client,
            body=ChatCompletionRequest(
                conversation_id=self.conversation_id,
                message=WireMessage(role="user", content="hello"),
            ),
            fake=fake,
            harness=self._harness(),
            role=None,
        )
        payload = self._payload(response)

        self.assertEqual(payload["notice"]["code"], "harness_unavailable")
        self.assertEqual(payload["message"]["content"], "Hi")
        self.assertEqual(fake.paths(), [])

    def test_a_run_without_cameras_falls_back_and_says_so(self) -> None:
        fake = FakeHarness()
        client = FakeChatClient([{"content": "Hi", "finish_reason": "stop"}])
        response = self._run(
            client=client,
            body=ChatCompletionRequest(
                conversation_id=self.conversation_id,
                message=WireMessage(role="user", content="hello"),
            ),
            fake=fake,
            harness=self._harness(),
            cameras=[],
        )
        payload = self._payload(response)

        self.assertEqual(payload["notice"]["code"], "harness_unavailable")
        self.assertEqual(payload["message"]["content"], "Hi")
        self.assertEqual(fake.paths(), [])

    def test_answering_a_builtin_pause_is_not_a_fallback(self) -> None:
        _append_messages(
            self.conversation_id,
            [
                {"role": "user", "content": "hello"},
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "type": "function",
                            "function": {"name": "create_export", "arguments": "{}"},
                        }
                    ],
                },
            ],
        )
        ChatPendingApproval.create(
            id=uuid.uuid4().hex,
            conversation_id=self.conversation_id,
            run_id="run-1",
            call_id="call-1",
            tool_name="create_export",
            arguments={},
            status="pending",
            created_at=self.now,
            decided_at=None,
        )

        fake = FakeHarness()
        client = FakeChatClient([{"content": "Hi", "finish_reason": "stop"}])
        response = self._run(
            client=client,
            body=ChatCompletionRequest(
                conversation_id=self.conversation_id,
                tool_decisions={"call-1": "reject"},
            ),
            fake=fake,
            harness=self._harness(),
        )
        payload = self._payload(response)

        self.assertIsNone(payload["notice"])
        self.assertEqual(payload["message"]["content"], "Hi")
        self.assertEqual(fake.paths(), [])

    def test_complete_reports_why_it_fell_back(self) -> None:
        fake = FakeHarness()
        fake.connect_error = True
        harness_client = HarnessClient(HARNESS_URL, transport=fake.transport)
        fallback = chat_harness.Fallback()
        body = ChatCompletionRequest(message=WireMessage(role="user", content="hello"))

        with patch.object(
            chat_harness, "build_client", lambda _settings: harness_client
        ):
            response = asyncio.run(
                complete(
                    request=self._request(client=FakeChatClient()),
                    body=body,
                    settings=chat_harness.HarnessSettings(url=HARNESS_URL),
                    conversation_id=self.conversation_id,
                    username="alice",
                    allowed_cameras=["front_door"],
                    conversation=[dict(SYSTEM_MESSAGE)],
                    fallback=fallback,
                )
            )

        self.assertIsNone(response)
        self.assertEqual(fallback.reason, chat_harness.REASON_HARNESS_UNAVAILABLE)

    def test_complete_reports_a_builtin_pause(self) -> None:
        fallback = chat_harness.Fallback()
        body = ChatCompletionRequest(tool_decisions={"call-1": "reject"})
        response = asyncio.run(
            complete(
                request=self._request(client=FakeChatClient()),
                body=body,
                settings=chat_harness.HarnessSettings(url=HARNESS_URL),
                conversation_id=self.conversation_id,
                username="alice",
                allowed_cameras=["front_door"],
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
                fallback=fallback,
            )
        )

        self.assertIsNone(response)
        self.assertEqual(fallback.reason, chat_harness.REASON_BUILTIN_PAUSE)

    def test_complete_reports_a_missing_role(self) -> None:
        fallback = chat_harness.Fallback()
        body = ChatCompletionRequest(message=WireMessage(role="user", content="hello"))
        response = asyncio.run(
            complete(
                request=self._request(client=FakeChatClient(), role=None),
                body=body,
                settings=chat_harness.HarnessSettings(url=HARNESS_URL),
                conversation_id=self.conversation_id,
                username="alice",
                allowed_cameras=["front_door"],
                conversation=[dict(SYSTEM_MESSAGE)],
                fallback=fallback,
            )
        )

        self.assertIsNone(response)
        self.assertEqual(fallback.reason, chat_harness.REASON_NO_IDENTITY)

    def test_the_notice_code_is_stable(self) -> None:
        self.assertEqual(chat_harness.HARNESS_UNAVAILABLE_CODE, "harness_unavailable")
        self.assertTrue(chat_harness.HARNESS_UNAVAILABLE_MESSAGE)


if __name__ == "__main__":
    unittest.main()
