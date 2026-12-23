"""Tests for the review fast behavior triage coordinator."""

import threading
import time
import unittest
from concurrent.futures import Future
from unittest.mock import MagicMock, patch

from myVision.const import UPDATE_REVIEW_FAST_TRIAGE
from myVision.data_processing.post.review_descriptions import (
    ReviewDescriptionProcessor,
)
from myVision.data_processing.post.task_executor import DaemonTaskExecutor
from myVision.genai.types import FastBehaviorFinding, FastTriageOutput


def make_output(detected: bool = True) -> FastTriageOutput:
    behaviors = (
        [
            FastBehaviorFinding(
                title="Two people fighting near the yard gate",
                confidence=0.7,
                evidence="Two people make repeated contact.",
            )
        ]
        if detected
        else []
    )
    return FastTriageOutput(
        title=(
            "Two people fighting near the yard gate"
            if detected
            else "No dangerous behavior observed"
        ),
        behaviors=behaviors,
        summary=(
            "A person should review the footage."
            if detected
            else "No dangerous behavior or phenomenon was observed."
        ),
        score=0.7 if detected else 0.0,
        risk_level=2 if detected else 0,
    )


def make_processor(client: MagicMock | None = None) -> ReviewDescriptionProcessor:
    processor = object.__new__(ReviewDescriptionProcessor)
    processor.genai_manager = MagicMock()
    processor.genai_manager.description_client = client
    processor.requestor = MagicMock()
    processor.fast_triage_publisher = MagicMock()
    processor.metrics = MagicMock()
    processor.fast_triage_speed = MagicMock()
    processor.fast_triage_dps = MagicMock()
    processor.config = MagicMock()
    processor.config.cameras.get.return_value = None
    processor._fast_triage_lock = threading.Lock()
    processor._fast_triage_inflight = {}
    processor._fast_triage_attempts = {}
    processor._fast_triage_scheduled = {}
    processor._fast_triage_review_data = {}
    processor._fast_triage_stopped = set()
    processor._fast_triage_last_start = {}
    processor._fast_triage_tokens = {}
    processor._fast_triage_sequence = 0
    processor._fast_triage_shutdown = False
    processor._description_shutdown = False
    processor._fast_triage_executor = DaemonTaskExecutor(
        "test_fast_triage", max_workers=1
    )
    return processor


def make_camera_config() -> MagicMock:
    camera_config = MagicMock()
    camera_config.name = "front"
    camera_config.review.genai.fast_triage.enabled = True
    camera_config.review.genai.fast_triage.required_zones = []
    camera_config.review.genai.fast_triage.interval = 5
    camera_config.review.genai.fast_triage.max_attempts = 5
    camera_config.review.genai.fast_triage.model_timeout = 10
    camera_config.review.genai.debug_save_thumbnails = False
    camera_config.review.genai.preferred_language = None
    return camera_config


def make_review(review_id: str = "review1") -> dict:
    return {
        "id": review_id,
        "camera": "front",
        "start_time": 100.0,
        "data": {
            "person_count": 1,
            "person_zones": ["yard"],
        },
    }


class FakeTimer:
    def __init__(self, interval, function, args=None, kwargs=None):
        self.interval = interval
        self.function = function
        self.args = args or ()
        self.kwargs = kwargs or {}
        self.daemon = False
        self.cancelled = False

    def start(self):
        pass

    def cancel(self):
        self.cancelled = True


class FastTriageProcessorTestCase(unittest.TestCase):
    def setUp(self):
        self.processors: list[ReviewDescriptionProcessor] = []

    def tearDown(self):
        for processor in self.processors:
            processor._fast_triage_executor.shutdown(wait=True)

    def make(self, client=None) -> ReviewDescriptionProcessor:
        processor = make_processor(client)
        self.processors.append(processor)
        return processor

    def register_request(
        self, processor: ReviewDescriptionProcessor, review_id: str = "review1"
    ) -> int:
        processor._fast_triage_sequence = 1
        processor._fast_triage_tokens[review_id] = 1
        processor._fast_triage_inflight["front"] = (review_id, 1)
        processor._fast_triage_attempts[review_id] = 1
        processor._fast_triage_last_start["front"] = time.monotonic()
        return 1


