"""Tests for versioned shadow semantic search indexes."""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from myVision.scale.local_state import LocalStateStore
from myVision.scale.shadow_index import (
    InvalidShadowIndexError,
    LocalStateShadowIndexStateStore,
    MemoryShadowIndexStateStore,
    ShadowGenerationConflictError,
    ShadowGenerationNotFoundError,
    ShadowGenerationState,
    ShadowIndexManager,
    ShadowIndexUnavailableError,
    ShadowValidationError,
    generation_id_for_model,
)
from myVision.scale.vector import (
    ModelVersion,
    VectorFilter,
    VectorQuery,
    VectorRecord,
    VectorSearchResult,
)
from myVision.scale.vector_backfill import (
    DEFAULT_SITE_ID,
    BackfillCameraTarget,
    BackfillEvent,
    MemoryBackfillCheckpointStore,
)
from myVision.scale.vector_store import SqliteVectorStore

V1 = ModelVersion("embed", "v1", 3, "prep-1")
V2 = ModelVersion("embed", "v2", 3, "prep-1")


def _record(
    event_id: str,
    model: ModelVersion,
    embedding: tuple[float, ...] = (1.0, 0.0, 0.0),
    *,
    modality: str = "thumbnail",
) -> VectorRecord:
    return VectorRecord(
        event_id=event_id,
        site_id="default",
        camera_id="front",
        modality=modality,
        model=model,
        embedding=embedding,
        event_time=1_700_000_000.0,
        label="person",
        attributes={"source": "test"},
    )


def _query(
    model: ModelVersion, embedding: tuple[float, ...] = (1.0, 0.0, 0.0)
) -> VectorQuery:
    return VectorQuery(
        embedding=embedding,
        model=model,
        modalities=frozenset({"thumbnail"}),
        filters=VectorFilter(),
        limit=10,
    )


class TrackingSearchStore:
    """Vector store wrapper that can block search and count writes."""

    def __init__(self, delegate: SqliteVectorStore) -> None:
        self.delegate = delegate
        self.upsert_calls = 0
        self.delete_calls = 0
        self.search_started = threading.Event()
        self.release_search = threading.Event()
        self.block_search = False

    def upsert(self, records) -> None:
        self.upsert_calls += 1
        self.delegate.upsert(records)

    def delete(self, event_ids, *, modality=None, model=None) -> int:
        self.delete_calls += 1
        return self.delegate.delete(event_ids, modality=modality, model=model)

    def search(self, query) -> VectorSearchResult:
        self.search_started.set()
        if self.block_search:
            self.release_search.wait(5.0)
        return self.delegate.search(query)

    def count(self, *, model=None, modality=None) -> int:
        return self.delegate.count(model=model, modality=modality)

    def close(self) -> None:
        self.delegate.close()


class FakeSource:
    def __init__(self, events: list[BackfillEvent]) -> None:
        self.events = events

    def iter_events(
        self,
        camera_id: str,
        start_time: float,
        end_time: float,
        *,
        site_id: str = DEFAULT_SITE_ID,
        before: tuple[float, str] | None = None,
        limit: int | None = None,
    ):
        matching = [
            event
            for event in self.events
            if event.camera_id == camera_id
            and start_time <= event.start_time < end_time
            and event.site_id == site_id
        ]
        matching.sort(
            key=lambda event: (event.start_time, event.event_id), reverse=True
        )
        if before is not None:
            before_time, before_id = before
            matching = [
                event
                for event in matching
                if event.start_time < before_time
                or (event.start_time == before_time and event.event_id < before_id)
            ]
        if limit is not None:
            matching = matching[:limit]
        yield from matching


class FakeEmbedder:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, str]] = []

    def embed_thumbnail(
        self, event: BackfillEvent, thumbnail: bytes
    ) -> tuple[float, ...]:
        if self.fail:
            raise RuntimeError("embedding failed")
        self.calls.append(("thumbnail", event.event_id))
        return (1.0, 2.0, 3.0)

    def embed_description(
        self, event: BackfillEvent, description: str
    ) -> tuple[float, ...]:
        if self.fail:
            raise RuntimeError("embedding failed")
        self.calls.append(("description", event.event_id))
        return (3.0, 2.0, 1.0)


