"""Tests for the Telegram inbound command receiver.

Nothing here reaches the network: the poll session answers from a script, the
chat agent is a fake completion and the channel layer is either a recording
stand-in or a real channel service with fake senders. Every receiver, service
and event loop a test starts is stopped again by the test.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import requests
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from peewee import SqliteDatabase
from peewee_migrate import Router

from myVision.api.chat import (
    chat_completion,
    delete_conversation,
    get_conversation,
    list_conversations,
)
from myVision.api.defs.request.chat_body import ChatCompletionRequest
from myVision.api.defs.request.chat_body import ChatMessage as WireMessage
from myVision.models import (
    ChatArtifact,
    ChatConversation,
    ChatMessage,
    ChatPendingApproval,
    ChatTraceBlock,
)
from myVision.notification_channels import inbound
from myVision.notification_channels.actions import (
    ChannelAction,
    ChannelActionRequest,
    ChannelActionResult,
    DeliveryState,
)
from myVision.notification_channels.inbound import (
    AGENT_FAILURE_REPLY,
    AGENT_UNAVAILABLE_REPLY,
    BUSY_REPLY,
    CONVERSATION_CONFLICT_REPLY,
    INVALID_NUMBER_REPLY,
    NEW_CONVERSATION_REPLY,
    TELEGRAM_MESSAGE_LIMIT,
    InboundSettings,
    TelegramInboundReceiver,
    build_inbound_settings,
    clear_agent_runtime,
    conversation_id_for,
    record_agent_runtime,
    service_username,
    split_for_telegram,
)
from myVision.notification_channels.senders import REQUEST_TIMEOUT_SECONDS
from myVision.test.notification_channel_helpers import (
    FakePollResponse,
    FakePollSession,
    FakePollSessionFactory,
    FakeSenderFactory,
    build_service,
    wait_for,
)

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"

CHANNEL = "ops"
BOT_TOKEN = "123456:fake-token"
CHAT_ID = "-1001234567890"
OTHER_CHAT_ID = "-1009876543210"
ALLOWED_SENDER = 4242
OTHER_SENDER = 5151

INBOUND_BLOCK = {"enabled": True, "allowed_senders": [str(ALLOWED_SENDER)]}

POLL_TIMEOUT = 0
BACKOFF_INITIAL = 0.01
BACKOFF_MAX = 0.05


def text_update(
    update_id: int,
    text: str,
    *,
    sender: int = ALLOWED_SENDER,
    chat: str = CHAT_ID,
) -> dict[str, Any]:
    """Build a Telegram update that carries a text message."""
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id * 10,
            "from": {"id": sender, "is_bot": False, "first_name": "Operator"},
            "chat": {"id": int(chat), "type": "group"},
            "date": 1700000000,
            "text": text,
        },
    }


def photo_update(
    update_id: int, *, sender: int = ALLOWED_SENDER, chat: str = CHAT_ID
) -> dict[str, Any]:
    """Build a Telegram update that carries a photo instead of text."""
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id * 10,
            "from": {"id": sender, "is_bot": False, "first_name": "Operator"},
            "chat": {"id": int(chat), "type": "group"},
            "date": 1700000000,
            "photo": [{"file_id": "photo-1", "width": 90, "height": 90}],
        },
    }


def batch(*updates: dict[str, Any]) -> FakePollResponse:
    """Build the response of one poll that returns the given updates."""
    return FakePollResponse(payload={"ok": True, "result": list(updates)})


def answer_response(content: str) -> JSONResponse:
    """Build the response of a chat completion that answered a command."""
    return JSONResponse(
        content={
            "conversation_id": "conversation",
            "message": {"role": "assistant", "content": content},
            "finish_reason": "stop",
            "tool_iterations": 0,
            "tool_calls": [],
            "notice": None,
            "messages": [],
        }
    )


def approval_response(*calls: tuple[str, str]) -> JSONResponse:
    """Build the response of a chat completion that paused on write tools.

    Args:
        calls: The paused calls, each a (call id, tool name) pair.
    """
    return JSONResponse(
        content={
            "conversation_id": "conversation",
            "message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": call_id, "name": name, "arguments": {}}
                    for call_id, name in calls
                ],
            },
            "finish_reason": "approval_required",
            "tool_iterations": 1,
            "tool_calls": [],
            "notice": None,
            "messages": [],
        }
    )


def error_response(message: str, status_code: int = 500) -> JSONResponse:
    """Build the response of a chat completion that failed."""
    return JSONResponse(content={"error": message}, status_code=status_code)


class RecordingHost:
    """Channel layer stand-in that records replies and inbound reports."""

    def __init__(self) -> None:
        self.requests: list[ChannelActionRequest] = []
        self.running: list[bool] = []
        self.errors: list[str | None] = []
        self.accepted = True
        self._lock = threading.Lock()

    def submit(
        self, request: ChannelActionRequest, *, role: str | None = None
    ) -> ChannelActionResult:
        with self._lock:
            self.requests.append(request)

        return ChannelActionResult(
            accepted=self.accepted,
            state=DeliveryState.queued if self.accepted else DeliveryState.failed,
            reason=None if self.accepted else "the channel rejected the reply",
        )

    def report_inbound_running(self, name: str, running: bool) -> None:
        with self._lock:
            self.running.append(running)

    def report_inbound_error(self, name: str, reason: str | None) -> None:
        with self._lock:
            self.errors.append(reason)

    @property
    def replies(self) -> list[str]:
        with self._lock:
            return [request.text for request in self.requests]

    @property
    def last_error(self) -> str | None:
        with self._lock:
            return self.errors[-1] if self.errors else None


class FakeCompletion:
    """Stands in for ``myVision.api.chat.chat_completion``.

    Attributes:
        calls: Every call, with the request, the body and the camera scope.
        responses: Scripted answers, each a response or an exception to raise.
        gate: Event a call waits on before it answers, None to answer at once.
        entered: Set once a call reached the fake.
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.responses: list[Any] = []
        self.gate: asyncio.Event | None = None
        self.entered = threading.Event()
        self._lock = threading.Lock()

    def script(self, *responses: Any) -> None:
        with self._lock:
            self.responses.extend(responses)

    async def __call__(
        self, *, request: Any, body: ChatCompletionRequest, allowed_cameras: list[str]
    ) -> Any:
        with self._lock:
            self.calls.append(
                {
                    "request": request,
                    "body": body,
                    "allowed_cameras": list(allowed_cameras),
                }
            )
            response = self.responses.pop(0) if self.responses else None

        self.entered.set()

        if self.gate is not None:
            await self.gate.wait()

        if isinstance(response, Exception):
            raise response

        return answer_response("ok") if response is None else response