class TestFastTriageStartGating(FastTriageProcessorTestCase):
    def test_same_review_and_camera_are_deduplicated(self):
        processor = self.make()
        camera_config = make_camera_config()
        data = {"type": "update", "after": make_review()}

        with patch(
            "myVision.data_processing.post.review_descriptions.threading.Thread"
        ) as thread_cls:
            processor._maybe_start_fast_triage(data, camera_config)
            processor._maybe_start_fast_triage(data, camera_config)

        self.assertEqual(thread_cls.call_count, 1)
        self.assertEqual(processor._fast_triage_attempts["review1"], 1)
        self.assertEqual(processor._fast_triage_inflight["front"], ("review1", 1))

    def test_interval_blocks_a_second_review(self):
        processor = self.make()
        camera_config = make_camera_config()
        first = {"type": "update", "after": make_review("review1")}
        second = {"type": "update", "after": make_review("review2")}

        with (
            patch(
                "myVision.data_processing.post.review_descriptions.threading.Thread"
            ) as thread_cls,
            patch(
                "myVision.data_processing.post.review_descriptions.threading.Timer",
                FakeTimer,
            ),
        ):
            processor._maybe_start_fast_triage(first, camera_config)
            processor._fast_triage_inflight.clear()
            processor._maybe_start_fast_triage(second, camera_config)

        self.assertEqual(thread_cls.call_count, 1)
        self.assertEqual(processor._fast_triage_attempts.get("review2", 0), 0)
        self.assertIn("review2", processor._fast_triage_scheduled)
        timer = processor._fast_triage_scheduled["review2"]
        self.assertGreater(timer.interval, 4.5)
        self.assertLessEqual(timer.interval, 5.0)

    def test_disabled_or_untriggered_review_does_not_start(self):
        processor = self.make()
        camera_config = make_camera_config()
        camera_config.review.genai.fast_triage.enabled = False

        with patch(
            "myVision.data_processing.post.review_descriptions.threading.Thread"
        ) as thread_cls:
            processor._maybe_start_fast_triage(
                {"type": "update", "after": make_review()}, camera_config
            )
            camera_config.review.genai.fast_triage.enabled = True
            no_person = make_review()
            no_person["data"]["person_count"] = 0
            processor._maybe_start_fast_triage(
                {"type": "update", "after": no_person}, camera_config
            )

        thread_cls.assert_not_called()


