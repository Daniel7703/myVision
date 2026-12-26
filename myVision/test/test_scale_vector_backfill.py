"""Tests for retained-history semantic search vector backfill."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from peewee import SqliteDatabase

from myVision.models import Event
from myVision.scale.local_state import LocalStateStore
from myVision.scale.semantic_index import (
    SemanticIndexState,
    SemanticSearchIndexStateMachine,
)
from myVision.scale.vector import ModelVersion
from myVision.scale.vector_backfill import (
    DEFAULT_SITE_ID,
    BackfillCameraTarget,
    BackfillCheckpointError,
    BackfillEvent,
    BackfillProgress,
    InvalidBackfillError,
    LocalStateBackfillCheckpointStore,
    MemoryBackfillCheckpointStore,
    PeeweeEventSource,
    TokenBucketRateLimiter,
    VectorBackfillEngine,
    plan_backfill_shards,
    resolve_backfill_targets,
)
from myVision.scale.vector_store import SqliteVectorStore


class FakeEventSource:
    def __init__(self, events: list[BackfillEvent]) -> None:
        self.events = events
        self.calls: list[dict[str, Any]] = []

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
        self.calls.append(
            {
                "camera_id": camera_id,
                "start_time": start_time,
                "end_time": end_time,
                "site_id": site_id,
                "before": before,
                "limit": limit,
            }
        )
        matching = [
            event
            for event in self.events
            if event.camera_id == camera_id
            and start_time <= event.start_time < end_time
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
        for event in matching:
            yield BackfillEvent(
                event_id=event.event_id,
                camera_id=event.camera_id,
                site_id=site_id,
                start_time=event.start_time,
                label=event.label,
                attributes=event.attributes,
                thumbnail=event.thumbnail,
                description=event.description,
            )


class RecordingEmbedder:
    def __init__(self, fail_on_call: int | None = None) -> None:
        self.fail_on_call = fail_on_call
        self.calls: list[tuple[str, str]] = []

    def _record(self, kind: str, event: BackfillEvent) -> None:
        call_number = len(self.calls) + 1
        self.calls.append((kind, event.event_id))
        if self.fail_on_call == call_number:
            raise RuntimeError("embedding failed")

    def embed_thumbnail(
        self, event: BackfillEvent, thumbnail: bytes
    ) -> tuple[float, ...]:
        self._record("thumbnail", event)
        return (float(len(thumbnail)), 2.0, 3.0)

    def embed_description(
        self, event: BackfillEvent, description: str
    ) -> tuple[float, ...]:
        self._record("description", event)
        return (float(len(description)), 4.0, 5.0)


class RecordingWriter:
    def __init__(self, delegate: SqliteVectorStore) -> None:
        self.delegate = delegate
        self.batches: list[tuple[Any, ...]] = []

    def upsert(self, records) -> None:
        self.batches.append(tuple(records))
        self.delegate.upsert(records)


class RecordingRateLimiter:
    def __init__(self) -> None:
        self.acquires = 0

    def acquire(self, amount: int = 1) -> None:
        self.acquires += amount


class TestBackfillPlanningAndTargets(unittest.TestCase):
    def test_targets_use_effective_semantic_switch_and_retention(self) -> None:
        config = SimpleNamespace(
            semantic_search=SimpleNamespace(enabled=True),
            retention_policy=SimpleNamespace(resolved_days=lambda: 60),
            sites={
                "site-on": SimpleNamespace(
                    semantic_search=SimpleNamespace(enabled=None),
                    retention_policy=SimpleNamespace(resolved_days=lambda: 30),
                ),
                "site-off": SimpleNamespace(
                    semantic_search=SimpleNamespace(enabled=False),
                    retention_policy=None,
                ),
            },
            cameras={
                "cam-default": SimpleNamespace(
                    site=None,
                    semantic_search=SimpleNamespace(enabled=None),
                    retention_policy=None,
                ),
                "cam-partial": SimpleNamespace(site=None),
                "cam-site-off": SimpleNamespace(
                    site="site-off",
                    semantic_search=SimpleNamespace(enabled=None),
                    retention_policy=None,
                ),
                "cam-site-on": SimpleNamespace(
                    site="site-on",
                    semantic_search=SimpleNamespace(enabled=None),
                    retention_policy=SimpleNamespace(resolved_days=lambda: 180),
                ),
                "cam-explicit-off": SimpleNamespace(
                    site="site-on",
                    semantic_search=SimpleNamespace(enabled=False),
                    retention_policy=None,
                ),
            },
        )

        targets = resolve_backfill_targets(config)

        self.assertEqual(
            targets,
            (
                BackfillCameraTarget("cam-default", "default", 60),
                BackfillCameraTarget("cam-partial", "default", 60),
                BackfillCameraTarget("cam-site-on", "site-on", 180),
            ),
        )
        config.semantic_search.enabled = False
        self.assertEqual(resolve_backfill_targets(config), ())
        self.assertEqual(resolve_backfill_targets(SimpleNamespace()), ())

    def test_shards_are_clipped_aligned_and_ordered_recent_first(self) -> None:
        now = 1_700_006_400.0
        shard_seconds = 6 * 3600
        targets = (
            BackfillCameraTarget("front", "site-a", 1),
            BackfillCameraTarget("back", "site-a", 1),
        )

        shards = plan_backfill_shards(targets, now=now, shard_seconds=shard_seconds)

        for target in targets:
            camera_shards = [
                shard for shard in shards if shard.camera_id == target.camera_id
            ]
            self.assertTrue(camera_shards)
            ordered = sorted(camera_shards, key=lambda shard: shard.start_time)
            self.assertEqual(ordered[0].start_time, now - target.retention_days * 86400)
            self.assertEqual(ordered[-1].end_time, now)
            for earlier, later in zip(ordered, ordered[1:]):
                self.assertEqual(earlier.end_time, later.start_time)
        self.assertEqual(
            shards,
            tuple(
                sorted(
                    shards,
                    key=lambda shard: (
                        -shard.start_time,
                        -shard.end_time,
                        shard.camera_id,
                    ),
                )
            ),
        )
        self.assertEqual(shards[0].end_time, now)
        self.assertEqual(len({shard.key for shard in shards}), len(shards))

        with self.assertRaises(InvalidBackfillError):
            plan_backfill_shards(targets, now=now, shard_seconds=0)
        with self.assertRaises(InvalidBackfillError):
            plan_backfill_shards(
                (
                    BackfillCameraTarget("front", "default", 1),
                    BackfillCameraTarget("front", "default", 1),
                ),
                now=now,
            )

    def test_rate_limiter_token_bucket_and_validation(self) -> None:
        current_time = [0.0]
        sleeps: list[float] = []

        def clock() -> float:
            return current_time[0]

        def sleep(delay: float) -> None:
            sleeps.append(delay)
            current_time[0] += delay

        limiter = TokenBucketRateLimiter(2.0, burst=2.0, clock=clock, sleep=sleep)
        limiter.acquire()
        limiter.acquire()
        limiter.acquire()
        limiter.acquire()
        self.assertEqual(sleeps, [0.5, 0.5])
        self.assertEqual(limiter.rate_per_second, 2.0)
        self.assertEqual(limiter.burst, 2.0)

        with self.assertRaises(InvalidBackfillError):
            TokenBucketRateLimiter(0)
        with self.assertRaises(InvalidBackfillError):
            TokenBucketRateLimiter(1.0, burst=0.5)
        with self.assertRaises(InvalidBackfillError):
            limiter.acquire(3)


class TestVectorBackfillExecution(unittest.TestCase):
    def setUp(self) -> None:
        self.model = ModelVersion("embed", "1", 3, "prep-1")
        self.now = 1_700_006_400.0
        self.store = SqliteVectorStore(":memory:")
        self.addCleanup(self.store.close)

    def test_full_backfill_modalities_progress_non_vectorizable(self) -> None:
        events = [
            BackfillEvent(
                event_id="ev-both",
                camera_id="front",
                start_time=self.now - 100,
                site_id="site-a",
                label="person",
                attributes={"zone": "porch"},
                thumbnail=b"thumb-both",
                description="a person at the door",
            ),
            BackfillEvent(
                event_id="ev-thumb",
                camera_id="front",
                start_time=self.now - 200,
                thumbnail=b"thumb-only",
                description="   ",
            ),
            BackfillEvent(
                event_id="ev-desc",
                camera_id="front",
                start_time=self.now - 300,
                description="description only",
            ),
            BackfillEvent(
                event_id="ev-none",
                camera_id="front",
                start_time=self.now - 400,
            ),
        ]
        source = FakeEventSource(events)
        writer = RecordingWriter(self.store)
        embedder = RecordingEmbedder()
        rate_limiter = RecordingRateLimiter()
        checkpoint_store = MemoryBackfillCheckpointStore()
        state_machine = SemanticSearchIndexStateMachine()
        progress: list[BackfillProgress] = []
        engine = VectorBackfillEngine(
            source,
            writer,
            embedder,
            self.model,
            checkpoint_store=checkpoint_store,
            checkpoint_key="full",
            state_machine=state_machine,
            rate_limiter=rate_limiter,
            shard_seconds=6 * 3600,
            on_progress=progress.append,
        )

        result = engine.run(
            targets=(BackfillCameraTarget("front", "site-a", 1),),
            now=self.now,
        )

        shards = plan_backfill_shards(
            (BackfillCameraTarget("front", "site-a", 1),),
            now=self.now,
            shard_seconds=6 * 3600,
        )
        self.assertTrue(result.completed)
        self.assertEqual(result.total_shards, len(shards))
        self.assertEqual(result.completed_shards, len(shards))
        self.assertEqual(result.processed_events, 4)
        self.assertEqual(result.total_processed_events, 4)
        self.assertEqual(result.embedded_thumbnails, 2)
        self.assertEqual(result.embedded_descriptions, 2)
        self.assertEqual(result.total_embedded_thumbnails, 2)
        self.assertEqual(result.total_embedded_descriptions, 2)
        self.assertFalse(result.resumed)
        self.assertEqual(result.coverage_start, self.now - 86400)
        self.assertEqual(result.coverage_end, self.now)
        self.assertEqual(
            [record.event_id for record in result.non_vectorizable],
            ["ev-desc", "ev-none", "ev-thumb"],
        )
        self.assertEqual(result.non_vectorizable[0].missing_modalities, ("thumbnail",))
        self.assertEqual(
            result.non_vectorizable[1].missing_modalities,
            ("thumbnail", "description"),
        )
        self.assertEqual(
            result.non_vectorizable[2].missing_modalities, ("description",)
        )
        self.assertEqual(result.to_dict()["non_vectorizable"][0]["event_id"], "ev-desc")

        self.assertEqual(rate_limiter.acquires, 4)
        self.assertEqual(self.store.count(model=self.model, modality="thumbnail"), 2)
        self.assertEqual(self.store.count(model=self.model, modality="description"), 2)
        all_records = [record for batch in writer.batches for record in batch]
        both_thumbnail = next(
            record
            for record in all_records
            if record.event_id == "ev-both" and record.modality == "thumbnail"
        )
        self.assertEqual(both_thumbnail.site_id, "site-a")
        self.assertEqual(both_thumbnail.camera_id, "front")
        self.assertEqual(both_thumbnail.label, "person")
        self.assertEqual(both_thumbnail.attributes, {"zone": "porch"})
        self.assertEqual(both_thumbnail.model, self.model)

        self.assertEqual(progress[0].phase, "started")
        self.assertEqual(progress[-1].phase, "completed")
        self.assertEqual(progress[-1].progress, 1.0)
        self.assertIn("event", {item.phase for item in progress})
        self.assertIn("shard", {item.phase for item in progress})
        self.assertEqual(engine.last_progress, progress[-1])

        status = state_machine.status()
        self.assertEqual(status.state, SemanticIndexState.READY)
        self.assertEqual(status.coverage_start, self.now - 86400)
        self.assertEqual(status.coverage_end, self.now)
        self.assertEqual(status.backfill_completed, len(shards))
        self.assertEqual(status.backfill_total, len(shards))
        self.assertEqual(status.lag_seconds, 0.0)
        self.assertTrue(status.queryable)
        self.assertFalse(status.incomplete)

        payload = checkpoint_store.load("full")
        assert payload is not None
        self.assertEqual(len(payload["non_vectorizable"]), 3)
        self.assertEqual(
            payload["completed_shards"], sorted(shard.key for shard in shards)
        )

    def test_resume_after_failure_restart_and_idempotent_repeat(self) -> None:
        events = [
            BackfillEvent(
                event_id="ev-3",
                camera_id="front",
                start_time=self.now - 100,
                description="newest",
            ),
            BackfillEvent(
                event_id="ev-2",
                camera_id="front",
                start_time=self.now - 200,
                description="middle",
            ),
            BackfillEvent(
                event_id="ev-1",
                camera_id="front",
                start_time=self.now - 300,
                description="oldest",
            ),
        ]
        target = (BackfillCameraTarget("front", "default", 1),)
        source = FakeEventSource(events)
        failing_embedder = RecordingEmbedder(fail_on_call=2)
        state_machine = SemanticSearchIndexStateMachine()
        progress: list[BackfillProgress] = []
        with tempfile.TemporaryDirectory() as temp_dir:
            state_path = Path(temp_dir) / "local-state.db"
            with LocalStateStore(state_path) as state_store:
                checkpoint_store = LocalStateBackfillCheckpointStore(state_store)
                first_engine = VectorBackfillEngine(
                    source,
                    self.store,
                    failing_embedder,
                    self.model,
                    checkpoint_store=checkpoint_store,
                    state_machine=state_machine,
                    on_progress=progress.append,
                )

                with self.assertRaises(RuntimeError):
                    first_engine.run(targets=target, now=self.now)

                status = state_machine.status()
                self.assertEqual(status.state, SemanticIndexState.DEGRADED)
                self.assertIn("backfill failed", status.degraded_reason or "")
                self.assertEqual(self.store.count(model=self.model), 1)
                checkpoint = state_store.load_checkpoint(
                    "vector-backfill:vector-backfill"
                )
                assert checkpoint is not None
                self.assertEqual(checkpoint.payload["processed_events"], 1)
                self.assertEqual(len(checkpoint.payload["cursors"]), 1)
                self.assertEqual(checkpoint.payload["completed_shards"], [])

            with LocalStateStore(state_path) as reopened_store:
                resumed_checkpoint_store = LocalStateBackfillCheckpointStore(
                    reopened_store
                )
                resumed_embedder = RecordingEmbedder()
                resumed_engine = VectorBackfillEngine(
                    source,
                    self.store,
                    resumed_embedder,
                    self.model,
                    checkpoint_store=resumed_checkpoint_store,
                    state_machine=state_machine,
                )
                result = resumed_engine.run(targets=target, now=self.now)

            self.assertTrue(result.resumed)
            self.assertEqual(result.processed_events, 2)
            self.assertEqual(result.total_processed_events, 3)
            self.assertEqual(result.embedded_descriptions, 2)
            self.assertEqual(result.total_embedded_descriptions, 3)
            self.assertEqual(
                resumed_embedder.calls,
                [("description", "ev-2"), ("description", "ev-1")],
            )
            self.assertEqual(source.calls[-1]["before"], (self.now - 100, "ev-3"))
            self.assertEqual(self.store.count(model=self.model), 3)
            self.assertEqual(state_machine.state, SemanticIndexState.READY)

            with LocalStateStore(state_path) as repeat_store:
                repeat_embedder = RecordingEmbedder()
                repeat_engine = VectorBackfillEngine(
                    source,
                    self.store,
                    repeat_embedder,
                    self.model,
                    checkpoint_store=LocalStateBackfillCheckpointStore(repeat_store),
                )
                repeat_result = repeat_engine.run(targets=target, now=self.now)
            self.assertTrue(repeat_result.resumed)
            self.assertEqual(repeat_result.processed_events, 0)
            self.assertEqual(repeat_result.embedded_descriptions, 0)
            self.assertEqual(repeat_result.total_processed_events, 3)
            self.assertEqual(repeat_embedder.calls, [])
            self.assertEqual(self.store.count(model=self.model), 3)

            fresh_engine = VectorBackfillEngine(
                source,
                self.store,
                RecordingEmbedder(),
                self.model,
                checkpoint_store=MemoryBackfillCheckpointStore(),
            )
            fresh_result = fresh_engine.run(targets=target, now=self.now)
            self.assertFalse(fresh_result.resumed)
            self.assertEqual(fresh_result.processed_events, 3)
            self.assertEqual(self.store.count(model=self.model), 3)
            self.assertEqual(
                self.store.count(model=self.model, modality="description"), 3
            )

    def test_engine_validates_embedding_output_and_rate_options(self) -> None:
        class BadEmbedder(RecordingEmbedder):
            def embed_description(
                self, event: BackfillEvent, description: str
            ) -> tuple[float, ...]:
                return (1.0,)

        source = FakeEventSource(
            [
                BackfillEvent(
                    event_id="ev-bad",
                    camera_id="front",
                    start_time=self.now - 100,
                    description="bad vector",
                )
            ]
        )
        target = (BackfillCameraTarget("front", "default", 1),)
        engine = VectorBackfillEngine(source, self.store, BadEmbedder(), self.model)
        with self.assertRaises(InvalidBackfillError):
            engine.run(targets=target, now=self.now)
        self.assertEqual(self.store.count(model=self.model), 0)

        with self.assertRaises(InvalidBackfillError):
            VectorBackfillEngine(
                source,
                self.store,
                RecordingEmbedder(),
                self.model,
                rate_limiter=RecordingRateLimiter(),
                max_embeddings_per_second=1.0,
            )
        with self.assertRaises(InvalidBackfillError):
            engine.run(now=self.now)

        class BadCheckpointStore:
            def load(self, key: str) -> dict[str, Any]:
                return {"version": 99}

            def save(self, key: str, payload: Any) -> None:
                raise AssertionError("should not save")

        bad_checkpoint_engine = VectorBackfillEngine(
            source,
            self.store,
            RecordingEmbedder(),
            self.model,
            checkpoint_store=BadCheckpointStore(),
        )
        with self.assertRaises(BackfillCheckpointError):
            bad_checkpoint_engine.run(targets=target, now=self.now)


class TestPeeweeEventSource(unittest.TestCase):
    def setUp(self) -> None:
        self.db = SqliteDatabase(":memory:")
        self.db.bind([Event])
        self.db.create_tables([Event])
        self.addCleanup(self.db.close)

    def _insert(
        self,
        event_id: str,
        camera: str,
        start_time: float,
        data: dict[str, Any],
    ) -> None:
        Event.create(
            id=event_id,
            label="person",
            camera=camera,
            start_time=start_time,
            end_time=start_time + 5,
            top_score=0.9,
            score=0.8,
            false_positive=False,
            zones=[],
            thumbnail="",
            has_clip=True,
            has_snapshot=True,
            region=[],
            box=[],
            area=0,
            plus_id="",
            model_hash="",
            detector_type="cpu",
            model_type="ssd",
            data=data,
        )

    def test_orders_newest_first_with_cursor_description_and_thumbnail(self) -> None:
        base = 1_700_000_000.0
        self._insert(
            "ev-new", "front", base - 10, {"description": " new ", "zone": "a"}
        )
        self._insert("ev-mid-a", "front", base - 20, {"zone": "b"})
        self._insert("ev-mid-b", "front", base - 20, {"description": "mid"})
        self._insert("ev-old", "front", base - 30, {"description": "old"})
        self._insert("ev-other", "back", base - 10, {"description": "other"})
        source = PeeweeEventSource(
            thumbnail_loader=lambda event: f"thumb-{event.id}".encode()
        )

        events = list(source.iter_events("front", base - 25, base, site_id="site-a"))

        self.assertEqual(
            [event.event_id for event in events], ["ev-new", "ev-mid-b", "ev-mid-a"]
        )
        first = events[0]
        self.assertEqual(first.start_time, base - 10)
        self.assertEqual(first.site_id, "site-a")
        self.assertEqual(first.description, "new")
        self.assertEqual(first.attributes, {"zone": "a"})
        self.assertEqual(first.thumbnail, b"thumb-ev-new")
        self.assertEqual(first.label, "person")
        self.assertEqual(events[1].missing_modalities, ())
        self.assertEqual(events[2].missing_modalities, ("description",))

        resumed = list(
            source.iter_events(
                "front",
                base - 40,
                base,
                before=(base - 20, "ev-mid-b"),
            )
        )
        self.assertEqual([event.event_id for event in resumed], ["ev-mid-a", "ev-old"])
        limited = list(source.iter_events("front", base - 40, base, limit=1))
        self.assertEqual([event.event_id for event in limited], ["ev-new"])

    def test_returns_no_thumbnail_when_loader_fails(self) -> None:
        base = 1_700_000_000.0
        self._insert("ev-no-thumb", "front", base - 10, {})

        def failing_loader(event: Any) -> bytes | None:
            raise OSError("missing file")

        source = PeeweeEventSource(thumbnail_loader=failing_loader)
        events = list(source.iter_events("front", base - 20, base))
        self.assertEqual(len(events), 1)
        self.assertIsNone(events[0].thumbnail)
        self.assertEqual(events[0].missing_modalities, ("thumbnail", "description"))


if __name__ == "__main__":
    unittest.main()
