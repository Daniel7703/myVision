"""Tests for edge-generated event vectors, outbox delivery, and local indexing."""

from __future__ import annotations

import asyncio
import json
import socket
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from myVision.scale.edge_agent import EdgeAgent
from myVision.scale.edge_protocol import (
    EdgeControlPlaneReceiver,
)
from myVision.scale.edge_vectors import (
    VECTOR_ITEM_KIND,
    EdgeVectorError,
    EdgeVectorGenerator,
    EdgeVectorPublisher,
    InvalidEdgeVectorError,
    SingleNodeVectorIndexer,
    VectorIngestApplier,
    model_version_from_payload,
    model_version_to_payload,
    vector_outbox_identity,
    vector_record_from_payload,
    vector_record_identity,
    vector_record_to_payload,
)
from myVision.scale.ingest import (
    BatchIngestStatus,
    IdempotentBatchIngestor,
    IngestItemKind,
)
from myVision.scale.vector import (
    ModelVersion,
    VectorQuery,
    VectorRecord,
    validate_vector_record,
)
from myVision.scale.vector_backfill import (
    DESCRIPTION_MODALITY,
    THUMBNAIL_MODALITY,
    BackfillEvent,
    NonVectorizableRecord,
)
from myVision.scale.vector_store import SqliteVectorStore

MODEL = ModelVersion("siglip", "1.0", 3, "prep-1")
OTHER_MODEL = ModelVersion("siglip", "2.0", 3, "prep-2")


class FakeEmbedder:
    """Deterministic embedder implementing the backfill embedder protocol."""

    def __init__(self, *, dimension_error: bool = False) -> None:
        self.dimension_error = dimension_error
        self.thumbnail_calls: list[str] = []
        self.description_calls: list[tuple[str, str]] = []

    def embed_thumbnail(
        self, event: BackfillEvent, thumbnail: bytes
    ) -> Sequence[float]:
        self.thumbnail_calls.append(event.event_id)
        if self.dimension_error:
            return (1.0, 2.0)
        return (1.0, 0.0, 0.0)

    def embed_description(
        self, event: BackfillEvent, description: str
    ) -> Sequence[float]:
        self.description_calls.append((event.event_id, description))
        if self.dimension_error:
            return (1.0, 2.0)
        return (0.6, 0.8, 0.0)


def _desired_state() -> dict[str, Any]:
    return {
        "node_id": "edge-a",
        "site_id": "site-a",
        "desired_version": 1,
        "config_version": 1,
        "etag": "etag-1",
        "node": {"version": "2.1.0"},
        "cameras": [
            {
                "camera_id": "front_door",
                "site_id": "site-a",
                "config": {"name": "Front Door"},
                "policies": {},
            }
        ],
        "camera_allocations": [
            {
                "camera_id": "front_door",
                "site_id": "site-a",
                "policies": {},
            }
        ],
    }


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _person_detector(
    _camera_id: str, _data: bytes, _frame_id: int
) -> list[dict[str, Any]]:
    return [
        {
            "label": "person",
            "confidence": 0.9,
            "description": "person walking near the front door",
        }
    ]


async def _wait_until(predicate: Any, timeout: float = 6.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.03)
    raise AssertionError("condition was not met before timeout")


def _record(
    event_id: str = "evt-1",
    *,
    modality: str = THUMBNAIL_MODALITY,
    model: ModelVersion = MODEL,
) -> VectorRecord:
    return VectorRecord(
        event_id=event_id,
        site_id="site-a",
        camera_id="front_door",
        modality=modality,
        model=model,
        embedding=(1.0, 0.0, 0.0),
        event_time=1766200000.0,
        label="person",
        attributes={"zone": "porch"},
    )


