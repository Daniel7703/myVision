"""Tests for idempotent center batch ingest."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from myVision.scale.ingest import (
    BatchIngestStatus,
    IdempotentBatchIngestor,
    IngestClosedError,
    IngestItemKind,
    IngestItemStatus,
    InvalidIngestError,
)
from myVision.scale.outbox import EventOutbox


class TestIdempotentBatchIngestor(unittest.TestCase):
    def test_ingest_dedupes_duplicate_batches_and_reports_conflicts(self) -> None:
        ingestor = IdempotentBatchIngestor(":memory:")
        self.addCleanup(ingestor.close)
        items = [
            {
                "item_id": "evt-1",
                "idempotency_key": "idem-1",
                "kind": "event",
                "payload": {"camera_id": "front_door", "label": "person"},
                "sequence": 1,
            },
            {
                "event_id": "rec-2",
                "idempotency_key": "idem-2",
                "kind": "recording_segment",
                "payload": {"segment_id": "node:cam:main:1:000001"},
                "sequence": 2,
            },
            {
                "id": "snap-3",
                "idempotency_key": "idem-3",
                "kind": "snapshot_index",
                "payload": {"snapshot_id": "snap-1", "camera_id": "front_door"},
                "sequence": 3,
            },
        ]
        result = ingestor.ingest_batch("edge-a", items, batch_id="batch-1", now=500.0)
        self.assertIs(result.status, BatchIngestStatus.APPLIED)
        self.assertTrue(result.acknowledged)
        self.assertEqual(result.batch_id, "batch-1")
        self.assertEqual(result.node_id, "edge-a")
        self.assertEqual(result.applied, 3)
        self.assertEqual(result.duplicates, 0)
        self.assertEqual(result.failed, 0)
        self.assertEqual(result.acknowledged_item_ids, ("evt-1", "rec-2", "snap-3"))
        self.assertEqual(
            result.acknowledged_idempotency_keys,
            ("idem-1", "idem-2", "idem-3"),
        )
        self.assertEqual(
            result.counts_by_kind,
            {"event": 1, "recording_index": 1, "snapshot_index": 1, "vector": 0},
        )
        self.assertEqual(result.received_at, 500.0)
        self.assertEqual(
            [item.status for item in result.results],
            [IngestItemStatus.APPLIED] * 3,
        )
        self.assertEqual([item.sequence for item in result.results], [1, 2, 3])

        stats = ingestor.stats()
        self.assertEqual(stats.total_items, 3)
        self.assertEqual(
            stats.by_kind,
            {"event": 1, "recording_index": 1, "snapshot_index": 1, "vector": 0},
        )
        self.assertEqual(stats.by_node, {"edge-a": 3})
        stored = ingestor.get_item("evt-1")
        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertEqual(stored.kind, "event")
        self.assertEqual(stored.node_id, "edge-a")
        self.assertEqual(stored.payload, {"camera_id": "front_door", "label": "person"})
        self.assertEqual(stored.sequence, 1)
        self.assertEqual(stored.batch_id, "batch-1")
        self.assertEqual(
            ingestor.get_by_idempotency_key("idem-2").item_id,  # type: ignore[union-attr]
            "rec-2",
        )
        self.assertEqual(
            [item.item_id for item in ingestor.list_items(node_id="edge-a")],
            ["evt-1", "rec-2", "snap-3"],
        )
        self.assertEqual(
            [item.item_id for item in ingestor.list_items(kind=IngestItemKind.EVENT)],
            ["evt-1"],
        )

        duplicate = ingestor.ingest_batch(
            "edge-a", items, batch_id="batch-2", now=501.0
        )
        self.assertIs(duplicate.status, BatchIngestStatus.DUPLICATE)
        self.assertTrue(duplicate.acknowledged)
        self.assertEqual(duplicate.applied, 0)
        self.assertEqual(duplicate.duplicates, 3)
        self.assertEqual(duplicate.failed, 0)
        self.assertEqual(len(duplicate.acknowledged_item_ids), 3)
        self.assertEqual(
            [item.status for item in duplicate.results],
            [IngestItemStatus.DUPLICATE] * 3,
        )
        self.assertEqual(ingestor.stats().total_items, 3)

        conflicts = [
            {
                "item_id": "evt-1",
                "idempotency_key": "other-key",
                "kind": "event",
                "payload": {"camera_id": "front_door", "label": "person"},
                "sequence": 1,
            },
            {
                "item_id": "evt-other",
                "idempotency_key": "idem-1",
                "kind": "event",
                "payload": {"camera_id": "front_door", "label": "person"},
                "sequence": 1,
            },
            {
                "item_id": "evt-1",
                "idempotency_key": "idem-1",
                "kind": "event",
                "payload": {"camera_id": "front_door", "label": "car"},
                "sequence": 1,
            },
        ]
        rejected = ingestor.ingest_batch("edge-a", conflicts, batch_id="batch-3")
        self.assertIs(rejected.status, BatchIngestStatus.FAILED)
        self.assertFalse(rejected.acknowledged)
        self.assertEqual(rejected.applied, 0)
        self.assertEqual(rejected.failed, 3)
        self.assertTrue(
            all(item.status is IngestItemStatus.FAILED for item in rejected.results)
        )
        self.assertTrue(
            all("conflict" in (item.error or "") for item in rejected.results)
        )
        self.assertEqual(ingestor.stats().total_items, 3)
        self.assertEqual(
            ingestor.get_item("evt-1").payload,  # type: ignore[union-attr]
            {"camera_id": "front_door", "label": "person"},
        )

    def test_ack_loss_retry_clears_outbox_only_after_center_ack(self) -> None:
        with EventOutbox(":memory:", max_records=10) as outbox:
            outbox.enqueue(
                "event",
                {"camera_id": "front_door", "label": "person"},
                item_id="out-evt-1",
                idempotency_key="out-idem-1",
                now=100.0,
            )
            outbox.enqueue(
                "recording_index",
                {"segment_id": "node:front_door:main:1:000001"},
                item_id="out-rec-2",
                idempotency_key="out-idem-2",
                now=101.0,
            )
            outbox.enqueue(
                "snapshot_index",
                {"snapshot_id": "snap-1"},
                item_id="out-snap-3",
                idempotency_key="out-idem-3",
                now=102.0,
            )
            records = outbox.next_batch(limit=10, checkpoint="edge-upload")
            self.assertEqual(len(records), 3)
            items = [
                {
                    "item_id": record.item_id,
                    "idempotency_key": record.idempotency_key,
                    "kind": record.kind,
                    "payload": record.payload,
                    "sequence": record.sequence,
                }
                for record in records
            ]

            with IdempotentBatchIngestor(":memory:") as ingestor:
                first = ingestor.ingest_batch("edge-a", items, batch_id="sync-1")
                self.assertIs(first.status, BatchIngestStatus.APPLIED)
                self.assertEqual(first.applied, 3)
                # Simulate an acknowledgment lost before the edge processed it.
                self.assertEqual(len(outbox.peek(limit=10)), 3)
                self.assertEqual(
                    outbox.load_checkpoint("edge-upload").sequence,
                    0,
                )
                retry = ingestor.ingest_batch("edge-a", items, batch_id="sync-2")
                self.assertIs(retry.status, BatchIngestStatus.DUPLICATE)
                self.assertEqual(retry.applied, 0)
                self.assertEqual(retry.duplicates, 3)
                self.assertTrue(retry.acknowledged)
                self.assertEqual(ingestor.stats().total_items, 3)

                deleted = outbox.acknowledge(
                    records[-1].sequence,
                    checkpoint="edge-upload",
                    now=110.0,
                )
                self.assertEqual(deleted, 3)
                self.assertEqual(outbox.peek(limit=10), ())
                self.assertEqual(
                    outbox.next_batch(limit=10, checkpoint="edge-upload"), ()
                )
                checkpoint = outbox.load_checkpoint("edge-upload")
                self.assertEqual(checkpoint.sequence, records[-1].sequence)
                self.assertEqual(checkpoint.updated_at, 110.0)
                metrics = outbox.metrics(checkpoint="edge-upload")
                self.assertEqual(metrics.acknowledged_total, 3)
                self.assertEqual(metrics.pending_count, 0)
                self.assertEqual(metrics.checkpoint_sequence, records[-1].sequence)

    def test_out_of_order_backfill_partial_failure_and_retry(self) -> None:
        with IdempotentBatchIngestor(":memory:") as ingestor:
            first = ingestor.ingest_batch(
                "edge-a",
                [
                    {
                        "item_id": "event-5",
                        "idempotency_key": "event-5",
                        "kind": "event",
                        "payload": {"camera_id": "front_door", "label": "person"},
                        "sequence": 5,
                    },
                    {
                        "item_id": "rec-2",
                        "idempotency_key": "rec-2",
                        "kind": "recording_index",
                        "payload": {"segment_id": "seg-2"},
                        "sequence": 2,
                    },
                ],
                batch_id="backfill-1",
            )
            self.assertIs(first.status, BatchIngestStatus.APPLIED)
            self.assertEqual(first.applied, 2)

            mixed = ingestor.ingest_batch(
                "edge-a",
                [
                    {
                        "item_id": "snap-9",
                        "idempotency_key": "snap-9",
                        "kind": "snapshot_index",
                        "payload": {"snapshot_id": "snap-9"},
                        "sequence": 9,
                    },
                    {
                        "item_id": "bad-missing-key",
                        "kind": "event",
                        "payload": {},
                    },
                    {
                        "item_id": "bad-kind",
                        "idempotency_key": "bad-kind",
                        "kind": "unsupported_kind",
                        "payload": {},
                    },
                    {
                        "item_id": "event-5",
                        "idempotency_key": "event-5",
                        "kind": "event",
                        "payload": {"changed": True},
                        "sequence": 5,
                    },
                    {
                        "item_id": "event-12",
                        "idempotency_key": "event-12",
                        "kind": "event",
                        "payload": {"camera_id": "garage"},
                        "sequence": 12,
                    },
                ],
                batch_id="backfill-2",
            )
            self.assertIs(mixed.status, BatchIngestStatus.PARTIAL_FAILURE)
            self.assertFalse(mixed.acknowledged)
            self.assertEqual(mixed.applied, 2)
            self.assertEqual(mixed.duplicates, 0)
            self.assertEqual(mixed.failed, 3)
            self.assertEqual(mixed.acknowledged_item_ids, ("snap-9", "event-12"))
            self.assertEqual(
                mixed.counts_by_kind,
                {"snapshot_index": 1, "event": 1, "recording_index": 0, "vector": 0},
            )
            self.assertEqual(ingestor.stats().total_items, 4)
            self.assertEqual(
                ingestor.get_item("event-5").payload,  # type: ignore[union-attr]
                {"camera_id": "front_door", "label": "person"},
            )

            corrected = ingestor.ingest_batch(
                "edge-a",
                [
                    {
                        "item_id": "snap-9",
                        "idempotency_key": "snap-9",
                        "kind": "snapshot_index",
                        "payload": {"snapshot_id": "snap-9"},
                        "sequence": 9,
                    },
                    {
                        "item_id": "bad-missing-key",
                        "idempotency_key": "bad-missing-key",
                        "kind": "event",
                        "payload": {},
                        "sequence": 10,
                    },
                    {
                        "item_id": "bad-kind",
                        "idempotency_key": "bad-kind",
                        "kind": "event",
                        "payload": {"corrected": True},
                        "sequence": 11,
                    },
                    {
                        "item_id": "event-5",
                        "idempotency_key": "event-5",
                        "kind": "event",
                        "payload": {"camera_id": "front_door", "label": "person"},
                        "sequence": 5,
                    },
                ],
                batch_id="backfill-3",
            )
            self.assertIs(corrected.status, BatchIngestStatus.APPLIED)
            self.assertEqual(corrected.applied, 2)
            self.assertEqual(corrected.duplicates, 2)
            self.assertEqual(corrected.failed, 0)
            self.assertTrue(corrected.acknowledged)
            self.assertEqual(ingestor.stats().total_items, 6)
            self.assertEqual(
                [item.item_id for item in ingestor.list_items()],
                [
                    "event-5",
                    "rec-2",
                    "snap-9",
                    "event-12",
                    "bad-missing-key",
                    "bad-kind",
                ],
            )
            self.assertEqual(
                ingestor.get_item("bad-kind").payload,  # type: ignore[union-attr]
                {"corrected": True},
            )

    def test_restart_persistence_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ingest.sqlite3"
            item = {
                "item_id": "persisted-event",
                "idempotency_key": "persisted-key",
                "kind": "event",
                "payload": {"camera_id": "front_door"},
                "sequence": 7,
            }
            with IdempotentBatchIngestor(path, clock=lambda: 200.0) as ingestor:
                self.assertTrue(ingestor.ingest_batch("edge-a", [item]).acknowledged)
            with IdempotentBatchIngestor(path, clock=lambda: 201.0) as reopened:
                self.assertEqual(reopened.stats().total_items, 1)
                self.assertEqual(
                    reopened.get_item("persisted-event").sequence,  # type: ignore[union-attr]
                    7,
                )
                duplicate = reopened.ingest_batch("edge-a", [item])
                self.assertIs(duplicate.status, BatchIngestStatus.DUPLICATE)
                self.assertTrue(duplicate.acknowledged)
                new_item = {
                    "item_id": "second-event",
                    "idempotency_key": "second-key",
                    "kind": "event",
                    "payload": {"camera_id": "garage"},
                }
                result = reopened.ingest_batch("edge-a", [new_item])
                self.assertIs(result.status, BatchIngestStatus.APPLIED)
                self.assertEqual(result.received_at, 201.0)
                self.assertEqual(reopened.stats().total_items, 2)

        with self.assertRaises(InvalidIngestError):
            IdempotentBatchIngestor(":memory:", clock="not-callable")  # type: ignore[arg-type]

        ingestor = IdempotentBatchIngestor(":memory:")
        try:
            with self.assertRaises(InvalidIngestError):
                ingestor.ingest_batch("", [item])
            with self.assertRaises(InvalidIngestError):
                ingestor.ingest_batch("edge-a", [])
            with self.assertRaises(InvalidIngestError):
                ingestor.ingest_batch("edge-a", "not-a-list")  # type: ignore[arg-type]
            with self.assertRaises(InvalidIngestError):
                ingestor.ingest_batch("edge-a", [item], now=-1.0)
            wrong_node = ingestor.ingest_batch(
                "edge-a",
                [
                    {
                        **item,
                        "node_id": "edge-b",
                    }
                ],
            )
            self.assertIs(wrong_node.status, BatchIngestStatus.FAILED)
            self.assertEqual(wrong_node.failed, 1)
            with self.assertRaises(InvalidIngestError):
                ingestor.list_items(limit=0)
        finally:
            ingestor.close()
        with self.assertRaises(IngestClosedError):
            ingestor.ingest_batch("edge-a", [item])
        with self.assertRaises(IngestClosedError):
            ingestor.get_item("persisted-event")


if __name__ == "__main__":
    unittest.main()
