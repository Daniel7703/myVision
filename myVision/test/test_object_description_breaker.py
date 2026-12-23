"""Tests for the object description failure breaker."""

import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

# Mock TFLite before importing the maintainer
_MOCK_MODULES = [
    "tflite_runtime",
    "tflite_runtime.interpreter",
    "ai_edge_litert",
    "ai_edge_litert.interpreter",
]
for mod in _MOCK_MODULES:
    if mod not in sys.modules:
        sys.modules[mod] = MagicMock()

# imported from the maintainer to avoid tripping the circular import between
# the maintainer and the processor modules
from myVision.config.camera.review import ReviewFrameModeEnum  # noqa: E402
from myVision.data_processing.post.review_descriptions import (  # noqa: E402
    ReviewDescriptionProcessor,
)
from myVision.embeddings.maintainer import (  # noqa: E402
    ObjectDescriptionProcessor,
)


class TestObjectDescriptionBreaker(unittest.TestCase):
    """The object description breaker is local, bounded, and recoverable."""

    def _make_processor(self) -> ObjectDescriptionProcessor:
        config = MagicMock()
        camera = MagicMock()
        camera.objects.genai.enabled = True
        camera.objects.genai.send_triggers.after_significant_updates = None
        config.cameras = {"front": camera}
        config.semantic_search.enabled = False

        genai_manager = MagicMock()
        genai_manager.description_client = MagicMock()

        processor = ObjectDescriptionProcessor(
            config,
            MagicMock(),
            MagicMock(),
            MagicMock(),
            genai_manager,
            None,
        )
        self.addCleanup(processor.shutdown)
        return processor

    def test_three_model_failures_open_breaker_and_skip_enqueue(self):
        processor = self._make_processor()
        client = processor.genai_manager.description_client
        client.generate_object_description.return_value = None
        event = SimpleNamespace(id="event-1", camera="front")

        for _ in range(3):
            processor._genai_embed_description(event, (b"jpg",))

        self.assertEqual(processor._consecutive_failures, 3)
        self.assertGreater(processor._breaker_open_until, time.monotonic())
        self.assertFalse(processor._breaker_half_open)

        with patch.object(
            processor._description_executor, "submit", return_value=True
        ) as submit:
            self.assertFalse(processor._submit_description(event, (b"jpg",)))

        submit.assert_not_called()

    def test_model_exception_counts_as_failure(self):
        processor = self._make_processor()
        client = processor.genai_manager.description_client
        client.generate_object_description.side_effect = RuntimeError("model failed")
        event = SimpleNamespace(id="event-1", camera="front")

        with self.assertRaises(RuntimeError):
            processor._genai_embed_description(event, (b"jpg",))

        self.assertEqual(processor._consecutive_failures, 1)
        self.assertEqual(processor._breaker_open_until, 0.0)

    def test_half_open_allows_only_one_probe(self):
        processor = self._make_processor()
        client = processor.genai_manager.description_client
        client.generate_object_description.return_value = None
        event = SimpleNamespace(id="event-1", camera="front")
        processor._consecutive_failures = 3
        processor._breaker_open_until = time.monotonic() - 1

        processor._genai_embed_description(event, (b"jpg",))

        self.assertEqual(client.generate_object_description.call_count, 1)
        self.assertGreater(processor._breaker_open_until, time.monotonic())
        self.assertFalse(processor._breaker_half_open)

        processor._genai_embed_description(event, (b"jpg",))

        self.assertEqual(client.generate_object_description.call_count, 1)

    def test_successful_probe_closes_breaker(self):
        processor = self._make_processor()
        client = processor.genai_manager.description_client
        client.generate_object_description.return_value = "a person walking"
        event = SimpleNamespace(id="event-1", camera="front")
        processor._consecutive_failures = 3
        processor._breaker_open_until = time.monotonic() - 1

        processor._genai_embed_description(event, (b"jpg",))

        self.assertEqual(client.generate_object_description.call_count, 1)
        self.assertEqual(processor._consecutive_failures, 0)
        self.assertEqual(processor._breaker_open_until, 0.0)
        self.assertFalse(processor._breaker_half_open)

    def test_missing_client_does_not_count_as_failure(self):
        processor = self._make_processor()
        processor.genai_manager.description_client = None
        event = SimpleNamespace(id="event-1", camera="front")

        processor._genai_embed_description(event, (b"jpg",))

        self.assertEqual(processor._consecutive_failures, 0)
        self.assertEqual(processor._breaker_open_until, 0.0)

    def test_embedding_failure_does_not_reopen_breaker(self):
        processor = self._make_processor()
        client = processor.genai_manager.description_client
        client.generate_object_description.return_value = "a person walking"
        processor.config.semantic_search.enabled = True
        processor.embeddings.embed_description.side_effect = RuntimeError(
            "embed failed"
        )
        event = SimpleNamespace(id="event-1", camera="front")

        with self.assertRaises(RuntimeError):
            processor._genai_embed_description(event, (b"jpg",))

        self.assertEqual(processor._consecutive_failures, 0)
        self.assertEqual(processor._breaker_open_until, 0.0)

    def test_breaker_is_local_to_the_object_processor(self):
        processor = self._make_processor()
        other = self._make_processor()
        other.genai_manager = processor.genai_manager
        client = processor.genai_manager.description_client
        event = SimpleNamespace(id="event-1", camera="front")

        client.generate_object_description.return_value = None
        for _ in range(3):
            processor._genai_embed_description(event, (b"jpg",))

        self.assertGreater(processor._breaker_open_until, time.monotonic())

        client.generate_object_description.return_value = "a person walking"
        other._genai_embed_description(event, (b"jpg",))

        self.assertEqual(client.generate_object_description.call_count, 4)
        self.assertEqual(other._consecutive_failures, 0)

    def test_stats_expose_breaker_and_executor_state(self):
        processor = self._make_processor()
        initial = processor.stats()
        self.assertEqual(initial["breaker"]["state"], "closed")
        self.assertEqual(initial["breaker"]["consecutive_failures"], 0)
        self.assertIn("pending", initial["executor"])
        self.assertIn("active", initial["executor"])
        self.assertEqual(initial["executor"]["workers"], 2)

        processor._consecutive_failures = 3
        processor._breaker_open_until = time.monotonic() + 120
        opened = processor.stats()
        self.assertEqual(opened["breaker"]["state"], "open")
        self.assertGreater(opened["breaker"]["open_remaining_seconds"], 0)

    def test_breaker_logs_transition_without_image_content(self):
        processor = self._make_processor()
        client = processor.genai_manager.description_client
        client.generate_object_description.return_value = None
        event = SimpleNamespace(id="event-1", camera="front")

        with self.assertLogs(
            "myVision.data_processing.post.object_descriptions", level="WARNING"
        ) as captured:
            for _ in range(3):
                processor._genai_embed_description(event, (b"jpg",))

        output = "\n".join(captured.output)
        self.assertIn("breaker opened", output)
        self.assertNotIn("jpg", output)

    def test_open_object_breaker_does_not_gate_review_analysis(self):
        processor = self._make_processor()
        processor._breaker_open_until = time.monotonic() + 120
        review = object.__new__(ReviewDescriptionProcessor)
        review.requestor = MagicMock()
        review.review_desc_speed = MagicMock()
        review.review_desc_dps = MagicMock()
        review.genai_manager = processor.genai_manager
        review.config = SimpleNamespace(all_labels=set(), all_attributes={})
        camera_config = MagicMock()
        camera_config.review.genai.frame_mode = ReviewFrameModeEnum.frames
        final_data = {"id": "review-1", "data": {}}

        with patch(
            "myVision.data_processing.post.review_descriptions.run_analysis"
        ) as run_analysis:
            review.start_analysis(camera_config, final_data, [(b"jpg", 1.0)])

        run_analysis.assert_called_once()
        args = run_analysis.call_args.args
        self.assertIs(args[1], processor.genai_manager.description_client)


if __name__ == "__main__":
    unittest.main()
