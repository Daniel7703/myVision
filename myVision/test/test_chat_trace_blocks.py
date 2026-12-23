"""Tests for the thinking block model and the block chunks of the chat stream."""

import asyncio
import json
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from myVision.api.chat import chat_completion
from myVision.api.defs.request.chat_body import ChatCompletionRequest
from myVision.api.defs.request.chat_body import (
    ChatMessage as WireMessage,
)
from myVision.genai.trace_blocks import (
    FALLBACK_BLOCK_KIND,
    TRACE_BLOCK_KINDS,
    TRACE_CHUNK_TYPES,
    TraceRecorder,
    new_block,
    trace_delta_chunk,
    trace_end_chunk,
    trace_start_chunk,
)
from myVision.models import (
    ChatConversation,
    ChatMessage,
    ChatPendingApproval,
    ChatTraceBlock,
)
from myVision.test.test_chat_conversations import ChatDatabaseTestCase

# The chunk types the chat stream already had. Adding block chunks must not
# change what these mean.
LEGACY_CHUNK_TYPES = (
    "messages",
    "content",
    "reasoning",
    "stats",
    "error",
    "approval_required",
    "done",
)

BLOCK_FIELDS = {
    "id",
    "kind",
    "status",
    "started_at",
    "ended_at",
    "parent_id",
    "title",
    "content",
    "meta",
}


class TestTraceBlockModel(unittest.TestCase):
    """The block model: required fields, optional nesting, degradation."""

    def test_block_has_the_required_fields(self) -> None:
        block = new_block("thought")

        self.assertEqual(len(block.id), 32)
        self.assertEqual(block.kind, "thought")
        self.assertEqual(block.status, "running")
        self.assertIsNotNone(block.started_at)
        self.assertIsNone(block.ended_at)

    def test_parent_and_title_are_optional_and_kept(self) -> None:
        parent = new_block("plan", title="Plan")
        child = new_block("step", title="Step 1", parent_id=parent.id)
        plain = new_block("thought")

        self.assertEqual(child.parent_id, parent.id)
        self.assertEqual(child.title, "Step 1")
        self.assertIsNone(plain.parent_id)
        self.assertIsNone(plain.title)

    def test_every_kind_of_the_fixed_set_is_accepted(self) -> None:
        for kind in TRACE_BLOCK_KINDS:
            self.assertEqual(new_block(kind).kind, kind)

    def test_unknown_kind_degrades_instead_of_raising(self) -> None:
        block = new_block("mystery")

        self.assertEqual(block.kind, FALLBACK_BLOCK_KIND)
        self.assertIn(block.kind, TRACE_BLOCK_KINDS)

    def test_unknown_status_degrades(self) -> None:
        recorder = TraceRecorder()
        block = recorder.start("thought")

        self.assertEqual(new_block("thought", status="mystery").status, "running")
        self.assertEqual(recorder.finish(block.id, status="mystery").status, "complete")

    def test_recorder_keeps_blocks_in_order_and_merges_meta(self) -> None:
        recorder = TraceRecorder()
        first = recorder.start("plan", title="Plan", meta={"steps": 2})
        second = recorder.start("step", parent_id=first.id)
        recorder.append(second.id, "checking ")
        recorder.append(second.id, "cameras")
        recorder.finish(second.id, meta={"duration_ms": 12})

        self.assertEqual(
            [block.id for block in recorder.blocks()], [first.id, second.id]
        )
        self.assertEqual(second.content, "checking cameras")
        self.assertEqual(second.meta, {"duration_ms": 12})
        self.assertEqual(second.status, "complete")
        self.assertIsNotNone(second.ended_at)