class TestFastTriageCoordinator(FastTriageProcessorTestCase):
    def run_request(
        self,
        processor: ReviewDescriptionProcessor,
        camera_config: MagicMock,
        review: dict,
    ) -> None:
        token = self.register_request(processor, review["id"])
        processor._run_fast_triage(camera_config, review, token, time.monotonic())

    def test_success_publishes_behaviors_and_needs_review(self):
        client = MagicMock()
        client.generate_fast_behavior_triage.return_value = make_output()
        processor = self.make(client)
        camera_config = make_camera_config()
        camera_config.review.genai.fast_triage.prompt = (
            "Custom triage prompt for $camera."
        )
        review = make_review()
        frames = [(b"frame", 100.0 + idx) for idx in range(4)]

        with (
            patch(
                "myVision.data_processing.post.review_descriptions.list_recent_preview_frames",
                return_value=[(f"/tmp/{idx}.webp", 100.0 + idx) for idx in range(4)],
            ),
            patch.object(
                processor,
                "_load_fast_triage_frames",
                return_value=frames,
            ),
        ):
            self.run_request(processor, camera_config, review)

        client.generate_fast_behavior_triage.assert_called_once()
        call_args = client.generate_fast_behavior_triage.call_args.args
        self.assertEqual(len(call_args[1]), 4)
        self.assertGreater(call_args[4], 0)
        self.assertEqual(
            client.generate_fast_behavior_triage.call_args.kwargs["prompt_template"],
            "Custom triage prompt for $camera.",
        )

        payload = processor.requestor.send_data.call_args.args
        self.assertEqual(payload[0], UPDATE_REVIEW_FAST_TRIAGE)
        result = payload[1]["fast_triage"]
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["frames"], 4)
        self.assertTrue(result["needs_review"])
        self.assertEqual(result["title"], "Two people fighting near the yard gate")
        self.assertEqual(result["score"], 0.7)
        self.assertEqual(result["risk_level"], 2)
        self.assertEqual(len(result["behaviors"]), 1)
        self.assertEqual(
            result["behaviors"][0]["title"],
            "Two people fighting near the yard gate",
        )
        self.assertEqual(result["reason"], None)
        processor.fast_triage_publisher.publish.assert_called_once()
        processor.fast_triage_speed.update.assert_called_once()
        self.assertGreaterEqual(
            processor.fast_triage_speed.update.call_args.args[0], 0.0
        )
        processor.fast_triage_dps.update.assert_called_once_with()
        self.assertNotIn("front", processor._fast_triage_inflight)

    def test_success_without_detected_behaviors_does_not_need_review(self):
        client = MagicMock()
        client.generate_fast_behavior_triage.return_value = make_output(detected=False)
        processor = self.make(client)
        camera_config = make_camera_config()
        review = make_review()
        frames = [(b"frame", 100.0 + idx) for idx in range(4)]

        with (
            patch(
                "myVision.data_processing.post.review_descriptions.list_recent_preview_frames",
                return_value=[(f"/tmp/{idx}.webp", 100.0 + idx) for idx in range(4)],
            ),
            patch.object(
                processor,
                "_load_fast_triage_frames",
                return_value=frames,
            ),
        ):
            self.run_request(processor, camera_config, review)

        payload = processor.requestor.send_data.call_args.args
        result = payload[1]["fast_triage"]
        self.assertEqual(result["status"], "success")
        self.assertFalse(result["needs_review"])
        self.assertEqual(result["title"], "No dangerous behavior observed")
        self.assertEqual(result["score"], 0.0)
        self.assertEqual(result["risk_level"], 0)
        self.assertEqual(result["behaviors"], [])
        processor.fast_triage_publisher.publish.assert_called_once()
        self.assertNotIn("front", processor._fast_triage_inflight)

    def test_insufficient_frames_writes_skipped(self):
        processor = self.make(MagicMock())
        camera_config = make_camera_config()
        review = make_review()

        with (
            patch(
                "myVision.data_processing.post.review_descriptions.list_recent_preview_frames",
                return_value=[("/tmp/1.webp", 100.0)] * 3,
            ),
            patch(
                "myVision.data_processing.post.review_descriptions.FAST_TRIAGE_FRAME_WAIT",
                0.01,
            ),
            patch(
                "myVision.data_processing.post.review_descriptions.FAST_TRIAGE_FRAME_POLL",
                0.001,
            ),
        ):
            self.run_request(processor, camera_config, review)

        result = processor.requestor.send_data.call_args.args[1]["fast_triage"]
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["reason"], "insufficient_frames")
        self.assertEqual(result["frames"], 3)
        self.assertNotIn("behaviors", result)
        processor.fast_triage_speed.update.assert_not_called()
        processor.fast_triage_dps.update.assert_not_called()
        self.assertNotIn("front", processor._fast_triage_inflight)

    def test_unavailable_without_a_descriptions_model(self):
        processor = self.make(None)
        camera_config = make_camera_config()
        review = make_review()

        self.run_request(processor, camera_config, review)

        result = processor.requestor.send_data.call_args.args[1]["fast_triage"]
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["reason"], "no_descriptions_model")
        processor.fast_triage_publisher.publish.assert_called_once()
        processor.fast_triage_speed.update.assert_not_called()
        processor.fast_triage_dps.update.assert_not_called()

    def test_invalid_response_writes_failed(self):
        client = MagicMock()
        client.generate_fast_behavior_triage.return_value = None
        processor = self.make(client)
        camera_config = make_camera_config()
        review = make_review()
        frames = [(b"frame", 100.0 + idx) for idx in range(4)]

        with (
            patch(
                "myVision.data_processing.post.review_descriptions.list_recent_preview_frames",
                return_value=[(f"/tmp/{idx}.webp", 100.0 + idx) for idx in range(4)],
            ),
            patch.object(
                processor,
                "_load_fast_triage_frames",
                return_value=frames,
            ),
        ):
            self.run_request(processor, camera_config, review)

        result = processor.requestor.send_data.call_args.args[1]["fast_triage"]
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "invalid_response")
        self.assertNotIn("behaviors", result)
        processor.fast_triage_speed.update.assert_not_called()
        processor.fast_triage_dps.update.assert_not_called()

    def test_model_exception_writes_failed(self):
        client = MagicMock()
        client.generate_fast_behavior_triage.side_effect = RuntimeError("model down")
        processor = self.make(client)
        camera_config = make_camera_config()
        review = make_review()
        frames = [(b"frame", 100.0 + idx) for idx in range(4)]

        with (
            patch(
                "myVision.data_processing.post.review_descriptions.list_recent_preview_frames",
                return_value=[(f"/tmp/{idx}.webp", 100.0 + idx) for idx in range(4)],
            ),
            patch.object(
                processor,
                "_load_fast_triage_frames",
                return_value=frames,
            ),
            patch("myVision.data_processing.post.review_descriptions.logger.exception"),
        ):
            self.run_request(processor, camera_config, review)

        result = processor.requestor.send_data.call_args.args[1]["fast_triage"]
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "model_error")
        processor.fast_triage_speed.update.assert_not_called()
        processor.fast_triage_dps.update.assert_not_called()

    def test_attempt_uses_configured_model_timeout(self):
        client = MagicMock()
        client.generate_fast_behavior_triage.return_value = make_output()
        processor = self.make(client)
        camera_config = make_camera_config()
        camera_config.review.genai.fast_triage.model_timeout = 2.5
        review = make_review()
        frames = [(b"frame", 100.0 + idx) for idx in range(4)]

        with (
            patch(
                "myVision.data_processing.post.review_descriptions.list_recent_preview_frames",
                return_value=[(f"/tmp/{idx}.webp", 100.0 + idx) for idx in range(4)],
            ),
            patch.object(
                processor,
                "_load_fast_triage_frames",
                return_value=frames,
            ),
        ):
            self.run_request(processor, camera_config, review)

        call_args = client.generate_fast_behavior_triage.call_args.args
        self.assertEqual(call_args[4], 2.5)

    def test_timeout_keeps_inflight_until_worker_ends(self):
        output = make_output()

        def slow_call(*args, **kwargs):
            time.sleep(0.2)
            return output

        client = MagicMock()
        client.generate_fast_behavior_triage.side_effect = slow_call
        processor = self.make(client)
        camera_config = make_camera_config()
        camera_config.review.genai.fast_triage.model_timeout = 0.02
        review = make_review()
        frames = [(b"frame", 100.0 + idx) for idx in range(4)]

        with (
            patch(
                "myVision.data_processing.post.review_descriptions.list_recent_preview_frames",
                return_value=[(f"/tmp/{idx}.webp", 100.0 + idx) for idx in range(4)],
            ),
            patch.object(
                processor,
                "_load_fast_triage_frames",
                return_value=frames,
            ),
        ):
            self.run_request(processor, camera_config, review)

        result = processor.requestor.send_data.call_args.args[1]["fast_triage"]
        self.assertEqual(result["status"], "timeout")
        self.assertNotIn("behaviors", result)
        processor.fast_triage_speed.update.assert_not_called()
        processor.fast_triage_dps.update.assert_not_called()
        self.assertIn("front", processor._fast_triage_inflight)

        time.sleep(0.25)

        self.assertNotIn("front", processor._fast_triage_inflight)
        self.assertEqual(processor.requestor.send_data.call_count, 1)
        processor.fast_triage_publisher.publish.assert_called_once()
        processor.fast_triage_speed.update.assert_not_called()
        processor.fast_triage_dps.update.assert_not_called()

    def test_frame_wait_is_independent_of_model_timeout(self):
        processor = self.make(MagicMock())
        camera_config = make_camera_config()
        camera_config.review.genai.fast_triage.model_timeout = 0.01
        review = make_review()

        with (
            patch(
                "myVision.data_processing.post.review_descriptions.list_recent_preview_frames",
                return_value=[("/tmp/1.webp", 100.0)] * 3,
            ),
            patch(
                "myVision.data_processing.post.review_descriptions.FAST_TRIAGE_FRAME_WAIT",
                0.05,
            ),
            patch(
                "myVision.data_processing.post.review_descriptions.FAST_TRIAGE_FRAME_POLL",
                0.01,
            ),
        ):
            self.run_request(processor, camera_config, review)

        result = processor.requestor.send_data.call_args.args[1]["fast_triage"]
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["reason"], "insufficient_frames")


