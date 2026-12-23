"""Tests for hourly flow count aggregation."""

import datetime
import os
import queue
import tempfile
import threading
import unittest
from unittest.mock import patch

from peewee import SqliteDatabase

from myVision.models import FlowCount
from myVision.track.flow_counter import FlowCrossing
from myVision.track.flow_writer import FlowCountWriter, bucket_start_for

TEMP_DIR = tempfile.mkdtemp(prefix="frigate-flow-test-")
DATABASE = SqliteDatabase(os.path.join(TEMP_DIR, "flow.db"))


class FakeDispatcher:
    def __init__(self) -> None:
        self.comms = []
        self.published = []

    def publish(self, topic, payload, retain=False) -> None:
        self.published.append((topic, payload, retain))


def crossing(frame_time: float, direction: str = "in") -> FlowCrossing:
    return FlowCrossing(
        camera="cam",
        line="gate",
        direction=direction,
        label="person",
        frame_time=frame_time,
    )


class TestFlowCountWriter(unittest.TestCase):
    def setUp(self) -> None:
        DATABASE.bind([FlowCount])
        DATABASE.connect(reuse_if_open=True)
        DATABASE.create_tables([FlowCount])
        FlowCount.delete().execute()

    def tearDown(self) -> None:
        DATABASE.drop_tables([FlowCount])
        DATABASE.close()

    def run_writer(self, events: list[FlowCrossing]) -> FakeDispatcher:
        flow_queue: queue.Queue = queue.Queue()

        for event in events:
            flow_queue.put(event)

        dispatcher = FakeDispatcher()
        stop_event = threading.Event()
        writer = FlowCountWriter(
            flow_queue,
            stop_event,
            dispatcher,
            flush_interval=3600,
        )
        writer.start()
        stop_event.set()
        writer.join(timeout=5)

        return dispatcher

    def test_same_hour_accumulates_single_row(self) -> None:
        base = datetime.datetime(2026, 1, 1, 10, 5, tzinfo=datetime.UTC).timestamp()
        dispatcher = self.run_writer([crossing(base), crossing(base + 60)])

        rows = list(FlowCount.select())

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].count, 2)
        self.assertEqual(rows[0].bucket_start, datetime.datetime(2026, 1, 1, 10))
        self.assertEqual(dispatcher.published[0][0], "flow_counting")
        self.assertEqual(dispatcher.published[0][1]["total"], 2)

    def test_crossing_hour_boundary_creates_two_rows(self) -> None:
        first = datetime.datetime(2026, 1, 1, 10, 59, tzinfo=datetime.UTC).timestamp()
        second = datetime.datetime(2026, 1, 1, 11, 1, tzinfo=datetime.UTC).timestamp()
        self.run_writer([crossing(first), crossing(second)])

        buckets = sorted(row.bucket_start for row in FlowCount.select())

        self.assertEqual(
            buckets,
            [
                datetime.datetime(2026, 1, 1, 10),
                datetime.datetime(2026, 1, 1, 11),
            ],
        )

    def test_restart_continues_existing_aggregate(self) -> None:
        base = datetime.datetime(2026, 1, 1, 10, 30, tzinfo=datetime.UTC).timestamp()

        self.run_writer([crossing(base)])
        dispatcher = self.run_writer([crossing(base + 120)])

        rows = list(FlowCount.select())

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].count, 2)
        self.assertEqual(dispatcher.published[0][1]["count"], 1)
        self.assertEqual(dispatcher.published[0][1]["total"], 2)

    def test_directions_are_separate_rows(self) -> None:
        base = datetime.datetime(2026, 1, 1, 10, 30, tzinfo=datetime.UTC).timestamp()
        self.run_writer([crossing(base, "in"), crossing(base, "out")])

        rows = {row.direction: row.count for row in FlowCount.select()}

        self.assertEqual(rows, {"in": 1, "out": 1})

    def test_bucket_start_is_naive_utc_hour(self) -> None:
        moment = datetime.datetime(2026, 1, 1, 10, 45, tzinfo=datetime.UTC).timestamp()

        self.assertEqual(
            bucket_start_for(moment),
            datetime.datetime(2026, 1, 1, 10),
        )

    def test_counts_persist_without_mqtt_client(self) -> None:
        base = datetime.datetime(2026, 1, 1, 10, 30, tzinfo=datetime.UTC).timestamp()
        dispatcher = self.run_writer([crossing(base)])

        self.assertEqual(dispatcher.comms, [])
        self.assertEqual(FlowCount.select().count(), 1)
        self.assertEqual(FlowCount.get().count, 1)

    def test_flush_does_not_require_transaction_support(self) -> None:
        # The production database is a SqliteQueueDatabase, which has no
        # atomic(); each upsert must stand on its own.
        base = datetime.datetime(2026, 1, 1, 10, 30, tzinfo=datetime.UTC).timestamp()

        with patch.object(
            DATABASE,
            "atomic",
            side_effect=AssertionError("atomic() is not available"),
        ):
            dispatcher = self.run_writer([crossing(base)])

        self.assertEqual(FlowCount.select().count(), 1)
        self.assertEqual(dispatcher.published[0][1]["total"], 1)


if __name__ == "__main__":
    unittest.main()
