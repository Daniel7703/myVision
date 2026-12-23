"""Post processor shutdown lifecycle tests."""

import threading
import unittest
from unittest.mock import MagicMock

from myVision.data_processing.post.object_descriptions import (
    ObjectDescriptionProcessor,
)
from myVision.data_processing.post.review_descriptions import (
    ReviewDescriptionProcessor,
)


class TestPostProcessorShutdown(unittest.TestCase):
    def _make_processor(self, processor_type):
        processor = object.__new__(processor_type)
        processor._description_shutdown = False
        processor._description_executor = MagicMock()
        if processor_type is ReviewDescriptionProcessor:
            processor._fast_triage_lock = threading.Lock()
            processor._fast_triage_shutdown = False
            processor._fast_triage_scheduled = {}
            processor._fast_triage_executor = MagicMock()
        return processor

    def test_object_description_shutdown_is_idempotent(self):
        processor = self._make_processor(ObjectDescriptionProcessor)

        processor.shutdown()
        processor.shutdown()

        processor._description_executor.shutdown.assert_called_once_with()

    def test_review_description_shutdown_is_idempotent(self):
        processor = self._make_processor(ReviewDescriptionProcessor)

        processor.shutdown()
        processor.shutdown()

        processor._fast_triage_executor.shutdown.assert_called_once_with(
            wait=True, timeout=5
        )
        processor._description_executor.shutdown.assert_called_once_with(
            wait=True, timeout=5
        )

    def test_shutdown_without_executor_is_a_noop(self):
        processor = object.__new__(ObjectDescriptionProcessor)
        processor._description_shutdown = False

        processor.shutdown()
        processor.shutdown()

        self.assertTrue(processor._description_shutdown)
