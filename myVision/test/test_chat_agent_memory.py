"""Tests for the agent memory store and the memory tools exposed over MCP."""

import logging
import os
import tempfile
import unittest
from types import SimpleNamespace

import numpy as np
import sqlite_vec
from fastapi.testclient import TestClient
from joserfc.jwk import OctKey

from myVision.api.agent_memory_tools import (
    DELETE_MEMORY,
    RECALL_MEMORY,
    SAVE_MEMORY,
    build_memory_tools,
)
from myVision.api.agent_tokens import FULL_MODE, READONLY_MODE, create_run_token
from myVision.api.mcp_server import MCP_PATH, create_mcp_app
from myVision.config.classification import SemanticSearchModelEnum
from myVision.db.sqlitevecq import SqliteVecQueueDatabase
from myVision.genai.agent_memory import (
    MEMORY_MAX_CONTENT_LENGTH,
    MEMORY_TABLE,
    MEMORY_VEC_TABLE,
    AgentMemoryError,
    AgentMemoryStore,
    ensure_memory_tables,
    read_memory_dimensions,
)

SECRET = OctKey.import_key(b"a" * 64)
DIMENSIONS = 8

# each keyword lands on its own axis, so two different keywords are orthogonal
# and a query on an unused axis matches nothing
KEYWORD_AXES = {"dog": 0, "cat": 1, "camera": 2, "truck": 3}


class FakeEmbedder:
    """Deterministic embeddings: one axis per keyword, the last axis otherwise."""

    def __init__(self, dimensions: int = DIMENSIONS) -> None:
        self.dimensions = dimensions
        self.texts: list[str] = []

    def embed(self, texts=None, images=None):
        self.texts.extend(texts or [])
        vectors = []

        for text in texts or []:
            vector = [0.0] * self.dimensions
            matched = False

            for word, axis in KEYWORD_AXES.items():
                if axis < self.dimensions and word in text.lower():
                    vector[axis] = 1.0
                    matched = True

            if not matched:
                vector[self.dimensions - 1] = 1.0

            vectors.append(np.array(vector, dtype=np.float32))

        return vectors


class MemoryTestCase(unittest.TestCase):
    """A real sqlite-vec database in a temporary directory."""

    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        # autostart is off so the writer thread only connects after the path is
        # set, otherwise it races the assignment and loads the container path
        self.db = SqliteVecQueueDatabase(
            os.path.join(self._tempdir.name, "myVision.db"),
            load_vec_extension=True,
            autostart=False,
        )
        # the container path is not available to tests, use the bundled extension
        self.db.sqlite_vec_path = sqlite_vec.loadable_path()
        self.db.start()
        self.addCleanup(self.db.close)
        self.addCleanup(self.db.stop)
        self.embedder = FakeEmbedder()
        self.store = AgentMemoryStore(self.db, self.embedder)
        # the tables exist up front so a rejected write can be checked for real
        ensure_memory_tables(self.db, DIMENSIONS)

    def rows(self, sql: str, params=None) -> list[tuple]:
        return list(self.db.execute_sql(sql, params or []).fetchall())

    def memory_count(self) -> int:
        return int(self.rows(f"SELECT count(*) FROM {MEMORY_TABLE}")[0][0])