class TestTraceChunkShapes(unittest.TestCase):
    """The three additive chunks that carry blocks in the response stream."""

    def test_start_chunk_shape(self) -> None:
        block = new_block("thought", title="Thinking")
        chunk = trace_start_chunk(block)

        self.assertEqual(set(chunk), {"type", "block"})
        self.assertEqual(chunk["type"], "trace")
        self.assertEqual(set(chunk["block"]), BLOCK_FIELDS)
        self.assertEqual(chunk["block"]["id"], block.id)
        self.assertEqual(chunk["block"]["kind"], "thought")
        self.assertEqual(chunk["block"]["status"], "running")
        self.assertEqual(chunk["block"]["title"], "Thinking")
        self.assertIsInstance(chunk["block"]["started_at"], str)
        self.assertIsNone(chunk["block"]["ended_at"])

    def test_delta_chunk_shape(self) -> None:
        self.assertEqual(
            trace_delta_chunk("block-1", "hello"),
            {"type": "trace_delta", "block_id": "block-1", "delta": "hello"},
        )

    def test_end_chunk_shape(self) -> None:
        recorder = TraceRecorder()
        block = recorder.start("tool", title="search_objects")
        recorder.append(block.id, "done")
        recorder.finish(block.id, meta={"duration_ms": 5})
        chunk = trace_end_chunk(block)

        self.assertEqual(set(chunk), {"type", "block"})
        self.assertEqual(chunk["type"], "trace_end")
        self.assertEqual(chunk["block"]["status"], "complete")
        self.assertEqual(chunk["block"]["content"], "done")
        self.assertEqual(chunk["block"]["meta"], {"duration_ms": 5})
        self.assertIsInstance(chunk["block"]["ended_at"], str)

    def test_only_three_block_chunk_types_exist(self) -> None:
        self.assertEqual(TRACE_CHUNK_TYPES, ("trace", "trace_delta", "trace_end"))


class FakeStreamChatClient:
    """A chat client that replays canned stream events and records its calls."""

    def __init__(self, batches: list[list[tuple[str, Any]]]) -> None:
        self.batches = list(batches)
        self.calls: list[dict] = []

    async def chat_with_tools_stream(self, **kwargs):
        self.calls.append(
            {
                **kwargs,
                "messages": [dict(message) for message in kwargs.get("messages", [])],
            }
        )

        if not self.batches:
            raise AssertionError("chat client was called more often than expected")

        for event in self.batches.pop(0):
            yield event


class FakeReasoningChatClient:
    """A client without streaming that answers with a reasoning trace."""

    def chat_with_tools(self, **kwargs) -> dict:
        return {
            "content": "Hi",
            "reasoning": "Let me think.",
            "finish_reason": "stop",
        }


class FakeToolChatClient:
    """A client without streaming that replays canned responses in order."""

    def __init__(self, responses: list[dict]) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    def chat_with_tools(self, **kwargs) -> dict:
        self.calls.append(
            {
                **kwargs,
                "messages": [dict(message) for message in kwargs.get("messages", [])],
            }
        )

        if not self.responses:
            raise AssertionError("chat client was called more often than expected")

        return self.responses.pop(0)


