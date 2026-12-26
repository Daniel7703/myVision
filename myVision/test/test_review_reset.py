"""Tests for review reset notifications and database cleanup."""

import unittest
from unittest.mock import MagicMock, patch

from peewee import SqliteDatabase

from myVision.comms.dispatcher import Dispatcher
from myVision.comms.review_updater import (
    ReviewResetPublisher,
    ReviewResetSubscriber,
    get_review_reset_publisher,
)
from myVision.comms.zmq_proxy import Publisher, Subscriber
from myVision.const import DELETE_REVIEW_SEGMENTS
from myVision.models import ReviewSegment, UserReviewStatus
from myVision.review.maintainer import PendingReviewSegment, ReviewSegmentMaintainer
from myVision.review.types import SeverityEnum


class TestReviewResetComms(unittest.TestCase):
    def test_publisher_uses_review_reset_topic_and_payload(self):
        with (
            patch.object(Publisher, "__init__", return_value=None),
            patch.object(Publisher, "publish") as base_publish,
        ):
            publisher = ReviewResetPublisher()
            publisher.publish({"review_ids": ["review1", "review2"]})

        base_publish.assert_called_once_with(
            {"review_ids": ["review1", "review2"]},
            "",
        )
        self.assertEqual(ReviewResetPublisher.topic_base, "review_reset/")

    def test_publisher_stop_flushes_before_closing(self):
        with patch.object(Publisher, "__init__", return_value=None):
            publisher = ReviewResetPublisher()

        publisher.socket = MagicMock()
        publisher.context = MagicMock()
        publisher.stop()

        publisher.socket.close.assert_called_once_with(linger=1000)
        publisher.context.destroy.assert_called_once_with(linger=1000)

    def test_subscriber_exposes_review_reset_topic(self):
        self.assertEqual(ReviewResetSubscriber.topic_base, "review_reset/")

        payload = {"review_ids": ["review1"]}
        with (
            patch.object(Subscriber, "__init__", return_value=None),
            patch.object(Subscriber, "check_for_update", return_value=payload),
        ):
            subscriber = ReviewResetSubscriber()
            self.assertEqual(subscriber.check_for_update(), payload)

    def test_reset_publisher_is_created_once(self):
        with (
            patch("myVision.comms.review_updater._review_reset_publisher", None),
            patch(
                "myVision.comms.review_updater.ReviewResetPublisher"
            ) as publisher_cls,
        ):
            first = get_review_reset_publisher()
            second = get_review_reset_publisher()

        self.assertIs(first, second)
        publisher_cls.assert_called_once_with()


class TestDeleteReviewSegments(unittest.TestCase):
    def setUp(self):
        self.db = SqliteDatabase(":memory:")
        self.db.bind([ReviewSegment, UserReviewStatus])
        self.db.create_tables([ReviewSegment, UserReviewStatus])

        with (
            patch("myVision.comms.dispatcher.CameraActivityManager"),
            patch("myVision.comms.dispatcher.AudioActivityManager"),
            patch("myVision.comms.dispatcher.RuntimeStatePersistence"),
        ):
            self.dispatcher = Dispatcher(MagicMock(), MagicMock(), MagicMock(), {}, [])

    def tearDown(self):
        self.db.close()

    def _create_review(self, review_id: str) -> None:
        ReviewSegment.create(
            id=review_id,
            camera="front",
            start_time=100.0,
            end_time=105.0,
            severity="alert",
            thumb_path=f"/media/front/{review_id}.webp",
            data={"detections": [], "objects": ["person"]},
        )
        UserReviewStatus.create(
            user_id="user1",
            review_segment=review_id,
            has_been_reviewed=False,
        )

    def test_deletes_review_and_user_status(self):
        self._create_review("review1")

        self.dispatcher._receive(
            DELETE_REVIEW_SEGMENTS,
            {"review_ids": ["review1"]},
        )

        self.assertEqual(ReviewSegment.select().count(), 0)
        self.assertEqual(UserReviewStatus.select().count(), 0)

    def test_empty_id_list_is_a_noop(self):
        self._create_review("review1")

        self.dispatcher._receive(DELETE_REVIEW_SEGMENTS, {"review_ids": []})

        self.assertEqual(ReviewSegment.select().count(), 1)
        self.assertEqual(UserReviewStatus.select().count(), 1)

    def test_repeated_delete_is_idempotent(self):
        self._create_review("review1")

        self.dispatcher._receive(
            DELETE_REVIEW_SEGMENTS,
            {"review_ids": ["review1"]},
        )
        self.dispatcher._receive(
            DELETE_REVIEW_SEGMENTS,
            {"review_ids": ["review1"]},
        )

        self.assertEqual(ReviewSegment.select().count(), 0)
        self.assertEqual(UserReviewStatus.select().count(), 0)