class TestEdgeVectorPayloadsAndGeneration(unittest.TestCase):
    def test_payload_roundtrip_and_validation(self) -> None:
        record = _record()
        payload = vector_record_to_payload(record)
        self.assertEqual(payload["time_partition"], "2025-12-20")
        self.assertEqual(payload["embedding"], [1.0, 0.0, 0.0])
        restored = vector_record_from_payload(json.loads(json.dumps(payload)))
        self.assertEqual(restored, record)
        validate_vector_record(restored)

        self.assertEqual(
            model_version_from_payload(model_version_to_payload(MODEL)), MODEL
        )
        with self.assertRaises(InvalidEdgeVectorError):
            model_version_from_payload({"model_id": "siglip"})
        with self.assertRaises(InvalidEdgeVectorError):
            model_version_to_payload(
                ModelVersion("siglip", "1.0", 0, "prep")  # type: ignore[arg-type]
            )
        with self.assertRaises(InvalidEdgeVectorError):
            vector_record_from_payload({**payload, "embedding": [1.0, float("nan")]})
        with self.assertRaises(InvalidEdgeVectorError):
            vector_record_from_payload({**payload, "embedding": "not-a-vector"})
        with self.assertRaises(InvalidEdgeVectorError):
            vector_record_from_payload({**payload, "attributes": {"bad": object()}})
        with self.assertRaises(InvalidEdgeVectorError):
            vector_record_from_payload({**payload, "model": "wrong"})
        with self.assertRaises(InvalidEdgeVectorError):
            vector_record_to_payload("not-a-record")  # type: ignore[arg-type]

    def test_generator_handles_available_and_missing_modalities(self) -> None:
        embedder = FakeEmbedder()
        generator = EdgeVectorGenerator(embedder, MODEL)
        event = BackfillEvent(
            event_id="evt-1",
            camera_id="front_door",
            site_id="site-a",
            start_time=1766200000.0,
            label="person",
            attributes={"zone": "porch"},
            thumbnail=b"jpeg-bytes",
            description="person walking",
        )

        batch = generator.generate_batch(event)
        self.assertEqual(len(batch.records), 2)
        self.assertEqual(batch.missing_modalities, ())
        self.assertEqual(
            batch.indexed_modalities, (THUMBNAIL_MODALITY, DESCRIPTION_MODALITY)
        )
        self.assertEqual(embedder.thumbnail_calls, ["evt-1"])
        self.assertEqual(embedder.description_calls, [("evt-1", "person walking")])
        self.assertEqual(batch.records[0].label, "person")
        self.assertEqual(batch.records[0].attributes, {"zone": "porch"})
        self.assertEqual(batch.records[0].time_partition, "2025-12-20")

        thumbnail_only = generator.generate_batch(
            BackfillEvent(
                event_id="evt-2",
                camera_id="front_door",
                start_time=1766200000.0,
                thumbnail=b"jpeg-bytes",
            )
        )
        self.assertEqual(
            tuple(record.modality for record in thumbnail_only.records),
            (THUMBNAIL_MODALITY,),
        )
        self.assertEqual(thumbnail_only.missing_modalities, (DESCRIPTION_MODALITY,))
        description_only = generator.generate_batch(
            BackfillEvent(
                event_id="evt-3",
                camera_id="front_door",
                start_time=1766200000.0,
                description="only text",
            )
        )
        self.assertEqual(
            tuple(record.modality for record in description_only.records),
            (DESCRIPTION_MODALITY,),
        )
        self.assertEqual(description_only.missing_modalities, (THUMBNAIL_MODALITY,))
        missing = generator.generate_batch(
            BackfillEvent(
                event_id="evt-4",
                camera_id="front_door",
                start_time=1766200000.0,
            )
        )
        self.assertEqual(missing.records, ())
        self.assertEqual(
            missing.missing_modalities,
            (THUMBNAIL_MODALITY, DESCRIPTION_MODALITY),
        )

        with self.assertRaises(InvalidEdgeVectorError):
            EdgeVectorGenerator(embedder, "bad-model")  # type: ignore[arg-type]
        with self.assertRaises(InvalidEdgeVectorError):
            EdgeVectorGenerator(object(), MODEL)  # type: ignore[arg-type]
        with self.assertRaises(InvalidEdgeVectorError):
            generator.generate_batch("not-an-event")  # type: ignore[arg-type]

    def test_generator_rejects_dimension_mismatch_and_embedder_errors(self) -> None:
        event = BackfillEvent(
            event_id="evt-1",
            camera_id="front_door",
            start_time=1766200000.0,
            thumbnail=b"jpeg",
            description="person",
        )
        invalid = EdgeVectorGenerator(FakeEmbedder(dimension_error=True), MODEL)
        with self.assertRaises(InvalidEdgeVectorError):
            invalid.generate(event)
        self.assertEqual(invalid.model, MODEL)

        class FailingEmbedder:
            def embed_thumbnail(
                self, event: BackfillEvent, thumbnail: bytes
            ) -> Sequence[float]:
                raise RuntimeError("model unavailable")

            def embed_description(
                self, event: BackfillEvent, description: str
            ) -> Sequence[float]:
                return (1.0, 0.0, 0.0)

        failing = EdgeVectorGenerator(FailingEmbedder(), MODEL)
        with self.assertRaises(EdgeVectorError):
            failing.generate(event)

    def test_deterministic_token_safe_identities(self) -> None:
        first = vector_outbox_identity(
            "evt/with spaces", THUMBNAIL_MODALITY, MODEL, node_id="edge-a"
        )
        second = vector_outbox_identity(
            "evt/with spaces", THUMBNAIL_MODALITY, MODEL, node_id="edge-a"
        )
        other_node = vector_outbox_identity(
            "evt/with spaces", THUMBNAIL_MODALITY, MODEL, node_id="edge-b"
        )
        other_modality = vector_outbox_identity(
            "evt/with spaces", DESCRIPTION_MODALITY, MODEL, node_id="edge-a"
        )
        other_model = vector_outbox_identity(
            "evt/with spaces", THUMBNAIL_MODALITY, OTHER_MODEL, node_id="edge-a"
        )
        self.assertEqual(first, second)
        self.assertNotEqual(first, other_node)
        self.assertNotEqual(first, other_modality)
        self.assertNotEqual(first, other_model)
        for item_id, key in (first, second, other_node, other_modality, other_model):
            self.assertLessEqual(len(item_id), 128)
            self.assertLessEqual(len(key), 128)
            self.assertRegex(item_id, r"^vec-[0-9a-f]{32}$")
            self.assertRegex(key, r"^vector:[0-9a-f]{48}$")
        record = _record("evt-1")
        self.assertEqual(
            vector_record_identity(record, node_id="edge-a"),
            vector_outbox_identity(
                "evt-1", THUMBNAIL_MODALITY, MODEL, node_id="edge-a"
            ),
        )
        with self.assertRaises(InvalidEdgeVectorError):
            vector_outbox_identity("", THUMBNAIL_MODALITY, MODEL)
        with self.assertRaises(InvalidEdgeVectorError):
            vector_record_identity("bad")  # type: ignore[arg-type]

    def test_publisher_builds_and_publishes_compact_items(self) -> None:
        generator = EdgeVectorGenerator(FakeEmbedder(), MODEL)
        publisher = EdgeVectorPublisher(generator, node_id="edge-a")
        event = BackfillEvent(
            event_id="evt-1",
            camera_id="front_door",
            site_id="site-a",
            start_time=1766200000.0,
            thumbnail=b"frame",
            description="person at door",
        )
        items = publisher.build_items(event)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].to_dict()["kind"], VECTOR_ITEM_KIND)
        self.assertEqual(items[0].payload["event_id"], "evt-1")
        self.assertNotIn("thumbnail", items[0].payload)

        enqueued: list[tuple[str, dict[str, Any], str, str, int]] = []

        def enqueue(
            kind: str,
            payload: dict[str, Any],
            *,
            item_id: str,
            idempotency_key: str,
            priority: int,
        ) -> None:
            enqueued.append((kind, payload, item_id, idempotency_key, priority))

        published = publisher.publish(event, enqueue)
        self.assertEqual(published, items)
        self.assertEqual(len(enqueued), 2)
        self.assertEqual({entry[0] for entry in enqueued}, {VECTOR_ITEM_KIND})
        self.assertEqual({entry[4] for entry in enqueued}, {7})
        with self.assertRaises(InvalidEdgeVectorError):
            EdgeVectorPublisher(generator, priority=-1)
        with self.assertRaises(InvalidEdgeVectorError):
            publisher.publish(event, "not-callable")  # type: ignore[arg-type]


