"""Bounds for review description image encoding."""

import os
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

import cv2
import numpy as np

from myVision.config.camera.review import ImageSourceEnum, ReviewFrameModeEnum
from myVision.config.frame_privacy import FramePrivacySettings
from myVision.data_processing.post.review_descriptions import (
    DESCRIPTION_JPEG_QUALITY,
    DESCRIPTION_MAX_IMAGE_HEIGHT,
    ReviewDescriptionProcessor,
)


class TestReviewDescriptionImages(unittest.TestCase):
    def _processor(self) -> tuple[ReviewDescriptionProcessor, MagicMock]:
        processor = object.__new__(ReviewDescriptionProcessor)
        camera_config = MagicMock()
        camera_config.detect.width = 640
        camera_config.detect.height = 480
        camera_config.review.genai.frame_mode = ReviewFrameModeEnum.frames
        camera_config.review.genai.debug_save_thumbnails = False
        camera_config.get_frame_privacy.return_value = FramePrivacySettings()

        processor.config = MagicMock()
        processor.config.cameras = {"cam": camera_config}
        processor.genai_manager = MagicMock()
        processor.genai_manager.description_client = MagicMock()
        processor.genai_manager.description_client.get_context_size.return_value = (
            128000
        )
        processor.genai_manager.description_client.estimate_image_tokens.return_value = 100
        processor.review_desc_dps = MagicMock()
        processor.review_desc_speed = MagicMock()
        processor.requestor = MagicMock()
        processor._frame_extraction_lock = threading.Lock()
        processor.start_analysis = MagicMock()
        processor.save_debug_recording_frames = MagicMock()
        return processor, camera_config

    def test_preview_frames_are_bounded_and_encoded_at_quality(self):
        processor, _ = self._processor()
        image = np.full((720, 1280, 3), 128, dtype=np.uint8)
        encode_calls: list[tuple] = []
        real_imencode = cv2.imencode

        def capture_encode(*args, **kwargs):
            encode_calls.append(args)
            return real_imencode(*args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "preview.jpg")
            self.assertTrue(cv2.imwrite(path, image))

            with (
                patch.object(
                    processor,
                    "get_cache_frames",
                    return_value=[(path, 1.0)],
                ),
                patch(
                    "myVision.data_processing.post.review_descriptions.cv2.imencode",
                    side_effect=capture_encode,
                ),
            ):
                frames = processor.get_preview_frames_as_bytes(
                    "cam", 0.0, 1.0, path, "review1", False
                )

        self.assertEqual(len(frames), 1)
        decoded = cv2.imdecode(
            np.frombuffer(frames[0][0], dtype=np.uint8), cv2.IMREAD_COLOR
        )
        self.assertIsNotNone(decoded)
        assert decoded is not None
        self.assertEqual(decoded.shape[0], DESCRIPTION_MAX_IMAGE_HEIGHT)
        self.assertEqual(
            encode_calls[0][2],
            [int(cv2.IMWRITE_JPEG_QUALITY), DESCRIPTION_JPEG_QUALITY],
        )

    def test_finished_review_extracts_recordings_at_bounded_height(self):
        processor, camera_config = self._processor()
        frames = [(b"jpg", 1.0)]
        processor.get_recording_frames = MagicMock(return_value=frames)
        final_data = {
            "camera": "cam",
            "id": "review1",
            "start_time": 1.0,
            "end_time": 5.0,
            "thumb_path": "/tmp/thumb.jpg",
            "data": {"detections": []},
        }

        processor._describe_finished_review(
            camera_config,
            final_data,
            ImageSourceEnum.recordings,
            preview_fallback=False,
        )

        processor.get_recording_frames.assert_called_once()
        self.assertEqual(
            processor.get_recording_frames.call_args.kwargs["height"],
            DESCRIPTION_MAX_IMAGE_HEIGHT,
        )
        processor.start_analysis.assert_called_once_with(
            camera_config, final_data, frames, None
        )

    def test_calculate_frame_count_estimates_recording_height_320(self):
        processor, _ = self._processor()

        processor.calculate_frame_count(
            "cam",
            10.0,
            ImageSourceEnum.recordings,
        )

        processor.genai_manager.description_client.estimate_image_tokens.assert_called_once_with(
            426,
            DESCRIPTION_MAX_IMAGE_HEIGHT,
        )
