"""Bounded object description queue and thumbnail snapshots."""

import unittest
from threading import Thread
from unittest.mock import MagicMock, patch

from myVision.config.frame_privacy import FramePrivacySettings
from myVision.data_processing.post.object_descriptions import (
    ObjectDescriptionProcessor,
)
from myVision.data_processing.types import PostProcessDataEnum

EVENT_ID = "1234.5-abcdef"


class TestObjectDescriptionExecutor(unittest.TestCase):
    def setUp(self):
        camera = MagicMock()
        camera.objects.genai.enabled = True
        camera.objects.genai.send_triggers.after_significant_updates = 1
        camera.objects.genai.send_triggers.tracked_object_end = True
        camera.objects.genai.objects = []
        camera.objects.genai.required_zones = []
        camera.objects.genai.use_snapshot = False
        camera.objects.genai.debug_save_thumbnails = False
        camera.get_frame_privacy.return_value = FramePrivacySettings()

        self.config = MagicMock()
        self.config.cameras = {"front": camera}
        self.genai_manager = MagicMock()
        self.genai_manager.description_client = MagicMock()

        self.processor = ObjectDescriptionProcessor(
            self.config,
            None,
            MagicMock(),
            MagicMock(),
            self.genai_manager,
            None,
        )
        self.addCleanup(self.processor.shutdown)
        self.submit = MagicMock(return_value=True)
        self.processor._description_executor.submit = self.submit

        self.event = MagicMock()
        self.event.id = EVENT_ID
        self.event.label = "person"
        self.event.camera = "front"
        self.event.has_snapshot = False
        self.event.zones = []
        self.event.data = {}

    def _update(self) -> None:
        self.processor.process_data(
            {
                "camera": "front",
                "data": {
                    "id": EVENT_ID,
                    "box": (0, 0, 10, 10),
                    "stationary": False,
                    "has_clip": True,
                    "has_snapshot": True,
                    "entered_zones": [],
                },
                "state": "update",
                "yuv_frame": MagicMock(),
            },
            PostProcessDataEnum.tracked_object,
        )

    def _finalize(self) -> None:
        self.processor.process_data(
            {
                "camera": "front",
                "event": self.event,
                "thumbnail": b"final",
                "state": "finalize",
            },
            PostProcessDataEnum.tracked_object,
        )

    @patch(
        "myVision.data_processing.post.object_descriptions.Event.get",
        return_value=MagicMock(id=EVENT_ID, camera="front"),
    )
    @patch(
        "myVision.data_processing.post.object_descriptions.create_thumbnail",
        return_value=b"jpg",
    )
    def test_early_and_finalize_use_executor_and_immutable_snapshot(
        self, mock_create_thumbnail, mock_event_get
    ):
        with patch.object(
            self.processor, "_genai_embed_description"
        ) as embed_description:
            self._update()
            self._finalize()

            self.assertEqual(self.submit.call_count, 2)
            self.assertEqual(self.submit.call_args_list[0].args[0], EVENT_ID)
            self.assertEqual(self.submit.call_args_list[1].args[0], EVENT_ID)
            self.assertEqual(self.processor.tracked_events, {})

            self.submit.call_args_list[0].args[1]()
            self.submit.call_args_list[1].args[1]()

        self.assertEqual(embed_description.call_count, 2)
        self.assertIsInstance(embed_description.call_args_list[1].args[1], tuple)
        self.assertEqual(embed_description.call_args_list[1].args[1], (b"jpg",))

    @patch(
        "myVision.data_processing.post.object_descriptions.Event.get",
        return_value=MagicMock(id=EVENT_ID, camera="front"),
    )
    @patch(
        "myVision.data_processing.post.object_descriptions.create_thumbnail",
        side_effect=[f"jpg-{idx}".encode() for idx in range(12)],
    )
    def test_finalize_snapshot_uses_latest_ten_images(
        self, mock_create_thumbnail, mock_event_get
    ):
        with patch.object(
            self.processor, "_genai_embed_description"
        ) as embed_description:
            for _ in range(12):
                self._update()

            self._finalize()
            final_job = self.submit.call_args_list[-1].args[1]
            self.assertEqual(self.processor.tracked_events, {})

            final_job()

        thumbnails = embed_description.call_args.args[1]
        self.assertIsInstance(thumbnails, tuple)
        self.assertEqual(len(thumbnails), 10)
        self.assertEqual(thumbnails[0], b"jpg-0")
        self.assertEqual(thumbnails[-1], b"jpg-11")

    @patch(
        "myVision.data_processing.post.object_descriptions.Event.get",
        return_value=MagicMock(id=EVENT_ID, camera="front"),
    )
    @patch(
        "myVision.data_processing.post.object_descriptions.create_thumbnail",
        return_value=b"jpg",
    )
    def test_does_not_start_description_threads(
        self, mock_create_thumbnail, mock_event_get
    ):
        with patch.object(Thread, "start") as thread_start:
            self._update()
            self._finalize()

        thread_start.assert_not_called()
