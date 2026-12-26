"""Tests for the embedding worker pool and embedding runtime integration."""

import io
import sys
import threading
import time
import unittest
from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
from PIL import Image

from myVision.scale.embedding_pool import (
    EmbeddingLane,
    EmbeddingPoolBusyError,
    EmbeddingPoolClosedError,
    EmbeddingPoolError,
    EmbeddingTask,
    EmbeddingWorkerPool,
)
from myVision.test.scale_contract_suite import wait_until

_MOCK_MODULES = [
    "tflite_runtime",
    "tflite_runtime.interpreter",
    "ai_edge_litert",
    "ai_edge_litert.interpreter",
]
for _mod in _MOCK_MODULES:
    if _mod not in sys.modules:
        sys.modules[_mod] = MagicMock()

from myVision.data_processing.types import PostProcessDataEnum  # noqa: E402
from myVision.embeddings.embeddings import Embeddings  # noqa: E402
from myVision.embeddings.maintainer import EmbeddingMaintainer  # noqa: E402


class _Metric:
    def __init__(self) -> None:
        self.value = 0.0


class _Speed:
    def __init__(self) -> None:
        self.updates: list[float] = []

    def update(self, value: float) -> None:
        self.updates.append(value)


class _Eps:
    def __init__(self) -> None:
        self.updates = 0

    def start(self) -> None:
        return None

    def update(self) -> None:
        self.updates += 1


class _FakeDb:
    def __init__(self) -> None:
        self.upserts: list[tuple[str, str, dict[str, object]]] = []

    def upsert_embeddings(
        self, table: str, column: str, items: dict[str, object]
    ) -> None:
        self.upserts.append((table, column, dict(items)))


class _RecordingEmbeddings:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...], dict[str, object]]] = []
        self.pending: Future[object] = Future()

    def embed_description(self, *args: object, **kwargs: object) -> np.ndarray:
        self.calls.append(("embed_description", args, kwargs))
        return np.array([1.0, 2.0], dtype=np.float32)

    def embed_thumbnail(self, *args: object, **kwargs: object) -> np.ndarray:
        self.calls.append(("embed_thumbnail", args, kwargs))
        return np.array([3.0, 4.0], dtype=np.float32)

    def submit_embed_thumbnail(
        self, event_id: str, thumbnail: bytes, upsert: bool = True
    ) -> Future[object]:
        self.calls.append(
            (
                "submit_embed_thumbnail",
                (event_id, thumbnail, upsert),
                {},
            )
        )
        return self.pending

    def shutdown(self) -> None:
        self.calls.append(("shutdown", (), {}))


class _FakeResponder:
    def __init__(self, cases: list[tuple[str, dict[str, object]]]) -> None:
        self.cases = cases
        self.responses: list[object] = []

    def check_for_request(self, handler) -> None:
        for topic, data in self.cases:
            self.responses.append(handler(topic, data))


class _OtherProcessor:
    def __init__(self) -> None:
        self.topics: list[str] = []

    def handle_request(self, topic: str, data: dict[str, object]) -> object:
        if topic == "other_ai":
            self.topics.append(topic)
            return "handled"
        return None


def _jpeg_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (2, 2), color=(10, 20, 30)).save(buffer, format="JPEG")
    return buffer.getvalue()


def _make_embeddings(
    *,
    max_embedding_rate: float | None = None,
) -> tuple[Embeddings, _FakeDb]:
    embeddings = Embeddings.__new__(Embeddings)
    db = _FakeDb()
    embeddings.db = db
    embeddings.config = SimpleNamespace(
        capacity_budget=SimpleNamespace(max_embedding_rate=max_embedding_rate)
    )
    embeddings.image_inference_speed = _Speed()
    embeddings.image_eps = _Eps()
    embeddings.text_inference_speed = _Speed()
    embeddings.text_eps = _Eps()
    embeddings.text_embedding = lambda items: [
        np.array([1.0, float(len(str(item)))], dtype=np.float32) for item in items
    ]
    embeddings.vision_embedding = lambda items: [
        np.array([2.0, float(len(items))], dtype=np.float32) for _ in items
    ]
    embeddings._init_embedding_pool()
    return embeddings, db


