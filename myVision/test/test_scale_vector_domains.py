"""Tests for isolated trigger, face identity, and agent memory vector domains."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from myVision.scale.local_state import LocalStateStore
from myVision.scale.vector import ModelVersion
from myVision.scale.vector_domains import (
    AGENT_MEMORY_MAX_CONTENT_LENGTH,
    AGENT_MEMORY_NAMESPACE,
    EVENT_VECTOR_NAMESPACE,
    FACE_IDENTITY_MANIFEST_NAME,
    FACE_IDENTITY_NAMESPACE,
    TRIGGER_VECTOR_NAMESPACE,
    EdgeTriggerConfigCache,
    EdgeTriggerEvaluator,
    FaceIdentityDirectory,
    InvalidVectorDomainError,
    NamespacedAgentMemoryStore,
    StaleTriggerVectorConfigError,
    TriggerVector,
    TriggerVectorConfig,
    TriggerVectorConfigConflictError,
    TriggerVectorConfigPublisher,
    VectorDomainClosedError,
    VectorDomainDimensionError,
    build_trigger_vectors,
    validate_agent_memory_namespace,
)
from myVision.scale.vector_store import SqliteVectorStore

MODEL = ModelVersion("embed", "1", 3, "prep-1")
OTHER_MODEL_SAME_DIMS = ModelVersion("embed", "2", 3, "prep-1")
OTHER_MODEL_DIMS = ModelVersion("embed", "1", 4, "prep-1")


def _trigger_vectors() -> tuple[TriggerVector, ...]:
    return (
        TriggerVector(
            name="car-thumb",
            trigger_type="thumbnail",
            embedding=(0.0, 1.0, 0.0),
            threshold=0.8,
            data="car",
            actions=("attribute",),
        ),
        TriggerVector(
            name="person-desc",
            trigger_type="description",
            embedding=(1.0, 0.0, 0.0),
            threshold=0.8,
            data="person description",
            friendly_name="Person",
            actions=("sub_label",),
        ),
        TriggerVector(
            name="disabled",
            trigger_type="description",
            embedding=(0.0, 0.0, 1.0),
            enabled=False,
        ),
    )


class TestTriggerVectorDomain(unittest.TestCase):
    def test_versioned_config_sync_persists_and_evaluates_offline(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "local-state.sqlite3"
            publisher = TriggerVectorConfigPublisher()
            self.assertEqual(publisher.namespace, TRIGGER_VECTOR_NAMESPACE)
            config = publisher.create_config("front", MODEL, _trigger_vectors())
            self.assertEqual(config.version, 1)
            self.assertEqual(
                [trigger.name for trigger in config.triggers],
                ["car-thumb", "disabled", "person-desc"],
            )
            self.assertEqual(
                [trigger.name for trigger in config.enabled_triggers],
                ["car-thumb", "person-desc"],
            )
            self.assertIs(publisher.current_config("front"), config)
            self.assertEqual(publisher.list_configs(), (config,))

            state_store = LocalStateStore(state_path)
            cache = EdgeTriggerConfigCache(state_store=state_store)
            self.assertEqual(cache.namespace, TRIGGER_VECTOR_NAMESPACE)
            first_apply = cache.apply_payload(config.to_payload())
            self.assertTrue(first_apply.applied)
            self.assertEqual(first_apply.status, "applied")
            self.assertIsNone(first_apply.previous_version)
            duplicate = cache.apply_config(config)
            self.assertTrue(duplicate.duplicate)
            self.assertEqual(duplicate.status, "duplicate")
            self.assertEqual(duplicate.previous_version, 1)
            self.assertEqual(duplicate.to_dict()["status"], "duplicate")
            state_store.close()

            reopened_state = LocalStateStore(state_path)
            self.addCleanup(reopened_state.close)
            reopened_cache = EdgeTriggerConfigCache(state_store=reopened_state)
            reloaded = reopened_cache.get_config("front")
            self.assertEqual(reloaded, config)

            evaluator = EdgeTriggerEvaluator(reopened_cache)
            self.assertEqual(evaluator.namespace, TRIGGER_VECTOR_NAMESPACE)
            matches = evaluator.evaluate(
                "front",
                thumbnail_embedding=(0.0, 1.0, 0.0),
                description_embedding=(1.0, 0.0, 0.0),
                model=MODEL,
            )
            self.assertEqual(
                [match.name for match in matches],
                ["car-thumb", "person-desc"],
            )
            self.assertAlmostEqual(matches[0].score, 1.0)
            self.assertEqual(matches[1].actions, ("sub_label",))
            self.assertEqual(matches[1].to_dict()["friendly_name"], "Person")
            thumbnail_only = evaluator.evaluate(
                "front", thumbnail_embedding=(0.0, 1.0, 0.0)
            )
            self.assertEqual([match.name for match in thumbnail_only], ["car-thumb"])
            below_threshold = evaluator.evaluate(
                "front", thumbnail_embedding=(1.0, 0.0, 0.0)
            )
            self.assertEqual(below_threshold, ())
            self.assertEqual(evaluator.evaluate("missing"), ())

            with self.assertRaises(InvalidVectorDomainError):
                evaluator.evaluate(
                    "front",
                    thumbnail_embedding=(1.0, 0.0, 0.0),
                    model=OTHER_MODEL_SAME_DIMS,
                )
            with self.assertRaises(VectorDomainDimensionError):
                evaluator.evaluate("front", thumbnail_embedding=(1.0, 0.0, 0.0, 0.0))

            second = publisher.create_config("front", MODEL, _trigger_vectors())
            self.assertEqual(second.version, 2)
            self.assertTrue(reopened_cache.apply_config(second).applied)
            with self.assertRaises(StaleTriggerVectorConfigError):
                reopened_cache.apply_config(config)
            conflict = TriggerVectorConfig(
                camera_id="front",
                model=MODEL,
                triggers=_trigger_vectors()[:1],
                version=2,
            )
            with self.assertRaises(TriggerVectorConfigConflictError):
                reopened_cache.apply_config(conflict)
            self.assertTrue(reopened_cache.remove_config("front"))
            self.assertIsNone(reopened_cache.get_config("front"))
            removed_reopen = EdgeTriggerConfigCache(state_store=reopened_state)
            self.assertIsNone(removed_reopen.get_config("front"))

    def test_build_trigger_vectors_and_payload_validation(self) -> None:
        triggers = {
            "person": {
                "type": "description",
                "data": "find person",
                "threshold": 0.7,
                "actions": ["sub_label"],
            },
            "party-thumb": {
                "type": "thumbnail",
                "data": "party",
            },
            "disabled": {
                "type": "thumbnail",
                "enabled": False,
            },
        }
        embeddings = {
            "person": (1.0, 2.0, 3.0),
            "party-thumb": (0.0, 1.0, 0.0),
        }
        vectors = build_trigger_vectors(MODEL, triggers, embeddings)
        self.assertEqual([vector.name for vector in vectors], ["party-thumb", "person"])
        config = TriggerVectorConfig(
            camera_id="front", model=MODEL, triggers=vectors, version=3
        )
        roundtrip = TriggerVectorConfig.from_payload(config.to_payload())
        self.assertEqual(roundtrip, config)
        self.assertTrue(config.etag.startswith("sha256:"))
        with self.assertRaises(InvalidVectorDomainError):
            TriggerVectorConfig.from_payload(
                {**config.to_payload(), "etag": "sha256:bad"}
            )
        with self.assertRaises(InvalidVectorDomainError):
            build_trigger_vectors(
                MODEL,
                {"missing": {"type": "description"}},
                {},
            )
        with self.assertRaises(VectorDomainDimensionError):
            build_trigger_vectors(
                MODEL,
                {"person": {"type": "description"}},
                {"person": (1.0, 0.0, 0.0, 0.0)},
            )
        with self.assertRaises(InvalidVectorDomainError):
            TriggerVector(
                name="bad",
                trigger_type="unknown",
                embedding=(1.0, 0.0, 0.0),
            )
        with self.assertRaises(InvalidVectorDomainError):
            TriggerVector(
                name="bad",
                trigger_type="description",
                embedding=(1.0, 0.0, 0.0),
                threshold=0.0,
            )
        with self.assertRaises(VectorDomainDimensionError):
            TriggerVectorConfig(
                camera_id="front",
                model=MODEL,
                triggers=(
                    TriggerVector("too-big", "description", (1.0, 2.0, 3.0, 4.0)),
                ),
            )
        with self.assertRaises(InvalidVectorDomainError):
            TriggerVectorConfig(
                camera_id="front",
                model=MODEL,
                triggers=(
                    TriggerVector("x", "description", (1.0, 0.0, 0.0)),
                    TriggerVector("x", "thumbnail", (0.0, 1.0, 0.0)),
                ),
            )
        with self.assertRaises(InvalidVectorDomainError):
            publisher = TriggerVectorConfigPublisher()
            publisher.create_config("front", MODEL, vectors, version=2)
            publisher.create_config("front", MODEL, vectors, version=2)
        with self.assertRaises(InvalidVectorDomainError):
            EdgeTriggerConfigCache(state_namespace=EVENT_VECTOR_NAMESPACE)


class TestFaceIdentityDirectory(unittest.TestCase):
    def test_local_directory_matches_persists_and_rejects_dimension_mismatch(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "face-identities"
            faces = FaceIdentityDirectory(root, MODEL)
            self.assertEqual(faces.namespace, FACE_IDENTITY_NAMESPACE)
            self.assertEqual(faces.directory, root)
            self.assertEqual(faces.count(), 0)
            faces.upsert("bob", (0.0, 1.0, 0.0))
            faces.upsert_identity("alice", (1.0, 0.0, 0.0))
            faces.upsert("carol", (0.0, 0.0, 1.0))
            self.assertEqual(
                [record.name for record in faces.list_identities()],
                ["alice", "bob", "carol"],
            )
            manifest = root / FACE_IDENTITY_MANIFEST_NAME
            self.assertTrue(manifest.exists())

            reopened = FaceIdentityDirectory(root, MODEL)
            self.assertEqual(reopened.count(), 3)
            matches = reopened.match((0.9, 0.1, 0.0))
            self.assertEqual(matches[0].name, "alice")
            self.assertGreater(matches[0].score, 0.99)
            self.assertEqual(matches[0].to_dict()["name"], "alice")
            filtered = reopened.match((0.0, 1.0, 0.0), threshold=0.9)
            self.assertEqual([match.name for match in filtered], ["bob"])
            self.assertIsNotNone(reopened.get("bob"))
            self.assertTrue(reopened.remove("bob"))
            self.assertFalse(reopened.remove("bob"))
            self.assertIsNone(FaceIdentityDirectory(root, MODEL).get("bob"))

            with self.assertRaises(VectorDomainDimensionError):
                reopened.upsert("wrong", (1.0, 0.0, 0.0, 0.0))
            with self.assertRaises(VectorDomainDimensionError):
                reopened.match((1.0, 0.0, 0.0, 0.0))
            with self.assertRaises(VectorDomainDimensionError):
                FaceIdentityDirectory(root, OTHER_MODEL_DIMS)
            with self.assertRaises(InvalidVectorDomainError):
                FaceIdentityDirectory(root, OTHER_MODEL_SAME_DIMS)
            with self.assertRaises(InvalidVectorDomainError):
                reopened.match((1.0, 0.0, 0.0), threshold=2.0)

            event_store = SqliteVectorStore(":memory:")
            self.addCleanup(event_store.close)
            self.assertEqual(event_store.count(), 0)
            self.assertEqual(event_store.list_time_partitions(), ())


class TestNamespacedAgentMemory(unittest.TestCase):
    def test_scope_and_namespace_isolation_and_dimension_validation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "agent-memory.sqlite3"
            ticks = iter([10.0, 11.0, 12.0, 13.0, 14.0, 15.0])
            store = NamespacedAgentMemoryStore(
                path, model=MODEL, clock=lambda: next(ticks)
            )
            self.assertEqual(store.namespace, AGENT_MEMORY_NAMESPACE)
            self.assertEqual(store.model, MODEL)
            first = store.save(
                user="alice",
                conversation_id="conv-1",
                content="first memory",
                embedding=(1.0, 0.0, 0.0),
                memory_id="m1",
            )
            self.assertEqual(first.namespace, AGENT_MEMORY_NAMESPACE)
            self.assertEqual(first.to_dict()["memory_id"], "m1")
            store.save(
                user="alice",
                conversation_id="conv-1",
                content="second memory",
                embedding=(0.8, 0.2, 0.0),
                memory_id="m2",
            )
            store.save(
                user="alice",
                conversation_id="conv-2",
                content="other conversation",
                embedding=(1.0, 0.0, 0.0),
                memory_id="m3",
            )
            store.save(
                user="bob",
                conversation_id="conv-1",
                content="other user",
                embedding=(1.0, 0.0, 0.0),
                memory_id="m4",
            )

            recalled = store.recall(
                user="alice",
                conversation_id="conv-1",
                query_embedding=(1.0, 0.0, 0.0),
                min_similarity=0.5,
            )
            self.assertEqual(
                [match.entry.memory_id for match in recalled], ["m1", "m2"]
            )
            self.assertGreaterEqual(recalled[0].score, recalled[1].score)
            self.assertEqual(recalled[0].to_dict()["entry"]["user"], "alice")
            strict = store.recall(
                user="alice",
                conversation_id="conv-1",
                query_embedding=(1.0, 0.0, 0.0),
                min_similarity=0.99,
            )
            self.assertEqual([match.entry.memory_id for match in strict], ["m1"])
            self.assertEqual(
                [entry.memory_id for entry in store.list_entries(user="alice")],
                ["m1", "m2", "m3"],
            )
            self.assertEqual(
                [
                    entry.memory_id
                    for entry in store.list_entries(
                        user="alice", conversation_id="conv-1"
                    )
                ],
                ["m1", "m2"],
            )
            self.assertEqual(store.count(user="bob"), 1)
            with self.assertRaises(InvalidVectorDomainError):
                store.list_entries(conversation_id="conv-1")

            self.assertFalse(
                store.delete(user="bob", conversation_id="conv-1", memory_id="m1")
            )
            self.assertTrue(
                store.delete(user="alice", conversation_id="conv-1", memory_id="m2")
            )
            self.assertEqual(store.clear(user="alice", conversation_id="conv-1"), 1)
            self.assertEqual(store.count(user="alice"), 1)
            self.assertEqual(store.count(user="bob"), 1)

            other_namespace = NamespacedAgentMemoryStore(
                path,
                model=OTHER_MODEL_DIMS,
                namespace="agent-memory-tenant-b",
            )
            other_namespace.save(
                user="alice",
                conversation_id="conv-1",
                content="tenant memory",
                embedding=(1.0, 0.0, 0.0, 0.0),
                memory_id="m1",
            )
            self.assertEqual(other_namespace.count(), 1)
            self.assertEqual(store.count(), 2)
            other_namespace.close()
            store.close()
            self.assertTrue(store.closed)
            with self.assertRaises(VectorDomainClosedError):
                store.recall(
                    user="alice",
                    conversation_id="conv-1",
                    query_embedding=(1.0, 0.0, 0.0),
                )
            with self.assertRaises(VectorDomainClosedError):
                store.save(
                    user="alice",
                    conversation_id="conv-1",
                    content="closed store",
                    embedding=(1.0, 0.0, 0.0),
                )

            reopened = NamespacedAgentMemoryStore(path, model=MODEL)
            self.addCleanup(reopened.close)
            self.assertEqual(reopened.count(), 2)
            self.assertIsNotNone(reopened.list_entries(user="bob")[0])
            self.assertEqual(reopened.clear_namespace(), 2)
            self.assertEqual(reopened.count(), 0)
            with self.assertRaises(VectorDomainDimensionError):
                NamespacedAgentMemoryStore(path, model=OTHER_MODEL_DIMS)
            with self.assertRaises(InvalidVectorDomainError):
                NamespacedAgentMemoryStore(path, model=OTHER_MODEL_SAME_DIMS)
            with self.assertRaises(VectorDomainDimensionError):
                reopened.save(
                    user="alice",
                    conversation_id="conv-1",
                    content="bad dims",
                    embedding=(1.0, 0.0, 0.0, 0.0),
                )
            with self.assertRaises(VectorDomainDimensionError):
                reopened.recall(
                    user="alice",
                    conversation_id="conv-1",
                    query_embedding=(1.0, 0.0),
                )
            with self.assertRaises(InvalidVectorDomainError):
                reopened.save(
                    user="alice",
                    conversation_id="conv-1",
                    content="x" * (AGENT_MEMORY_MAX_CONTENT_LENGTH + 1),
                    embedding=(1.0, 0.0, 0.0),
                )
            with self.assertRaises(InvalidVectorDomainError):
                reopened.save(
                    user="alice",
                    conversation_id="conv-1",
                    content="valid",
                    embedding=(1.0, 0.0, 0.0),
                    memory_id="duplicate",
                )
                reopened.save(
                    user="alice",
                    conversation_id="conv-1",
                    content="valid again",
                    embedding=(1.0, 0.0, 0.0),
                    memory_id="duplicate",
                )

    def test_namespace_validation_and_dimension_mismatch_rejection(self) -> None:
        self.assertEqual(
            validate_agent_memory_namespace("custom-memory"), "custom-memory"
        )
        for namespace in (
            EVENT_VECTOR_NAMESPACE,
            TRIGGER_VECTOR_NAMESPACE,
            FACE_IDENTITY_NAMESPACE,
            "",
            " ",
        ):
            with self.subTest(namespace=namespace):
                with self.assertRaises(InvalidVectorDomainError):
                    validate_agent_memory_namespace(namespace)
                with self.assertRaises(InvalidVectorDomainError):
                    NamespacedAgentMemoryStore(
                        ":memory:", model=MODEL, namespace=namespace
                    )
        with NamespacedAgentMemoryStore(":memory:", model=MODEL) as store:
            with self.assertRaises(InvalidVectorDomainError):
                store.save(
                    user="alice",
                    conversation_id="conv",
                    content="invalid",
                    embedding=(1.0, float("nan"), 0.0),
                )
            with self.assertRaises(VectorDomainDimensionError):
                store.save(
                    user="alice",
                    conversation_id="conv",
                    content="invalid",
                    embedding=(1.0, 0.0),
                )
            with self.assertRaises(InvalidVectorDomainError):
                store.recall(
                    user="alice",
                    conversation_id="conv",
                    query_embedding=(1.0, 0.0, 0.0),
                    limit=21,
                )
            with self.assertRaises(InvalidVectorDomainError):
                store.recall(
                    user="alice",
                    conversation_id="conv",
                    query_embedding=(1.0, 0.0, 0.0),
                    min_similarity=1.5,
                )
            with self.assertRaises(InvalidVectorDomainError):
                store.save(
                    user="",
                    conversation_id="conv",
                    content="missing user",
                    embedding=(1.0, 0.0, 0.0),
                )


if __name__ == "__main__":
    unittest.main()
