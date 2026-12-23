"""Tests for the server-side chat conversation, message and trace block tables."""

import asyncio
import importlib.util
import json
import os
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from peewee import IntegrityError, SqliteDatabase
from peewee_migrate import Router
from peewee_migrate.migrator import Migrator

from myVision.api.chat import (
    ConversationCreateRequest,
    ConversationRenameRequest,
    chat_completion,
    create_conversation,
    delete_conversation,
    get_conversation,
    list_conversations,
    rename_conversation,
)
from myVision.api.defs.request.chat_body import (
    ChatCompletionRequest,
)
from myVision.api.defs.request.chat_body import (
    ChatMessage as WireMessage,
)
from myVision.genai.prompts import (
    CHAT_SYSTEM_PROMPT_PREFIX,
    build_chat_system_prompt,
)
from myVision.models import (
    ChatArtifact,
    ChatConversation,
    ChatMessage,
    ChatPendingApproval,
    ChatTraceBlock,
)

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"
MIGRATION_NAME = "043_create_chat_conversations"
CHAT_TABLES = {
    "chatconversation",
    "chatmessage",
    "chattraceblock",
    "chatpendingapproval",
}


def _load_migration() -> ModuleType:
    """Load the chat conversation migration module from the migrations folder."""
    path = MIGRATIONS_DIR / f"{MIGRATION_NAME}.py"
    spec = importlib.util.spec_from_file_location(MIGRATION_NAME, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ChatDatabaseTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.db_path = os.path.join(self._tempdir.name, "myVision.db")
        self.db = SqliteDatabase(self.db_path)
        self.addCleanup(self.db.close)

    def migrate(self) -> list[str]:
        """Run every pending migration and return the names that were applied."""
        return Router(self.db, migrate_dir=MIGRATIONS_DIR).run()

    def tables(self) -> set[str]:
        return set(self.db.get_tables())

    def insert_existing_data(self) -> None:
        """Insert a row into a table that predates the chat tables."""
        now = datetime(2024, 1, 1, 12, 0, 0)
        self.db.execute_sql(
            'INSERT INTO "notice" '
            '("id", "kind", "scope", "params", "first_seen", "last_seen", "count") '
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("notice-1", "test", None, "{}", now, now, 1),
        )

    def existing_rows(self) -> int:
        cursor = self.db.execute_sql('SELECT COUNT(*) FROM "notice"')
        return cursor.fetchone()[0]


class TestChatMigration(ChatDatabaseTestCase):
    def test_migration_on_empty_database(self) -> None:
        applied = self.migrate()

        self.assertIn(MIGRATION_NAME, applied)
        self.assertTrue(CHAT_TABLES.issubset(self.tables()))

    def test_migration_on_existing_database_keeps_data(self) -> None:
        self.migrate()
        self.insert_existing_data()

        # Rewind to a database that predates the chat tables
        for table in sorted(CHAT_TABLES):
            self.db.execute_sql(f'DROP TABLE IF EXISTS "{table}"')
        self.db.execute_sql(
            "DELETE FROM migratehistory WHERE name = ?", (MIGRATION_NAME,)
        )
        self.assertFalse(CHAT_TABLES & self.tables())

        applied = self.migrate()

        self.assertEqual(applied, [MIGRATION_NAME])
        self.assertTrue(CHAT_TABLES.issubset(self.tables()))
        self.assertEqual(self.existing_rows(), 1)

    def test_repeated_migration_is_a_no_op(self) -> None:
        self.migrate()
        self.insert_existing_data()

        self.assertEqual(self.migrate(), [])
        self.assertTrue(CHAT_TABLES.issubset(self.tables()))
        self.assertEqual(self.existing_rows(), 1)

    def test_migration_sql_is_idempotent(self) -> None:
        self.migrate()
        self.insert_existing_data()
        module = _load_migration()

        for _ in range(2):
            migrator = Migrator(self.db)
            module.migrate(migrator, self.db)
            migrator()

        self.assertTrue(CHAT_TABLES.issubset(self.tables()))
        self.assertEqual(self.existing_rows(), 1)

    def test_rollback_drops_chat_tables(self) -> None:
        self.migrate()
        module = _load_migration()
        migrator = Migrator(self.db)

        module.rollback(migrator, self.db)
        migrator()

        self.assertFalse(CHAT_TABLES & self.tables())


class TestChatModels(ChatDatabaseTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.migrate()
        self.db.bind(
            [
                ChatConversation,
                ChatMessage,
                ChatTraceBlock,
                ChatPendingApproval,
            ]
        )
        self.now = datetime(2024, 1, 1, 12, 0, 0)
        ChatConversation.create(
            id="conversation-1",
            user="alice",
            title="First conversation",
            frozen_at=self.now,
            created_at=self.now,
            updated_at=self.now,
        )

    def test_conversation_messages_blocks_and_approvals_round_trip(self) -> None:
        ChatMessage.create(
            id="message-1",
            conversation_id="conversation-1",
            seq=0,
            role="user",
            content="what happened today?",
            created_at=self.now,
        )
        ChatMessage.create(
            id="message-2",
            conversation_id="conversation-1",
            seq=1,
            role="assistant",
            content="nothing notable",
            tool_calls=[{"id": "call-1", "function": {"name": "get_recap"}}],
            created_at=self.now,
        )
        ChatTraceBlock.create(
            id="block-1",
            conversation_id="conversation-1",
            message_id="message-2",
            seq=0,
            kind="thought",
            status="complete",
            started_at=self.now,
            ended_at=self.now,
            content="checking the recap",
            meta={"tool": "get_recap"},
        )
        ChatPendingApproval.create(
            id="approval-1",
            conversation_id="conversation-1",
            run_id="run-1",
            call_id="call-2",
            tool_name="create_export",
            arguments={"camera": "front_door"},
            status="pending",
            created_at=self.now,
        )

        conversation = ChatConversation.get(ChatConversation.id == "conversation-1")
        self.assertEqual(conversation.user, "alice")
        self.assertEqual(conversation.frozen_at, self.now)

        messages = list(
            ChatMessage.select()
            .where(ChatMessage.conversation_id == "conversation-1")
            .order_by(ChatMessage.seq)
        )
        self.assertEqual([message.role for message in messages], ["user", "assistant"])
        self.assertEqual(messages[1].tool_calls[0]["id"], "call-1")

        block = ChatTraceBlock.get(ChatTraceBlock.id == "block-1")
        self.assertEqual(block.kind, "thought")
        self.assertEqual(block.meta, {"tool": "get_recap"})
        self.assertEqual(block.ended_at, self.now)

        approval = ChatPendingApproval.get(ChatPendingApproval.id == "approval-1")
        self.assertEqual(approval.arguments, {"camera": "front_door"})
        self.assertEqual(approval.status, "pending")
        self.assertIsNone(approval.decided_at)

    def test_message_sequence_is_unique_per_conversation(self) -> None:
        ChatMessage.create(
            id="message-1",
            conversation_id="conversation-1",
            seq=0,
            role="user",
            content="hello",
            created_at=self.now,
        )

        with self.assertRaises(IntegrityError):
            ChatMessage.create(
                id="message-2",
                conversation_id="conversation-1",
                seq=0,
                role="assistant",
                content="hi",
                created_at=self.now,
            )

    def test_pending_approval_is_unique_per_run_and_call(self) -> None:
        ChatPendingApproval.create(
            id="approval-1",
            conversation_id="conversation-1",
            run_id="run-1",
            call_id="call-1",
            tool_name="create_export",
            arguments={},
            status="pending",
            created_at=self.now,
        )

        with self.assertRaises(IntegrityError):
            ChatPendingApproval.create(
                id="approval-2",
                conversation_id="conversation-1",
                run_id="run-1",
                call_id="call-1",
                tool_name="create_export",
                arguments={},
                status="pending",
                created_at=self.now,
            )

    def test_trace_block_may_precede_its_message(self) -> None:
        ChatTraceBlock.create(
            id="block-1",
            conversation_id="conversation-1",
            message_id=None,
            seq=0,
            kind="plan",
            status="running",
            started_at=self.now,
            content=None,
            meta=None,
        )

        block = ChatTraceBlock.get(ChatTraceBlock.id == "block-1")
        self.assertIsNone(block.message_id)
        self.assertIsNone(block.ended_at)
        self.assertIsNone(block.content)
        self.assertIsNone(block.meta)


class TestConversationEndpoints(ChatDatabaseTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.migrate()
        self.db.bind(
            [
                ChatArtifact,
                ChatConversation,
                ChatMessage,
                ChatTraceBlock,
                ChatPendingApproval,
            ]
        )
        self.now = datetime(2024, 1, 1, 12, 0, 0)
        ChatConversation.create(
            id="conversation-1",
            user="alice",
            title="Alice conversation",
            frozen_at=self.now,
            created_at=self.now,
            updated_at=self.now,
        )
        ChatConversation.create(
            id="conversation-2",
            user="bob",
            title="Bob conversation",
            frozen_at=self.now,
            created_at=self.now,
            updated_at=self.now,
        )
        ChatMessage.create(
            id="message-1",
            conversation_id="conversation-1",
            seq=0,
            role="user",
            content="what happened today?",
            created_at=self.now,
        )
        ChatMessage.create(
            id="message-2",
            conversation_id="conversation-1",
            seq=1,
            role="assistant",
            content="nothing notable",
            tool_calls=[{"id": "call-1", "function": {"name": "get_recap"}}],
            created_at=self.now,
        )
        ChatMessage.create(
            id="message-3",
            conversation_id="conversation-2",
            seq=0,
            role="user",
            content="bob question",
            created_at=self.now,
        )
        ChatTraceBlock.create(
            id="block-1",
            conversation_id="conversation-1",
            message_id="message-2",
            seq=0,
            kind="thought",
            status="complete",
            started_at=self.now,
            ended_at=self.now,
            content="checking the recap",
            meta={"tool": "get_recap"},
        )
        ChatTraceBlock.create(
            id="block-2",
            conversation_id="conversation-2",
            message_id="message-3",
            seq=0,
            kind="plan",
            status="running",
            started_at=self.now,
        )
        ChatPendingApproval.create(
            id="approval-1",
            conversation_id="conversation-1",
            run_id="run-1",
            call_id="call-2",
            tool_name="create_export",
            arguments={"camera": "front_door"},
            status="pending",
            created_at=self.now,
        )
        ChatPendingApproval.create(
            id="approval-2",
            conversation_id="conversation-1",
            run_id="run-1",
            call_id="call-3",
            tool_name="set_camera_state",
            arguments={"camera": "front_door"},
            status="approved",
            created_at=self.now,
            decided_at=self.now,
        )
        ChatArtifact.create(
            id="artifact-1",
            conversation_id="conversation-1",
            message_id="message-2",
            kind="image",
            name="front_door-snapshot.jpg",
            media_type="image/jpeg",
            storage_path="",
            size_bytes=10,
            status="ready",
            cameras=["front_door"],
            preview={"image": "snapshot"},
            created_at=self.now,
        )

    def _request(self, username: str | None = "alice") -> SimpleNamespace:
        headers = {} if username is None else {"remote-user": username}
        return SimpleNamespace(
            app=SimpleNamespace(
                frigate_config=SimpleNamespace(
                    chat=SimpleNamespace(
                        artifacts=SimpleNamespace(video_pending_timeout_minutes=10),
                    ),
                ),
            ),
            headers=headers,
        )

    def _payload(self, response) -> dict:
        return json.loads(response.body.decode("utf-8"))

    def test_list_returns_only_own_conversations(self) -> None:
        payload = self._payload(list_conversations(self._request("alice")))

        self.assertEqual(
            [conversation["id"] for conversation in payload["conversations"]],
            ["conversation-1"],
        )

        payload = self._payload(list_conversations(self._request("bob")))

        self.assertEqual(
            [conversation["id"] for conversation in payload["conversations"]],
            ["conversation-2"],
        )

    def test_list_orders_by_most_recently_updated(self) -> None:
        later = datetime(2024, 1, 2, 12, 0, 0)
        ChatConversation.create(
            id="conversation-3",
            user="alice",
            title=None,
            frozen_at=later,
            created_at=later,
            updated_at=later,
        )

        payload = self._payload(list_conversations(self._request("alice")))

        self.assertEqual(
            [conversation["id"] for conversation in payload["conversations"]],
            ["conversation-3", "conversation-1"],
        )

    def test_create_stores_owner_and_frozen_timestamp(self) -> None:
        response = create_conversation(
            self._request("alice"), ConversationCreateRequest(title="  Trip  ")
        )
        payload = self._payload(response)

        self.assertEqual(response.status_code, 201)
        conversation = payload["conversation"]
        self.assertEqual(len(conversation["id"]), 32)
        self.assertEqual(conversation["title"], "Trip")
        self.assertEqual(
            conversation["frozen_at"],
            conversation["created_at"],
        )
        self.assertEqual(conversation["created_at"], conversation["updated_at"])

        stored = ChatConversation.get(ChatConversation.id == conversation["id"])
        self.assertEqual(stored.user, "alice")

    def test_create_without_title_stores_no_title(self) -> None:
        response = create_conversation(self._request("alice"), None)
        payload = self._payload(response)

        self.assertIsNone(payload["conversation"]["title"])

        response = create_conversation(
            self._request("alice"), ConversationCreateRequest(title="   ")
        )
        payload = self._payload(response)

        self.assertIsNone(payload["conversation"]["title"])

    def test_read_returns_messages_blocks_and_pending_approvals(self) -> None:
        payload = self._payload(
            get_conversation(self._request("alice"), "conversation-1", ["front_door"])
        )

        self.assertEqual(payload["conversation"]["title"], "Alice conversation")
        self.assertEqual(
            [message["id"] for message in payload["messages"]],
            ["message-1", "message-2"],
        )
        self.assertEqual(payload["messages"][1]["tool_calls"][0]["id"], "call-1")
        self.assertEqual(
            [block["id"] for block in payload["trace_blocks"]],
            ["block-1"],
        )
        self.assertEqual(payload["trace_blocks"][0]["meta"], {"tool": "get_recap"})
        self.assertEqual(
            [approval["id"] for approval in payload["pending_approvals"]],
            ["approval-1"],
        )
        self.assertEqual(
            payload["pending_approvals"][0]["arguments"],
            {"camera": "front_door"},
        )
        self.assertEqual(
            [artifact["id"] for artifact in payload["artifacts"]],
            ["artifact-1"],
        )
        self.assertEqual(payload["artifacts"][0]["kind"], "image")
        self.assertEqual(payload["artifacts"][0]["status"], "ready")

    def test_read_of_foreign_or_missing_conversation_is_not_found(self) -> None:
        for conversation_id in ("conversation-1", "conversation-9"):
            with self.subTest(conversation_id=conversation_id, user="bob"):
                with self.assertRaises(HTTPException) as raised:
                    get_conversation(
                        self._request("bob"), conversation_id, ["front_door"]
                    )

                self.assertEqual(raised.exception.status_code, 404)

    def test_rename_changes_title_without_touching_updated_at(self) -> None:
        response = rename_conversation(
            self._request("alice"),
            "conversation-1",
            ConversationRenameRequest(title="  Renamed  "),
        )
        payload = self._payload(response)

        self.assertEqual(payload["conversation"]["title"], "Renamed")
        self.assertEqual(
            payload["conversation"]["updated_at"],
            self.now.isoformat(),
        )

        stored = ChatConversation.get(ChatConversation.id == "conversation-1")
        self.assertEqual(stored.title, "Renamed")
        self.assertEqual(stored.updated_at, self.now)

    def test_rename_rejects_blank_title(self) -> None:
        with self.assertRaises(HTTPException) as raised:
            rename_conversation(
                self._request("alice"),
                "conversation-1",
                ConversationRenameRequest(title="   "),
            )

        self.assertEqual(raised.exception.status_code, 400)

    def test_rename_of_foreign_conversation_is_not_found(self) -> None:
        with self.assertRaises(HTTPException) as raised:
            rename_conversation(
                self._request("bob"),
                "conversation-1",
                ConversationRenameRequest(title="Stolen"),
            )

        self.assertEqual(raised.exception.status_code, 404)
        self.assertEqual(
            ChatConversation.get(ChatConversation.id == "conversation-1").title,
            "Alice conversation",
        )

    def test_delete_removes_messages_blocks_and_approvals(self) -> None:
        response = delete_conversation(self._request("alice"), "conversation-1")
        payload = self._payload(response)

        self.assertTrue(payload["success"])
        self.assertEqual(
            ChatMessage.select()
            .where(ChatMessage.conversation_id == "conversation-1")
            .count(),
            0,
        )
        self.assertEqual(
            ChatTraceBlock.select()
            .where(ChatTraceBlock.conversation_id == "conversation-1")
            .count(),
            0,
        )
        self.assertEqual(
            ChatPendingApproval.select()
            .where(ChatPendingApproval.conversation_id == "conversation-1")
            .count(),
            0,
        )

        with self.assertRaises(HTTPException) as raised:
            get_conversation(self._request("alice"), "conversation-1", ["front_door"])

        self.assertEqual(raised.exception.status_code, 404)

    def test_delete_keeps_other_conversations(self) -> None:
        delete_conversation(self._request("alice"), "conversation-1")

        payload = self._payload(
            get_conversation(self._request("bob"), "conversation-2", ["front_door"])
        )

        self.assertEqual(
            [message["id"] for message in payload["messages"]], ["message-3"]
        )
        self.assertEqual(
            [block["id"] for block in payload["trace_blocks"]], ["block-2"]
        )

    def test_delete_of_foreign_conversation_is_not_found(self) -> None:
        with self.assertRaises(HTTPException) as raised:
            delete_conversation(self._request("bob"), "conversation-1")

        self.assertEqual(raised.exception.status_code, 404)
        self.assertEqual(
            ChatMessage.select()
            .where(ChatMessage.conversation_id == "conversation-1")
            .count(),
            2,
        )

    def test_missing_user_header_is_unauthorized(self) -> None:
        for call in (
            lambda: list_conversations(self._request(None)),
            lambda: create_conversation(self._request(None), None),
            lambda: get_conversation(
                self._request(None), "conversation-1", ["front_door"]
            ),
            lambda: rename_conversation(
                self._request(None),
                "conversation-1",
                ConversationRenameRequest(title="Renamed"),
            ),
            lambda: delete_conversation(self._request(None), "conversation-1"),
        ):
            with self.assertRaises(HTTPException) as raised:
                call()

            self.assertEqual(raised.exception.status_code, 401)


class FakeChatClient:
    """A chat client that replays canned responses and records its calls."""

    def __init__(self, responses: list[dict] | None = None) -> None:
        self.responses = list(responses or [])
        self.calls: list[dict] = []

    def chat_with_tools(self, **kwargs) -> dict:
        # Snapshot the transcript: the endpoint keeps mutating the list it
        # passed in, so a live reference would show later messages too.
        self.calls.append(
            {
                **kwargs,
                "messages": [dict(message) for message in kwargs.get("messages", [])],
            }
        )
        if not self.responses:
            raise AssertionError("chat client was called more often than expected")
        return self.responses.pop(0)


class TestChatCompletion(ChatDatabaseTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.migrate()
        self.db.bind(
            [
                ChatArtifact,
                ChatConversation,
                ChatMessage,
                ChatTraceBlock,
                ChatPendingApproval,
            ]
        )
        self.client = FakeChatClient()
        self.now = datetime(2024, 1, 1, 12, 0, 0)

    def _request(self, username: str | None = "alice") -> SimpleNamespace:
        headers = {} if username is None else {"remote-user": username}
        return SimpleNamespace(
            app=SimpleNamespace(
                genai_manager=SimpleNamespace(
                    chat_client=self.client,
                    chat_model_override=lambda model: None,
                ),
                frigate_config=SimpleNamespace(
                    cameras={},
                    semantic_search=SimpleNamespace(enabled=False, model="other"),
                    classification=SimpleNamespace(custom={}),
                ),
            ),
            headers=headers,
        )

    def _complete(self, body: ChatCompletionRequest, username: str | None = "alice"):
        return asyncio.run(
            chat_completion(self._request(username), body, ["front_door"])
        )

    def _payload(self, response) -> dict:
        return json.loads(response.body.decode("utf-8"))

    def _stored(self, conversation_id: str) -> list[ChatMessage]:
        return list(
            ChatMessage.select()
            .where(ChatMessage.conversation_id == conversation_id)
            .order_by(ChatMessage.seq)
        )

    def _create_conversation(self, conversation_id: str, user: str = "alice") -> None:
        ChatConversation.create(
            id=conversation_id,
            user=user,
            title=None,
            frozen_at=self.now,
            created_at=self.now,
            updated_at=self.now,
        )

    def test_new_conversation_is_created_and_messages_are_stored(self) -> None:
        self.client.responses = [{"content": "Hi there", "finish_reason": "stop"}]

        response = self._complete(
            ChatCompletionRequest(message=WireMessage(role="user", content="hello"))
        )
        payload = self._payload(response)

        conversation_id = payload["conversation_id"]
        self.assertEqual(len(conversation_id), 32)
        self.assertEqual(payload["message"]["content"], "Hi there")
        self.assertEqual(
            ChatConversation.get(ChatConversation.id == conversation_id).user,
            "alice",
        )

        stored = self._stored(conversation_id)
        self.assertEqual([message.role for message in stored], ["user", "assistant"])
        self.assertEqual([message.seq for message in stored], [1, 2])
        self.assertEqual(stored[0].content, "hello")
        self.assertEqual(stored[1].content, "Hi there")

        sent = self.client.calls[0]["messages"]
        self.assertEqual([message["role"] for message in sent], ["system", "user"])
        self.assertEqual(sent[1]["content"], "hello")

    def test_request_model_reaches_the_builtin_client(self) -> None:
        self.client.responses = [{"content": "Hi there", "finish_reason": "stop"}]

        self._complete(
            ChatCompletionRequest(
                message=WireMessage(role="user", content="hello"),
                model="qwen-mini",
            )
        )

        self.assertEqual(self.client.calls[0]["model"], "qwen-mini")

    def test_request_without_model_uses_the_configured_model(self) -> None:
        self.client.responses = [{"content": "Hi there", "finish_reason": "stop"}]

        self._complete(
            ChatCompletionRequest(message=WireMessage(role="user", content="hello"))
        )

        self.assertIsNone(self.client.calls[0]["model"])

    def test_provider_rejected_model_returns_a_readable_error(self) -> None:
        self.client.responses = [{"finish_reason": "error"}]

        response = self._complete(
            ChatCompletionRequest(
                message=WireMessage(role="user", content="hello"),
                model="missing-model",
            )
        )

        self.assertEqual(response.status_code, 500)
        payload = self._payload(response)
        self.assertIn("error", payload)
        self.assertTrue(payload["error"])
        self.assertEqual(self.client.calls[0]["model"], "missing-model")

    def test_request_continues_from_server_side_history(self) -> None:
        self._create_conversation("conversation-1")
        ChatMessage.create(
            id="message-1",
            conversation_id="conversation-1",
            seq=1,
            role="user",
            content="first",
            created_at=self.now,
        )
        ChatMessage.create(
            id="message-2",
            conversation_id="conversation-1",
            seq=2,
            role="assistant",
            content="answer",
            created_at=self.now,
        )
        self.client.responses = [{"content": "second answer", "finish_reason": "stop"}]

        response = self._complete(
            ChatCompletionRequest(
                conversation_id="conversation-1",
                message=WireMessage(role="user", content="second"),
            )
        )
        payload = self._payload(response)

        self.assertEqual(payload["conversation_id"], "conversation-1")

        sent = self.client.calls[0]["messages"]
        self.assertEqual(
            [message["role"] for message in sent],
            ["system", "user", "assistant", "user"],
        )
        self.assertEqual(
            [message["content"] for message in sent[1:]],
            ["first", "answer", "second"],
        )

        stored = self._stored("conversation-1")
        self.assertEqual([message.seq for message in stored], [1, 2, 3, 4])
        self.assertEqual(stored[3].content, "second answer")

    def test_foreign_conversation_is_not_found(self) -> None:
        self._create_conversation("conversation-1", user="bob")

        with self.assertRaises(HTTPException) as raised:
            self._complete(
                ChatCompletionRequest(
                    conversation_id="conversation-1",
                    message=WireMessage(role="user", content="hello"),
                )
            )

        self.assertEqual(raised.exception.status_code, 404)
        self.assertEqual(self.client.calls, [])

    def test_missing_user_header_is_unauthorized(self) -> None:
        with self.assertRaises(HTTPException) as raised:
            self._complete(
                ChatCompletionRequest(
                    message=WireMessage(role="user", content="hello")
                ),
                username=None,
            )

        self.assertEqual(raised.exception.status_code, 401)

    def test_only_user_messages_can_be_appended(self) -> None:
        response = self._complete(
            ChatCompletionRequest(message=WireMessage(role="assistant", content="hi"))
        )
        payload = self._payload(response)

        self.assertEqual(response.status_code, 400)
        self.assertIn("Only user messages", payload["error"])
        self.assertEqual(ChatConversation.select().count(), 0)

    def test_message_is_required_without_pending_approval(self) -> None:
        self._create_conversation("conversation-1")

        response = self._complete(
            ChatCompletionRequest(conversation_id="conversation-1")
        )
        payload = self._payload(response)

        self.assertEqual(response.status_code, 400)
        self.assertIn("A message is required", payload["error"])
        self.assertEqual(self._stored("conversation-1"), [])

    def test_write_tool_pauses_for_approval_and_resumes(self) -> None:
        self.client.responses = [
            {
                "content": None,
                "finish_reason": "tool_calls",
                "tool_calls": [
                    {
                        "name": "create_export",
                        "arguments": {"camera": "front_door"},
                    }
                ],
            },
            {"content": "Export started", "finish_reason": "stop"},
        ]

        response = self._complete(
            ChatCompletionRequest(
                message=WireMessage(role="user", content="export the clip")
            )
        )
        payload = self._payload(response)
        conversation_id = payload["conversation_id"]

        self.assertEqual(payload["finish_reason"], "approval_required")
        call_id = payload["message"]["tool_calls"][0]["id"]
        self.assertEqual(payload["message"]["tool_calls"][0]["name"], "create_export")

        stored = self._stored(conversation_id)
        self.assertEqual([message.role for message in stored], ["user", "assistant"])
        self.assertEqual(stored[1].tool_calls[0]["id"], call_id)

        execute = AsyncMock(return_value={"success": True, "export_id": "export-1"})
        with patch("myVision.api.chat._execute_tool_internal", execute):
            resumed = self._complete(
                ChatCompletionRequest(
                    conversation_id=conversation_id,
                    tool_decisions={call_id: "approve"},
                )
            )
        resumed_payload = self._payload(resumed)

        execute.assert_awaited_once()
        self.assertEqual(resumed_payload["message"]["content"], "Export started")

        stored = self._stored(conversation_id)
        self.assertEqual(
            [message.role for message in stored],
            ["user", "assistant", "tool", "assistant"],
        )
        self.assertEqual(stored[2].tool_call_id, call_id)
        self.assertIn("export-1", stored[2].content)

    def test_new_message_declines_pending_tool_calls(self) -> None:
        self.client.responses = [
            {
                "content": None,
                "finish_reason": "tool_calls",
                "tool_calls": [
                    {"name": "set_camera_state", "arguments": {"camera": "front_door"}}
                ],
            },
            {"content": "Understood", "finish_reason": "stop"},
        ]

        response = self._complete(
            ChatCompletionRequest(
                message=WireMessage(role="user", content="turn it on")
            )
        )
        payload = self._payload(response)
        conversation_id = payload["conversation_id"]
        self.assertEqual(payload["finish_reason"], "approval_required")

        execute = AsyncMock(return_value={"success": True})
        with patch("myVision.api.chat._execute_tool_internal", execute):
            follow_up = self._complete(
                ChatCompletionRequest(
                    conversation_id=conversation_id,
                    message=WireMessage(role="user", content="never mind"),
                )
            )
        follow_up_payload = self._payload(follow_up)

        execute.assert_not_awaited()
        self.assertEqual(follow_up_payload["message"]["content"], "Understood")

        stored = self._stored(conversation_id)
        self.assertEqual(
            [message.role for message in stored],
            ["user", "assistant", "tool", "user", "user", "assistant"],
        )
        self.assertIn("user_rejected", stored[2].content)
        self.assertEqual(stored[4].content, "never mind")


class TestChatSystemPromptPrefix(ChatDatabaseTestCase):
    """The static prefix of the system prompt must not move between turns."""

    def setUp(self) -> None:
        super().setUp()
        self.migrate()
        self.db.bind(
            [
                ChatArtifact,
                ChatConversation,
                ChatMessage,
                ChatTraceBlock,
                ChatPendingApproval,
            ]
        )
        self.client = FakeChatClient()
        self.now = datetime(2024, 1, 2, 3, 4, 5)

    def _request(self, username: str | None = "alice") -> SimpleNamespace:
        headers = {} if username is None else {"remote-user": username}
        return SimpleNamespace(
            app=SimpleNamespace(
                genai_manager=SimpleNamespace(
                    chat_client=self.client,
                    chat_model_override=lambda model: None,
                ),
                frigate_config=SimpleNamespace(
                    cameras={},
                    semantic_search=SimpleNamespace(enabled=False, model="other"),
                    classification=SimpleNamespace(custom={}),
                ),
            ),
            headers=headers,
        )

    def _complete(self, body: ChatCompletionRequest, username: str | None = "alice"):
        return asyncio.run(
            chat_completion(self._request(username), body, ["front_door"])
        )

    def _payload(self, response) -> dict:
        return json.loads(response.body.decode("utf-8"))

    def _system_prompt(self, call_index: int) -> str:
        return self.client.calls[call_index]["messages"][0]["content"]

    def test_prefix_is_byte_identical_across_turns_of_one_conversation(self) -> None:
        self.client.responses = [
            {"content": "first answer", "finish_reason": "stop"},
            {"content": "second answer", "finish_reason": "stop"},
        ]

        first = self._payload(
            self._complete(
                ChatCompletionRequest(message=WireMessage(role="user", content="one"))
            )
        )
        self._complete(
            ChatCompletionRequest(
                conversation_id=first["conversation_id"],
                message=WireMessage(role="user", content="two"),
            )
        )

        first_prompt = self._system_prompt(0)
        second_prompt = self._system_prompt(1)
        prefix_length = len(CHAT_SYSTEM_PROMPT_PREFIX)

        self.assertTrue(first_prompt.startswith(CHAT_SYSTEM_PROMPT_PREFIX))
        self.assertTrue(second_prompt.startswith(CHAT_SYSTEM_PROMPT_PREFIX))
        self.assertEqual(
            first_prompt[:prefix_length].encode("utf-8"),
            second_prompt[:prefix_length].encode("utf-8"),
        )
        # The frozen timestamp keeps the rest of the prompt identical too.
        self.assertEqual(first_prompt, second_prompt)

    def test_timestamp_is_frozen_and_follows_the_prefix(self) -> None:
        ChatConversation.create(
            id="conversation-1",
            user="alice",
            title=None,
            frozen_at=self.now,
            created_at=self.now,
            updated_at=self.now,
        )
        self.client.responses = [{"content": "ok", "finish_reason": "stop"}]

        self._complete(
            ChatCompletionRequest(
                conversation_id="conversation-1",
                message=WireMessage(role="user", content="hi"),
            )
        )

        prompt = self._system_prompt(0)
        frozen_local = self.now.replace(tzinfo=UTC).astimezone().replace(tzinfo=None)

        self.assertTrue(prompt.startswith(CHAT_SYSTEM_PROMPT_PREFIX))
        self.assertGreaterEqual(
            prompt.index("Current server local date and time"),
            len(CHAT_SYSTEM_PROMPT_PREFIX),
        )
        self.assertIn(frozen_local.strftime("%Y-%m-%d"), prompt)
        self.assertIn(frozen_local.strftime("%I:%M:%S %p"), prompt)
        self.assertNotIn(datetime.now().strftime("%Y-%m-%d"), prompt)

    def test_dynamic_sections_are_appended_after_the_prefix(self) -> None:
        config = SimpleNamespace(cameras={})

        without_dynamic = build_chat_system_prompt(
            config=config,
            allowed_cameras=[],
            semantic_search_enabled=False,
            attribute_classifications=[],
            now=self.now,
        )
        with_dynamic = build_chat_system_prompt(
            config=config,
            allowed_cameras=[],
            semantic_search_enabled=False,
            attribute_classifications=[],
            now=self.now,
            dynamic_sections=["Recalled memory: the user prefers metric units.", "  "],
        )

        self.assertTrue(without_dynamic.startswith(CHAT_SYSTEM_PROMPT_PREFIX))
        self.assertTrue(with_dynamic.startswith(CHAT_SYSTEM_PROMPT_PREFIX))
        self.assertEqual(
            with_dynamic[: len(without_dynamic)],
            without_dynamic,
        )
        self.assertIn(
            "Recalled memory: the user prefers metric units.",
            with_dynamic[len(without_dynamic) :],
        )


class TestChatApprovalsAndTraceBlocks(ChatDatabaseTestCase):
    """Paused approvals and thinking blocks, which must survive a restart."""

    def setUp(self) -> None:
        super().setUp()
        self.migrate()
        self.db.bind(
            [
                ChatArtifact,
                ChatConversation,
                ChatMessage,
                ChatTraceBlock,
                ChatPendingApproval,
            ]
        )
        self.client = FakeChatClient()
        self.now = datetime(2024, 1, 1, 12, 0, 0)

    def _request(self, username: str | None = "alice") -> SimpleNamespace:
        headers = {} if username is None else {"remote-user": username}
        return SimpleNamespace(
            app=SimpleNamespace(
                genai_manager=SimpleNamespace(
                    chat_client=self.client,
                    chat_model_override=lambda model: None,
                ),
                frigate_config=SimpleNamespace(
                    cameras={},
                    semantic_search=SimpleNamespace(enabled=False, model="other"),
                    classification=SimpleNamespace(custom={}),
                ),
            ),
            headers=headers,
        )

    def _complete(self, body: ChatCompletionRequest, username: str | None = "alice"):
        return asyncio.run(
            chat_completion(self._request(username), body, ["front_door"])
        )

    def _payload(self, response) -> dict:
        return json.loads(response.body.decode("utf-8"))

    def _restart(self) -> None:
        """Close the database and open the same file again, as a restart does."""
        self.db.close()
        self.db = SqliteDatabase(self.db_path)
        self.addCleanup(self.db.close)
        self.db.bind(
            [ChatConversation, ChatMessage, ChatTraceBlock, ChatPendingApproval]
        )

    def _approvals(self, conversation_id: str) -> list[ChatPendingApproval]:
        return list(
            ChatPendingApproval.select()
            .where(ChatPendingApproval.conversation_id == conversation_id)
            .order_by(ChatPendingApproval.created_at, ChatPendingApproval.id)
        )

    def _blocks(self, conversation_id: str) -> list[ChatTraceBlock]:
        return list(
            ChatTraceBlock.select()
            .where(ChatTraceBlock.conversation_id == conversation_id)
            .order_by(ChatTraceBlock.seq)
        )

    def _messages(self, conversation_id: str) -> list[ChatMessage]:
        return list(
            ChatMessage.select()
            .where(ChatMessage.conversation_id == conversation_id)
            .order_by(ChatMessage.seq)
        )

    def _pause_on(
        self, tool_name: str = "create_export", arguments: dict | None = None
    ) -> tuple[str, str]:
        """Run a turn that pauses on a write tool call and return its ids."""
        self.client.responses = [
            {
                "content": None,
                "finish_reason": "tool_calls",
                "tool_calls": [
                    {
                        "name": tool_name,
                        "arguments": arguments or {"camera": "front_door"},
                    }
                ],
            }
        ]

        response = self._complete(
            ChatCompletionRequest(message=WireMessage(role="user", content="do it"))
        )
        payload = self._payload(response)

        self.assertEqual(payload["finish_reason"], "approval_required")
        return payload["conversation_id"], payload["message"]["tool_calls"][0]["id"]

    def test_paused_approval_is_stored_for_the_conversation(self) -> None:
        conversation_id, call_id = self._pause_on()

        approvals = self._approvals(conversation_id)

        self.assertEqual(len(approvals), 1)
        approval = approvals[0]
        self.assertEqual(approval.call_id, call_id)
        self.assertEqual(approval.tool_name, "create_export")
        self.assertEqual(approval.arguments, {"camera": "front_door"})
        self.assertEqual(approval.status, "pending")
        self.assertIsNone(approval.decided_at)
        self.assertEqual(len(approval.run_id), 32)

    def test_pausing_again_does_not_duplicate_the_approval(self) -> None:
        conversation_id, call_id = self._pause_on()

        # The client asks again without deciding, so the same call pauses again.
        again = self._complete(ChatCompletionRequest(conversation_id=conversation_id))
        payload = self._payload(again)

        self.assertEqual(payload["finish_reason"], "approval_required")
        self.assertEqual(payload["message"]["tool_calls"][0]["id"], call_id)
        self.assertEqual(len(self._approvals(conversation_id)), 1)

    def test_pending_approval_survives_a_restart_and_resumes_the_same_run(self) -> None:
        conversation_id, call_id = self._pause_on()
        run_id = self._approvals(conversation_id)[0].run_id
        self.client.responses.append(
            {
                "content": None,
                "finish_reason": "tool_calls",
                "tool_calls": [
                    {
                        "name": "set_camera_state",
                        "arguments": {"camera": "front_door"},
                    }
                ],
            }
        )

        self._restart()

        reopened = self._payload(
            get_conversation(self._request(), conversation_id, ["front_door"])
        )
        self.assertEqual(
            [approval["call_id"] for approval in reopened["pending_approvals"]],
            [call_id],
        )
        self.assertEqual(reopened["pending_approvals"][0]["status"], "pending")
        self.assertEqual(reopened["pending_approvals"][0]["run_id"], run_id)

        execute = AsyncMock(return_value={"success": True, "export_id": "export-1"})
        with patch("myVision.api.chat._execute_tool_internal", execute):
            resumed = self._complete(
                ChatCompletionRequest(
                    conversation_id=conversation_id,
                    tool_decisions={call_id: "approve"},
                )
            )
        resumed_payload = self._payload(resumed)

        execute.assert_awaited_once()
        self.assertEqual(resumed_payload["finish_reason"], "approval_required")
        second_call_id = resumed_payload["message"]["tool_calls"][0]["id"]

        approvals = {
            approval.call_id: approval for approval in self._approvals(conversation_id)
        }
        self.assertEqual(approvals[call_id].status, "approved")
        self.assertIsNotNone(approvals[call_id].decided_at)
        # The resumed turn continues the run that paused instead of starting over
        self.assertEqual(approvals[second_call_id].run_id, run_id)
        self.assertEqual(approvals[second_call_id].status, "pending")

    def test_rejected_decision_is_recorded_and_runs_nothing(self) -> None:
        conversation_id, call_id = self._pause_on()
        self.client.responses.append({"content": "Understood", "finish_reason": "stop"})

        execute = AsyncMock(return_value={"success": True})
        with patch("myVision.api.chat._execute_tool_internal", execute):
            resumed = self._complete(
                ChatCompletionRequest(
                    conversation_id=conversation_id,
                    tool_decisions={call_id: "reject"},
                )
            )

        self.assertEqual(self._payload(resumed)["message"]["content"], "Understood")
        execute.assert_not_awaited()

        approval = self._approvals(conversation_id)[0]
        self.assertEqual(approval.status, "rejected")
        self.assertIsNotNone(approval.decided_at)
        # A call that never ran has no tool block
        self.assertEqual(self._blocks(conversation_id), [])

    def test_new_message_records_the_declined_approvals(self) -> None:
        conversation_id, _call_id = self._pause_on(tool_name="set_camera_state")
        self.client.responses.append({"content": "Understood", "finish_reason": "stop"})

        execute = AsyncMock(return_value={"success": True})
        with patch("myVision.api.chat._execute_tool_internal", execute):
            self._complete(
                ChatCompletionRequest(
                    conversation_id=conversation_id,
                    message=WireMessage(role="user", content="never mind"),
                )
            )

        execute.assert_not_awaited()
        approval = self._approvals(conversation_id)[0]
        self.assertEqual(approval.status, "rejected")
        self.assertIsNotNone(approval.decided_at)

    def test_tool_call_that_raises_is_recorded_as_failed(self) -> None:
        conversation_id, call_id = self._pause_on()
        self.client.responses.append({"content": "Sorry", "finish_reason": "stop"})

        execute = AsyncMock(side_effect=RuntimeError("camera offline"))
        with patch("myVision.api.chat._execute_tool_internal", execute):
            self._complete(
                ChatCompletionRequest(
                    conversation_id=conversation_id,
                    tool_decisions={call_id: "approve"},
                )
            )

        approval = self._approvals(conversation_id)[0]
        self.assertEqual(approval.status, "failed")
        self.assertIsNotNone(approval.decided_at)

        blocks = self._blocks(conversation_id)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].kind, "tool")
        self.assertEqual(blocks[0].status, "failed")
        self.assertIn("camera offline", blocks[0].content)
        self.assertIn("camera offline", blocks[0].meta["error"])
        self.assertIsInstance(blocks[0].meta["duration_ms"], int)

    def test_tool_call_that_returns_an_error_is_recorded_as_failed(self) -> None:
        conversation_id, call_id = self._pause_on()
        self.client.responses.append({"content": "Sorry", "finish_reason": "stop"})

        execute = AsyncMock(return_value={"error": "camera not found"})
        with patch("myVision.api.chat._execute_tool_internal", execute):
            self._complete(
                ChatCompletionRequest(
                    conversation_id=conversation_id,
                    tool_decisions={call_id: "approve"},
                )
            )

        self.assertEqual(self._approvals(conversation_id)[0].status, "failed")
        blocks = self._blocks(conversation_id)
        self.assertEqual(blocks[0].status, "failed")
        self.assertEqual(blocks[0].content, "camera not found")

    def test_thinking_and_tool_blocks_are_stored_with_their_message(self) -> None:
        self.client.responses = [
            {
                "content": None,
                "finish_reason": "tool_calls",
                "reasoning": "I should check the recap",
                "tool_calls": [
                    {"name": "get_recap", "arguments": {"camera": "front_door"}}
                ],
            },
            {
                "content": "All quiet",
                "finish_reason": "stop",
                "reasoning": "Nothing to add",
            },
        ]

        execute = AsyncMock(return_value={"events": []})
        with patch("myVision.api.chat._execute_tool_internal", execute):
            response = self._complete(
                ChatCompletionRequest(
                    message=WireMessage(role="user", content="what happened?")
                )
            )
        payload = self._payload(response)
        conversation_id = payload["conversation_id"]
        self.assertEqual(payload["message"]["content"], "All quiet")

        messages = self._messages(conversation_id)
        self.assertEqual(
            [message.role for message in messages],
            ["user", "assistant", "tool", "assistant"],
        )

        blocks = self._blocks(conversation_id)
        self.assertEqual(
            [(block.kind, block.status) for block in blocks],
            [("thought", "complete"), ("tool", "complete"), ("thought", "complete")],
        )
        # Thinking belongs to the message it was produced for, never to the answer
        self.assertEqual(blocks[0].content, "I should check the recap")
        self.assertEqual(blocks[0].message_id, messages[1].id)
        self.assertEqual(blocks[2].content, "Nothing to add")
        self.assertEqual(blocks[2].message_id, messages[3].id)
        self.assertNotIn("Nothing to add", payload["message"]["content"])

        tool_block = blocks[1]
        self.assertEqual(tool_block.title, "get_recap")
        self.assertEqual(tool_block.message_id, messages[1].id)
        self.assertEqual(tool_block.meta["call_id"], messages[1].tool_calls[0]["id"])
        self.assertEqual(tool_block.meta["arguments"], {"camera": "front_door"})
        self.assertIsInstance(tool_block.meta["duration_ms"], int)
        self.assertIsNotNone(tool_block.ended_at)

        self._restart()

        reopened = self._payload(
            get_conversation(self._request(), conversation_id, ["front_door"])
        )
        self.assertEqual(
            [block["id"] for block in reopened["trace_blocks"]],
            [block.id for block in blocks],
        )
        self.assertEqual(
            [block["kind"] for block in reopened["trace_blocks"]],
            ["thought", "tool", "thought"],
        )
        self.assertEqual(reopened["trace_blocks"][1]["title"], "get_recap")


if __name__ == "__main__":
    unittest.main()
