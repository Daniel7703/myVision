"""Tests for fast behavior triage storage and cross-process updates."""

import json
import unittest
from unittest.mock import MagicMock, patch

from peewee import SqliteDatabase

from myVision.comms.dispatcher import Dispatcher
from myVision.const import UPDATE_REVIEW_FAST_TRIAGE
from myVision.models import ReviewSegment
from myVision.review.maintainer import PendingReviewSegment, ReviewSegmentMaintainer
from myVision.review.types import SeverityEnum


class TestFastTriageDispatcherMerge(unittest.TestCase):
    def setUp(self):
        self.db = SqliteDatabase(":memory:")
        self.db.bind([ReviewSegment])
        self.db.create_tables([ReviewSegment])

        config = MagicMock()
        config.cameras = {}

        with (
            patch("myVision.comms.dispatcher.CameraActivityManager"),
            patch("myVision.comms.dispatcher.AudioActivityManager"),
            patch("myVision.comms.dispatcher.RuntimeStatePersistence"),
        ):
            self.dispatcher = Dispatcher(
                config,
                MagicMock(),
                MagicMock(),
                {},
                [],
            )

        self.dispatcher.publish = MagicMock()

    def tearDown(self):
        self.db.close()

    def insert_review(self) -> None:
        ReviewSegment.create(
            id="review1",
            camera="front",
            start_time=100.0,
            end_time=105.0,
            severity="alert",
            thumb_path="/media/front/review1.webp",
            data={
                "detections": ["1.0-abc"],
                "objects": ["person"],
                "verified_objects": [],
                "sub_labels": [],
                "zones": ["yard"],
                "person_count": 1,
                "person_zones": ["yard"],
                "audio": [],
                "classification_state_changes": [],
                "thumb_time": 101.0,
                "metadata": {"title": "Person in yard"},
                "watchlist_targets": [],
            },
        )

    def test_merge_preserves_other_data_and_publishes(self):
        self.insert_review()
        result = {
            "status": "success",
            "source": "preview",
            "generated_at": 105.0,
            "elapsed_ms": 7000,
            "frames": 5,
            "title": "Two people fighting near the yard gate",
            "score": 0.7,
            "risk_level": 2,
            "needs_review": True,
            "behaviors": [
                {
                    "title": "Two people fighting near the yard gate",
                    "confidence": 0.7,
                    "evidence": "Repeated contact.",
                }
            ],
            "summary": "A person should review the footage.",
            "reason": None,
        }

        self.dispatcher._receive(
            UPDATE_REVIEW_FAST_TRIAGE,
            {"id": "review1", "camera": "front", "fast_triage": result},
        )

        review = ReviewSegment.get_by_id("review1")
        self.assertEqual(review.data["fast_triage"], result)
        self.assertEqual(review.data["metadata"], {"title": "Person in yard"})
        self.assertEqual(review.data["zones"], ["yard"])
        self.assertEqual(review.data["person_count"], 1)

        self.dispatcher.publish.assert_called_once()
        topic, payload = self.dispatcher.publish.call_args.args
        self.assertEqual(topic, "reviews")
        message = json.loads(payload)
        self.assertEqual(message["type"], "fast_triage")
        self.assertEqual(message["after"]["data"]["fast_triage"], result)
        self.assertEqual(message["after"]["end_time"], 105.0)

    def test_missing_review_does_not_publish(self):
        self.dispatcher._receive(
            UPDATE_REVIEW_FAST_TRIAGE,
            {
                "id": "missing",
                "camera": "front",
                "fast_triage": {"status": "success"},
            },
        )

        self.dispatcher.publish.assert_not_called()


class TestFastTriageMaintainerUpdate(unittest.TestCase):
    def make_maintainer(self) -> ReviewSegmentMaintainer:
        maintainer = ReviewSegmentMaintainer.__new__(ReviewSegmentMaintainer)
        maintainer.config = MagicMock()
        maintainer.config.cameras = {"front": MagicMock()}
        maintainer.active_review_segments = {}
        maintainer.requestor = MagicMock()
        maintainer._publish_segment_update = MagicMock()
        return maintainer

    def make_segment(self) -> PendingReviewSegment:
        segment = PendingReviewSegment(
            "front",
            100.0,
            SeverityEnum.alert,
            {},
            {},
            [],
            set(),
        )
        segment.id = "review1"
        return segment

    def test_active_review_keeps_result_for_later_upserts(self):
        maintainer = self.make_maintainer()
        segment = self.make_segment()
        maintainer.active_review_segments["front"] = segment
        result = {"status": "success", "needs_review": True}

        maintainer.handle_fast_triage_update(
            {
                "review_id": "review1",
                "camera": "front",
                "fast_triage": result,
            }
        )

        self.assertEqual(segment.fast_triage, result)
        self.assertEqual(segment.get_data(False)["data"]["fast_triage"], result)
        maintainer._publish_segment_update.assert_called_once()
        maintainer.requestor.send_data.assert_not_called()

    def test_ended_review_is_remerged_into_the_database(self):
        maintainer = self.make_maintainer()
        result = {"status": "timeout", "needs_review": False}

        maintainer.handle_fast_triage_update(
            {
                "review_id": "review1",
                "camera": "front",
                "fast_triage": result,
            }
        )

        maintainer.requestor.send_data.assert_called_once_with(
            UPDATE_REVIEW_FAST_TRIAGE,
            {
                "id": "review1",
                "camera": "front",
                "fast_triage": result,
            },
        )
        maintainer._publish_segment_update.assert_not_called()


if __name__ == "__main__":
    unittest.main()