class TestAgentMemoryStore(MemoryTestCase):
    def test_saved_memory_is_immediately_recallable(self):
        entry = self.store.save(
            user="alice", conversation_id="conv-1", content="The neighbor has a dog"
        )

        entries = self.store.recall(user="alice", conversation_id="conv-1", query="dog")

        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].id, entry.id)
        self.assertEqual(entries[0].content, "The neighbor has a dog")
        self.assertEqual(entries[0].similarity, 1.0)

    def test_unrelated_query_returns_an_empty_list(self):
        self.store.save(user="alice", conversation_id="conv-1", content="a dog")

        self.assertEqual(
            self.store.recall(user="alice", conversation_id="conv-1", query="truck"),
            [],
        )

    def test_recall_of_an_empty_store_returns_an_empty_list(self):
        self.assertEqual(
            self.store.recall(user="alice", conversation_id="conv-1", query="dog"),
            [],
        )

    def test_empty_content_is_rejected_and_nothing_is_written(self):
        for content in ("", "   ", None, 5):
            with self.subTest(content=content):
                with self.assertRaises(AgentMemoryError):
                    self.store.save(
                        user="alice", conversation_id="conv-1", content=content
                    )

        self.assertEqual(self.memory_count(), 0)

    def test_too_long_content_is_rejected_and_nothing_is_written(self):
        with self.assertRaises(AgentMemoryError) as caught:
            self.store.save(
                user="alice",
                conversation_id="conv-1",
                content="dog " * MEMORY_MAX_CONTENT_LENGTH,
            )

        self.assertIn(str(MEMORY_MAX_CONTENT_LENGTH), str(caught.exception))
        self.assertEqual(self.memory_count(), 0)

    def test_content_at_the_limit_is_accepted(self):
        entry = self.store.save(
            user="alice",
            conversation_id="conv-1",
            content="dog" + "x" * (MEMORY_MAX_CONTENT_LENGTH - 3),
        )

        self.assertEqual(len(entry.content), MEMORY_MAX_CONTENT_LENGTH)

    def test_empty_query_is_rejected(self):
        for query in ("", "  ", None):
            with self.subTest(query=query):
                with self.assertRaises(AgentMemoryError):
                    self.store.recall(
                        user="alice", conversation_id="conv-1", query=query
                    )

    def test_memories_are_isolated_per_user(self):
        self.store.save(user="alice", conversation_id="conv-1", content="a dog")

        self.assertEqual(
            self.store.recall(user="bob", conversation_id="conv-1", query="dog"),
            [],
        )

    def test_memories_are_isolated_per_conversation(self):
        self.store.save(user="alice", conversation_id="conv-1", content="a dog")

        self.assertEqual(
            self.store.recall(user="alice", conversation_id="conv-2", query="dog"),
            [],
        )

    def test_dimension_mismatch_is_refused_instead_of_written(self):
        self.store.save(user="alice", conversation_id="conv-1", content="a dog")
        self.assertEqual(read_memory_dimensions(self.db), DIMENSIONS)

        narrower = AgentMemoryStore(self.db, FakeEmbedder(dimensions=4))

        with self.assertRaises(AgentMemoryError) as caught:
            narrower.save(user="alice", conversation_id="conv-1", content="a cat")

        self.assertIn("4-dimensional", str(caught.exception))

        with self.assertRaises(AgentMemoryError):
            narrower.recall(user="alice", conversation_id="conv-1", query="a cat")

        self.assertEqual(self.memory_count(), 1)

    def test_ensure_memory_tables_refuses_another_dimension(self):
        ensure_memory_tables(self.db, DIMENSIONS)
        ensure_memory_tables(self.db, DIMENSIONS)

        with self.assertRaises(AgentMemoryError):
            ensure_memory_tables(self.db, DIMENSIONS + 1)

    def test_ensure_memory_tables_refuses_an_empty_vector(self):
        with self.assertRaises(AgentMemoryError):
            ensure_memory_tables(self.db, 0)

    def test_memories_are_refused_without_the_vec_extension(self):
        self.db.load_vec_extension = False

        with self.assertRaises(AgentMemoryError) as caught:
            self.store.save(user="alice", conversation_id="conv-1", content="a dog")

        self.assertIn("sqlite-vec", str(caught.exception))

    def test_embeddings_without_a_vector_are_refused(self):
        class EmptyEmbedder:
            def embed(self, texts=None, images=None):
                return []

        store = AgentMemoryStore(self.db, EmptyEmbedder())

        with self.assertRaises(AgentMemoryError):
            store.save(user="alice", conversation_id="conv-1", content="a dog")

    def test_delete_removes_the_memory(self):
        entry = self.store.save(user="alice", conversation_id="conv-1", content="a dog")

        self.assertTrue(
            self.store.delete(
                user="alice", conversation_id="conv-1", memory_id=entry.id
            )
        )
        self.assertEqual(
            self.store.recall(user="alice", conversation_id="conv-1", query="dog"),
            [],
        )
        self.assertEqual(self.memory_count(), 0)
        self.assertEqual(self.rows(f"SELECT count(*) FROM {MEMORY_VEC_TABLE}")[0][0], 0)

    def test_cannot_delete_another_users_memory(self):
        entry = self.store.save(user="alice", conversation_id="conv-1", content="a dog")

        self.assertFalse(
            self.store.delete(user="bob", conversation_id="conv-1", memory_id=entry.id)
        )
        self.assertEqual(
            len(self.store.recall(user="alice", conversation_id="conv-1", query="dog")),
            1,
        )

    def test_cannot_delete_a_memory_of_another_conversation(self):
        entry = self.store.save(user="alice", conversation_id="conv-1", content="a dog")

        self.assertFalse(
            self.store.delete(
                user="alice", conversation_id="conv-2", memory_id=entry.id
            )
        )
        self.assertEqual(self.memory_count(), 1)

    def test_deleting_an_unknown_memory_reports_false(self):
        self.assertFalse(
            self.store.delete(user="alice", conversation_id="conv-1", memory_id="nope")
        )
        self.assertFalse(
            self.store.delete(user="alice", conversation_id="conv-1", memory_id=None)
        )

    def test_clear_only_removes_the_current_conversation(self):
        self.store.save(user="alice", conversation_id="conv-1", content="a dog")
        self.store.save(user="alice", conversation_id="conv-1", content="a cat")
        self.store.save(user="alice", conversation_id="conv-2", content="a truck")
        self.store.save(user="bob", conversation_id="conv-1", content="a dog")

        self.assertEqual(self.store.clear(user="alice", conversation_id="conv-1"), 2)
        self.assertEqual(self.memory_count(), 2)
        self.assertEqual(
            len(
                self.store.recall(user="alice", conversation_id="conv-2", query="truck")
            ),
            1,
        )
        self.assertEqual(
            len(self.store.recall(user="bob", conversation_id="conv-1", query="dog")), 1
        )

    def test_clear_of_an_empty_conversation_reports_zero(self):
        self.assertEqual(self.store.clear(user="alice", conversation_id="conv-1"), 0)

    def test_limit_is_clamped_and_validated(self):
        for index in range(3):
            self.store.save(
                user="alice", conversation_id="conv-1", content=f"dog {index}"
            )

        self.assertEqual(
            len(
                self.store.recall(
                    user="alice", conversation_id="conv-1", query="dog", limit=2
                )
            ),
            2,
        )
        self.assertEqual(
            len(
                self.store.recall(
                    user="alice", conversation_id="conv-1", query="dog", limit=1000
                )
            ),
            3,
        )

        for limit in ("two", True, 1.5):
            with self.subTest(limit=limit):
                with self.assertRaises(AgentMemoryError):
                    self.store.recall(
                        user="alice", conversation_id="conv-1", query="dog", limit=limit
                    )

    def test_memory_writes_leave_other_tables_alone(self):
        self.db.execute_write("CREATE TABLE event (id TEXT PRIMARY KEY, label TEXT)")
        self.db.execute_write("INSERT INTO event(id, label) VALUES ('e1', 'person')")

        entry = self.store.save(user="alice", conversation_id="conv-1", content="a dog")
        self.store.delete(user="alice", conversation_id="conv-1", memory_id=entry.id)
        self.store.clear(user="alice", conversation_id="conv-1")

        self.assertEqual(self.rows("SELECT id, label FROM event"), [("e1", "person")])

    def test_logs_never_contain_the_memory_content(self):
        with self.assertLogs(
            "myVision.genai.agent_memory", level=logging.DEBUG
        ) as logs:
            entry = self.store.save(
                user="alice",
                conversation_id="conv-1",
                content="the secret dog is called Rex",
            )
            self.store.recall(user="alice", conversation_id="conv-1", query="dog")
            self.store.delete(
                user="alice", conversation_id="conv-1", memory_id=entry.id
            )

        joined = "\n".join(logs.output)
        self.assertIn(entry.id, joined)
        self.assertNotIn("Rex", joined)
        self.assertNotIn("the secret dog", joined)


