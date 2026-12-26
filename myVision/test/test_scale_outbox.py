"""Tests for the persistent bounded event outbox."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from myVision.scale.outbox import (
    EventOutbox,
    InvalidOutboxError,
    Outbox,
    OutboxBackpressureError,
    OutboxClosedError,
    OutboxNotFoundError,
    OutboxOverflowPolicy,
)


class FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class TestEventOutbox(unittest.TestCase):
    def test_enqueue_peek_ack_checkpoint_and_monotonic_sequences(self) -> None:
        with EventOutbox(clock=FakeClock(100.0)) as outbox:
            first = outbox.enqueue(
                "event",
                {"event_id": "e1", "camera": "front"},
                item_id="item-1",
                idempotency_key="idem-1",
                priority=1,
                now=100.0,
            )
            assert first is not None
            second = outbox.enqueue(
                "recording_index",
                {"segment_id": "seg-1"},
                item_id="item-2",
                priority=2,
                now=101.0,
            )
            assert second is not None
            third = outbox.enqueue(
                "config_status",
                {"version": 4},
                item_id="item-3",
                now=102.0,
            )
            assert third is not None

            duplicate = outbox.enqueue(
                "event",
                {"event_id": "different"},
                item_id="item-1",
                idempotency_key="idem-1",
                now=103.0,
            )
            self.assertEqual(duplicate, first)
            self.assertEqual([record.sequence for record in outbox.peek()], [1, 2, 3])
            self.assertEqual(
                [record.sequence for record in outbox.peek(after_sequence=1)],
                [2, 3],
            )
            self.assertEqual(
                [record.sequence for record in outbox.peek(limit=5, kinds=["event"])],
                [1],
            )
            self.assertEqual(
                [
                    record.sequence
                    for record in outbox.peek(
                        kinds=["recording_index", "config_status"]
                    )
                ],
                [2, 3],
            )
            self.assertEqual(
                [record.sequence for record in outbox.next_batch(checkpoint="upload")],
                [1, 2, 3],
            )

            self.assertEqual(outbox.acknowledge(2, checkpoint="upload", now=110.0), 2)
            checkpoint = outbox.load_checkpoint("upload")
            self.assertEqual(checkpoint.sequence, 2)
            self.assertEqual(checkpoint.updated_at, 110.0)
            self.assertEqual(outbox.checkpoint("upload").sequence, 2)
            self.assertEqual(outbox.load_checkpoint("default").sequence, 0)
            self.assertEqual(
                [record.sequence for record in outbox.next_batch(checkpoint="upload")],
                [3],
            )
            self.assertEqual([record.sequence for record in outbox.next_batch()], [3])

            # Re-acknowledging is idempotent; future sequences are rejected.
            self.assertEqual(outbox.acknowledge(2, checkpoint="upload", now=120.0), 0)
            self.assertEqual(
                outbox.load_checkpoint("upload").updated_at,
                110.0,
            )
            with self.assertRaises(InvalidOutboxError):
                outbox.acknowledge(99)

            fourth = outbox.enqueue("stats", {"fps": 5}, item_id="item-4", now=105.0)
            assert fourth is not None
            self.assertEqual(fourth.sequence, 4)
            # Deleted sequence numbers are never reused after restart either.
            metrics = outbox.metrics(checkpoint="upload")
            self.assertEqual(metrics.enqueued_total, 4)
            self.assertEqual(metrics.acknowledged_total, 2)
            self.assertEqual(metrics.pending_count, 2)
            self.assertEqual(metrics.latest_sequence, 4)
            self.assertEqual(metrics.checkpoint_sequence, 2)
            self.assertEqual(metrics.dropped_total, 0)
            self.assertEqual(metrics.failure_total, 0)
            self.assertEqual(metrics.backpressure_total, 0)
            self.assertEqual(outbox.stats().to_dict()["pending_count"], 2)

    def test_restart_recovers_pending_records_checkpoint_failures_and_metrics(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "outbox.sqlite3"
            clock = FakeClock(100.0)
            with EventOutbox(
                path, clock=clock, max_records=5, max_bytes=4096
            ) as outbox:
                first = outbox.enqueue(
                    "event",
                    {"event_id": "e1"},
                    item_id="item-1",
                    idempotency_key="idem-1",
                    priority=1,
                    now=100.0,
                )
                assert first is not None
                second = outbox.enqueue(
                    "recording_index",
                    {"segment_id": "seg-1"},
                    item_id="item-2",
                    priority=4,
                    now=101.0,
                )
                assert second is not None
                outbox.mark_attempt(second.sequence, now=102.0)
                failure = outbox.record_failure(
                    "center unreachable", sequence=second.sequence, now=103.0
                )
                self.assertEqual(failure.sequence, 2)
                outbox.acknowledge(first.sequence, checkpoint="upload", now=104.0)
                before = outbox.metrics(checkpoint="upload")

            with EventOutbox(
                path, clock=clock, max_records=5, max_bytes=4096
            ) as reopened:
                pending = reopened.peek()
                self.assertEqual([record.sequence for record in pending], [2])
                recovered = pending[0]
                self.assertEqual(recovered.item_id, "item-2")
                self.assertEqual(recovered.payload, {"segment_id": "seg-1"})
                self.assertEqual(recovered.attempts, 2)
                self.assertEqual(recovered.last_error, "center unreachable")
                checkpoint = reopened.load_checkpoint("upload")
                self.assertEqual(checkpoint.sequence, 1)
                self.assertEqual(checkpoint.updated_at, 104.0)
                failures = reopened.list_failures()
                self.assertEqual(len(failures), 1)
                self.assertEqual(failures[0].error, "center unreachable")
                self.assertEqual(failures[0].sequence, 2)
                self.assertEqual(reopened.metrics(checkpoint="upload"), before)
                third = reopened.enqueue(
                    "stats", {"fps": 5}, item_id="item-3", now=105.0
                )
                assert third is not None
                self.assertEqual(third.sequence, 3)
                self.assertEqual(
                    reopened.metrics(checkpoint="upload").latest_sequence, 3
                )

    def test_full_capacity_backpressure_and_recovery_after_ack(self) -> None:
        with EventOutbox(max_records=2) as outbox:
            first = outbox.enqueue("event", {"n": 1}, item_id="one")
            second = outbox.enqueue("event", {"n": 2}, item_id="two")
            assert first is not None and second is not None
            with self.assertRaises(OutboxBackpressureError):
                outbox.enqueue("event", {"n": 3}, item_id="three")
            with self.assertRaises(OutboxBackpressureError):
                outbox.enqueue("event", {"n": 4}, item_id="four", wait_timeout=0.01)
            metrics = outbox.metrics()
            self.assertEqual(metrics.pending_count, 2)
            self.assertEqual(metrics.enqueued_total, 2)
            self.assertEqual(metrics.backpressure_total, 2)
            self.assertEqual(metrics.dropped_total, 0)
            self.assertIsNone(outbox.get(3))

            self.assertEqual(outbox.acknowledge(first.sequence), 1)
            third = outbox.enqueue("event", {"n": 3}, item_id="three")
            assert third is not None
            self.assertEqual(third.sequence, 3)
            metrics = outbox.metrics()
            self.assertEqual(metrics.pending_count, 2)
            self.assertEqual(metrics.enqueued_total, 3)
            self.assertEqual(metrics.acknowledged_total, 1)
            self.assertEqual(metrics.backpressure_total, 2)
            self.assertEqual([record.sequence for record in outbox.peek()], [2, 3])

    def test_drop_lowest_priority_policy_evicts_and_counts_drops(self) -> None:
        with EventOutbox(
            max_records=3,
            overflow_policy=OutboxOverflowPolicy.DROP_LOWEST_PRIORITY,
        ) as outbox:
            first = outbox.enqueue("event", {"n": 1}, item_id="one", priority=1)
            second = outbox.enqueue("event", {"n": 2}, item_id="two", priority=5)
            third = outbox.enqueue("event", {"n": 3}, item_id="three", priority=0)
            assert first is not None and second is not None and third is not None
            fourth = outbox.enqueue("event", {"n": 4}, item_id="four", priority=10)
            assert fourth is not None
            # Oldest lowest-priority record (sequence 3) is evicted first.
            self.assertEqual([record.sequence for record in outbox.peek()], [1, 2, 4])
            incoming = outbox.enqueue("event", {"n": 5}, item_id="five", priority=-5)
            self.assertIsNone(incoming)
            self.assertEqual([record.sequence for record in outbox.peek()], [1, 2, 4])
            metrics = outbox.metrics()
            self.assertEqual(metrics.pending_count, 3)
            self.assertEqual(metrics.dropped_total, 2)
            self.assertEqual(metrics.enqueued_total, 5)
            self.assertEqual(metrics.latest_sequence, 5)
            self.assertEqual(metrics.backpressure_total, 0)
            self.assertEqual(outbox.get(3), None)
            self.assertEqual(outbox.get(5), None)

        with EventOutbox(
            max_records=10,
            max_bytes=250,
            overflow_policy=OutboxOverflowPolicy.DROP_LOWEST_PRIORITY,
        ) as outbox:
            first = outbox.enqueue(
                "event", {"data": "a" * 100}, item_id="one", priority=1
            )
            second = outbox.enqueue(
                "event", {"data": "b" * 100}, item_id="two", priority=1
            )
            third = outbox.enqueue(
                "event", {"data": "c" * 100}, item_id="three", priority=1
            )
            assert first is not None and second is not None and third is not None
            metrics = outbox.metrics()
            self.assertEqual(metrics.pending_count, 2)
            self.assertLessEqual(metrics.pending_bytes, 250)
            self.assertEqual(metrics.dropped_total, 1)
            self.assertEqual([record.sequence for record in outbox.peek()], [2, 3])
            oversized = outbox.enqueue("event", {"data": "x" * 500}, item_id="huge")
            self.assertIsNone(oversized)
            self.assertEqual(outbox.metrics().dropped_total, 2)

    def test_delete_matching_records_preserves_other_kinds(self) -> None:
        outbox = EventOutbox(":memory:", clock=FakeClock(100.0))
        self.addCleanup(outbox.close)
        outbox.enqueue(
            "recording_index",
            {"id": "seg-1"},
            item_id="seg-1",
            idempotency_key="recording_index:seg-1",
        )
        outbox.enqueue(
            "recording_index",
            {"id": "seg-2"},
            item_id="seg-2",
            idempotency_key="recording_index:seg-2",
        )
        outbox.enqueue(
            "event",
            {"id": "evt-1"},
            item_id="evt-1",
            idempotency_key="event:evt-1",
        )
        outbox.enqueue(
            "snapshot_index",
            {"id": "snap-1"},
            item_id="snap-1",
            idempotency_key="snapshot_index:snap-1",
        )
        self.assertEqual(outbox.delete_by_kinds(["recording_index"]), 2)
        self.assertEqual(
            [record.kind for record in outbox.peek()],
            ["event", "snapshot_index"],
        )
        self.assertEqual(outbox.delete_by_item_ids(["evt-1"]), 1)
        self.assertEqual(outbox.delete_by_item_ids([]), 0)
        self.assertEqual(
            outbox.delete_by_idempotency_keys(["snapshot_index:snap-1"]), 1
        )
        self.assertEqual(outbox.peek(), ())
        self.assertEqual(outbox.metrics().pending_count, 0)
        with self.assertRaises(InvalidOutboxError):
            outbox.delete_by_kinds("event")
        with self.assertRaises(InvalidOutboxError):
            outbox.delete_by_item_ids([""])
        outbox.close()
        with self.assertRaises(OutboxClosedError):
            outbox.delete_by_kinds(["event"])

    def test_failure_metrics_validation_and_closed_state(self) -> None:
        outbox = EventOutbox(clock=FakeClock(50.0), max_records=2)
        record = outbox.enqueue("stats", {"fps": 5}, item_id="stats-1", now=50.0)
        assert record is not None
        attempted = outbox.mark_attempt(record.sequence, now=51.0)
        self.assertEqual(attempted.attempts, 1)
        self.assertEqual(attempted.updated_at, 51.0)
        failure = outbox.record_failure(
            "upload timeout", sequence=record.sequence, now=52.0
        )
        self.assertEqual(failure.id, 1)
        self.assertEqual(failure.sequence, 1)
        failed_record = outbox.get(record.sequence)
        assert failed_record is not None
        self.assertEqual(failed_record.attempts, 2)
        self.assertEqual(failed_record.last_error, "upload timeout")
        second_failure = outbox.record_failure("heartbeat lost", now=53.0)
        self.assertEqual(second_failure.id, 2)
        self.assertIsNone(second_failure.sequence)
        self.assertEqual(
            [item.error for item in outbox.list_failures()],
            ["heartbeat lost", "upload timeout"],
        )
        self.assertEqual(len(outbox.list_failures(limit=1)), 1)
        metrics = outbox.metrics()
        self.assertEqual(metrics.failure_total, 2)
        self.assertEqual(metrics.pending_count, 1)
        self.assertEqual(metrics.to_dict()["failure_total"], 2)

        with self.assertRaises(OutboxNotFoundError):
            outbox.mark_attempt(99)
        with self.assertRaises(OutboxNotFoundError):
            outbox.record_failure("missing", sequence=99)
        with self.assertRaises(InvalidOutboxError):
            outbox.enqueue("", {"ok": True})
        with self.assertRaises(InvalidOutboxError):
            outbox.enqueue("event", "not a mapping")  # type: ignore[arg-type]
        with self.assertRaises(InvalidOutboxError):
            outbox.enqueue("event", {"bad": float("nan")})
        with self.assertRaises(InvalidOutboxError):
            outbox.enqueue("event", {"ok": True}, priority=True)  # type: ignore[arg-type]
        with self.assertRaises(InvalidOutboxError):
            outbox.enqueue("event", {"ok": True}, wait_timeout=-1.0)
        with self.assertRaises(InvalidOutboxError):
            outbox.enqueue("event", {"ok": True}, now=float("inf"))
        with self.assertRaises(InvalidOutboxError):
            EventOutbox(overflow_policy="invalid")
        with self.assertRaises(InvalidOutboxError):
            EventOutbox(max_records=0)
        self.assertTrue(issubclass(Outbox, EventOutbox))
        self.assertFalse(outbox.closed)
        outbox.close()
        self.assertTrue(outbox.closed)
        with self.assertRaises(OutboxClosedError):
            outbox.enqueue("event", {"ok": True})
        with self.assertRaises(OutboxClosedError):
            outbox.metrics()
        outbox.close()


if __name__ == "__main__":
    unittest.main()