class TestShadowIndexLifecycle(unittest.TestCase):
    def setUp(self) -> None:
        self.store = SqliteVectorStore(":memory:")
        self.addCleanup(self.store.close)

    def test_dual_write_atomic_switch_consistent_queries_rollback_and_cleanup(
        self,
    ) -> None:
        tracking_store = TrackingSearchStore(self.store)
        changes: list[Any] = []
        manager = ShadowIndexManager(
            tracking_store,
            state_store=MemoryShadowIndexStateStore(),
            cleanup_delay_seconds=60,
            on_change=changes.append,
        )
        self.assertIsNone(manager.active_generation_id)

        gen_v1 = manager.create_shadow_generation(V1)
        self.assertEqual(gen_v1.state, ShadowGenerationState.SHADOW)
        self.assertEqual(gen_v1.generation_id, generation_id_for_model(V1))
        manager.upsert([_record("evt1", V1)])
        validation = manager.validate_generation(
            gen_v1.generation_id,
            expected_event_ids={"evt1"},
            quality_score=0.9,
            min_quality_score=0.8,
        )
        self.assertTrue(validation.passed)
        self.assertEqual(validation.coverage_ratio, 1.0)
        self.assertEqual(
            manager.generation(gen_v1.generation_id).state,
            ShadowGenerationState.READY,
        )
        switch = manager.activate(
            gen_v1.generation_id,
            now=100.0,
            cleanup_delay_seconds=60,
        )
        self.assertEqual(switch.active_generation_id, gen_v1.generation_id)
        self.assertEqual(switch.active_model, V1)
        self.assertIsNone(switch.previous_generation_id)
        self.assertEqual(manager.active_model_version(), V1)
        self.assertEqual(changes[-1].active_generation_id, gen_v1.generation_id)

        gen_v2 = manager.create_shadow_generation(V2, expected_event_count=2)
        dual = manager.dual_write(
            [
                _record("evt2", V1, (0.9, 0.1, 0.0)),
                _record("evt2", V2, (0.8, 0.2, 0.0)),
            ]
        )
        self.assertEqual(dual.vector_count, 2)
        self.assertEqual(dual.event_ids, ("evt2",))
        self.assertEqual(
            set(dual.generation_ids),
            {gen_v1.generation_id, gen_v2.generation_id},
        )
        shadow_only = manager.upsert([_record("evt3", V2, (0.2, 0.8, 0.0))])
        self.assertEqual(
            manager.generation(gen_v1.generation_id).event_ids, ("evt1", "evt2")
        )
        self.assertEqual(
            manager.generation(gen_v2.generation_id).event_ids, ("evt2", "evt3")
        )
        self.assertEqual(self.store.count(model=V1), 2)
        self.assertEqual(self.store.count(model=V2), 2)
        # upsert as VectorStore writer returns None while dual_write returns metadata
        self.assertIsNone(shadow_only)

        validation_v2 = manager.validate_generation(
            gen_v2.generation_id,
            expected_event_ids={"evt2", "evt3"},
            quality_check=lambda generation, count: count == 2,
            quality_score=0.85,
        )
        self.assertTrue(validation_v2.passed)
        self.assertEqual(validation_v2.quality_score, 0.85)
        self.assertEqual(validation_v2.vector_count, 2)

        before = manager.search_with_metadata(_query(V1))
        self.assertEqual(before.generation_id, gen_v1.generation_id)
        self.assertEqual(before.model, V1)
        self.assertEqual(
            {match.event_id for match in before.result.matches},
            {"evt1", "evt2"},
        )
        self.assertTrue(all(match.model == V1 for match in before.result.matches))

        tracking_store.block_search = True
        search_results: list[Any] = []

        def run_search() -> None:
            search_results.append(manager.search_with_metadata(_query(V2)))

        search_thread = threading.Thread(target=run_search)
        search_thread.start()
        self.assertTrue(tracking_store.search_started.wait(2.0))
        tracking_store.search_started.clear()

        activate_result: list[Any] = []

        def run_activate() -> None:
            activate_result.append(
                manager.activate(
                    gen_v2.generation_id,
                    now=200.0,
                    cleanup_delay_seconds=60,
                )
            )

        switch_thread = threading.Thread(target=run_activate)
        switch_thread.start()
        time.sleep(0.05)
        self.assertTrue(switch_thread.is_alive())
        tracking_store.release_search.set()
        tracking_store.block_search = False
        search_thread.join(2.0)
        switch_thread.join(2.0)
        self.assertFalse(search_thread.is_alive())
        self.assertFalse(switch_thread.is_alive())

        in_flight = search_results[0]
        self.assertEqual(in_flight.generation_id, gen_v1.generation_id)
        self.assertEqual(in_flight.model, V1)
        self.assertEqual(
            {match.event_id for match in in_flight.result.matches},
            {"evt1", "evt2"},
        )
        self.assertTrue(all(match.model == V1 for match in in_flight.result.matches))

        switched = activate_result[0]
        self.assertEqual(switched.active_generation_id, gen_v2.generation_id)
        self.assertEqual(switched.previous_generation_id, gen_v1.generation_id)
        self.assertEqual(switched.previous_cleanup_not_before, 260.0)
        self.assertEqual(
            manager.generation(gen_v1.generation_id).state,
            ShadowGenerationState.RETAINED,
        )
        self.assertEqual(
            manager.generation(gen_v1.generation_id).cleanup_not_before,
            260.0,
        )

        after = manager.search_with_metadata(_query(V1))
        self.assertEqual(after.generation_id, gen_v2.generation_id)
        self.assertEqual(after.model, V2)
        self.assertEqual(
            {match.event_id for match in after.result.matches},
            {"evt2", "evt3"},
        )
        self.assertTrue(all(match.model == V2 for match in after.result.matches))

        upsert_calls_before_rollback = tracking_store.upsert_calls
        rolled_back = manager.rollback(
            now=300.0,
            cleanup_delay_seconds=60,
        )
        self.assertTrue(rolled_back.rollback)
        self.assertEqual(rolled_back.active_generation_id, gen_v1.generation_id)
        self.assertEqual(rolled_back.previous_generation_id, gen_v2.generation_id)
        self.assertEqual(rolled_back.active_model, V1)
        self.assertEqual(rolled_back.previous_cleanup_not_before, 360.0)
        self.assertEqual(tracking_store.upsert_calls, upsert_calls_before_rollback)
        self.assertEqual(self.store.count(model=V1), 2)
        self.assertEqual(self.store.count(model=V2), 2)
        rolled_back_search = manager.search_with_metadata(_query(V2))
        self.assertEqual(rolled_back_search.model, V1)
        self.assertEqual(
            {match.event_id for match in rolled_back_search.result.matches},
            {"evt1", "evt2"},
        )

        not_due = manager.cleanup_expired(now=359.0)
        self.assertEqual(not_due.cleaned, ())
        self.assertIn(gen_v2.generation_id, not_due.retained_generation_ids)
        self.assertEqual(self.store.count(model=V2), 2)

        cleaned = manager.cleanup_expired(now=360.0)
        self.assertEqual(len(cleaned.cleaned), 1)
        entry = cleaned.cleaned[0]
        self.assertEqual(entry.generation_id, gen_v2.generation_id)
        self.assertEqual(entry.model, V2)
        self.assertEqual(entry.deleted_vectors, 2)
        self.assertEqual(cleaned.deleted_vectors, 2)
        self.assertEqual(self.store.count(model=V2), 0)
        self.assertEqual(self.store.count(model=V1), 2)
        cleaned_generation = manager.generation(gen_v2.generation_id)
        self.assertEqual(cleaned_generation.state, ShadowGenerationState.CLEANED)
        self.assertEqual(cleaned_generation.event_ids, ())
        self.assertIsNotNone(cleaned_generation.cleaned_at)
        with self.assertRaises(ShadowGenerationConflictError):
            manager.rollback(gen_v2.generation_id, now=361.0)

    def test_validation_rejections_and_invalid_operations(self) -> None:
        manager = ShadowIndexManager(
            self.store,
            state_store=MemoryShadowIndexStateStore(),
        )
        with self.assertRaises(ShadowIndexUnavailableError):
            manager.search_with_metadata(_query(V1))
        with self.assertRaises(ShadowGenerationNotFoundError):
            manager.generation("missing")
        with self.assertRaises(ShadowGenerationNotFoundError):
            manager.rollback(now=1.0)

        gen = manager.create_shadow_generation(V1)
        with self.assertRaises(ShadowGenerationConflictError):
            manager.create_shadow_generation(V1)
        with self.assertRaises(ShadowGenerationConflictError):
            manager.create_shadow_generation(V2, generation_id=gen.generation_id)
        with self.assertRaises(InvalidShadowIndexError):
            manager.upsert([_record("unknown", V2)])

        failed_empty = manager.validate_generation(gen.generation_id)
        self.assertFalse(failed_empty.passed)
        self.assertIn("no stored vectors", " ".join(failed_empty.failures))
        self.assertEqual(
            manager.generation(gen.generation_id).state,
            ShadowGenerationState.SHADOW,
        )
        with self.assertRaises(ShadowValidationError):
            manager.activate(gen.generation_id, now=1.0)
        self.assertIsNone(manager.active_generation_id)

        manager.upsert([_record("evt1", V1)])
        low_coverage = manager.validate_generation(
            gen.generation_id,
            expected_event_count=2,
        )
        self.assertFalse(low_coverage.passed)
        self.assertEqual(low_coverage.coverage_ratio, 0.5)
        self.assertIn("tracked 1 of 2 events", " ".join(low_coverage.failures))

        bad_quality = manager.validate_generation(
            gen.generation_id,
            expected_event_count=1,
            quality_check=lambda generation, count: False,
        )
        self.assertFalse(bad_quality.passed)
        self.assertIn("quality check", " ".join(bad_quality.failures))

        with self.assertRaises(InvalidShadowIndexError):
            manager.validate_generation(
                gen.generation_id,
                expected_event_count=1,
                quality_check=lambda generation, count: "invalid",  # type: ignore[return-value]
            )

        with self.assertRaises(InvalidShadowIndexError):
            manager.validate_generation(gen.generation_id, min_coverage_ratio=1.5)

        passed = manager.validate_generation(
            gen.generation_id,
            expected_event_count=1,
            quality_score=0.9,
            min_quality_score=0.8,
            quality_check=lambda generation, count: 0.95,
        )
        self.assertTrue(passed.passed)
        self.assertEqual(passed.quality_score, 0.9)
        self.assertEqual(
            manager.generation(gen.generation_id).state,
            ShadowGenerationState.READY,
        )
        manager.activate(gen.generation_id, now=10.0, cleanup_delay_seconds=0.0)
        with self.assertRaises(ShadowValidationError):
            manager.activate(
                manager.create_shadow_generation(V2).generation_id,
                now=11.0,
            )

        deleted = manager.delete(["evt1"], model=V1)
        self.assertEqual(deleted, 1)
        self.assertEqual(manager.generation(gen.generation_id).event_ids, ())

    def test_backfill_generation_tracks_events_and_failures(self) -> None:
        manager = ShadowIndexManager(
            self.store,
            state_store=MemoryShadowIndexStateStore(),
        )
        now = 1_700_006_400.0
        target = (BackfillCameraTarget("front", "default", 1),)
        source = FakeSource(
            [
                BackfillEvent(
                    event_id="evt-bf",
                    camera_id="front",
                    start_time=now - 100,
                    site_id="default",
                    description="backfilled event",
                )
            ]
        )
        gen = manager.create_shadow_generation(V2)
        embedder = FakeEmbedder()
        result = manager.backfill_generation(
            gen.generation_id,
            source,
            embedder,
            targets=target,
            now=now,
            shard_seconds=6 * 3600,
            checkpoint_store=MemoryBackfillCheckpointStore(),
        )
        self.assertTrue(result.completed)
        self.assertEqual(result.processed_events, 1)
        self.assertEqual(embedder.calls, [("description", "evt-bf")])
        updated = manager.generation(gen.generation_id)
        self.assertEqual(updated.expected_event_count, 1)
        self.assertEqual(updated.coverage_start, now - 86400)
        self.assertEqual(updated.coverage_end, now)
        self.assertEqual(updated.event_ids, ("evt-bf",))
        self.assertEqual(updated.state, ShadowGenerationState.SHADOW)
        self.assertEqual(self.store.count(model=V2), 1)

        validation = manager.validate_generation(
            gen.generation_id, expected_event_ids={"evt-bf"}
        )
        self.assertTrue(validation.passed)
        manager.activate(gen.generation_id, now=now, cleanup_delay_seconds=0.0)
        self.assertEqual(manager.active_model_version(), V2)

        failing_gen = manager.create_shadow_generation(V1)
        with self.assertRaises(RuntimeError):
            manager.backfill_generation(
                failing_gen.generation_id,
                source,
                FakeEmbedder(fail=True),
                targets=target,
                now=now,
                checkpoint_store=MemoryBackfillCheckpointStore(),
            )
        failed = manager.generation(failing_gen.generation_id)
        self.assertIn("backfill failed", failed.failure_reason or "")
        self.assertEqual(failed.state, ShadowGenerationState.SHADOW)
        self.assertIsNone(failed.validation_passed)

    def test_local_state_persistence_reload_and_delayed_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "shadow-state.db"
            with LocalStateStore(path) as state_store:
                manager = ShadowIndexManager(
                    self.store,
                    state_store=LocalStateShadowIndexStateStore(state_store),
                    cleanup_delay_seconds=30,
                )
                gen_v1 = manager.create_shadow_generation(V1)
                manager.upsert([_record("evt1", V1)])
                manager.validate_generation(
                    gen_v1.generation_id, expected_event_ids={"evt1"}
                )
                manager.activate(gen_v1.generation_id, now=100.0)

                gen_v2 = manager.create_shadow_generation(V2)
                manager.upsert([_record("evt2", V2)])
                manager.validate_generation(
                    gen_v2.generation_id, expected_event_ids={"evt2"}
                )
                manager.activate(gen_v2.generation_id, now=200.0)
                self.assertEqual(
                    manager.generation(gen_v1.generation_id).cleanup_not_before,
                    230.0,
                )

            with LocalStateStore(path) as reopened_store:
                changes: list[Any] = []
                reloaded = ShadowIndexManager(
                    self.store,
                    state_store=LocalStateShadowIndexStateStore(reopened_store),
                    cleanup_delay_seconds=30,
                    on_change=changes.append,
                )
                snapshot = reloaded.snapshot()
                self.assertEqual(snapshot.active_generation_id, gen_v2.generation_id)
                self.assertEqual(snapshot.previous_generation_id, gen_v1.generation_id)
                self.assertEqual(snapshot.active_model, V2)
                self.assertEqual(
                    reloaded.generation(gen_v1.generation_id).state,
                    ShadowGenerationState.RETAINED,
                )
                self.assertEqual(
                    reloaded.generation(gen_v1.generation_id).event_ids,
                    ("evt1",),
                )
                self.assertEqual(
                    reloaded.generation(gen_v1.generation_id).cleanup_not_before,
                    230.0,
                )
                self.assertEqual(
                    reloaded.generation(gen_v2.generation_id).event_ids,
                    ("evt2",),
                )
                self.assertEqual(reloaded.active_generation().model, V2)
                search = reloaded.search_with_metadata(_query(V1))
                self.assertEqual(search.model, V2)
                self.assertEqual(
                    {match.event_id for match in search.result.matches},
                    {"evt2"},
                )

                early = reloaded.cleanup_expired(now=229.0)
                self.assertEqual(early.cleaned, ())
                self.assertEqual(self.store.count(model=V1), 1)
                due = reloaded.cleanup_expired(now=230.0)
                self.assertEqual(len(due.cleaned), 1)
                self.assertEqual(due.cleaned[0].generation_id, gen_v1.generation_id)
                self.assertEqual(self.store.count(model=V1), 0)
                self.assertEqual(self.store.count(model=V2), 1)
                self.assertTrue(changes)
                self.assertEqual(changes[-1].active_generation_id, gen_v2.generation_id)
                self.assertEqual(
                    snapshot.to_dict()["active_generation_id"],
                    gen_v2.generation_id,
                )


if __name__ == "__main__":
    unittest.main()