class TestCenterVectorIngest(unittest.TestCase):
    def setUp(self) -> None:
        self.store = SqliteVectorStore(":memory:")
        self.addCleanup(self.store.close)

    def test_applier_accepts_single_and_batched_payloads(self) -> None:
        applier = VectorIngestApplier(self.store)
        first = _record("evt-1")
        second = _record("evt-2", modality=DESCRIPTION_MODALITY)
        applier(vector_record_to_payload(first))
        applier.apply({"records": [vector_record_to_payload(second)]})
        self.assertEqual(self.store.count(model=MODEL), 2)
        self.assertEqual(
            {
                match.event_id
                for match in self.store.search(
                    VectorQuery(
                        embedding=(1.0, 0.0, 0.0),
                        model=MODEL,
                        modalities=frozenset(
                            {THUMBNAIL_MODALITY, DESCRIPTION_MODALITY}
                        ),
                        limit=10,
                    )
                ).matches
            },
            {"evt-1", "evt-2"},
        )
        with self.assertRaises(InvalidEdgeVectorError):
            applier({"records": []})
        with self.assertRaises(InvalidEdgeVectorError):
            applier("bad")  # type: ignore[arg-type]
        with self.assertRaises(InvalidEdgeVectorError):
            VectorIngestApplier(object())  # type: ignore[arg-type]

    def test_ingestor_applies_vector_items_once_and_reports_failures(self) -> None:
        calls: list[str] = []

        def apply_vector(payload: dict[str, Any]) -> None:
            vector_record_from_payload(payload)
            calls.append(str(payload.get("event_id")))
            if payload.get("event_id") == "evt-fail":
                raise ValueError("store rejected vector")

        ingestor = IdempotentBatchIngestor(
            ":memory:", appliers={IngestItemKind.VECTOR: apply_vector}
        )
        self.addCleanup(ingestor.close)
        receiver = EdgeControlPlaneReceiver(ingestor, clock=lambda: 50.0)
        good = vector_record_to_payload(_record("evt-good"))
        bad = vector_record_to_payload(_record("evt-fail"))
        message = {
            "type": "ingest_batch",
            "node_id": "edge-a",
            "batch_id": "batch-1",
            "items": [
                {
                    "item_id": "vec-good",
                    "idempotency_key": "vector:good",
                    "kind": "vector",
                    "payload": good,
                    "sequence": 1,
                    "node_id": "edge-a",
                },
                {
                    "item_id": "vec-bad",
                    "idempotency_key": "vector:bad",
                    "kind": "vector_record",
                    "payload": bad,
                    "sequence": 2,
                    "node_id": "edge-a",
                },
            ],
        }
        ack = receiver.handle_message("edge-a", message)
        assert ack is not None
        self.assertFalse(ack["acknowledged"])
        self.assertEqual(ack["applied"], 1)
        self.assertEqual(ack["failed"], 1)
        self.assertEqual(ack["counts_by_kind"]["vector"], 1)
        statuses = {result["item_id"]: result["status"] for result in ack["results"]}
        self.assertEqual(statuses, {"vec-good": "applied", "vec-bad": "failed"})
        self.assertIn("applier failed", ack["results"][1]["error"])
        self.assertEqual(calls, ["evt-good", "evt-fail"])
        self.assertEqual(ingestor.stats().by_kind["vector"], 1)
        self.assertIsNone(ingestor.get_item("vec-bad"))

        duplicate = ingestor.ingest_batch(
            "edge-a",
            [message["items"][0]],
            batch_id="batch-2",
        )
        self.assertIs(duplicate.status, BatchIngestStatus.DUPLICATE)
        self.assertEqual(calls, ["evt-good", "evt-fail"])
        self.assertEqual(ingestor.stats().by_kind["vector"], 1)

    def test_end_to_end_vector_batch_writes_to_center_store(self) -> None:
        applier = VectorIngestApplier(self.store)
        ingestor = IdempotentBatchIngestor(":memory:", appliers={"vector": applier})
        self.addCleanup(ingestor.close)
        records = (_record("evt-1"), _record("evt-1", modality=DESCRIPTION_MODALITY))
        result = ingestor.ingest_batch(
            "edge-a",
            [
                {
                    "item_id": f"vec-{index}",
                    "idempotency_key": f"vector:{index}",
                    "kind": IngestItemKind.VECTOR.value,
                    "payload": vector_record_to_payload(record),
                    "sequence": index + 1,
                }
                for index, record in enumerate(records)
            ],
            batch_id="vector-batch",
            now=10.0,
        )
        self.assertTrue(result.acknowledged)
        self.assertEqual(result.applied, 2)
        self.assertEqual(self.store.count(model=MODEL), 2)
        duplicate = ingestor.ingest_batch(
            "edge-a",
            [
                {
                    "item_id": "vec-0",
                    "idempotency_key": "vector:0",
                    "kind": "vector",
                    "payload": vector_record_to_payload(records[0]),
                    "sequence": 1,
                }
            ],
            batch_id="vector-batch-retry",
        )
        self.assertIs(duplicate.status, BatchIngestStatus.DUPLICATE)
        self.assertEqual(self.store.count(model=MODEL), 2)


