"""Tests for control-plane GenAI review descriptions."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from myVision.comms.embeddings_updater import EmbeddingsRequestEnum
from myVision.config import FrigateConfig
from myVision.config.camera.review import ImageSourceEnum, ReviewFrameModeEnum
from myVision.const import UPDATE_REVIEW_DESCRIPTION
from myVision.data_processing.post.review_descriptions import (
    ReviewDescriptionProcessor,
)
from myVision.data_processing.types import PostProcessDataEnum
from myVision.models import Event, Recordings, ReviewSegment
from myVision.review.types import SeverityEnum
from myVision.scale.genai_reviews import (
    ControlPlaneGenAIReviewService,
    ControlPlaneReviewDescriptionProcessor,
    _DirectReviewRequestor,
)
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


def _service_config(
    *,
    enabled: bool = True,
    alerts: bool = True,
    detections: bool = True,
) -> FrigateConfig:
    return FrigateConfig(
        **{
            "mqtt": {"host": "mqtt"},
            "objects": {
                "track": ["person"],
                "filters": {"person": {"min_score": 0.5}},
            },
            "cameras": {
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://10.0.0.1:554/video",
                                "roles": ["detect"],
                            }
                        ]
                    },
                    "detect": {"width": 1280, "height": 720, "fps": 5},
                    "review": {
                        "genai": {
                            "enabled": enabled,
                            "alerts": alerts,
                            "detections": detections,
                        }
                    },
                }
            },
        }
    )


def _create_review_table(path: str) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            """
            CREATE TABLE reviewsegment (
                id TEXT PRIMARY KEY,
                camera TEXT NOT NULL,
                start_time REAL NOT NULL,
                end_time REAL,
                severity TEXT NOT NULL,
                thumb_path TEXT NOT NULL,
                data TEXT NOT NULL
            )
            """
        )
        connection.commit()
    finally:
        connection.close()


def _insert_review(
    path: str,
    review_id: str,
    *,
    camera: str = "front_door",
    start_time: float = 950.0,
    end_time: float | None = 1000.0,
    severity: str = "alert",
    thumb_path: str = "api/events/event-1/thumbnail.webp",
    data: dict | None = None,
) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            """
            INSERT INTO reviewsegment (
                id, camera, start_time, end_time, severity, thumb_path, data
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                review_id,
                camera,
                start_time,
                end_time,
                severity,
                thumb_path,
                json.dumps(data if data is not None else {}),
            ),
        )
        connection.commit()
    finally:
        connection.close()


def _review_row(path: str, review_id: str) -> dict:
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    try:
        row = connection.execute(
            "SELECT * FROM reviewsegment WHERE id = ?", (review_id,)
        ).fetchone()
        assert row is not None
        result = dict(row)
        result["data"] = json.loads(result["data"])
        return result
    finally:
        connection.close()