class TestFastTriageRetryPolicy(FastTriageProcessorTestCase):
    def test_negative_success_schedules_retry(self):
        processor = self.make()
        camera_config = make_camera_config()
        processor.config.cameras.get.return_value = camera_config
        token = self.register_request(processor)
        processor._schedule_fast_triage = MagicMock()

        processor._finish_fast_triage(
            "review1",
            "front",
            token,
            "success",
            4,
            time.monotonic(),
            behaviors={},
            needs_review=False,
            summary="No concerns.",
        )

        processor._schedule_fast_triage.assert_called_once()
        review_id, delay = processor._schedule_fast_triage.call_args.args
        self.assertEqual(review_id, "review1")
        self.assertGreater(delay, 4.5)
        self.assertLessEqual(delay, 5.0)
        self.assertNotIn("review1", processor._fast_triage_stopped)

    def test_timer_waits_for_interval_from_last_start(self):
        processor = self.make()
        camera_config = make_camera_config()
        processor.config.cameras.get.return_value = camera_config
        processor._fast_triage_last_start["front"] = time.monotonic()
        processor._fast_triage_review_data["review1"] = make_review()

        with (
            patch(
                "myVision.data_processing.post.review_descriptions.threading.Thread"
            ) as thread_cls,
            patch(
                "myVision.data_processing.post.review_descriptions.threading.Timer",
                FakeTimer,
            ),
        ):
            processor._on_fast_triage_timer("review1")

        thread_cls.assert_not_called()
        timer = processor._fast_triage_scheduled["review1"]
        self.assertGreater(timer.interval, 4.5)
        self.assertLessEqual(timer.interval, 5.0)

    def test_positive_success_stops_without_retry(self):
        processor = self.make()
        camera_config = make_camera_config()
        processor.config.cameras.get.return_value = camera_config
        token = self.register_request(processor)
        processor._schedule_fast_triage = MagicMock()

        processor._finish_fast_triage(
            "review1",
            "front",
            token,
            "success",
            4,
            time.monotonic(),
            behaviors={},
            needs_review=True,
            summary="Possible fight.",
        )

        processor._schedule_fast_triage.assert_not_called()
        self.assertIn("review1", processor._fast_triage_stopped)

    def test_max_attempts_stops_without_retry(self):
        processor = self.make()
        camera_config = make_camera_config()
        camera_config.review.genai.fast_triage.max_attempts = 5
        processor.config.cameras.get.return_value = camera_config
        token = self.register_request(processor)
        processor._fast_triage_attempts["review1"] = 5
        processor._schedule_fast_triage = MagicMock()

        processor._finish_fast_triage(
            "review1",
            "front",
            token,
            "success",
            4,
            time.monotonic(),
            behaviors={},
            needs_review=False,
        )

        processor._schedule_fast_triage.assert_not_called()
        self.assertIn("review1", processor._fast_triage_stopped)

    def test_unavailable_model_stops_without_retry(self):
        processor = self.make()
        camera_config = make_camera_config()
        processor.config.cameras.get.return_value = camera_config
        token = self.register_request(processor)
        processor._schedule_fast_triage = MagicMock()

        processor._finish_fast_triage(
            "review1",
            "front",
            token,
            "unavailable",
            0,
            time.monotonic(),
            reason="no_descriptions_model",
        )

        processor._schedule_fast_triage.assert_not_called()
        self.assertIn("review1", processor._fast_triage_stopped)

    def test_review_end_cancels_scheduled_timer(self):
        processor = self.make()
        camera_config = make_camera_config()
        timer = FakeTimer(60, lambda: None)
        processor._fast_triage_scheduled["review1"] = timer
        processor._fast_triage_review_data["review1"] = make_review()

        processor._maybe_start_fast_triage(
            {"type": "end", "after": make_review()}, camera_config
        )

        self.assertTrue(timer.cancelled)
        self.assertNotIn("review1", processor._fast_triage_scheduled)
        self.assertIn("review1", processor._fast_triage_stopped)

    def test_stale_worker_does_not_release_new_attempt(self):
        processor = self.make()
        processor._fast_triage_inflight["front"] = ("review1", 2)

        processor._release_fast_triage("front", "review1", 1)

        self.assertEqual(processor._fast_triage_inflight["front"], ("review1", 2))

        processor._release_fast_triage("front", "review1", 2)

        self.assertNotIn("front", processor._fast_triage_inflight)

    def test_update_refreshes_review_data_without_new_attempt(self):
        processor = self.make()
        camera_config = make_camera_config()
        timer = FakeTimer(60, lambda: None)
        processor._fast_triage_scheduled["review1"] = timer
        processor._fast_triage_review_data["review1"] = make_review()

        updated = make_review()
        updated["data"]["person_count"] = 3
        processor._maybe_start_fast_triage(
            {"type": "update", "after": updated}, camera_config
        )

        self.assertEqual(
            processor._fast_triage_review_data["review1"]["data"]["person_count"],
            3,
        )
        self.assertEqual(processor._fast_triage_attempts.get("review1", 0), 0)
        self.assertEqual(processor._fast_triage_scheduled["review1"], timer)