class FakeChatClient:
    """Chat client that records its calls and answers from a script."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def chat_with_tools(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {"content": "an answer", "finish_reason": "stop"}


class InboundTestCase(unittest.TestCase):
    """Receiver tests that run commands against a fake chat agent."""

    def setUp(self) -> None:
        self.app = SimpleNamespace(
            frigate_config=SimpleNamespace(
                cameras={
                    "front_door": SimpleNamespace(enabled=True),
                    "back_yard": SimpleNamespace(enabled=True),
                    "garage": SimpleNamespace(enabled=False),
                }
            )
        )
        self.settings = InboundSettings(
            name=CHANNEL,
            bot_token=BOT_TOKEN,
            chat_id=CHAT_ID,
            api_base_url="https://api.telegram.org",
            allowed_senders=frozenset({str(ALLOWED_SENDER)}),
        )
        self.host = RecordingHost()
        self.completion = FakeCompletion()
        self.session = FakePollSession()
        self.created: list[tuple[str, str]] = []

        self.loop = asyncio.new_event_loop()
        self.loop_thread = threading.Thread(
            target=self._run_loop, name="inbound-test-loop", daemon=True
        )
        self.loop_thread.start()
        record_agent_runtime(self.app, self.loop)
        self.addCleanup(self._stop_loop)

        completion_patch = patch.object(
            inbound, "_load_chat_completion", lambda: self.completion
        )
        completion_patch.start()
        self.addCleanup(completion_patch.stop)

        conversation_patch = patch.object(
            inbound, "_ensure_conversation", self._record_conversation
        )
        conversation_patch.start()
        self.addCleanup(conversation_patch.stop)

    def _record_conversation(self, conversation_id: str, username: str) -> None:
        self.created.append((conversation_id, username))

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def _stop_loop(self) -> None:
        clear_agent_runtime()
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.loop_thread.join(5)
        self.loop.close()

    def build_receiver(
        self,
        *,
        host: Any = None,
        session: FakePollSession | None = None,
        backoff_initial: float = BACKOFF_INITIAL,
        backoff_max: float = BACKOFF_MAX,
    ) -> TelegramInboundReceiver:
        """Build a receiver that polls the scripted session of the test."""
        receiver = TelegramInboundReceiver(
            self.settings,
            host or self.host,
            session_factory=lambda: session or self.session,
            poll_timeout=POLL_TIMEOUT,
            backoff_initial=backoff_initial,
            backoff_max=backoff_max,
        )
        self.addCleanup(receiver.stop)
        return receiver

    def start(self, *updates: dict[str, Any]) -> TelegramInboundReceiver:
        """Start a receiver whose first poll returns the given updates."""
        receiver = self.build_receiver()
        self.session.script(batch(*updates))
        receiver.start()
        return receiver

    def send(self, *updates: dict[str, Any]) -> None:
        """Let the next poll of the running receiver return these updates."""
        self.session.script(batch(*updates))

    def wait_for_reply(self, text: str) -> None:
        self.assertTrue(
            wait_for(lambda: text in self.host.replies),
            f"the reply {text!r} never arrived, got {self.host.replies!r}",
        )

    def wait_for_reply_count(self, count: int) -> None:
        self.assertTrue(
            wait_for(lambda: len(self.host.replies) >= count),
            f"expected {count} replies, got {self.host.replies!r}",
        )


class TestInboundPolling(InboundTestCase):
    """Which updates the receiver accepts and how it polls for them."""

    def test_allowlisted_text_in_the_bound_chat_reaches_the_agent(self) -> None:
        self.completion.script(answer_response("The front door is quiet."))
        self.start(text_update(1, "what happened at the front door?"))

        self.wait_for_reply("The front door is quiet.")
        self.assertEqual(len(self.completion.calls), 1)
        body = self.completion.calls[0]["body"]
        self.assertEqual(body.message.role, "user")
        self.assertEqual(body.message.content, "what happened at the front door?")

    def test_message_of_a_sender_outside_the_allowlist_is_ignored(self) -> None:
        self.completion.script(answer_response("marker answer"))
        self.start(
            text_update(1, "drop this", sender=OTHER_SENDER),
            text_update(2, "marker"),
        )

        self.wait_for_reply("marker answer")
        self.assertEqual(len(self.completion.calls), 1)
        self.assertEqual(self.completion.calls[0]["body"].message.content, "marker")
        self.assertEqual(self.host.replies, ["marker answer"])

    def test_message_of_another_chat_is_ignored(self) -> None:
        self.completion.script(answer_response("marker answer"))
        self.start(
            text_update(1, "drop this", chat=OTHER_CHAT_ID),
            text_update(2, "marker"),
        )

        self.wait_for_reply("marker answer")
        self.assertEqual(len(self.completion.calls), 1)
        self.assertEqual(self.host.replies, ["marker answer"])

    def test_non_text_message_is_ignored(self) -> None:
        self.completion.script(answer_response("marker answer"))
        self.start(photo_update(1), text_update(2, "marker"))

        self.wait_for_reply("marker answer")
        self.assertEqual(len(self.completion.calls), 1)
        self.assertEqual(self.host.replies, ["marker answer"])

    def test_offset_advances_past_the_last_update(self) -> None:
        self.start(
            text_update(10, "drop this", sender=OTHER_SENDER),
            text_update(11, "drop this too", sender=OTHER_SENDER),
        )

        self.assertTrue(wait_for(lambda: 12 in self.session.offsets))
        self.assertEqual(self.session.offsets[0], 0)
        self.assertEqual(max(self.session.offsets), 12)

        first = self.session.calls[0]
        self.assertEqual(first["method"], "GET")
        self.assertTrue(first["url"].endswith("/getUpdates"))
        self.assertEqual(first["params"]["offset"], 0)
        self.assertEqual(first["params"]["timeout"], POLL_TIMEOUT)
        self.assertEqual(first["params"]["allowed_updates"], json.dumps(["message"]))

        connect_timeout, read_timeout = first["timeout"]
        self.assertEqual(connect_timeout, REQUEST_TIMEOUT_SECONDS)
        self.assertGreater(read_timeout, POLL_TIMEOUT)

        self.assertEqual(self.completion.calls, [])
        self.assertEqual(self.host.replies, [])

    def test_failed_poll_backs_off_and_keeps_polling(self) -> None:
        receiver = self.build_receiver(backoff_initial=0.02, backoff_max=0.04)
        self.session.failure = requests.RequestException(
            f"connection failed for https://api.telegram.org/bot{BOT_TOKEN}/getUpdates"
        )
        receiver.start()

        self.assertTrue(wait_for(lambda: len(self.session.calls) >= 6))
        intervals = [
            later - earlier
            for earlier, later in zip(
                self.session.timestamps, self.session.timestamps[1:]
            )
        ]
        # every retry waits, and the wait never grows past the bound
        self.assertGreaterEqual(min(intervals), 0.01)
        self.assertLessEqual(max(intervals), 0.5)

        reason = self.host.last_error
        self.assertIsNotNone(reason)
        self.assertNotIn(BOT_TOKEN, reason)
        self.assertNotIn("api.telegram.org", reason)
        self.assertEqual(self.completion.calls, [])
        self.assertEqual(self.host.replies, [])

    def test_successful_poll_clears_the_reported_error(self) -> None:
        self.session.script(requests.RequestException("boom"), FakePollResponse())
        receiver = self.build_receiver()
        receiver.start()

        self.assertTrue(wait_for(lambda: len(self.session.calls) >= 2))
        self.assertTrue(wait_for(lambda: self.host.errors[-1] is None))
        self.assertTrue(any(reason is not None for reason in self.host.errors))

    def test_logs_hold_no_credential_and_no_message_body(self) -> None:
        self.completion.script(RuntimeError(f"boom for {BOT_TOKEN}"))
        receiver = self.build_receiver()

        with self.assertLogs(inbound.logger, level="WARNING") as captured:
            self.session.script(
                requests.RequestException(f"failed for {BOT_TOKEN}"),
                batch(text_update(1, "export the clip")),
            )
            receiver.start()
            self.wait_for_reply(AGENT_FAILURE_REPLY)

        logged = "\n".join(captured.output)
        self.assertNotIn(BOT_TOKEN, logged)
        self.assertNotIn("export the clip", logged)
        self.assertIn("RuntimeError", logged)

    def test_channel_without_inbound_starts_no_receiver(self) -> None:
        factory = FakePollSessionFactory()
        service, _senders = build_service(
            {CHANNEL: {"kind": "telegram", "credentials": _credentials()}},
            sender_factory=FakeSenderFactory(),
            inbound_session_factory=factory,
        )
        self.addCleanup(service.stop)

        service.start()

        self.assertEqual(factory.created, [])
        self.assertEqual(
            service.status()[CHANNEL]["inbound"],
            {"enabled": False, "running": False, "last_error": None},
        )

    def test_service_starts_and_stops_one_receiver_of_an_inbound_channel(self) -> None:
        factory = FakePollSessionFactory()
        service, _senders = build_service(
            {CHANNEL: _channel(inbound=INBOUND_BLOCK)},
            sender_factory=FakeSenderFactory(),
            inbound_session_factory=factory,
        )
        self.addCleanup(service.stop)

        service.start()

        # the receiver builds its session on the first poll, so it is created
        # by the poll thread right after the start
        self.assertTrue(wait_for(lambda: len(factory.created) == 1))
        self.assertTrue(service.status()[CHANNEL]["inbound"]["running"])
        self.assertTrue(wait_for(lambda: len(factory.session.calls) >= 1))

        service.stop()
        self.assertFalse(service.status()[CHANNEL]["inbound"]["running"])

    def test_inbound_settings_need_the_block_and_the_credentials(self) -> None:
        credentials = _credentials()
        enabled = SimpleNamespace(enabled=True, allowed_senders=[" 4242 ", ""])

        settings = build_inbound_settings(CHANNEL, credentials, enabled)
        self.assertIsNotNone(settings)
        self.assertEqual(settings.allowed_senders, frozenset({"4242"}))
        self.assertEqual(settings.api_base_url, "https://api.telegram.org")

        self.assertIsNone(
            build_inbound_settings(CHANNEL, credentials, SimpleNamespace(enabled=False))
        )
        self.assertIsNone(
            build_inbound_settings(
                CHANNEL, {"chat_id": CHAT_ID}, SimpleNamespace(enabled=True)
            )
        )
        self.assertIsNone(
            build_inbound_settings(
                CHANNEL, {"bot_token": BOT_TOKEN}, SimpleNamespace(enabled=True)
            )
        )


class TestInboundForwarding(InboundTestCase):
    """How an accepted command reaches the chat agent."""

    def test_synthetic_request_carries_the_service_identity(self) -> None:
        self.completion.script(answer_response("an answer"))
        self.start(text_update(1, "status please"))

        self.wait_for_reply("an answer")
        request = self.completion.calls[0]["request"]
        self.assertEqual(request.headers["remote-user"], f"channel:{CHANNEL}")
        self.assertEqual(request.headers["remote-role"], "admin")
        self.assertIs(request.app, self.app)
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.url.path, "/chat/completion")

    def test_command_runs_with_full_access_over_enabled_cameras_only(self) -> None:
        self.completion.script(answer_response("an answer"))
        self.start(text_update(1, "status please"))

        self.wait_for_reply("an answer")
        call = self.completion.calls[0]
        self.assertEqual(call["allowed_cameras"], ["back_yard", "front_door"])
        self.assertEqual(call["body"].mode, "full")
        self.assertFalse(call["body"].stream)

    def test_session_reuses_one_deterministic_conversation(self) -> None:
        self.completion.script(
            answer_response("first answer"), answer_response("second answer")
        )
        self.start(text_update(1, "first"))
        self.wait_for_reply("first answer")

        self.send(text_update(2, "second"))
        self.wait_for_reply("second answer")

        expected = conversation_id_for(CHANNEL, CHAT_ID)
        self.assertEqual(self.completion.calls[0]["body"].conversation_id, expected)
        self.assertEqual(self.completion.calls[1]["body"].conversation_id, expected)
        self.assertEqual(
            self.created,
            [(expected, f"channel:{CHANNEL}"), (expected, f"channel:{CHANNEL}")],
        )

        # a receiver that starts after a restart keeps the same session
        restarted = self.build_receiver()
        self.assertEqual(
            restarted._session.conversation_id,
            expected,
        )

    def test_new_command_starts_a_fresh_conversation(self) -> None:
        self.completion.script(
            answer_response("first answer"), answer_response("second answer")
        )
        self.start(text_update(1, "first"))
        self.wait_for_reply("first answer")

        self.send(text_update(2, "/new"))
        self.wait_for_reply(NEW_CONVERSATION_REPLY)

        self.send(text_update(3, "second"))
        self.wait_for_reply("second answer")

        first = self.completion.calls[0]["body"].conversation_id
        second = self.completion.calls[1]["body"].conversation_id
        self.assertEqual(first, conversation_id_for(CHANNEL, CHAT_ID))
        self.assertNotEqual(second, first)
        self.assertEqual(len(second), 32)
        self.assertEqual(self.created[-1], (second, f"channel:{CHANNEL}"))
        self.assertEqual(self.completion.calls[1]["body"].message.content, "second")

    def test_concurrent_command_is_refused_while_a_run_is_in_flight(self) -> None:
        gate = asyncio.Event()
        self.completion.gate = gate
        self.completion.script(answer_response("first answer"))
        self.start(text_update(1, "first"))

        self.assertTrue(self.completion.entered.wait(5))
        self.send(text_update(2, "second"))

        self.wait_for_reply(BUSY_REPLY)
        self.assertEqual(len(self.completion.calls), 1)

        self.loop.call_soon_threadsafe(gate.set)
        self.wait_for_reply("first answer")
        self.assertEqual(len(self.completion.calls), 1)

    def test_command_without_a_recorded_agent_runtime_replies_a_reason(self) -> None:
        clear_agent_runtime()
        self.start(text_update(1, "status please"))

        self.wait_for_reply(AGENT_UNAVAILABLE_REPLY)
        self.assertEqual(self.completion.calls, [])
        self.assertEqual(self.host.replies, [AGENT_UNAVAILABLE_REPLY])

    def test_conversation_of_another_identity_is_refused(self) -> None:
        with patch.object(
            inbound,
            "_ensure_conversation",
            side_effect=inbound.ConversationOwnershipError("taken"),
        ):
            self.start(text_update(1, "status please"))
            self.wait_for_reply(CONVERSATION_CONFLICT_REPLY)

        self.assertEqual(self.completion.calls, [])

    def test_command_word_may_carry_the_bot_name(self) -> None:
        self.completion.script(
            answer_response("an answer"), answer_response("second answer")
        )
        self.start(text_update(1, "status please"))
        self.wait_for_reply("an answer")

        self.send(text_update(2, "/new@frigate_bot"))
        self.wait_for_reply(NEW_CONVERSATION_REPLY)

        self.send(text_update(3, "second"))
        self.wait_for_reply("second answer")
        self.assertNotEqual(
            self.completion.calls[0]["body"].conversation_id,
            self.completion.calls[1]["body"].conversation_id,
        )


class TestInboundApprovals(InboundTestCase):
    """Write tools still pause, and the decision is given in the channel."""

    def test_pause_lists_the_tool_names_with_their_numbers(self) -> None:
        self.completion.script(
            approval_response(
                ("call-1", "create_export"), ("call-2", "set_camera_state")
            )
        )
        self.start(text_update(1, "export the clip"))

        self.wait_for_reply_count(1)
        reply = self.host.replies[0]
        self.assertIn("1. create_export", reply)
        self.assertIn("2. set_camera_state", reply)
        self.assertIn("/approve", reply)
        self.assertIn("/reject", reply)
        self.assertEqual(len(self.completion.calls), 1)

    def test_approve_resumes_the_same_run_with_the_decision(self) -> None:
        self.completion.script(
            approval_response(("call-1", "create_export")),
            answer_response("Export started"),
        )
        self.start(text_update(1, "export the clip"))
        self.wait_for_reply_count(1)

        self.send(text_update(2, "/approve 1"))
        self.wait_for_reply("Export started")

        resumed = self.completion.calls[1]
        self.assertIsNone(resumed["body"].message)
        self.assertEqual(
            resumed["body"].conversation_id,
            self.completion.calls[0]["body"].conversation_id,
        )
        self.assertEqual(resumed["body"].tool_decisions, {"call-1": "approve"})
        self.assertFalse(resumed["body"].stream)

    def test_reject_resumes_the_run_with_a_rejection(self) -> None:
        self.completion.script(
            approval_response(("call-1", "create_export")),
            answer_response("Understood"),
        )
        self.start(text_update(1, "export the clip"))
        self.wait_for_reply_count(1)

        self.send(text_update(2, "/reject 1"))
        self.wait_for_reply("Understood")

        self.assertEqual(
            self.completion.calls[1]["body"].tool_decisions, {"call-1": "reject"}
        )

    def test_approving_one_of_several_calls_keeps_the_numbers_of_the_rest(
        self,
    ) -> None:
        self.completion.script(
            approval_response(
                ("call-1", "create_export"), ("call-2", "set_camera_state")
            ),
            approval_response(("call-2", "set_camera_state")),
            answer_response("Both done"),
        )
        self.start(text_update(1, "export the clip and turn the camera on"))
        self.wait_for_reply_count(1)

        self.send(text_update(2, "/approve 1"))
        self.wait_for_reply_count(2)
        listing = self.host.replies[1]
        self.assertIn("2. set_camera_state", listing)
        self.assertNotIn("create_export", listing)
        self.assertEqual(
            self.completion.calls[1]["body"].tool_decisions, {"call-1": "approve"}
        )

        self.send(text_update(3, "/approve 2"))
        self.wait_for_reply("Both done")
        self.assertEqual(
            self.completion.calls[2]["body"].tool_decisions,
            {"call-1": "approve", "call-2": "approve"},
        )

    def test_invalid_number_replies_a_reason_and_changes_no_pending_state(self) -> None:
        self.completion.script(
            approval_response(("call-1", "create_export")),
            answer_response("Export started"),
        )
        self.start(text_update(1, "export the clip"))
        self.wait_for_reply_count(1)

        for index, text in enumerate(
            ("/approve 7", "/approve", "/approve abc", "/approve 0", "/reject -1"),
            start=2,
        ):
            self.send(text_update(index, text))
            self.wait_for_reply_count(index)

        self.assertEqual(self.host.replies[1:], [INVALID_NUMBER_REPLY] * 5)
        self.assertEqual(len(self.completion.calls), 1)

        # the call that waited is still decidable, and only it was decided
        self.send(text_update(20, "/approve 1"))
        self.wait_for_reply("Export started")
        self.assertEqual(
            self.completion.calls[1]["body"].tool_decisions, {"call-1": "approve"}
        )

    def test_new_text_command_abandons_the_pending_calls(self) -> None:
        self.completion.script(
            approval_response(("call-1", "create_export")),
            answer_response("Understood"),
        )
        self.start(text_update(1, "export the clip"))
        self.wait_for_reply_count(1)

        self.send(text_update(2, "never mind"))
        self.wait_for_reply("Understood")

        abandoned = self.completion.calls[1]
        self.assertEqual(abandoned["body"].message.content, "never mind")
        self.assertEqual(abandoned["body"].tool_decisions, {})

    def test_number_of_an_abandoned_call_is_expired(self) -> None:
        self.completion.script(
            approval_response(("call-1", "create_export")),
            answer_response("Understood"),
        )
        self.start(text_update(1, "export the clip"))
        self.wait_for_reply_count(1)

        self.send(text_update(2, "never mind"))
        self.wait_for_reply("Understood")

        self.send(text_update(3, "/approve 1"))
        self.wait_for_reply_count(3)
        self.assertEqual(self.host.replies[2], INVALID_NUMBER_REPLY)
        self.assertEqual(len(self.completion.calls), 2)


class TestInboundReplies(InboundTestCase):
    """How an answer travels back into the channel."""

    def test_reply_goes_back_to_the_bound_chat_through_the_channel(self) -> None:
        # the receiver of the test drives the channel, so the channel itself
        # needs no inbound block and starts no second receiver
        service, senders = build_service(
            {CHANNEL: _channel()},
            sender_factory=FakeSenderFactory(),
        )
        self.addCleanup(service.stop)
        service.start()

        self.completion.script(answer_response("The front door is quiet."))
        receiver = self.build_receiver(host=service)
        self.session.script(batch(text_update(1, "what happened?")))
        receiver.start()

        sender = senders.for_kind("telegram")
        self.assertTrue(wait_for(lambda: sender.call_count == 1))
        action = sender.calls[0]
        self.assertIs(action.action, ChannelAction.send_text)
        self.assertEqual(action.target, CHAT_ID)
        self.assertEqual(action.text, "The front door is quiet.")

        def delivered() -> bool:
            last = service.status()[CHANNEL]["last_delivery"]
            return last is not None and last["state"] == DeliveryState.sent.value

        self.assertTrue(wait_for(delivered))
        self.assertEqual(
            service.status()[CHANNEL]["last_delivery"]["origin"], "inbound"
        )

    def test_long_reply_is_split_without_losing_content(self) -> None:
        answer = "line of the answer\n" * 600
        expected = split_for_telegram(answer)
        self.assertGreater(len(expected), 1)
        self.completion.script(answer_response(answer))
        self.start(text_update(1, "tell me everything"))

        self.wait_for_reply_count(len(expected))
        parts = self.host.replies
        self.assertEqual(parts, expected)
        self.assertTrue(all(len(part) <= TELEGRAM_MESSAGE_LIMIT for part in parts))
        self.assertEqual("".join(parts), answer)
        self.assertTrue(
            all(
                request.target == CHAT_ID and request.origin == "inbound"
                for request in self.host.requests
            )
        )

    def test_split_prefers_a_line_or_a_word_boundary(self) -> None:
        text = "a" * 4000 + "\n" + "b" * 4000
        parts = split_for_telegram(text)
        self.assertEqual("".join(parts), text)
        self.assertEqual(parts[0], "a" * 4000 + "\n")

        words = "word " * 2000
        parts = split_for_telegram(words)
        self.assertEqual("".join(parts), words)
        self.assertTrue(all(part.endswith(" ") for part in parts[:-1]))

        self.assertEqual(split_for_telegram("short"), ["short"])
        self.assertEqual(split_for_telegram(""), [""])

    def test_failed_run_replies_a_readable_reason_without_a_credential(self) -> None:
        self.completion.script(
            RuntimeError(
                f"failed for https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
            )
        )
        self.start(text_update(1, "export the clip"))

        self.wait_for_reply(AGENT_FAILURE_REPLY)
        reply = self.host.replies[0]
        self.assertNotIn(BOT_TOKEN, reply)
        self.assertNotIn("http", reply)
        self.assertNotIn("sendMessage", reply)

    def test_failed_completion_replies_a_readable_reason_without_a_credential(
        self,
    ) -> None:
        self.completion.script(
            error_response(f"provider rejected {BOT_TOKEN} at https://api.telegram.org")
        )
        self.start(text_update(1, "export the clip"))

        self.wait_for_reply(AGENT_FAILURE_REPLY)
        reply = self.host.replies[0]
        self.assertNotIn(BOT_TOKEN, reply)
        self.assertNotIn("http", reply)

    def test_receiver_failure_does_not_affect_outbound_delivery(self) -> None:
        service, senders = build_service(
            {CHANNEL: _channel()},
            sender_factory=FakeSenderFactory(),
        )
        self.addCleanup(service.stop)
        service.start()

        self.session.failure = requests.RequestException(f"failed for {BOT_TOKEN}")
        receiver = self.build_receiver(host=service)
        receiver.start()

        self.assertTrue(
            wait_for(lambda: service.status()[CHANNEL]["inbound"]["last_error"])
        )
        result = service.submit(
            ChannelActionRequest(
                channel=CHANNEL,
                action=ChannelAction.send_text,
                text="A review started",
            )
        )

        self.assertTrue(result.accepted)
        self.assertTrue(service.wait_idle(5))
        sender = senders.for_kind("telegram")
        self.assertEqual(sender.call_count, 1)
        self.assertEqual(sender.calls[0].text, "A review started")

        inbound_status = service.status()[CHANNEL]["inbound"]
        self.assertTrue(inbound_status["running"])
        self.assertIsNotNone(inbound_status["last_error"])
        self.assertNotIn(BOT_TOKEN, inbound_status["last_error"])
        self.assertEqual(self.completion.calls, [])


class TestChannelConversationOwnership(unittest.TestCase):
    """The channel session belongs to the service identity and stays hidden."""

    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.db = SqliteDatabase(os.path.join(self._tempdir.name, "myVision.db"))
        self.addCleanup(self.db.close)
        Router(self.db, migrate_dir=MIGRATIONS_DIR).run()
        self.db.bind(
            [
                ChatArtifact,
                ChatConversation,
                ChatMessage,
                ChatTraceBlock,
                ChatPendingApproval,
            ]
        )
        self.conversation_id = conversation_id_for(CHANNEL, CHAT_ID)

    def _request(self, username: str, client: Any = None) -> SimpleNamespace:
        return SimpleNamespace(
            app=SimpleNamespace(
                genai_manager=SimpleNamespace(
                    chat_client=client,
                    chat_model_override=lambda model: None,
                ),
                frigate_config=SimpleNamespace(
                    cameras={},
                    semantic_search=SimpleNamespace(enabled=False, model="other"),
                    classification=SimpleNamespace(custom={}),
                ),
            ),
            headers={"remote-user": username},
        )

    def test_conversation_is_owned_by_the_service_identity(self) -> None:
        inbound._ensure_conversation(self.conversation_id, service_username(CHANNEL))

        row = ChatConversation.get(ChatConversation.id == self.conversation_id)
        self.assertEqual(row.user, f"channel:{CHANNEL}")

    def test_an_existing_conversation_of_another_identity_is_refused(self) -> None:
        from datetime import datetime

        now = datetime(2024, 1, 1, 12, 0, 0)
        ChatConversation.create(
            id=self.conversation_id,
            user="alice",
            title=None,
            frozen_at=now,
            created_at=now,
            updated_at=now,
        )

        with self.assertRaises(inbound.ConversationOwnershipError):
            inbound._ensure_conversation(
                self.conversation_id, service_username(CHANNEL)
            )

    def test_conversation_does_not_appear_in_the_web_chat_list(self) -> None:
        inbound._ensure_conversation(self.conversation_id, service_username(CHANNEL))

        payload = json.loads(list_conversations(self._request("alice")).body)
        self.assertEqual(payload["conversations"], [])

    def test_another_user_cannot_read_continue_or_delete_it(self) -> None:
        inbound._ensure_conversation(self.conversation_id, service_username(CHANNEL))

        with self.assertRaises(HTTPException) as raised:
            get_conversation(
                self._request("alice"), self.conversation_id, ["front_door"]
            )
        self.assertEqual(raised.exception.status_code, 404)

        client = FakeChatClient()
        with self.assertRaises(HTTPException) as raised:
            asyncio.run(
                chat_completion(
                    self._request("alice", client),
                    ChatCompletionRequest(
                        conversation_id=self.conversation_id,
                        message=WireMessage(role="user", content="hello"),
                    ),
                    ["front_door"],
                )
            )
        self.assertEqual(raised.exception.status_code, 404)
        self.assertEqual(client.calls, [])

        with self.assertRaises(HTTPException) as raised:
            delete_conversation(self._request("alice"), self.conversation_id)
        self.assertEqual(raised.exception.status_code, 404)
        self.assertTrue(
            ChatConversation.select()
            .where(ChatConversation.id == self.conversation_id)
            .exists()
        )

    def test_a_command_creates_the_hidden_session_for_the_service_identity(
        self,
    ) -> None:
        loop = asyncio.new_event_loop()
        thread = threading.Thread(
            target=lambda: (asyncio.set_event_loop(loop), loop.run_forever()),
            daemon=True,
        )
        thread.start()
        self.addCleanup(self._stop_loop, loop, thread)

        app = SimpleNamespace(frigate_config=SimpleNamespace(cameras={}))
        record_agent_runtime(app, loop)
        self.addCleanup(clear_agent_runtime)

        host = RecordingHost()
        session = FakePollSession()
        receiver = TelegramInboundReceiver(
            InboundSettings(
                name=CHANNEL,
                bot_token=BOT_TOKEN,
                chat_id=CHAT_ID,
                api_base_url="https://api.telegram.org",
                allowed_senders=frozenset({str(ALLOWED_SENDER)}),
            ),
            host,
            session_factory=lambda: session,
            poll_timeout=POLL_TIMEOUT,
            backoff_initial=BACKOFF_INITIAL,
            backoff_max=BACKOFF_MAX,
        )
        self.addCleanup(receiver.stop)

        completion = FakeCompletion()
        completion.script(answer_response("an answer"))
        with patch.object(inbound, "_load_chat_completion", lambda: completion):
            session.script(batch(text_update(1, "status please")))
            receiver.start()
            self.assertTrue(wait_for(lambda: "an answer" in host.replies))

        row = ChatConversation.get(ChatConversation.id == self.conversation_id)
        self.assertEqual(row.user, f"channel:{CHANNEL}")
        self.assertEqual(
            json.loads(list_conversations(self._request("alice")).body)[
                "conversations"
            ],
            [],
        )

    @staticmethod
    def _stop_loop(loop: asyncio.AbstractEventLoop, thread: threading.Thread) -> None:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.close()


class TestSessionIdentity(unittest.TestCase):
    """The deterministic ids and the service identity of a channel session."""

    def test_conversation_id_only_depends_on_the_channel_and_the_chat(self) -> None:
        self.assertEqual(
            conversation_id_for(CHANNEL, CHAT_ID),
            conversation_id_for(CHANNEL, CHAT_ID),
        )
        self.assertNotEqual(
            conversation_id_for(CHANNEL, CHAT_ID),
            conversation_id_for("other", CHAT_ID),
        )
        self.assertNotEqual(
            conversation_id_for(CHANNEL, CHAT_ID),
            conversation_id_for(CHANNEL, OTHER_CHAT_ID),
        )
        self.assertEqual(len(conversation_id_for(CHANNEL, CHAT_ID)), 32)

    def test_identity_of_a_short_name_is_the_prefixed_channel_name(self) -> None:
        self.assertEqual(service_username(CHANNEL), f"channel:{CHANNEL}")

    def test_identity_of_a_long_name_fits_the_owner_column(self) -> None:
        name = "a" * 40
        username = service_username(name)

        self.assertLessEqual(len(username), 30)
        self.assertTrue(username.startswith("channel:"))
        self.assertNotEqual(username, service_username("a" * 39 + "b"))


def _credentials() -> dict[str, str]:
    return {"bot_token": BOT_TOKEN, "chat_id": CHAT_ID}


def _channel(inbound: dict[str, Any] | None = None) -> dict[str, Any]:
    channel: dict[str, Any] = {"kind": "telegram", "credentials": _credentials()}

    if inbound is not None:
        channel["inbound"] = inbound

    return channel


if __name__ == "__main__":
    unittest.main()
