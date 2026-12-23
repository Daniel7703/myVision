"""Tests for review process startup and watchlist review updates."""

import datetime
import unittest
from unittest.mock import MagicMock, patch

from peewee import SqliteDatabase

from myVision.models import ReviewSegment
from myVision.review.maintainer import ReviewSegmentMaintainer
from myVision.review.review import ReviewProcess


class TestReviewProcessStartup(unittest.TestCase):
    def make_process(self, stop_event: MagicMock) -> ReviewProcess:
        config = MagicMock()
        config.database.path = "/tmp/frigate-test.db"
        config.cameras = {}
        return ReviewProcess(config, stop_event)

    def test_binds_review_segment_and_joins_maintainer(self):
        stop_event = MagicMock()
        stop_event.is_set.return_value = True
        process = self.make_process(stop_event)

        with (
            patch.object(ReviewProcess, "pre_run_setup"),
            patch("myVision.review.review.SqliteQueueDatabase") as db_cls,
            patch("myVision.review.review.ReviewSegmentMaintainer") as maintainer_cls,
        ):
            process.run()

        db_cls.return_value.bind.assert_called_once_with([ReviewSegment])
        maintainer_cls.return_value.start.assert_called_once_with()
        maintainer_cls.return_value.join.assert_called_once_with()

    def test_unexpected_maintainer_exit_fails_the_process(self):
        stop_event = MagicMock()
        stop_event.is_set.return_value = False
        process = self.make_process(stop_event)

        with (
            patch.object(ReviewProcess, "pre_run_setup"),
            patch("myVision.review.review.SqliteQueueDatabase"),
            patch("myVision.review.review.ReviewSegmentMaintainer"),
            self.assertRaisesRegex(RuntimeError, "exited unexpectedly"),
        ):
            process.run()


class TestWatchlistReviewLookup(unittest.TestCase):
    def setUp(self):
        self.db = SqliteDatabase(":memory:")
        self.db.bind([ReviewSegment])
        self.db.create_tables([ReviewSegment])
        self.maintainer = ReviewSegmentMaintainer.__new__(ReviewSegmentMaintainer)
        self.maintainer.config = MagicMock()
        self.maintainer.config.cameras = {"front": MagicMock()}
        self.maintainer.active_review_segments = {}
        self.maintainer.requestor = MagicMock()
        self.maintainer.review_publisher = MagicMock()

    def tearDown(self):
        self.db.close()

    def test_watchlist_hit_updates_previous_review_segment(self):
        timestamp = datetime.datetime.now(datetime.UTC).timestamp()
        start_time = datetime.datetime.fromtimestamp(
            timestamp, tz=datetime.UTC
        ).replace(tzinfo=None) - datetime.timedelta(seconds=5)
        review = ReviewSegment.create(
            id="review1",
            camera="front",
            start_time=start_time,
            end_time=start_time + datetime.timedelta(seconds=10),
            severity="detection",
            thumb_path="/media/front/review1.webp",
            data={"detections": []},
        )

        self.maintainer.handle_watchlist_hit(
            {
                "camera": "front",
                "timestamp": timestamp,
                "target_id": "target1",
                "target_name": "Alice",
                "kind": "face",
                "value": "Alice",
                "score": 0.95,
            }
        )

        review = ReviewSegment.get(ReviewSegment.id == "review1")
        self.assertEqual(review.severity, "alert")
        self.assertEqual(review.data["watchlist_targets"][0]["target_name"], "Alice")
        self.maintainer.requestor.send_data.assert_called_once()
        self.maintainer.review_publisher.publish.assert_called_once()


if __name__ == "__main__":
    unittest.main()