def _frigate_app() -> SimpleNamespace:
    return SimpleNamespace(
        frigate_config=SimpleNamespace(
            semantic_search=SimpleNamespace(
                enabled=False, model=SemanticSearchModelEnum.jinav2
            ),
            classification=SimpleNamespace(custom={}),
            networking=SimpleNamespace(listen=SimpleNamespace(internal_port=5000)),
        )
    )


class TestMemoryTools(MemoryTestCase):
    """The memory tools as a harness reaches them over MCP."""

    def setUp(self) -> None:
        super().setUp()
        self.client = TestClient(
            create_mcp_app(_frigate_app(), SECRET, memory_store=self.store)
        )

    def token(
        self,
        *,
        user: str = "alice",
        mode: str = READONLY_MODE,
        conversation_id: str | None = "conv-1",
    ) -> str:
        return create_run_token(
            SECRET,
            run_id="run-1",
            user=user,
            role="admin",
            cameras=("front",),
            mode=mode,
            conversation_id=conversation_id,
        )

    def rpc(self, method: str, params: dict | None = None, *, token: str | None = None):
        body: dict = {"jsonrpc": "2.0", "id": 1, "method": method}

        if params is not None:
            body["params"] = params

        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return self.client.post(MCP_PATH, json=body, headers=headers)

    def call(self, name: str, arguments: dict | None = None, **kwargs):
        return self.rpc(
            "tools/call", {"name": name, "arguments": arguments or {}}, **kwargs
        )

    def payload(self, response) -> dict:
        import json

        result = response.json()
        self.assertNotIn("error", result, result)
        return json.loads(result["result"]["content"][0]["text"])

    def tool_names(self, mode: str) -> list[str]:
        response = self.rpc("tools/list", token=self.token(mode=mode))
        return [tool["name"] for tool in response.json()["result"]["tools"]]

    def test_memory_tools_are_exposed_in_both_modes(self):
        for mode in (READONLY_MODE, FULL_MODE):
            with self.subTest(mode=mode):
                names = self.tool_names(mode)
                self.assertIn(RECALL_MEMORY, names)
                self.assertIn(SAVE_MEMORY, names)
                self.assertIn(DELETE_MEMORY, names)

    def test_memory_tools_are_built_for_a_store(self):
        names = [tool.name for tool in build_memory_tools(self.store)]

        self.assertEqual(names, [RECALL_MEMORY, SAVE_MEMORY, DELETE_MEMORY])

    def test_save_then_recall_over_mcp(self):
        saved = self.payload(
            self.call(
                SAVE_MEMORY,
                {"content": "The neighbor has a dog"},
                token=self.token(),
            )
        )
        self.assertTrue(saved["saved"])

        recalled = self.payload(
            self.call(RECALL_MEMORY, {"query": "dog"}, token=self.token())
        )

        self.assertEqual(len(recalled["memories"]), 1)
        self.assertEqual(recalled["memories"][0]["id"], saved["id"])
        self.assertEqual(recalled["memories"][0]["content"], "The neighbor has a dog")
        self.assertEqual(recalled["memories"][0]["similarity"], 1.0)

    def test_recall_without_a_match_is_an_empty_result_not_an_error(self):
        self.call(SAVE_MEMORY, {"content": "a dog"}, token=self.token())

        response = self.call(RECALL_MEMORY, {"query": "truck"}, token=self.token())

        self.assertFalse(response.json()["result"]["isError"])
        self.assertEqual(self.payload(response), {"memories": []})

    def test_empty_content_returns_a_readable_error(self):
        response = self.call(SAVE_MEMORY, {"content": "   "}, token=self.token())

        self.assertTrue(response.json()["result"]["isError"])
        self.assertIn("empty", self.payload(response)["error"])
        self.assertEqual(self.memory_count(), 0)

    def test_too_long_content_returns_a_readable_error(self):
        response = self.call(
            SAVE_MEMORY,
            {"content": "dog" * MEMORY_MAX_CONTENT_LENGTH},
            token=self.token(),
        )

        self.assertTrue(response.json()["result"]["isError"])
        self.assertIn(str(MEMORY_MAX_CONTENT_LENGTH), self.payload(response)["error"])
        self.assertEqual(self.memory_count(), 0)

    def test_missing_token_is_rejected(self):
        response = self.call(RECALL_MEMORY, {"query": "dog"})

        self.assertEqual(response.status_code, 401)
        self.assertIn("run token", response.json()["error"]["message"])

    def test_run_without_a_conversation_cannot_use_memories(self):
        token = self.token(conversation_id=None)

        response = self.call(SAVE_MEMORY, {"content": "a dog"}, token=token)

        self.assertTrue(response.json()["result"]["isError"])
        self.assertIn("conversation", self.payload(response)["error"])
        self.assertEqual(self.memory_count(), 0)

    def test_memories_do_not_leak_between_users(self):
        self.call(SAVE_MEMORY, {"content": "a dog"}, token=self.token(user="alice"))

        recalled = self.payload(
            self.call(RECALL_MEMORY, {"query": "dog"}, token=self.token(user="bob"))
        )

        self.assertEqual(recalled, {"memories": []})

    def test_memories_do_not_leak_between_conversations(self):
        self.call(SAVE_MEMORY, {"content": "a dog"}, token=self.token())

        recalled = self.payload(
            self.call(
                RECALL_MEMORY,
                {"query": "dog"},
                token=self.token(conversation_id="conv-2"),
            )
        )

        self.assertEqual(recalled, {"memories": []})

    def test_delete_over_mcp_removes_the_memory(self):
        saved = self.payload(
            self.call(SAVE_MEMORY, {"content": "a dog"}, token=self.token())
        )

        deleted = self.payload(
            self.call(DELETE_MEMORY, {"memory_id": saved["id"]}, token=self.token())
        )

        self.assertEqual(deleted, {"deleted": 1, "id": saved["id"]})
        self.assertEqual(
            self.payload(
                self.call(RECALL_MEMORY, {"query": "dog"}, token=self.token())
            ),
            {"memories": []},
        )

    def test_cannot_delete_another_users_memory_over_mcp(self):
        saved = self.payload(
            self.call(SAVE_MEMORY, {"content": "a dog"}, token=self.token(user="alice"))
        )

        response = self.call(
            DELETE_MEMORY,
            {"memory_id": saved["id"]},
            token=self.token(user="bob"),
        )

        self.assertTrue(response.json()["result"]["isError"])
        self.assertIn("belongs", self.payload(response)["error"])

        recalled = self.payload(
            self.call(RECALL_MEMORY, {"query": "dog"}, token=self.token(user="alice"))
        )
        self.assertEqual(len(recalled["memories"]), 1)

    def test_delete_without_an_id_clears_the_conversation(self):
        self.call(SAVE_MEMORY, {"content": "a dog"}, token=self.token())
        self.call(SAVE_MEMORY, {"content": "a cat"}, token=self.token())

        cleared = self.payload(self.call(DELETE_MEMORY, {}, token=self.token()))

        self.assertEqual(cleared, {"deleted": 2})
        self.assertEqual(self.memory_count(), 0)

    def test_tool_logs_never_contain_content_or_the_token(self):
        token = self.token()

        with self.assertLogs(
            "myVision.api.agent_memory_tools", level=logging.DEBUG
        ) as tool_logs:
            self.call(
                SAVE_MEMORY, {"content": "the secret dog is called Rex"}, token=token
            )

        joined = "\n".join(tool_logs.output)
        self.assertNotIn("Rex", joined)
        self.assertNotIn("the secret dog", joined)
        self.assertNotIn(token, joined)


if __name__ == "__main__":
    unittest.main()