class TestSingleNodeVectorIndexing(unittest.TestCase):
    def test_local_full_embedding_path_is_idempotent_and_tracks_missing(self) -> None:
        store = SqliteVectorStore(":memory:")
        self.addCleanup(store.close)
        embedder = FakeEmbedder()
        indexer = SingleNodeVectorIndexer(embedder, MODEL, store)
        events = [
            BackfillEvent(
                event_id="evt-full",
                camera_id="front_door",
                site_id="site-a",
                start_time=1766200000.0,
                label="person",
                thumbnail=b"frame-1",
                description="person walking",
            ),
            BackfillEvent(
                event_id="evt-thumb",
                camera_id="front_door",
                site_id="site-a",
                start_time=1766200100.0,
                thumbnail=b"frame-2",
            ),
            BackfillEvent(
                event_id="evt-none",
                camera_id="front_door",
                site_id="site-a",
                start_time=1766200200.0,
            ),
        ]
        first = indexer.index_events(events)
        self.assertEqual(first.processed_events, 3)
        self.assertEqual(first.indexed_records, 3)
        self.assertEqual(first.indexed_thumbnails, 2)
        self.assertEqual(first.indexed_descriptions, 1)
        self.assertEqual(
            first.non_vectorizable,
            (
                NonVectorizableRecord(
                    event_id="evt-none",
                    camera_id="front_door",
                    site_id="site-a",
                    event_time=1766200200.0,
                    missing_modalities=(
                        THUMBNAIL_MODALITY,
                        DESCRIPTION_MODALITY,
                    ),
                ),
                NonVectorizableRecord(
                    event_id="evt-thumb",
                    camera_id="front_door",
                    site_id="site-a",
                    event_time=1766200100.0,
                    missing_modalities=(DESCRIPTION_MODALITY,),
                ),
            ),
        )
        self.assertEqual(store.count(model=MODEL), 3)
        search = store.search(
            VectorQuery(
                embedding=(1.0, 0.0, 0.0),
                model=MODEL,
                modalities=frozenset({THUMBNAIL_MODALITY, DESCRIPTION_MODALITY}),
                limit=10,
            )
        )
        self.assertEqual(
            {match.event_id for match in search.matches},
            {"evt-full", "evt-thumb"},
        )
        self.assertIsNotNone(indexer.get_non_vectorizable("evt-none"))
        self.assertIsNone(indexer.get_non_vectorizable("evt-full"))
        self.assertEqual(len(indexer.non_vectorizable), 2)
        self.assertEqual(indexer.model, MODEL)

        direct = indexer.index_event(events[0])
        self.assertEqual(len(direct), 2)
        self.assertEqual(store.count(model=MODEL), 3)
        self.assertIsNone(indexer.get_non_vectorizable("evt-full"))
        self.assertEqual(indexer.non_vectorizable, first.non_vectorizable)
        self.assertEqual(first.to_dict()["indexed_records"], 3)
        with self.assertRaises(InvalidEdgeVectorError):
            indexer.index_events(["bad"])  # type: ignore[list-item]
        with self.assertRaises(InvalidEdgeVectorError):
            indexer.get_non_vectorizable("")