class TestChatStreamTraceChunks(ChatDatabaseTestCase):
    """The chat response stream: block chunks added, existing chunks unchanged."""

    def setUp(self) -> None:
        super().setUp()
        self.migrate()
        self.db.bind(
            [ChatConversation, ChatMessage, ChatTraceBlock, ChatPendingApproval]
        )

    def _run(self, client, body: ChatCompletionRequest | None = None) -> list[dict]:
        async def is_disconnected() -> bool:
            return False

        request = SimpleNamespace(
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
            headers={"remote-user": "alice"},
            is_disconnected=is_disconnected,
        )
        response = asyncio.run(
            chat_completion(
                request,
                body
                or ChatCompletionRequest(
                    message=WireMessage(role="user", content="hello"), stream=True
                ),
                ["front_door"],
            )
        )

        async def drain() -> list[dict]:
            return [
                json.loads(raw.decode("utf-8")) async for raw in response.body_iterator
            ]

        return asyncio.run(drain())

    def _stream(
        self,
        batches: list[list[tuple[str, Any]]],
        *,
        execute: Any = None,
        body: ChatCompletionRequest | None = None,
    ) -> list[dict]:
        if execute is None:
            return self._run(FakeStreamChatClient(batches), body)

        with patch("myVision.api.chat._execute_tool_internal", execute):
            return self._run(FakeStreamChatClient(batches), body)

    @staticmethod
    def _blocks_of(chunks: list[dict], chunk_type: str) -> list[dict]:
        """Return the blocks carried by the given chunk type, in stream order."""
        return [chunk["block"] for chunk in chunks if chunk["type"] == chunk_type]

    @staticmethod
    def _two_rounds() -> list[list[tuple[str, Any]]]:
        """Two model calls: the first asks for a read tool, the second answers."""
        return [
            [
                ("reasoning_delta", "First round"),
                (
                    "message",
                    {
                        "content": None,
                        "finish_reason": "tool_calls",
                        "tool_calls": [{"name": "get_recap", "arguments": {}}],
                    },
                ),
            ],
            [
                ("reasoning_delta", "Second round"),
                ("content_delta", "Hi"),
                ("message", {"content": "Hi", "finish_reason": "stop"}),
            ],
        ]

    def test_reasoning_is_streamed_as_start_delta_and_end_chunks(self) -> None:
        chunks = self._stream(
            [
                [
                    ("reasoning_delta", "Let me "),
                    ("reasoning_delta", "think."),
                    ("content_delta", "Hi"),
                    ("message", {"content": "Hi", "finish_reason": "stop"}),
                ]
            ]
        )

        self.assertEqual(
            [chunk["type"] for chunk in chunks],
            [
                "conversation",
                "trace",
                "trace_delta",
                "reasoning",
                "trace_delta",
                "reasoning",
                "content",
                "trace_end",
                "messages",
                "done",
            ],
        )

        start, first_delta, second_delta, end = (
            chunks[1],
            chunks[2],
            chunks[4],
            chunks[7],
        )
        self.assertEqual(start["block"]["kind"], "thought")
        self.assertEqual(start["block"]["status"], "running")
        self.assertEqual(first_delta["block_id"], start["block"]["id"])
        self.assertEqual(first_delta["delta"], "Let me ")
        self.assertEqual(second_delta["block_id"], start["block"]["id"])
        self.assertEqual(second_delta["delta"], "think.")
        self.assertEqual(end["block"]["id"], start["block"]["id"])
        self.assertEqual(end["block"]["status"], "complete")
        self.assertEqual(end["block"]["content"], "Let me think.")
        self.assertIsNotNone(end["block"]["ended_at"])

    def test_a_turn_without_reasoning_emits_no_block_chunks(self) -> None:
        chunks = self._stream(
            [
                [
                    ("content_delta", "Hi"),
                    ("message", {"content": "Hi", "finish_reason": "stop"}),
                ]
            ]
        )

        types = [chunk["type"] for chunk in chunks]
        self.assertEqual(types, ["conversation", "content", "messages", "done"])
        self.assertFalse(set(types) & set(TRACE_CHUNK_TYPES))

    def test_existing_chunks_keep_their_shape(self) -> None:
        chunks = self._stream(
            [
                [
                    ("reasoning_delta", "thinking"),
                    ("stats", {"prompt_tokens": 7, "completion_tokens": 3}),
                    ("content_delta", "Hi"),
                    ("message", {"content": "Hi", "finish_reason": "stop"}),
                ]
            ]
        )

        by_type: dict[str, list[dict]] = {}
        for chunk in chunks:
            by_type.setdefault(chunk["type"], []).append(chunk)

        self.assertEqual(
            by_type["reasoning"], [{"type": "reasoning", "delta": "thinking"}]
        )
        self.assertEqual(by_type["content"], [{"type": "content", "delta": "Hi"}])
        self.assertEqual(
            by_type["stats"],
            [{"type": "stats", "prompt_tokens": 7, "completion_tokens": 3}],
        )
        self.assertEqual(by_type["done"], [{"type": "done"}])
        self.assertEqual(
            [message["role"] for message in by_type["messages"][0]["messages"]],
            ["system", "user", "assistant"],
        )
        self.assertLessEqual(
            set(by_type),
            set(LEGACY_CHUNK_TYPES) | {"conversation"} | set(TRACE_CHUNK_TYPES),
        )

    def test_a_failed_model_call_closes_the_block_as_failed(self) -> None:
        chunks = self._stream(
            [
                [
                    ("reasoning_delta", "thinking"),
                    ("message", {"finish_reason": "error"}),
                ]
            ]
        )

        self.assertEqual(
            [chunk["type"] for chunk in chunks],
            ["conversation", "trace", "trace_delta", "reasoning", "trace_end", "error"],
        )
        self.assertEqual(chunks[4]["block"]["status"], "failed")
        self.assertEqual(
            chunks[5],
            {
                "type": "error",
                "error": "An error occurred while processing your request.",
            },
        )

    def test_blocks_are_stored_with_the_message_they_belong_to(self) -> None:
        chunks = self._stream(
            [
                [
                    ("reasoning_delta", "Let me think."),
                    ("message", {"content": "Hi", "finish_reason": "stop"}),
                ]
            ]
        )

        conversation_id = chunks[0]["conversation_id"]
        stored = list(
            ChatTraceBlock.select().where(
                ChatTraceBlock.conversation_id == conversation_id
            )
        )

        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0].kind, "thought")
        self.assertEqual(stored[0].content, "Let me think.")
        self.assertIsNotNone(stored[0].message_id)

    def test_a_client_without_streaming_still_emits_block_chunks(self) -> None:
        chunks = self._run(FakeReasoningChatClient())

        self.assertEqual(
            [chunk["type"] for chunk in chunks],
            [
                "conversation",
                "messages",
                "trace",
                "reasoning",
                "trace_delta",
                "trace_end",
                "content",
                "done",
            ],
        )
        self.assertEqual(chunks[2]["block"]["kind"], "thought")
        self.assertEqual(chunks[3], {"type": "reasoning", "delta": "Let me think."})
        self.assertEqual(chunks[4]["delta"], "Let me think.")
        self.assertEqual(chunks[5]["block"]["status"], "complete")
        self.assertEqual(chunks[5]["block"]["content"], "Let me think.")

    def test_each_model_call_gets_its_own_thinking_block(self) -> None:
        chunks = self._stream(
            self._two_rounds(), execute=AsyncMock(return_value={"events": []})
        )

        thoughts = [
            block
            for block in self._blocks_of(chunks, "trace")
            if block["kind"] == "thought"
        ]
        closed = [
            block
            for block in self._blocks_of(chunks, "trace_end")
            if block["kind"] == "thought"
        ]

        self.assertEqual(len(thoughts), 2)
        self.assertNotEqual(thoughts[0]["id"], thoughts[1]["id"])
        self.assertEqual([block["id"] for block in closed], [b["id"] for b in thoughts])
        self.assertEqual(
            [block["content"] for block in closed], ["First round", "Second round"]
        )
        self.assertEqual(
            [block["status"] for block in closed], ["complete", "complete"]
        )

        # Every delta belongs to the block of the call that produced it.
        deltas: dict[str, str] = {}
        for chunk in chunks:
            if chunk["type"] == "trace_delta":
                deltas[chunk["block_id"]] = (
                    deltas.get(chunk["block_id"], "") + chunk["delta"]
                )

        self.assertEqual(
            deltas,
            {
                thoughts[0]["id"]: "First round",
                thoughts[1]["id"]: "Second round",
            },
        )

        conversation_id = chunks[0]["conversation_id"]
        stored = list(
            ChatTraceBlock.select()
            .where(ChatTraceBlock.conversation_id == conversation_id)
            .order_by(ChatTraceBlock.seq)
        )

        self.assertEqual(
            [block.kind for block in stored], ["thought", "tool", "thought"]
        )
        self.assertEqual(
            [block.content for block in stored if block.kind == "thought"],
            ["First round", "Second round"],
        )

    def test_tool_block_is_running_then_completes_with_a_duration(self) -> None:
        chunks = self._stream(
            self._two_rounds(), execute=AsyncMock(return_value={"events": []})
        )

        started = next(
            block
            for block in self._blocks_of(chunks, "trace")
            if block["kind"] == "tool"
        )
        ended = next(
            block
            for block in self._blocks_of(chunks, "trace_end")
            if block["kind"] == "tool"
        )

        self.assertEqual(started["status"], "running")
        self.assertIsNone(started["ended_at"])
        self.assertEqual(started["title"], "get_recap")
        self.assertEqual(ended["id"], started["id"])
        self.assertEqual(ended["status"], "complete")
        self.assertIsNotNone(ended["ended_at"])
        self.assertIsInstance(ended["meta"]["duration_ms"], int)
        self.assertGreaterEqual(ended["meta"]["duration_ms"], 0)

        # The block opens and closes before the tool result reaches the chain.
        start_index = next(
            index
            for index, chunk in enumerate(chunks)
            if chunk["type"] == "trace" and chunk["block"]["kind"] == "tool"
        )
        end_index = next(
            index
            for index, chunk in enumerate(chunks)
            if chunk["type"] == "trace_end" and chunk["block"]["kind"] == "tool"
        )
        result_index = next(
            index
            for index, chunk in enumerate(chunks)
            if chunk["type"] == "messages"
            and any(message.get("role") == "tool" for message in chunk["messages"])
        )

        self.assertLess(start_index, end_index)
        self.assertLess(end_index, result_index)
        self.assertEqual(
            [chunk["type"] for chunk in chunks],
            [
                "conversation",
                "trace",
                "trace_delta",
                "reasoning",
                "trace_end",
                "trace",
                "trace_end",
                "messages",
                "trace",
                "trace_delta",
                "reasoning",
                "content",
                "trace_end",
                "messages",
                "done",
            ],
        )

    def test_tool_block_fails_with_a_readable_error_when_the_tool_raises(self) -> None:
        chunks = self._stream(
            self._two_rounds(),
            execute=AsyncMock(side_effect=RuntimeError("camera offline")),
        )

        ended = next(
            block
            for block in self._blocks_of(chunks, "trace_end")
            if block["kind"] == "tool"
        )

        self.assertEqual(ended["status"], "failed")
        self.assertIn("camera offline", ended["content"])
        self.assertIn("camera offline", ended["meta"]["error"])
        self.assertIsInstance(ended["meta"]["duration_ms"], int)

    def test_tool_block_fails_when_the_tool_returns_an_error(self) -> None:
        chunks = self._stream(
            self._two_rounds(),
            execute=AsyncMock(return_value={"error": "camera not found"}),
        )

        ended = next(
            block
            for block in self._blocks_of(chunks, "trace_end")
            if block["kind"] == "tool"
        )

        self.assertEqual(ended["status"], "failed")
        self.assertEqual(ended["content"], "camera not found")
        self.assertEqual(ended["meta"]["error"], "camera not found")
        self.assertIsInstance(ended["meta"]["duration_ms"], int)

    def test_a_rejected_call_produces_no_tool_block(self) -> None:
        execute = AsyncMock(return_value={"id": "export-1"})
        paused = self._stream(
            [
                [
                    (
                        "message",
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
                    )
                ]
            ],
            execute=execute,
        )
        approval = next(
            chunk for chunk in paused if chunk["type"] == "approval_required"
        )
        call_id = approval["tool_calls"][0]["id"]
        conversation_id = paused[0]["conversation_id"]
        self.assertEqual(execute.await_count, 0)

        chunks = self._stream(
            [
                [
                    ("content_delta", "Skipped"),
                    ("message", {"content": "Skipped", "finish_reason": "stop"}),
                ]
            ],
            execute=execute,
            body=ChatCompletionRequest(
                conversation_id=conversation_id,
                tool_decisions={call_id: "reject"},
                stream=True,
            ),
        )

        self.assertEqual(execute.await_count, 0)
        tool_blocks = [
            chunk["block"]
            for chunk in chunks
            if chunk["type"] in ("trace", "trace_end")
            and chunk["block"]["kind"] == "tool"
        ]
        self.assertEqual(tool_blocks, [])
        # The declined call still gets a result so the transcript stays valid.
        self.assertTrue(
            any(
                message.get("role") == "tool"
                for chunk in chunks
                if chunk["type"] == "messages"
                for message in chunk["messages"]
            )
        )

        stored = list(
            ChatTraceBlock.select().where(
                ChatTraceBlock.conversation_id == conversation_id
            )
        )
        self.assertNotIn("tool", [block.kind for block in stored])

    def test_a_client_without_streaming_replays_every_block_of_the_run(self) -> None:
        client = FakeToolChatClient(
            [
                {
                    "content": None,
                    "reasoning": "First round",
                    "finish_reason": "tool_calls",
                    "tool_calls": [{"name": "get_recap", "arguments": {}}],
                },
                {
                    "content": "Hi",
                    "reasoning": "Second round",
                    "finish_reason": "stop",
                },
            ]
        )

        with patch(
            "myVision.api.chat._execute_tool_internal",
            AsyncMock(return_value={"events": []}),
        ):
            chunks = self._run(client)

        self.assertEqual(
            [block["kind"] for block in self._blocks_of(chunks, "trace")],
            ["thought", "tool", "thought"],
        )

        thoughts = [
            block
            for block in self._blocks_of(chunks, "trace_end")
            if block["kind"] == "thought"
        ]
        tool = next(
            block
            for block in self._blocks_of(chunks, "trace_end")
            if block["kind"] == "tool"
        )

        self.assertEqual(
            [block["content"] for block in thoughts], ["First round", "Second round"]
        )
        self.assertNotEqual(thoughts[0]["id"], thoughts[1]["id"])
        self.assertEqual(tool["status"], "complete")
        self.assertIsInstance(tool["meta"]["duration_ms"], int)
        self.assertEqual(
            [chunk["delta"] for chunk in chunks if chunk["type"] == "reasoning"],
            ["First round", "Second round"],
        )