class TestFastTriageShutdown(FastTriageProcessorTestCase):
    def test_shutdown_cancels_timers_and_sets_flags(self):
        processor = self.make()
        timer = FakeTimer(60, lambda: None)
        processor._fast_triage_scheduled["review1"] = timer
        processor._fast_triage_inflight["front"] = ("review1", 1)
        processor._description_executor = MagicMock()

        processor.shutdown()

        self.assertTrue(timer.cancelled)
        self.assertEqual(processor._fast_triage_scheduled, {})
        self.assertTrue(processor._fast_triage_shutdown)
        self.assertTrue(processor._description_shutdown)

    def test_shutdown_is_idempotent(self):
        processor = self.make()
        processor._fast_triage_executor = MagicMock()
        processor._description_executor = MagicMock()

        processor.shutdown()
        processor.shutdown()

        processor._fast_triage_executor.shutdown.assert_called_once_with(
            wait=True, timeout=5
        )
        processor._description_executor.shutdown.assert_called_once_with(
            wait=True, timeout=5
        )

    def test_queued_future_cancellation_callback_does_not_deadlock(self):
        processor = self.make()
        executor = DaemonTaskExecutor("test_fast_triage_deadlock", max_workers=1)
        processor._fast_triage_executor = executor
        started = threading.Event()
        release = threading.Event()

        def block() -> None:
            started.set()
            release.wait(5)

        running = executor.submit(block)
        self.assertTrue(started.wait(2))

        queued = executor.submit(lambda: None)
        queued.add_done_callback(
            lambda _: processor._release_fast_triage("front", "review1", 1)
        )

        shutdown_thread = threading.Thread(target=processor.shutdown, daemon=True)
        shutdown_thread.start()

        deadline = time.monotonic() + 2
        while not processor._fast_triage_shutdown and time.monotonic() < deadline:
            time.sleep(0.01)

        release.set()
        shutdown_thread.join(3)

        self.assertFalse(shutdown_thread.is_alive())
        self.assertTrue(queued.cancelled())
        self.assertIsNone(running.result(2))

    def test_no_new_work_after_shutdown(self):
        processor = self.make()
        processor.shutdown()
        camera_config = make_camera_config()

        with (
            patch(
                "myVision.data_processing.post.review_descriptions.threading.Thread"
            ) as thread_cls,
            patch(
                "myVision.data_processing.post.review_descriptions.threading.Timer"
            ) as timer_cls,
        ):
            processor._maybe_start_fast_triage(
                {"type": "update", "after": make_review()}, camera_config
            )
            processor._schedule_fast_triage("review1", 1.0)
            processor._on_fast_triage_timer("review1")
            processor._start_fast_triage_attempt_locked(
                "review1", camera_config, make_review(), time.monotonic()
            )

        thread_cls.assert_not_called()
        timer_cls.assert_not_called()
        self.assertEqual(processor._fast_triage_scheduled, {})

    def test_worker_releases_inflight_without_publishing_after_shutdown(self):
        processor = self.make(MagicMock())
        processor.shutdown()
        processor._fast_triage_inflight["front"] = ("review1", 1)
        processor._fast_triage_tokens["review1"] = 1

        processor._run_fast_triage(
            make_camera_config(), make_review(), 1, time.monotonic()
        )

        self.assertNotIn("front", processor._fast_triage_inflight)
        processor.requestor.send_data.assert_not_called()

    def test_canceled_future_during_shutdown_releases_inflight(self):
        processor = self.make(MagicMock())
        canceled: Future = Future()
        canceled.cancel()
        executor = MagicMock()
        executor.submit.return_value = canceled
        processor._fast_triage_executor = executor
        processor._fast_triage_inflight["front"] = ("review1", 1)
        processor._fast_triage_tokens["review1"] = 1
        checks = {"count": 0}

        def is_shutdown() -> bool:
            checks["count"] += 1
            return checks["count"] >= 4

        frames = [(b"frame", 100.0 + idx) for idx in range(4)]

        with (
            patch.object(
                processor,
                "_fast_triage_is_shutdown",
                side_effect=is_shutdown,
            ),
            patch(
                "myVision.data_processing.post.review_descriptions.list_recent_preview_frames",
                return_value=[(f"/tmp/{idx}.webp", 100.0 + idx) for idx in range(4)],
            ),
            patch.object(
                processor,
                "_load_fast_triage_frames",
                return_value=frames,
            ),
        ):
            processor._run_fast_triage(
                make_camera_config(), make_review(), 1, time.monotonic()
            )

        self.assertNotIn("front", processor._fast_triage_inflight)
        processor.requestor.send_data.assert_not_called()


class TestFastTriageResultWrite(FastTriageProcessorTestCase):
    def test_finish_publishes_once_per_token(self):
        processor = self.make()
        token = self.register_request(processor)

        processor._finish_fast_triage(
            "review1",
            "front",
            token,
            "success",
            4,
            time.monotonic(),
            behaviors={},
            needs_review=False,
            summary="No concerns.",
        )
        processor._finish_fast_triage(
            "review1",
            "front",
            token,
            "success",
            4,
            time.monotonic(),
            behaviors={},
            needs_review=False,
            summary="No concerns.",
        )

        self.assertEqual(processor.requestor.send_data.call_count, 1)
        processor.fast_triage_publisher.publish.assert_called_once()
        payload = processor.fast_triage_publisher.publish.call_args.args[0]
        self.assertEqual(payload["review_id"], "review1")
        self.assertEqual(payload["fast_triage"]["status"], "success")


if __name__ == "__main__":
    unittest.main()
