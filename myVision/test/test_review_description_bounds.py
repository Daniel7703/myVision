"""Bounds for review description submission and execution."""

import threading
import unittest
from functools import partial
from unittest.mock import MagicMock, patch

from myVision.comms.embeddings_updater import EmbeddingsRequestEnum
from myVision.config.camera.review import ImageSourceEnum, ReviewFrameModeEnum
from myVision.data_processing.post.review_descriptions import (
    ReviewDescriptionProcessor,
)
from myVision.data_processing.post.task_executor import BoundedDescriptionExecutor
from myVision.data_processing.types import PostProcessDataEnum


class TestReviewDescriptionBounds(unittest.TestCase):
    def _processor(self) -> tuple[ReviewDescriptionProcessor, MagicMock]:
        processor = object.__new__(ReviewDescriptionProcessor)
        camera_config = MagicMock()
        camera_config.review.genai.enabled = True
        camera_config.review.genai.alerts = True
        camera_config.review.genai.detections = True
        camera_config.review.genai.frame_mode = ReviewFrameModeEnum.frames
        camera_config.review.genai.image_source = ImageSourceEnum.preview

        processor.metrics = MagicMock()
        processor.review_desc_dps = MagicMock()
        processor.review_desc_dps.eps.return_value = 0.0
        processor.review_desc_speed = MagicMock()
        processor.config = MagicMock()
        processor.config.cameras = {"cam": camera_config}
        processor.config.all_labels = set()
        processor.config.all_attributes = {}
        processor.genai_manager = MagicMock()
        processor.genai_manager.description_client = MagicMock()
        processor.requestor = MagicMock()
        processor._description_executor = MagicMock()
        processor._maybe_start_fast_triage = MagicMock()
        return processor, camera_config

    def test_process_data_submits_finished_review_by_id(self):
        processor, _ = self._processor()

        processor.process_data(
            {
                "type": "end",
                "after": {
                    "camera": "cam",
                    "id": "review1",
                    "severity": "detection",
                },
            },
            PostProcessDataEnum.review,
        )

        processor._maybe_start_fast_triage.assert_called_once()
        processor._description_executor.submit.assert_called_once()
        key, job = processor._description_executor.submit.call_args.args
        self.assertEqual(key, "review1")
        self.assertIs(
            job.func.__func__, ReviewDescriptionProcessor._describe_finished_review
        )
        self.assertIs(job.func.__self__, processor)
        self.assertEqual(job.args[0], processor.config.cameras["cam"])
        self.assertEqual(job.args[1]["id"], "review1")
        self.assertEqual(job.args[2], ImageSourceEnum.preview)

    def test_regenerate_submits_review_by_id(self):
        processor, _ = self._processor()

        result = processor.handle_request(
            EmbeddingsRequestEnum.regenerate_review_description.value,
            {"review_id": "review1"},
        )

        self.assertEqual(result, "started")
        processor._description_executor.submit.assert_called_once()
        key, job = processor._description_executor.submit.call_args.args
        self.assertEqual(key, "review1")
        self.assertIs(
            job.func.__func__, ReviewDescriptionProcessor.regenerate_description
        )
        self.assertIs(job.func.__self__, processor)
        self.assertEqual(job.args, ("review1",))

    def test_start_analysis_runs_inline_without_new_thread(self):
        processor, camera_config = self._processor()
        frames = [(b"jpg", 1.0)]

        with (
            patch(
                "myVision.data_processing.post.review_descriptions.run_analysis"
            ) as run_analysis,
            patch(
                "myVision.data_processing.post.review_descriptions.threading.Thread"
            ) as thread,
        ):
            processor.start_analysis(
                camera_config,
                {"id": "review1", "data": {"detections": []}},
                frames,
                [("person", "Alice")],
            )

        run_analysis.assert_called_once()
        self.assertEqual(run_analysis.call_args.args[0], processor.requestor)
        self.assertEqual(
            run_analysis.call_args.args[1],
            processor.genai_manager.description_client,
        )
        self.assertEqual(run_analysis.call_args.args[5], [b"jpg"])
        self.assertEqual(run_analysis.call_args.args[10], [("person", "Alice")])
        thread.assert_not_called()

    def test_executor_coalesces_same_review_and_shuts_down(self):
        executor = BoundedDescriptionExecutor(
            "review_description",
            max_workers=1,
            max_pending=8,
        )
        self.addCleanup(executor.shutdown)
        started = threading.Event()
        release = threading.Event()
        finished = threading.Event()
        seen: list[str] = []

        def job(value: str) -> None:
            started.set()
            release.wait(2)
            seen.append(value)
            if value == "third":
                finished.set()

        self.assertTrue(executor.submit("review1", partial(job, "first")))
        self.assertTrue(started.wait(2))
        self.assertTrue(executor.submit("review1", partial(job, "second")))
        self.assertTrue(executor.submit("review1", partial(job, "third")))
        release.set()
        self.assertTrue(finished.wait(2))
        executor.shutdown(wait=True, timeout=5)

        stats = executor.stats()
        self.assertEqual(seen, ["first", "third"])
        self.assertEqual(stats["workers"], 1)
        self.assertEqual(stats["capacity"], 8)
        self.assertEqual(stats["coalesced"], 1)
        self.assertEqual(stats["completed"], 2)
        self.assertTrue(stats["closed"])

        executor.shutdown(wait=True, timeout=5)