class TestDirectReviewRequestor(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = os.path.join(self.temp_dir.name, "reviews.db")
        _create_review_table(self.db_path)
        _insert_review(
            self.db_path,
            "review-1",
            data={
                "source": "edge",
                "objects": ["person"],
                "detections": ["event-1"],
                "metadata": None,
                "custom_field": "keep-me",
            },
        )
        self.requestor = _DirectReviewRequestor(self.db_path)

    def test_merges_metadata_and_preserves_other_fields(self) -> None:
        metadata = {"title": "Person at the door", "potential_threat_level": 0}
        self.requestor.send_data(
            UPDATE_REVIEW_DESCRIPTION,
            {
                "type": "genai",
                "before": {"id": "review-1", "data": {}},
                "after": {
                    "id": "review-1",
                    "data": {
                        "metadata": metadata,
                        "objects": ["should-not-overwrite"],
                    },
                },
            },
        )
        row = _review_row(self.db_path, "review-1")
        self.assertEqual(row["data"]["metadata"], metadata)
        self.assertEqual(row["data"]["objects"], ["person"])
        self.assertEqual(row["data"]["detections"], ["event-1"])
        self.assertEqual(row["data"]["custom_field"], "keep-me")

    def test_ignores_other_topics_missing_metadata_and_missing_review(self) -> None:
        self.requestor.send_data("other_topic", {"after": {"id": "review-1"}})
        self.requestor.send_data(
            UPDATE_REVIEW_DESCRIPTION,
            {"after": {"id": "review-1", "data": {"metadata": None}}},
        )
        self.requestor.send_data(
            UPDATE_REVIEW_DESCRIPTION,
            {"after": {"id": "missing", "data": {"metadata": {"title": "x"}}}},
        )
        row = _review_row(self.db_path, "review-1")
        self.assertIsNone(row["data"]["metadata"])

    def test_stop_is_safe(self) -> None:
        self.requestor.stop()


class TestControlPlaneReviewDescriptionProcessor(unittest.TestCase):
    def setUp(self) -> None:
        self.processor = object.__new__(ControlPlaneReviewDescriptionProcessor)
        self.processor._media_locator = object()
        self.processor.config = _service_config()
        self.processor._frame_extraction_lock = Mock()
        self.processor.genai_manager = SimpleNamespace(description_client=None)

    def test_get_cache_frames_returns_empty_when_cache_missing(self) -> None:
        with patch.object(
            ReviewDescriptionProcessor,
            "get_cache_frames",
            side_effect=OSError("missing"),
        ):
            self.assertEqual(
                self.processor.get_cache_frames("front_door", 0.0, 10.0), []
            )

    def test_preview_fallback_materializes_edge_snapshot(self) -> None:
        snapshot_path = Path("/tmp/opencode/materialized-snapshot.jpg")
        with (
            patch(
                "myVision.scale.genai_reviews.materialize_edge_event_snapshot",
                return_value=snapshot_path,
            ) as materialize,
            patch.object(
                ReviewDescriptionProcessor,
                "get_preview_frames_as_bytes",
                return_value=[],
            ) as base_preview,
        ):
            self.processor.get_preview_frames_as_bytes(
                "front_door",
                0.0,
                10.0,
                "api/events/session-1/thumbnail.webp",
                "review-1",
                False,
            )
        materialize.assert_called_once()
        event = materialize.call_args.args[1]
        self.assertEqual(event.id, "session-1")
        self.assertEqual(event.camera, "front_door")
        self.assertEqual(base_preview.call_args.args[3], str(snapshot_path))

    def test_materialize_recording_at_uses_single_recording(self) -> None:
        recording = SimpleNamespace(
            id="rec-1",
            path="/tmp/opencode/rec.mp4",
            camera="front_door",
            start_time=1.0,
        )

        class _FakeQuery:
            def where(self, *args):
                return self

            def order_by(self, *args):
                return self

            def limit(self, *args):
                return self

            def get(self):
                return recording

        with (
            patch(
                "myVision.scale.genai_reviews.Recordings.select",
                return_value=_FakeQuery(),
            ),
            patch(
                "myVision.scale.genai_reviews.materialize_edge_recording"
            ) as materialize,
        ):
            self.processor._materialize_recording_at("front_door", 1.5)
        materialize.assert_called_once_with(self.processor._media_locator, recording)

    def test_calculate_frame_count_caps_edge_frames(self) -> None:
        self.processor.genai_manager = SimpleNamespace(
            description_client=SimpleNamespace(
                get_context_size=lambda: 128000,
                estimate_image_tokens=lambda width, height: 1,
            )
        )
        self.assertEqual(
            self.processor.calculate_frame_count(
                "front_door",
                60.0,
                ImageSourceEnum.recordings,
                320,
                ReviewFrameModeEnum.annotated_frames,
            ),
            6,
        )
        self.processor.genai_manager = SimpleNamespace(description_client=None)
        self.assertEqual(self.processor.calculate_frame_count("front_door", 60.0), 3)

    def test_get_recording_frames_materializes_sampled_recordings(self) -> None:
        with (
            patch.object(
                self.processor,
                "_materialize_recording_at",
            ) as materialize,
            patch.object(
                ReviewDescriptionProcessor,
                "get_recording_frames",
                return_value=[],
            ) as base_frames,
        ):
            self.assertEqual(
                self.processor.get_recording_frames("front_door", 0.0, 10.0), []
            )
        self.assertEqual(
            [call.args[1] for call in materialize.call_args_list],
            [0.0, 5.0, 10.0],
        )
        base_frames.assert_called_once()

    def test_normalizes_edge_review_fields(self) -> None:
        normalized = self.processor._normalized_final_data(
            {
                "id": "review-1",
                "camera": "front_door",
                "start_time": "100.5",
                "end_time": 110,
                "data": {"objects": ["person"], "zones": None},
            }
        )
        self.assertEqual(normalized["start_time"], 100.5)
        self.assertEqual(normalized["end_time"], 110.0)
        self.assertEqual(normalized["data"]["objects"], ["person"])
        self.assertEqual(normalized["data"]["zones"], [])
        self.assertEqual(normalized["data"]["classification_state_changes"], [])

    def test_describe_finished_review_normalizes_before_delegating(self) -> None:
        camera_config = SimpleNamespace(name="front_door")
        final_data = {
            "id": "review-1",
            "camera": "front_door",
            "start_time": "100.0",
            "end_time": "110.0",
            "thumb_path": "api/events/event-1/thumbnail.webp",
            "data": {"objects": ["person"], "zones": None},
        }
        with (
            patch.object(
                self.processor,
                "_materialize_recording_at",
            ) as materialize,
            patch.object(
                ReviewDescriptionProcessor,
                "_describe_finished_review",
            ) as base_describe,
        ):
            self.processor._describe_finished_review(
                camera_config,
                final_data,
                ImageSourceEnum.recordings,
            )
        materialize.assert_not_called()
        base_describe.assert_called_once()
        args = base_describe.call_args.args
        self.assertEqual(args[1]["start_time"], 100.0)
        self.assertEqual(args[1]["end_time"], 110.0)
        self.assertEqual(args[1]["data"]["zones"], [])

    def test_regenerate_uses_preview_fallback_for_edge_reviews(self) -> None:
        self.processor.genai_manager = SimpleNamespace(description_client=object())
        review = SimpleNamespace(
            id="review-1",
            camera="front_door",
            start_time=100.0,
            end_time=200.0,
            severity="alert",
            thumb_path="api/events/event-1/thumbnail.webp",
            data={"detections": [], "objects": ["person"]},
        )
        with (
            patch(
                "myVision.scale.genai_reviews.ReviewSegment.get",
                return_value=review,
            ),
            patch(
                "myVision.scale.genai_reviews.model_to_dict",
                return_value={
                    "id": "review-1",
                    "camera": "front_door",
                    "start_time": 100.0,
                    "end_time": 200.0,
                    "severity": "alert",
                    "thumb_path": "api/events/event-1/thumbnail.webp",
                    "data": {"detections": [], "objects": ["person"]},
                },
            ),
            patch(
                "myVision.scale.genai_reviews.get_named_objects",
                return_value=[],
            ),
            patch.object(
                self.processor,
                "_describe_finished_review",
            ) as describe,
        ):
            self.processor.regenerate_description("review-1")
        describe.assert_called_once()
        self.assertEqual(
            describe.call_args.kwargs["preview_fallback"],
            True,
        )
        self.assertEqual(describe.call_args.args[2], ImageSourceEnum.recordings)


class TestControlPlaneGenAIReviewService(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = os.path.join(self.temp_dir.name, "reviews.db")
        _create_review_table(self.db_path)
        self.genai_manager = SimpleNamespace(description_client=object())
        self.service = ControlPlaneGenAIReviewService(
            _service_config(),
            self.db_path,
            self.genai_manager,
            None,
            poll_interval=0.1,
            quiet_seconds=30.0,
            lookback_seconds=300.0,
            clock=lambda: 1100.0,
        )
        self.addCleanup(self.service.stop)
        self.service.processor.process_data = Mock()

    def test_load_recent_reviews_newest_first(self) -> None:
        _insert_review(
            self.db_path,
            "older",
            start_time=900.0,
            end_time=950.0,
            data={"source": "edge", "metadata": None},
        )
        _insert_review(
            self.db_path,
            "newer",
            start_time=960.0,
            end_time=1000.0,
            data={"source": "edge", "metadata": None},
        )

        rows = self.service._load_recent_reviews(1100.0)

        self.assertEqual([row["id"] for row in rows], ["newer", "older"])

    def test_executor_limits_control_plane_queue(self) -> None:
        stats = self.service.processor._description_executor.stats()
        self.assertEqual(stats["capacity"], 6)
        self.assertEqual(stats["workers"], 2)

    def test_poll_submits_only_recent_unprocessed_edge_reviews(self) -> None:
        _insert_review(
            self.db_path,
            "eligible",
            start_time=950.0,
            end_time=1000.0,
            data={"source": "edge", "objects": ["person"], "metadata": None},
        )
        _insert_review(
            self.db_path,
            "has-metadata",
            start_time=950.0,
            end_time=1001.0,
            data={
                "source": "edge",
                "objects": ["person"],
                "metadata": {"title": "done"},
            },
        )
        _insert_review(
            self.db_path,
            "local",
            start_time=950.0,
            end_time=1002.0,
            data={"source": "local", "objects": ["person"], "metadata": None},
        )
        _insert_review(
            self.db_path,
            "old",
            start_time=500.0,
            end_time=501.0,
            data={"source": "edge", "objects": ["person"], "metadata": None},
        )
        _insert_review(
            self.db_path,
            "too-recent",
            start_time=1060.0,
            end_time=1090.0,
            data={"source": "edge", "objects": ["person"], "metadata": None},
        )
        _insert_review(
            self.db_path,
            "missing-camera",
            camera="other_camera",
            start_time=950.0,
            end_time=1003.0,
            data={"source": "edge", "objects": ["person"], "metadata": None},
        )

        self.service._poll_once()

        self.service.processor.process_data.assert_called_once()
        data, data_type = self.service.processor.process_data.call_args.args
        self.assertEqual(data_type, PostProcessDataEnum.review)
        self.assertEqual(data["type"], "end")
        after = data["after"]
        self.assertEqual(after["id"], "eligible")
        self.assertEqual(after["start_time"], 950.0)
        self.assertEqual(after["end_time"], 1000.0)
        self.assertEqual(after["data"]["objects"], ["person"])
        self.assertIsNone(after["data"]["metadata"])

        # Already submitted reviews are not submitted again on the next poll.
        self.service._poll_once()
        self.service.processor.process_data.assert_called_once()

    def test_poll_respects_severity_toggles(self) -> None:
        self.service.update_config(_service_config(alerts=False, detections=True))
        _insert_review(
            self.db_path,
            "alert-review",
            severity="alert",
            data={"source": "edge", "metadata": None},
        )
        _insert_review(
            self.db_path,
            "detection-review",
            severity="detection",
            data={"source": "edge", "metadata": None},
        )

        self.service._poll_once()

        self.service.processor.process_data.assert_called_once()
        self.assertEqual(
            self.service.processor.process_data.call_args.args[0]["after"]["id"],
            "detection-review",
        )

    def test_poll_skips_when_no_description_client(self) -> None:
        self.service.genai_manager.description_client = None
        _insert_review(
            self.db_path,
            "eligible",
            data={"source": "edge", "metadata": None},
        )
        self.service._poll_once()
        self.service.processor.process_data.assert_not_called()

    def test_poll_stops_when_executor_is_full(self) -> None:
        _insert_review(
            self.db_path,
            "eligible",
            data={"source": "edge", "metadata": None},
        )
        with patch.object(
            self.service.processor._description_executor,
            "stats",
            return_value={"capacity": 8, "pending": 8, "active": 0},
        ):
            self.service._poll_once()
        self.service.processor.process_data.assert_not_called()

    def test_retries_after_submission_exception(self) -> None:
        _insert_review(
            self.db_path,
            "eligible",
            data={"source": "edge", "metadata": None},
        )
        self.service.processor.process_data.side_effect = [RuntimeError("boom"), None]
        self.service._poll_once()
        self.service._poll_once()
        self.assertEqual(self.service.processor.process_data.call_count, 2)

    def test_retries_missing_metadata_with_backoff_and_attempt_limit(self) -> None:
        now = [1100.0]
        service = ControlPlaneGenAIReviewService(
            _service_config(),
            self.db_path,
            self.genai_manager,
            None,
            poll_interval=0.1,
            quiet_seconds=30.0,
            lookback_seconds=300.0,
            retry_seconds=60.0,
            max_attempts=2,
            clock=lambda: now[0],
        )
        self.addCleanup(service.stop)
        service.processor.process_data = Mock()
        _insert_review(
            self.db_path,
            "eligible",
            start_time=950.0,
            end_time=1000.0,
            data={"source": "edge", "objects": ["person"], "metadata": None},
        )

        service._poll_once()
        self.assertEqual(service.processor.process_data.call_count, 1)
        now[0] = 1120.0
        service._poll_once()
        self.assertEqual(service.processor.process_data.call_count, 1)
        now[0] = 1161.0
        service._poll_once()
        self.assertEqual(service.processor.process_data.call_count, 2)
        now[0] = 1230.0
        service._poll_once()
        self.assertEqual(service.processor.process_data.call_count, 2)

    def test_regenerate_and_summarize_delegate_to_processor(self) -> None:
        self.service.processor.handle_request = Mock(return_value="started")
        self.service.regenerate_review_description("review-1")
        self.service.processor.handle_request.assert_called_once_with(
            EmbeddingsRequestEnum.regenerate_review_description.value,
            {"review_id": "review-1"},
        )

        self.service.processor.handle_request = Mock(return_value="All clear")
        self.assertEqual(self.service.summarize_review(10.0, 20.0), "All clear")
        self.service.processor.handle_request.assert_called_once_with(
            EmbeddingsRequestEnum.summarize_review.value,
            {"start_ts": 10.0, "end_ts": 20.0},
        )

    def test_start_and_stop_are_idempotent(self) -> None:
        self.service.start()
        self.service.start()
        self.service.stop()
        self.service.stop()


class TestReviewGenAIFallback(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp([Event, ReviewSegment, Recordings])
        self.minimal_config["cameras"]["front_door"]["review"] = {
            "genai": {"enabled": True, "alerts": True, "detections": True}
        }
        self.app = self.create_app()
        self.app.genai_manager = SimpleNamespace(description_client=object())
        self.app.embeddings = None
        self.app.genai_review_service = None

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        super().tearDown()

    def test_regenerate_uses_control_plane_service_when_embeddings_missing(
        self,
    ) -> None:
        self.insert_mock_review_segment(
            "review-1",
            start_time=100.0,
            end_time=200.0,
            severity=SeverityEnum.alert,
            data={"source": "edge"},
        )
        service = SimpleNamespace(regenerate_review_description=Mock())
        self.app.genai_review_service = service

        with AuthTestClient(self.app) as client:
            response = client.put("/review/review-1/regenerate_description")

        self.assertEqual(response.status_code, 202)
        service.regenerate_review_description.assert_called_once_with("review-1")

    def test_regenerate_preserves_embeddings_path(self) -> None:
        self.insert_mock_review_segment(
            "review-1",
            start_time=100.0,
            end_time=200.0,
            severity=SeverityEnum.alert,
            data={"source": "edge"},
        )
        embeddings = SimpleNamespace(regenerate_review_description=Mock())
        service = SimpleNamespace(regenerate_review_description=Mock())
        self.app.embeddings = embeddings
        self.app.genai_review_service = service

        with AuthTestClient(self.app) as client:
            response = client.put("/review/review-1/regenerate_description")

        self.assertEqual(response.status_code, 202)
        embeddings.regenerate_review_description.assert_called_once_with("review-1")
        service.regenerate_review_description.assert_not_called()

    def test_regenerate_returns_503_without_service(self) -> None:
        self.insert_mock_review_segment(
            "review-1",
            start_time=100.0,
            end_time=200.0,
            severity=SeverityEnum.alert,
            data={"source": "edge"},
        )

        with AuthTestClient(self.app) as client:
            response = client.put("/review/review-1/regenerate_description")

        self.assertEqual(response.status_code, 503)

    def test_summary_uses_control_plane_service_when_embeddings_missing(self) -> None:
        service = SimpleNamespace(summarize_review=Mock(return_value="All clear"))
        self.app.genai_review_service = service

        with AuthTestClient(self.app) as client:
            response = client.post("/review/summarize/start/0/end/9999999999")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["summary"], "All clear")
        service.summarize_review.assert_called_once_with(0.0, 9999999999.0)

    def test_summary_preserves_embeddings_path(self) -> None:
        embeddings = SimpleNamespace(generate_review_summary=Mock(return_value="Local"))
        service = SimpleNamespace(summarize_review=Mock())
        self.app.embeddings = embeddings
        self.app.genai_review_service = service

        with AuthTestClient(self.app) as client:
            response = client.post("/review/summarize/start/0/end/9999999999")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["summary"], "Local")
        embeddings.generate_review_summary.assert_called_once_with(0.0, 9999999999.0)
        service.summarize_review.assert_not_called()

    def test_summary_returns_503_without_service(self) -> None:
        with AuthTestClient(self.app) as client:
            response = client.post("/review/summarize/start/0/end/9999999999")

        self.assertEqual(response.status_code, 503)


if __name__ == "__main__":
    unittest.main()