class TestEdgeAgentVectorDelivery(unittest.IsolatedAsyncioTestCase):
    async def test_edge_offline_accumulates_vectors_and_recovery_uploads_batches(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            clock_value = [100.0]

            def clock() -> float:
                return clock_value[0]

            port = _free_port()
            center_store = SqliteVectorStore(":memory:")
            self.addCleanup(center_store.close)
            embedder = FakeEmbedder()
            agent = EdgeAgent(
                "edge-a",
                "site-a",
                root,
                detector=_person_detector,
                vector_embedder=embedder,
                vector_model=MODEL,
                clock=clock,
                epoch=1,
                segment_seconds=1.0,
                snapshot_ttl=60.0,
                control_plane_url=f"ws://127.0.0.1:{port}/edge/connect",
                reconnect_initial_delay=0.02,
                reconnect_max_delay=0.05,
                connect_timeout=0.2,
                heartbeat_interval=0.1,
                status_interval=0.05,
                batch_size=3,
                ack_timeout=0.25,
            )
            agent.start()
            try:
                self.assertIsNotNone(agent.vector_publisher)
                applied = agent.apply_desired_state(_desired_state())
                self.assertTrue(applied.applied)
                offline_result = agent.process_frame(
                    "front_door",
                    b"offline-frame",
                    timestamp=100.0,
                    duration=0.5,
                    frame_id=1,
                )
                self.assertIsNotNone(offline_result.event_id)
                self.assertIsNotNone(offline_result.snapshot_id)
                pending = agent.outbox.next_batch(limit=100)
                vector_pending = [
                    record for record in pending if record.kind == VECTOR_ITEM_KIND
                ]
                self.assertEqual(len(vector_pending), 2)
                self.assertEqual(len(embedder.thumbnail_calls), 1)
                self.assertEqual(
                    embedder.description_calls,
                    [
                        (
                            str(offline_result.event_id),
                            "person walking near the front door",
                        )
                    ],
                )
                self.assertEqual(
                    {record.payload["modality"] for record in vector_pending},
                    {THUMBNAIL_MODALITY, DESCRIPTION_MODALITY},
                )
                for record in vector_pending:
                    self.assertNotIn("thumbnail", record.payload)
                    self.assertLess(record.size_bytes, 2048)
                self.assertEqual(agent.outbox.metrics().pending_count, 4)

                ingestor = IdempotentBatchIngestor(
                    ":memory:",
                    appliers={IngestItemKind.VECTOR: VectorIngestApplier(center_store)},
                )
                self.addCleanup(ingestor.close)
                receiver = EdgeControlPlaneReceiver(ingestor, clock=clock)
                received: list[dict[str, Any]] = []
                dropped_first_ack = False

                async def server_handler(websocket: Any) -> None:
                    nonlocal dropped_first_ack
                    try:
                        raw = await websocket.recv()
                        received.append(json.loads(raw))
                        await websocket.send(
                            json.dumps(
                                {
                                    "type": "registered",
                                    "node_id": "edge-a",
                                    "session_id": "session-vector",
                                }
                            )
                        )
                        while True:
                            raw = await websocket.recv()
                            message = json.loads(raw)
                            received.append(message)
                            if (
                                message.get("type") == "ingest_batch"
                                and not dropped_first_ack
                            ):
                                dropped_first_ack = True
                                receiver.handle_message("edge-a", message)
                                continue
                            response = receiver.handle_message("edge-a", message)
                            if response is not None:
                                await websocket.send(json.dumps(response))
                    except ConnectionClosed:
                        return

                async with serve(server_handler, "127.0.0.1", port):
                    await agent.connect()
                    await _wait_until(
                        lambda: bool(
                            agent.client is not None
                            and agent.client.connected
                            and agent.outbox.metrics().to_dict()["pending_count"] == 0
                            and receiver.latest_status("edge-a") is not None
                        )
                    )
                    self.assertTrue(dropped_first_ack)
                    self.assertEqual(
                        len(ingestor.list_items(node_id="edge-a", kind="vector")),
                        2,
                    )
                    self.assertEqual(center_store.count(model=MODEL), 2)
                    matches = center_store.search(
                        VectorQuery(
                            embedding=(1.0, 0.0, 0.0),
                            model=MODEL,
                            modalities=frozenset(
                                {THUMBNAIL_MODALITY, DESCRIPTION_MODALITY}
                            ),
                            limit=10,
                        )
                    ).matches
                    self.assertEqual(
                        {match.event_id for match in matches},
                        {str(offline_result.event_id)},
                    )
                    self.assertEqual(
                        {match.modality for match in matches},
                        {THUMBNAIL_MODALITY, DESCRIPTION_MODALITY},
                    )
                    await asyncio.sleep(0.05)
            finally:
                await agent.stop()
                agent.close()

    async def test_invalid_vector_embedder_configuration_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(Exception):
                EdgeAgent(
                    "edge-a",
                    "site-a",
                    Path(directory),
                    vector_embedder=FakeEmbedder(),
                )
            with self.assertRaises(Exception):
                EdgeAgent(
                    "edge-a",
                    "site-a",
                    Path(directory),
                    vector_model=MODEL,
                )


if __name__ == "__main__":
    unittest.main()