class TestMaintainerReviewReset(unittest.TestCase):
    def make_maintainer(self) -> ReviewSegmentMaintainer:
        maintainer = ReviewSegmentMaintainer.__new__(ReviewSegmentMaintainer)
        maintainer.active_review_segments = {}
        maintainer.indefinite_events = {}
        maintainer.recent_classification_state_changes = {}
        maintainer.requestor = MagicMock()
        return maintainer

    def make_segment(self, camera: str = "front_door") -> PendingReviewSegment:
        return PendingReviewSegment(
            camera,
            100.0,
            SeverityEnum.alert,
            {},
            {},
            [],
            set(),
        )

    def delete_payloads(self, maintainer: ReviewSegmentMaintainer) -> list[list[str]]:
        return [
            call.args[1]["review_ids"]
            for call in maintainer.requestor.send_data.call_args_list
            if call.args[0] == DELETE_REVIEW_SEGMENTS
        ]

    def test_active_segment_is_cleared_and_deleted(self):
        maintainer = self.make_maintainer()
        segment = self.make_segment()
        segment.id = "active1"
        segment.pending_detections = [self.make_segment()]
        maintainer.active_review_segments["front_door"] = segment
        maintainer.indefinite_events["front_door"] = {"event1": "person"}
        maintainer.recent_classification_state_changes["front_door"] = [
            {"model": "gate", "timestamp": 99.0}
        ]

        maintainer._handle_review_reset({"review_ids": ["old1", "old2"]})

        self.assertEqual(maintainer.active_review_segments, {})
        self.assertEqual(maintainer.indefinite_events, {})
        self.assertEqual(maintainer.recent_classification_state_changes, {})
        self.assertEqual(segment.pending_detections, [])
        self.assertEqual(
            self.delete_payloads(maintainer),
            [["active1", "old1", "old2"]],
        )
        status_calls = [
            call
            for call in maintainer.requestor.send_data.call_args_list
            if call.args[0] == "front_door/review_status"
        ]
        self.assertEqual(len(status_calls), 1)
        self.assertEqual(status_calls[0].args[1], "NONE")

    def test_reset_without_active_segment_only_deletes_message_ids(self):
        maintainer = self.make_maintainer()

        maintainer._handle_review_reset({"review_ids": ["old1"]})

        self.assertEqual(self.delete_payloads(maintainer), [["old1"]])
        maintainer.requestor.send_data.assert_called_once()

    def test_empty_reset_is_a_noop(self):
        maintainer = self.make_maintainer()

        for payload in ({"review_ids": []}, {}, None):
            with self.subTest(payload=payload):
                maintainer._handle_review_reset(payload)
                maintainer.requestor.send_data.assert_not_called()

    def test_segment_created_after_reset_keeps_its_new_id(self):
        maintainer = self.make_maintainer()
        active = self.make_segment()
        active.id = "active1"
        maintainer.active_review_segments["front_door"] = active

        maintainer._handle_review_reset({"review_ids": ["old1"]})

        new_segment = self.make_segment("back_door")
        new_segment.id = "new1"
        maintainer.active_review_segments["back_door"] = new_segment

        self.assertEqual(self.delete_payloads(maintainer), [["active1", "old1"]])
        self.assertNotIn("new1", self.delete_payloads(maintainer)[0])

    def test_multiple_active_cameras_get_status_notifications(self):
        maintainer = self.make_maintainer()
        front = self.make_segment("front_door")
        front.id = "front1"
        back = self.make_segment("back_door")
        back.id = "back1"
        maintainer.active_review_segments = {
            "front_door": front,
            "back_door": back,
        }

        maintainer._handle_review_reset({"review_ids": []})

        statuses = {
            call.args[0]: call.args[1]
            for call in maintainer.requestor.send_data.call_args_list
            if call.args[0].endswith("/review_status")
        }
        self.assertEqual(
            statuses,
            {"front_door/review_status": "NONE", "back_door/review_status": "NONE"},
        )
        self.assertEqual(
            self.delete_payloads(maintainer),
            [["back1", "front1"]],
        )


if __name__ == "__main__":
    unittest.main()
