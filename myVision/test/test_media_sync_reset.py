"""Tests for media sync reset mode."""

import datetime
import os
import tempfile
import unittest
from unittest.mock import patch

from peewee import SqliteDatabase

from myVision.comms.review_updater import stop_review_reset_publisher
from myVision.const import UPDATE_JOB_STATE
from myVision.jobs.media_sync import MediaSyncJob, MediaSyncRunner
from myVision.models import (
    Event,
    Export,
    ExportCase,
    Previews,
    Recordings,
    ReviewSegment,
    Timeline,
    TrackedTarget,
    TrackedTargetHit,
    Trigger,
    UserReviewStatus,
)
from myVision.util.media import (
    MediaSyncResults,
    SyncResult,
    _delete_reset_files,
    _model_atomic,
    reset_all_media,
    reset_event_snapshots,
    reset_event_thumbnails,
    reset_events,
    reset_exports,
    reset_face_attempts,
    reset_previews,
    reset_recordings,
    reset_review_thumbnails,
    sync_all_media,
)


class TestMediaSyncReset(unittest.TestCase):
    def setUp(self):
        self.db = SqliteDatabase(":memory:")
        self.models = [
            Event,
            ExportCase,
            Export,
            Previews,
            Recordings,
            ReviewSegment,
            Timeline,
            TrackedTarget,
            TrackedTargetHit,
            Trigger,
            UserReviewStatus,
        ]
        self.db.bind(self.models)
        self.db.create_tables(self.models)

        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        root = self.temp_dir.name
        self.clips_dir = os.path.join(root, "clips")
        self.thumb_dir = os.path.join(root, "thumbs")
        self.export_dir = os.path.join(root, "exports")
        self.record_dir = os.path.join(root, "recordings")
        self.face_dir = os.path.join(self.clips_dir, "faces")
        os.makedirs(self.clips_dir)
        os.makedirs(self.thumb_dir)
        os.makedirs(self.export_dir)
        os.makedirs(self.record_dir)

        for name, value in (
            ("CLIPS_DIR", self.clips_dir),
            ("THUMB_DIR", self.thumb_dir),
            ("EXPORT_DIR", self.export_dir),
            ("RECORD_DIR", self.record_dir),
            ("FACE_DIR", self.face_dir),
        ):
            patcher = patch(f"myVision.util.media.{name}", value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        # reset_all_media creates the process-wide reset publisher. Its socket
        # has to be closed here, otherwise it is finalized at interpreter exit
        # while a thread of another test still imports modules.
        stop_review_reset_publisher()
        self.db.close()

    def _write(self, path: str, content: bytes = b"data") -> str:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as file:
            file.write(content)
        return path

    def _create_event(
        self,
        event_id: str,
        camera: str = "front_door",
        has_snapshot: bool = True,
        thumbnail: str = "",
    ) -> Event:
        end_time = datetime.datetime.now().timestamp()
        return Event.create(
            id=event_id,
            label="car",
            camera=camera,
            start_time=end_time - 10,
            end_time=end_time,
            top_score=0.9,
            score=0.9,
            false_positive=False,
            zones=[],
            thumbnail=thumbnail,
            has_clip=True,
            has_snapshot=has_snapshot,
            region=[],
            box=[],
            area=0,
            plus_id="",
            model_hash="",
            detector_type="cpu",
            model_type="ssd",
            data={},
        )

    def test_sync_result_serializes_reset_counts(self):
        result = SyncResult(media_type="event_snapshots")
        serialized = result.to_dict()
        self.assertEqual(serialized["files_deleted"], 0)
        self.assertEqual(serialized["records_deleted"], 0)
        self.assertEqual(serialized["skipped"], 0)
        self.assertIn("orphans_found", serialized)

        results = MediaSyncResults()
        results.reset = True
        results.event_snapshots = SyncResult(
            media_type="event_snapshots",
            files_deleted=2,
            records_deleted=3,
            skipped=4,
        )
        results.events = SyncResult(
            media_type="events",
            files_deleted=5,
            records_deleted=4,
        )
        results.face_attempts = SyncResult(
            media_type="face_attempts",
            files_deleted=1,
        )
        payload = results.to_dict()
        self.assertTrue(payload["reset"])
        self.assertEqual(payload["totals"]["files_deleted"], 8)
        self.assertEqual(payload["totals"]["records_deleted"], 7)
        self.assertEqual(payload["totals"]["skipped"], 4)
        self.assertEqual(payload["event_snapshots"]["orphans_deleted"], 0)
        self.assertEqual(payload["events"]["records_deleted"], 4)
        self.assertEqual(payload["face_attempts"]["files_deleted"], 1)

    def test_delete_reset_files_tolerates_missing_and_failure(self):
        existing = self._write(os.path.join(self.clips_dir, "existing.jpg"))
        directory = os.path.join(self.clips_dir, "directory.jpg")
        os.makedirs(directory)
        result = SyncResult(media_type="event_snapshots")

        _delete_reset_files(
            [existing, os.path.join(self.clips_dir, "missing.jpg"), directory],
            result,
        )

        self.assertEqual(result.files_deleted, 1)
        self.assertIsNotNone(result.error)
        self.assertFalse(os.path.exists(existing))

    def test_model_atomic_skips_transaction_for_queue_database(self):
        class FakeQueueDatabase:
            pass

        original = Event._meta.database
        Event._meta.database = FakeQueueDatabase()

        try:
            with patch("myVision.util.media.SqliteQueueDatabase", FakeQueueDatabase):
                with _model_atomic(Event) as transaction:
                    self.assertIsNone(transaction)
        finally:
            Event._meta.database = original

    def test_reset_event_snapshots_deletes_files_and_clears_flag(self):
        self._create_event("snapshot-event")
        first = self._write(
            os.path.join(self.clips_dir, "front_door-snapshot-event-clean.webp")
        )
        second = self._write(
            os.path.join(self.clips_dir, "front_door-snapshot-event.jpg")
        )

        result = reset_event_snapshots()

        self.assertEqual(result.files_checked, 2)
        self.assertEqual(result.files_deleted, 2)
        self.assertEqual(result.records_deleted, 1)
        self.assertFalse(os.path.exists(first))
        self.assertFalse(os.path.exists(second))
        event = Event.get(Event.id == "snapshot-event")
        self.assertFalse(event.has_snapshot)

    def test_reset_event_thumbnails_clears_files_and_inline(self):
        file_event = self._create_event("file-thumb")
        inline_event = self._create_event(
            "inline-thumb", thumbnail="data:image/webp;base64,inline"
        )
        file_path = self._write(
            os.path.join(self.thumb_dir, "front_door", "file-thumb.webp")
        )
        inline_path = self._write(
            os.path.join(self.thumb_dir, "front_door", "inline-thumb.webp")
        )

        result = reset_event_thumbnails()

        self.assertEqual(result.files_checked, 2)
        self.assertEqual(result.files_deleted, 2)
        self.assertEqual(result.records_deleted, 1)
        self.assertFalse(os.path.exists(file_path))
        self.assertFalse(os.path.exists(inline_path))
        self.assertEqual(Event.get(Event.id == "file-thumb").thumbnail, "")
        self.assertEqual(Event.get(Event.id == "inline-thumb").thumbnail, "")
        self.assertIsNotNone(file_event)
        self.assertIsNotNone(inline_event)

    def test_reset_review_thumbnails_deletes_all_reviews_including_active(self):
        now = datetime.datetime.now().timestamp()
        completed = ReviewSegment.create(
            id="completed",
            camera="front_door",
            start_time=now - 100,
            end_time=now - 50,
            severity="alert",
            thumb_path=os.path.join(
                self.clips_dir, "review", "thumb-front_door-completed.webp"
            ),
            data={},
        )
        active = ReviewSegment.create(
            id="active",
            camera="front_door",
            start_time=now - 10,
            end_time=now + 100,
            severity="alert",
            thumb_path=os.path.join(
                self.clips_dir, "review", "thumb-front_door-active.webp"
            ),
            data={},
        )
        unfinished = ReviewSegment.create(
            id="unfinished",
            camera="front_door",
            start_time=now - 10,
            end_time=0,
            severity="alert",
            thumb_path=os.path.join(
                self.clips_dir, "review", "thumb-front_door-unfinished.webp"
            ),
            data={},
        )
        UserReviewStatus.create(
            user_id="reviewer", review_segment=completed, has_been_reviewed=True
        )
        UserReviewStatus.create(
            user_id="reviewer", review_segment=active, has_been_reviewed=True
        )
        completed_path = self._write(completed.thumb_path)
        active_path = self._write(active.thumb_path)
        unfinished_path = self._write(unfinished.thumb_path)

        with patch(
            "myVision.util.media.get_review_reset_publisher"
        ) as publisher_getter:
            publisher = publisher_getter.return_value
            result = reset_review_thumbnails()

        publisher.publish.assert_called_once()
        self.assertEqual(
            set(publisher.publish.call_args.args[0]["review_ids"]),
            {"completed", "active", "unfinished"},
        )
        self.assertEqual(result.skipped, 0)
        self.assertEqual(result.files_checked, 3)
        self.assertEqual(result.files_deleted, 3)
        self.assertEqual(result.records_deleted, 5)
        self.assertFalse(os.path.exists(completed_path))
        self.assertFalse(os.path.exists(active_path))
        self.assertFalse(os.path.exists(unfinished_path))
        self.assertFalse(ReviewSegment.select().exists())
        self.assertFalse(UserReviewStatus.select().exists())

    def test_review_reset_notification_failure_does_not_fail_reset(self):
        now = datetime.datetime.now().timestamp()
        review = ReviewSegment.create(
            id="active",
            camera="front_door",
            start_time=now - 10,
            end_time=now + 100,
            severity="alert",
            thumb_path=os.path.join(
                self.clips_dir, "review", "thumb-front_door-active.webp"
            ),
            data={},
        )
        thumb_path = self._write(review.thumb_path)

        with patch(
            "myVision.util.media.get_review_reset_publisher"
        ) as publisher_getter:
            publisher = publisher_getter.return_value
            publisher.publish.side_effect = RuntimeError("maintainer offline")
            with self.assertLogs("myVision.util.media", level="WARNING") as logs:
                result = reset_review_thumbnails()

        self.assertIsNone(result.error)
        self.assertEqual(result.files_deleted, 1)
        self.assertEqual(result.records_deleted, 1)
        self.assertFalse(os.path.exists(thumb_path))
        self.assertFalse(ReviewSegment.select().exists())
        self.assertTrue(
            any(
                "Failed to notify review maintainer" in message
                for message in logs.output
            )
        )

    def test_review_reset_publishes_empty_ids_with_no_reviews(self):
        with patch(
            "myVision.util.media.get_review_reset_publisher"
        ) as publisher_getter:
            publisher = publisher_getter.return_value
            result = reset_review_thumbnails()

        publisher.publish.assert_called_once_with({"review_ids": []})
        self.assertEqual(result.records_deleted, 0)

    def test_reset_previews_deletes_files_and_rows(self):
        first = self._write(
            os.path.join(self.clips_dir, "previews", "front_door", "first.mp4")
        )
        second = self._write(
            os.path.join(self.clips_dir, "previews", "front_door", "second.mp4")
        )
        now = datetime.datetime.now().timestamp()
        for preview_id, path in (("first", first), ("second", second)):
            Previews.create(
                id=preview_id,
                camera="front_door",
                path=path,
                start_time=now - 100,
                end_time=now - 50,
                duration=50,
            )

        result = reset_previews()

        self.assertEqual(result.files_checked, 2)
        self.assertEqual(result.files_deleted, 2)
        self.assertEqual(result.records_deleted, 2)
        self.assertFalse(os.path.exists(first))
        self.assertFalse(os.path.exists(second))
        self.assertFalse(Previews.select().exists())

    def test_reset_exports_preserves_cases_and_active_exports(self):
        now = datetime.datetime.now().timestamp()
        export_case = ExportCase.create(
            id="case",
            name="case",
            description="",
            created_at=now,
            updated_at=now,
        )
        ended_video = self._write(os.path.join(self.export_dir, "ended.mp4"))
        ended_thumb = self._write(os.path.join(self.clips_dir, "export", "ended.jpg"))
        active_video = self._write(os.path.join(self.export_dir, "active.mp4"))
        active_thumb = self._write(os.path.join(self.clips_dir, "export", "active.jpg"))
        Export.create(
            id="ended",
            camera="front_door",
            name="ended",
            date=now,
            video_path=ended_video,
            thumb_path=ended_thumb,
            in_progress=False,
            export_case=export_case,
        )
        Export.create(
            id="active",
            camera="front_door",
            name="active",
            date=now,
            video_path=active_video,
            thumb_path=active_thumb,
            in_progress=True,
            export_case=export_case,
        )

        result = reset_exports()

        self.assertEqual(result.skipped, 1)
        self.assertEqual(result.files_deleted, 2)
        self.assertEqual(result.records_deleted, 1)
        self.assertFalse(os.path.exists(ended_video))
        self.assertFalse(os.path.exists(ended_thumb))
        self.assertTrue(os.path.exists(active_video))
        self.assertTrue(os.path.exists(active_thumb))
        self.assertTrue(Export.select().where(Export.id == "active").exists())
        self.assertFalse(Export.select().where(Export.id == "ended").exists())
        self.assertTrue(ExportCase.select().where(ExportCase.id == "case").exists())

    def test_reset_recordings_deletes_active_and_clears_event_clips(self):
        now = datetime.datetime.now().timestamp()
        old_time = now - 3600
        old_dir = os.path.join(self.record_dir, "2026-01-01", "00")
        old_path = self._write(os.path.join(old_dir, "old.mp4"))
        os.utime(old_path, (old_time, old_time))
        active_path = self._write(os.path.join(self.record_dir, "active.mp4"))
        os.utime(active_path, (now, now))
        orphan_path = self._write(os.path.join(self.record_dir, "orphan", "old.mp4"))
        os.utime(orphan_path, (old_time, old_time))
        event = self._create_event("clip-event")
        Recordings.create(
            id="old",
            camera="front_door",
            path=old_path,
            start_time=old_time - 10,
            end_time=old_time,
            duration=10,
        )
        Recordings.create(
            id="active",
            camera="front_door",
            path=active_path,
            start_time=now - 10,
            end_time=now,
            duration=10,
        )
        Recordings.create(
            id="missing",
            camera="front_door",
            path=os.path.join(self.record_dir, "missing.mp4"),
            start_time=old_time - 10,
            end_time=old_time,
            duration=10,
        )

        result = reset_recordings()

        self.assertEqual(result.skipped, 0)
        self.assertEqual(result.files_checked, 3)
        self.assertEqual(result.files_deleted, 3)
        self.assertEqual(result.records_deleted, 4)
        self.assertFalse(os.path.exists(old_path))
        self.assertFalse(os.path.exists(orphan_path))
        self.assertFalse(os.path.exists(active_path))
        self.assertFalse(os.path.exists(old_dir))
        self.assertFalse(Recordings.select().exists())
        event = Event.get(Event.id == "clip-event")
        self.assertFalse(event.has_clip)

    def test_reset_events_deletes_dependencies_and_preserves_other_data(self):
        now = datetime.datetime.now().timestamp()
        self._create_event("event-one")
        self._create_event("event-two", camera="side")
        Timeline.create(
            timestamp=now,
            camera="front_door",
            source="tracked_object",
            source_id="event-one",
            class_type="entered_zone",
            data={},
        )
        Timeline.create(
            timestamp=now,
            camera="side",
            source="tracked_object",
            source_id="event-two",
            class_type="entered_zone",
            data={},
        )
        Timeline.create(
            timestamp=now,
            camera="front_door",
            source="audio",
            source_id="keep-timeline",
            class_type="audio_heard",
            data={},
        )
        TrackedTarget.create(
            id="face-target",
            name="Person",
            kind="face",
            face_name="Person",
            created_at=now,
            updated_at=now,
        )
        TrackedTargetHit.create(
            id="hit-event",
            target_id="face-target",
            camera="front_door",
            event_id="event-one",
            object_id="event-one",
            kind="face",
            value="Person",
            score=0.95,
            timestamp=now,
        )
        TrackedTargetHit.create(
            id="hit-no-event",
            target_id="face-target",
            camera="front_door",
            event_id=None,
            object_id=None,
            kind="face",
            value="Person",
            score=0.95,
            timestamp=now,
        )
        review = ReviewSegment.create(
            id="review-keep",
            camera="front_door",
            start_time=now - 10,
            end_time=now,
            severity="alert",
            thumb_path=os.path.join(
                self.clips_dir, "review", "thumb-front_door-review-keep.webp"
            ),
            data={},
        )
        UserReviewStatus.create(
            user_id="reviewer", review_segment=review, has_been_reviewed=True
        )
        Recordings.create(
            id="recording-keep",
            camera="front_door",
            path=os.path.join(self.record_dir, "keep.mp4"),
            start_time=now - 10,
            end_time=now,
            duration=10,
        )
        Previews.create(
            id="preview-keep",
            camera="front_door",
            path=os.path.join(self.clips_dir, "previews", "keep.mp4"),
            start_time=now - 10,
            end_time=now,
            duration=10,
        )
        export_case = ExportCase.create(
            id="case-keep",
            name="case",
            description="",
            created_at=now,
            updated_at=now,
        )
        Export.create(
            id="export-keep",
            camera="front_door",
            name="keep",
            date=now,
            video_path=os.path.join(self.export_dir, "keep.mp4"),
            thumb_path=os.path.join(self.clips_dir, "export", "keep.jpg"),
            in_progress=False,
            export_case=export_case,
        )
        Trigger.create(
            camera="front_door",
            name="keep-trigger",
            type="face",
            data="{}",
            threshold=0.5,
            model="arcface",
            embedding=b"embedding",
            triggering_event_id="event-one",
            last_triggered=now,
        )

        snapshot = self._write(os.path.join(self.clips_dir, "front_door-event-one.jpg"))
        clean_webp = self._write(
            os.path.join(self.clips_dir, "front_door-event-one-clean.webp")
        )
        clean_png = self._write(
            os.path.join(self.clips_dir, "front_door-event-one-clean.png")
        )
        plate = self._write(
            os.path.join(self.clips_dir, "front_door-event-one-plate.webp")
        )
        thumb = self._write(
            os.path.join(self.thumb_dir, "front_door", "event-one.webp")
        )
        other_thumb = self._write(
            os.path.join(self.thumb_dir, "side", "event-two.webp")
        )
        review_thumb = self._write(review.thumb_path)
        preview = self._write(os.path.join(self.clips_dir, "previews", "keep.mp4"))
        export_thumb = self._write(os.path.join(self.clips_dir, "export", "keep.jpg"))
        face_image = self._write(os.path.join(self.face_dir, "Person", "keep.webp"))

        result = reset_events()

        self.assertEqual(result.files_checked, 6)
        self.assertEqual(result.files_deleted, 6)
        self.assertEqual(result.records_deleted, 5)
        for path in (snapshot, clean_webp, clean_png, plate, thumb, other_thumb):
            self.assertFalse(os.path.exists(path))
        for path in (review_thumb, preview, export_thumb, face_image):
            self.assertTrue(os.path.exists(path))

        self.assertFalse(Event.select().exists())
        self.assertEqual(Timeline.select().count(), 1)
        self.assertEqual(Timeline.get().source_id, "keep-timeline")
        self.assertEqual(TrackedTargetHit.select().count(), 1)
        self.assertEqual(TrackedTargetHit.get().id, "hit-no-event")
        self.assertTrue(
            ReviewSegment.select().where(ReviewSegment.id == "review-keep").exists()
        )
        self.assertTrue(UserReviewStatus.select().exists())
        self.assertTrue(
            Recordings.select().where(Recordings.id == "recording-keep").exists()
        )
        self.assertTrue(Previews.select().where(Previews.id == "preview-keep").exists())
        self.assertTrue(Export.select().where(Export.id == "export-keep").exists())
        self.assertTrue(
            ExportCase.select().where(ExportCase.id == "case-keep").exists()
        )
        self.assertTrue(Trigger.select().where(Trigger.name == "keep-trigger").exists())
        self.assertTrue(
            TrackedTarget.select().where(TrackedTarget.id == "face-target").exists()
        )

    def test_reset_face_attempts_deletes_train_directory_only(self):
        train_dir = os.path.join(self.face_dir, "train")
        first = self._write(os.path.join(train_dir, "event-one.webp"))
        nested = self._write(os.path.join(train_dir, "nested", "event-two.webp"))
        registered = self._write(
            os.path.join(self.face_dir, "Person", "registered.webp")
        )
        root_image = self._write(os.path.join(self.face_dir, "root.webp"))

        result = reset_face_attempts()

        self.assertEqual(result.files_checked, 2)
        self.assertEqual(result.files_deleted, 2)
        self.assertEqual(result.records_deleted, 0)
        self.assertEqual(result.skipped, 0)
        self.assertFalse(os.path.exists(first))
        self.assertFalse(os.path.exists(nested))
        self.assertTrue(os.path.exists(registered))
        self.assertTrue(os.path.exists(root_image))

    def test_reset_all_includes_events_and_face_attempts(self):
        self._create_event("all-event")
        attempt = self._write(os.path.join(self.face_dir, "train", "all-event.webp"))

        results = reset_all_media(["all"])

        self.assertIsNotNone(results.events)
        self.assertIsNotNone(results.face_attempts)
        self.assertEqual(results.events.records_deleted, 1)  # type: ignore[union-attr]
        self.assertEqual(results.face_attempts.files_deleted, 1)  # type: ignore[union-attr]
        self.assertFalse(Event.select().exists())
        self.assertFalse(os.path.exists(attempt))

    def test_reset_all_continues_after_type_failure(self):
        self._create_event("snapshot-event")
        snapshot = self._write(
            os.path.join(self.clips_dir, "front_door-snapshot-event-clean.webp")
        )

        with patch(
            "myVision.util.media.reset_previews", side_effect=RuntimeError("boom")
        ):
            results = reset_all_media(["previews", "event_snapshots"])

        self.assertTrue(results.reset)
        self.assertEqual(results.previews.error, "boom")  # type: ignore[union-attr]
        self.assertEqual(results.event_snapshots.files_deleted, 1)  # type: ignore[union-attr]
        self.assertFalse(os.path.exists(snapshot))

    def test_normal_sync_still_reports_orphans(self):
        self._create_event("snapshot-event")
        orphan = self._write(
            os.path.join(self.clips_dir, "front_door-orphan-clean.webp")
        )

        results = sync_all_media(
            dry_run=True, media_types=["event_snapshots"], reset=False
        )

        self.assertFalse(results.reset)
        self.assertEqual(results.event_snapshots.orphans_found, 1)  # type: ignore[union-attr]
        self.assertTrue(os.path.exists(orphan))


class TestMediaSyncJobReset(unittest.TestCase):
    def test_job_payload_includes_reset_default_false(self):
        self.assertFalse(MediaSyncJob().to_dict()["reset"])
        self.assertTrue(MediaSyncJob(reset=True).to_dict()["reset"])

    @patch("myVision.jobs.media_sync.sync_all_media")
    @patch("myVision.jobs.media_sync.InterProcessRequestor")
    def test_runner_passes_reset_and_broadcasts_it(
        self, _requestor_cls, sync_all_media
    ):
        sync_all_media.return_value = MediaSyncResults()
        job = MediaSyncJob(reset=True, media_types=["event_snapshots"])
        runner = MediaSyncRunner(job)

        runner.run()

        sync_all_media.assert_called_once_with(
            dry_run=False,
            media_types=["event_snapshots"],
            force=False,
            reset=True,
        )
        payloads = [call.args[1] for call in runner.requestor.send_data.call_args_list]
        self.assertTrue(any(payload["reset"] for payload in payloads))
        self.assertTrue(
            all(
                call.args[0] == UPDATE_JOB_STATE
                for call in runner.requestor.send_data.call_args_list
            )
        )


if __name__ == "__main__":
    unittest.main()