class TestEmbeddingPoolValidation(unittest.TestCase):
    def test_constructor_validation(self) -> None:
        def handler(tasks):
            return [task.payload for task in tasks]

        invalid_kwargs = [
            {"background_workers": 0},
            {"background_workers": True},
            {"interactive_workers": 0},
            {"max_batch_size": 0},
            {"batch_window": -0.1},
            {"interactive_batch_window": float("nan")},
            {"max_pending_tasks": 0},
            {"max_rate": 0.0},
            {"max_background_rate": -1.0},
            {"max_background_rate": float("inf")},
        ]
        for kwargs in invalid_kwargs:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(EmbeddingPoolError):
                    EmbeddingWorkerPool(handler, **kwargs)
        with self.assertRaises(EmbeddingPoolError):
            EmbeddingWorkerPool(object())  # type: ignore[arg-type]

    def test_task_validation(self) -> None:
        for kwargs in (
            {"operation": ""},
            {"operation": "thumbnail", "lane": "background"},
            {"operation": "thumbnail", "timeout": -1.0},
            {"operation": "thumbnail", "timeout": float("nan")},
            {"operation": "thumbnail", "timeout": True},
            {"operation": "thumbnail", "batch_key": ""},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(EmbeddingPoolError):
                    EmbeddingTask(**kwargs)  # type: ignore[arg-type]


class TestEmbeddingPoolExecution(unittest.TestCase):
    def _pool(self, handler, **kwargs) -> EmbeddingWorkerPool:
        pool = EmbeddingWorkerPool(handler, **kwargs)
        self.addCleanup(pool.shutdown)
        return pool

    def test_batches_homogeneous_tasks_and_reports_stats(self) -> None:
        batches: list[list[object]] = []

        def handler(tasks):
            batches.append([task.payload for task in tasks])
            return [task.payload for task in tasks]

        pool = self._pool(
            handler,
            background_workers=1,
            interactive_workers=1,
            batch_window=0.05,
            max_batch_size=4,
        )
        futures = [
            pool.submit(EmbeddingTask("thumbnail", payload=index)) for index in range(4)
        ]
        self.assertEqual([future.result(timeout=2) for future in futures], [0, 1, 2, 3])
        self.assertTrue(any(len(batch) == 4 for batch in batches))
        stats = pool.stats()
        self.assertEqual(stats.worker_count, 2)
        self.assertEqual(stats.submitted_tasks, 4)
        self.assertEqual(stats.completed_tasks, 4)
        self.assertEqual(stats.pending_tasks, 0)
        self.assertEqual(stats.in_flight_tasks, 0)
        self.assertEqual(stats.max_batch_size_observed, 4)
        self.assertGreaterEqual(stats.batches_processed, 1)
        self.assertEqual(stats.tasks_batched, 4)
        self.assertFalse(stats.closed)
        pool.shutdown()
        self.assertTrue(pool.stats().closed)
        self.assertTrue(pool.closed)

    def test_slow_background_task_does_not_block_interactive_lane(self) -> None:
        started = threading.Event()
        release = threading.Event()

        def handler(tasks):
            task = tasks[0]
            if task.operation == "slow":
                started.set()
                self.assertTrue(release.wait(timeout=2))
            return [task.payload for task in tasks]

        pool = self._pool(
            handler,
            background_workers=2,
            interactive_workers=1,
            batch_window=0.0,
            interactive_batch_window=0.0,
            max_batch_size=1,
        )
        slow = pool.submit(
            EmbeddingTask("slow", payload="slow", lane=EmbeddingLane.BACKGROUND)
        )
        self.assertTrue(started.wait(timeout=1))

        search = pool.submit(
            EmbeddingTask("search", payload="query", lane=EmbeddingLane.INTERACTIVE)
        )
        other = pool.submit(
            EmbeddingTask("other", payload="other", lane=EmbeddingLane.BACKGROUND)
        )
        self.assertEqual(search.result(timeout=0.5), "query")
        self.assertEqual(other.result(timeout=0.5), "other")
        self.assertFalse(slow.done())

        release.set()
        self.assertEqual(slow.result(timeout=1), "slow")

    def test_task_timeout_marks_future_timed_out(self) -> None:
        started = threading.Event()
        release = threading.Event()

        def handler(tasks):
            task = tasks[0]
            if task.operation == "block":
                started.set()
                release.wait(timeout=2)
            return [task.payload for task in tasks]

        pool = self._pool(
            handler,
            background_workers=1,
            interactive_workers=1,
            batch_window=0.0,
            max_batch_size=1,
        )
        blocker = pool.submit(EmbeddingTask("block", payload="block"))
        self.assertTrue(started.wait(timeout=1))
        timed_out = pool.submit(EmbeddingTask("quick", payload="quick", timeout=0.05))
        time.sleep(0.08)
        release.set()
        self.assertEqual(blocker.result(timeout=1), "block")
        with self.assertRaises(TimeoutError):
            timed_out.result(timeout=1)
        self.assertEqual(pool.stats().timed_out_tasks, 1)

    def test_cancellation_and_backpressure(self) -> None:
        started = threading.Event()
        release = threading.Event()

        def handler(tasks):
            task = tasks[0]
            if task.operation == "block":
                started.set()
                release.wait(timeout=2)
            return [task.payload for task in tasks]

        pool = self._pool(
            handler,
            background_workers=1,
            interactive_workers=1,
            max_pending_tasks=1,
            batch_window=0.0,
            max_batch_size=1,
        )
        blocker = pool.submit(EmbeddingTask("block", payload="block"))
        self.assertTrue(started.wait(timeout=1))
        queued = pool.submit(EmbeddingTask("queued", payload="queued"))
        with self.assertRaises(EmbeddingPoolBusyError):
            pool.submit(EmbeddingTask("overflow", payload="overflow"), timeout=0.03)
        self.assertTrue(queued.cancel())
        with self.assertRaises(Exception):
            queued.result(timeout=0.1)
        wait_until(self, lambda: pool.stats().cancelled_tasks == 1)
        self.assertEqual(pool.stats().pending_tasks, 0)

        queued_after = pool.submit(
            EmbeddingTask("queued", payload="queued-2"), timeout=0.5
        )
        release.set()
        self.assertEqual(blocker.result(timeout=1), "block")
        self.assertEqual(queued_after.result(timeout=1), "queued-2")
        self.assertEqual(pool.stats().pending_tasks, 0)

    def test_background_backpressure_does_not_block_interactive_lane(self) -> None:
        started = threading.Event()
        release = threading.Event()

        def handler(tasks):
            task = tasks[0]
            if task.operation == "block":
                started.set()
                release.wait(timeout=2)
            return [task.payload for task in tasks]

        pool = self._pool(
            handler,
            background_workers=1,
            interactive_workers=1,
            max_pending_tasks=1,
            batch_window=0.0,
            interactive_batch_window=0.0,
            max_batch_size=1,
        )
        blocker = pool.submit(EmbeddingTask("block", payload="block"))
        self.assertTrue(started.wait(timeout=1))
        queued = pool.submit(EmbeddingTask("queued", payload="queued"))
        with self.assertRaises(EmbeddingPoolBusyError):
            pool.submit(EmbeddingTask("overflow", payload="overflow"), timeout=0.02)
        self.assertEqual(pool.pending_for_lane(EmbeddingLane.BACKGROUND), 1)

        search = pool.submit(
            EmbeddingTask("search", payload="query", lane=EmbeddingLane.INTERACTIVE)
        )
        self.assertEqual(search.result(timeout=0.5), "query")
        self.assertFalse(blocker.done())

        release.set()
        self.assertEqual(blocker.result(timeout=1), "block")
        self.assertEqual(queued.result(timeout=1), "queued")

    def test_background_rate_limit_does_not_throttle_interactive(self) -> None:
        pool = self._pool(
            lambda tasks: [task.payload for task in tasks],
            background_workers=1,
            interactive_workers=1,
            batch_window=0.0,
            interactive_batch_window=0.0,
            max_batch_size=1,
            max_background_rate=20.0,
        )
        self.assertEqual(
            pool.submit(EmbeddingTask("thumb", payload=1)).result(timeout=1), 1
        )
        started_at = time.monotonic()
        second = pool.submit(EmbeddingTask("thumb", payload=2))
        interactive = pool.submit(
            EmbeddingTask("search", payload=3, lane=EmbeddingLane.INTERACTIVE)
        )
        self.assertEqual(interactive.result(timeout=0.04), 3)
        interactive_elapsed = time.monotonic() - started_at
        self.assertLess(interactive_elapsed, 0.04)
        self.assertEqual(second.result(timeout=1), 2)
        self.assertGreaterEqual(time.monotonic() - started_at, 0.03)
        self.assertGreaterEqual(pool.stats().rate_limited_tasks, 1)

    def test_global_rate_limit_applies_to_interactive(self) -> None:
        pool = self._pool(
            lambda tasks: [task.payload for task in tasks],
            background_workers=1,
            interactive_workers=1,
            batch_window=0.0,
            interactive_batch_window=0.0,
            max_batch_size=1,
            max_rate=20.0,
        )
        self.assertEqual(
            pool.submit(
                EmbeddingTask("search", payload=1, lane=EmbeddingLane.INTERACTIVE)
            ).result(timeout=1),
            1,
        )
        started_at = time.monotonic()
        second = pool.submit(
            EmbeddingTask("search", payload=2, lane=EmbeddingLane.INTERACTIVE)
        )
        self.assertEqual(second.result(timeout=1), 2)
        self.assertGreaterEqual(time.monotonic() - started_at, 0.03)
        self.assertGreaterEqual(pool.stats().rate_limited_tasks, 1)

    def test_handler_errors_and_invalid_result_counts(self) -> None:
        def handler(tasks):
            if tasks[0].operation == "boom":
                raise RuntimeError("boom")
            return []

        pool = self._pool(handler, batch_window=0.0)
        with self.assertRaises(RuntimeError):
            pool.submit(EmbeddingTask("boom", payload=1)).result(timeout=1)
        with self.assertRaises(EmbeddingPoolError):
            pool.submit(EmbeddingTask("empty-result", payload=1)).result(timeout=1)
        stats = pool.stats()
        self.assertEqual(stats.failed_tasks, 2)
        self.assertEqual(stats.completed_tasks, 0)

    def test_shutdown_cancel_pending_and_closed_errors(self) -> None:
        started = threading.Event()
        release = threading.Event()

        def handler(tasks):
            task = tasks[0]
            if task.operation == "block":
                started.set()
                release.wait(timeout=2)
            return [task.payload for task in tasks]

        pool = EmbeddingWorkerPool(
            handler,
            background_workers=1,
            interactive_workers=1,
            batch_window=0.0,
            max_batch_size=1,
        )
        blocker = pool.submit(EmbeddingTask("block", payload="block"))
        self.assertTrue(started.wait(timeout=1))
        queued = pool.submit(EmbeddingTask("queued", payload="queued"))
        pool.shutdown(wait=False, cancel_pending=True)
        self.assertTrue(pool.closed)
        self.assertTrue(queued.cancelled())
        with self.assertRaises(EmbeddingPoolClosedError):
            pool.submit(EmbeddingTask("after", payload="after"))
        release.set()
        self.assertEqual(blocker.result(timeout=1), "block")
        pool.shutdown(wait=True)
        self.assertTrue(pool.stats().closed)
        self.assertEqual(pool.stats().cancelled_tasks, 1)

    def test_context_manager_closes_pool(self) -> None:
        with EmbeddingWorkerPool(
            lambda tasks: [task.payload for task in tasks],
            batch_window=0.0,
        ) as pool:
            self.assertEqual(
                pool.submit(EmbeddingTask("thumb", payload="ok")).result(timeout=1),
                "ok",
            )
        self.assertTrue(pool.closed)
        with self.assertRaises(EmbeddingPoolClosedError):
            pool.submit(EmbeddingTask("thumb", payload="late"))


class TestEmbeddingsWorkerPoolIntegration(unittest.TestCase):
    def test_embed_methods_use_background_and_interactive_lanes(self) -> None:
        embeddings, db = _make_embeddings()
        self.addCleanup(embeddings.shutdown)
        thread_names: list[str] = []
        original_text = embeddings.text_embedding

        def vision_embedding(items):
            thread_names.append(threading.current_thread().name)
            return [np.array([float(len(items))], dtype=np.float32) for _ in items]

        def text_embedding(items):
            thread_names.append(threading.current_thread().name)
            return original_text(items)

        embeddings.vision_embedding = vision_embedding
        embeddings.text_embedding = text_embedding
        thumb = embeddings.embed_thumbnail("ev-1", b"thumb")
        self.assertEqual(float(thumb[0]), 1.0)
        description = embeddings.embed_description(
            "ev-1", "desc", lane=EmbeddingLane.INTERACTIVE
        )
        self.assertEqual(float(description[0]), 1.0)
        self.assertTrue(
            any(name.startswith("embedding-background") for name in thread_names)
        )
        self.assertTrue(
            any(name.startswith("embedding-interactive") for name in thread_names)
        )
        self.assertEqual(len(db.upserts), 2)
        self.assertEqual(db.upserts[0][0], "vec_thumbnails")
        self.assertEqual(db.upserts[1][0], "vec_descriptions")
        self.assertEqual(embeddings.image_eps.updates, 1)
        self.assertEqual(embeddings.text_eps.updates, 1)

    def test_batch_embedding_uses_pool(self) -> None:
        embeddings, db = _make_embeddings()
        self.addCleanup(embeddings.shutdown)
        calls: list[int] = []

        def vision_embedding(items):
            calls.append(len(items))
            return [
                np.array([float(len(items)), float(index)], dtype=np.float32)
                for index, _ in enumerate(items)
            ]

        embeddings.vision_embedding = vision_embedding
        thumb = _jpeg_bytes()
        results = embeddings.batch_embed_thumbnail(
            {"ev-1": thumb, "ev-2": thumb, "ev-3": thumb}
        )
        self.assertEqual(len(results), 3)
        self.assertEqual(sum(calls), 3)
        self.assertEqual(len(db.upserts), 1)
        self.assertEqual(set(db.upserts[0][2]), {"ev-1", "ev-2", "ev-3"})

        description_results = embeddings.batch_embed_description(
            {"ev-1": "person", "ev-2": "car"}
        )
        self.assertEqual(len(description_results), 2)
        self.assertEqual(len(db.upserts), 2)
        self.assertEqual(set(db.upserts[1][2]), {"ev-1", "ev-2"})

    def test_submit_embed_thumbnail_stores_before_completion(self) -> None:
        embeddings, db = _make_embeddings()
        self.addCleanup(embeddings.shutdown)
        started = threading.Event()
        release = threading.Event()

        def vision_embedding(items):
            started.set()
            self.assertTrue(release.wait(timeout=2))
            return [np.array([5.0], dtype=np.float32) for _ in items]

        embeddings.vision_embedding = vision_embedding
        submitted_at = time.monotonic()
        future = embeddings.submit_embed_thumbnail("ev-slow", b"thumb")
        self.assertLess(time.monotonic() - submitted_at, 0.1)
        self.assertTrue(started.wait(timeout=1))
        self.assertFalse(future.done())
        self.assertEqual(db.upserts, [])
        release.set()
        embedding = future.result(timeout=1)
        self.assertEqual(float(embedding[0]), 5.0)
        self.assertEqual(db.upserts[0][0], "vec_thumbnails")
        self.assertEqual(set(db.upserts[0][2]), {"ev-slow"})
        self.assertEqual(embeddings.image_eps.updates, 1)

    def test_slow_thumbnail_embedding_does_not_block_search_and_other_tasks(
        self,
    ) -> None:
        embeddings, db = _make_embeddings()
        self.addCleanup(embeddings.shutdown)
        started = threading.Event()
        release = threading.Event()

        def vision_embedding(items):
            started.set()
            self.assertTrue(release.wait(timeout=2))
            return [np.array([9.0], dtype=np.float32) for _ in items]

        embeddings.vision_embedding = vision_embedding
        slow = embeddings.submit_embed_thumbnail("ev-slow", b"slow-thumb")
        self.assertTrue(started.wait(timeout=1))

        search_started = time.monotonic()
        query_embedding = embeddings.embed_description(
            "",
            "red car",
            upsert=False,
            lane=EmbeddingLane.INTERACTIVE,
            timeout=1.0,
        )
        self.assertEqual(float(query_embedding[0]), 1.0)
        self.assertLess(time.monotonic() - search_started, 0.5)

        description_started = time.monotonic()
        description_embedding = embeddings.embed_description("ev-desc", "person")
        self.assertEqual(float(description_embedding[0]), 1.0)
        self.assertLess(time.monotonic() - description_started, 0.5)
        self.assertFalse(slow.done())

        release.set()
        self.assertEqual(float(slow.result(timeout=1)[0]), 9.0)
        self.assertEqual(
            {key for _, _, items in db.upserts for key in items},
            {"ev-slow", "ev-desc"},
        )

    def test_submit_embed_thumbnail_failure_propagates_and_logs(self) -> None:
        embeddings, db = _make_embeddings()
        self.addCleanup(embeddings.shutdown)

        def vision_embedding(items):
            raise ValueError("bad thumbnail")

        embeddings.vision_embedding = vision_embedding
        future = embeddings.submit_embed_thumbnail("ev-bad", b"bad")
        with self.assertRaises(ValueError):
            future.result(timeout=1)
        self.assertEqual(db.upserts, [])

    def test_submit_embed_thumbnail_rejects_when_background_queue_full(self) -> None:
        embeddings, db = _make_embeddings()
        embeddings.shutdown()
        started = threading.Event()
        release = threading.Event()

        def vision_embedding(items):
            started.set()
            self.assertTrue(release.wait(timeout=2))
            return [np.array([1.0], dtype=np.float32) for _ in items]

        embeddings.vision_embedding = vision_embedding
        embeddings.embedding_pool = EmbeddingWorkerPool(
            embeddings._run_embedding_batch,
            background_workers=1,
            interactive_workers=1,
            max_pending_tasks=1,
            batch_window=0.0,
            max_batch_size=1,
        )
        self.addCleanup(embeddings.shutdown)
        first = embeddings.submit_embed_thumbnail("ev-1", b"one")
        self.assertTrue(started.wait(timeout=1))
        second = embeddings.submit_embed_thumbnail("ev-2", b"two")
        started_at = time.monotonic()
        with self.assertRaises(EmbeddingPoolBusyError):
            embeddings.submit_embed_thumbnail("ev-3", b"three")
        self.assertLess(time.monotonic() - started_at, 0.1)

        release.set()
        self.assertEqual(float(first.result(timeout=1)[0]), 1.0)
        self.assertEqual(float(second.result(timeout=1)[0]), 1.0)
        self.assertEqual(
            {key for _, _, items in db.upserts for key in items},
            {"ev-1", "ev-2"},
        )


class TestMaintainerEmbeddingPoolIntegration(unittest.TestCase):
    def _maintainer(self) -> EmbeddingMaintainer:
        maintainer = EmbeddingMaintainer.__new__(EmbeddingMaintainer)
        maintainer.config = SimpleNamespace(
            semantic_search=SimpleNamespace(enabled=True),
            cameras={},
        )
        maintainer.embeddings = _RecordingEmbeddings()
        maintainer.realtime_processors = []
        maintainer.post_processors = []
        maintainer._pending_semantic_triggers = []
        return maintainer

    def test_embed_thumbnail_submits_without_waiting(self) -> None:
        maintainer = self._maintainer()
        started_at = time.monotonic()
        future = maintainer._embed_thumbnail("ev-slow", b"thumb")
        self.assertIs(future, maintainer.embeddings.pending)
        self.assertLess(time.monotonic() - started_at, 0.1)
        self.assertFalse(future.done())
        self.assertEqual(maintainer.embeddings.calls[0][0], "submit_embed_thumbnail")

    def test_embed_thumbnail_falls_back_when_embeddings_lacks_async_method(
        self,
    ) -> None:
        class SyncEmbeddings:
            def __init__(self) -> None:
                self.calls: list[tuple[str, str]] = []

            def embed_thumbnail(self, event_id: str, thumbnail: bytes) -> None:
                self.calls.append((event_id, thumbnail.decode()))

        maintainer = self._maintainer()
        sync_embeddings = SyncEmbeddings()
        maintainer.embeddings = sync_embeddings
        result = maintainer._embed_thumbnail("ev-sync", b"thumb")
        self.assertIsNone(result)
        self.assertEqual(sync_embeddings.calls, [("ev-sync", "thumb")])

    def test_embed_thumbnail_disabled_returns_none(self) -> None:
        maintainer = self._maintainer()
        maintainer.config.semantic_search.enabled = False
        self.assertIsNone(maintainer._embed_thumbnail("ev-off", b"thumb"))
        self.assertEqual(maintainer.embeddings.calls, [])

    def test_process_requests_handles_search_and_other_ai_while_background_pending(
        self,
    ) -> None:
        maintainer = self._maintainer()
        other_processor = _OtherProcessor()
        maintainer.post_processors = [other_processor]
        pending = maintainer._embed_thumbnail("ev-slow", b"thumb")
        self.assertFalse(pending.done())

        responder = _FakeResponder(
            [
                ("generate_search", "query text"),
                ("other_ai", {"value": 1}),
            ]
        )
        maintainer.embeddings_responder = responder
        started_at = time.monotonic()
        maintainer._process_requests()
        self.assertLess(time.monotonic() - started_at, 0.5)
        self.assertIsNotNone(responder.responses[0])
        self.assertEqual(responder.responses[1], "handled")
        self.assertEqual(other_processor.topics, ["other_ai"])
        search_call = maintainer.embeddings.calls[-1]
        self.assertEqual(search_call[0], "embed_description")
        self.assertEqual(search_call[2]["lane"], EmbeddingLane.INTERACTIVE)
        self.assertFalse(pending.done())

    def test_process_pending_semantic_triggers_waits_and_runs(self) -> None:
        maintainer = self._maintainer()
        maintainer.config.cameras = {"cam-a": object()}
        future: Future[object] = Future()
        processed: list[tuple[dict[str, object], object]] = []

        class DeferredProcessor:
            def process_data(self, data, data_type):
                processed.append((data, data_type))

        payload = {"event_id": "ev-1", "camera": "cam-a", "type": "image"}
        maintainer._pending_semantic_triggers = [
            (future, DeferredProcessor(), payload)  # type: ignore[list-item]
        ]
        maintainer._process_pending_semantic_triggers()
        self.assertEqual(processed, [])
        self.assertEqual(len(maintainer._pending_semantic_triggers), 1)

        future.set_result(np.array([1.0]))
        maintainer._process_pending_semantic_triggers()
        self.assertEqual(processed, [(payload, PostProcessDataEnum.tracked_object)])
        self.assertEqual(maintainer._pending_semantic_triggers, [])

    def test_process_pending_semantic_triggers_skips_failed_future(self) -> None:
        maintainer = self._maintainer()
        future: Future[object] = Future()
        processed: list[object] = []

        class DeferredProcessor:
            def process_data(self, data, data_type):
                processed.append(data)

        maintainer._pending_semantic_triggers = [
            (
                future,
                DeferredProcessor(),
                {"event_id": "ev-1", "camera": "cam-a", "type": "image"},
            )  # type: ignore[list-item]
        ]
        future.set_exception(TimeoutError("timed out"))
        maintainer._process_pending_semantic_triggers()
        self.assertEqual(processed, [])
        self.assertEqual(maintainer._pending_semantic_triggers, [])

    def test_shutdown_processors_shuts_down_embeddings(self) -> None:
        maintainer = self._maintainer()
        maintainer._shutdown_processors()
        self.assertEqual(maintainer.embeddings.calls[-1][0], "shutdown")
        maintainer.embeddings = None
        maintainer._shutdown_processors()


if __name__ == "__main__":
    unittest.main()
