"""Tests for reusable recording frame extraction."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np
from peewee import SqliteDatabase

from myVision.api.media import (
    _read_image_dimensions,
    clear_recording_frame_cache,
    get_recording_frame,
)
from myVision.models import Recordings


def _encode_image(width: int = 64, height: int = 48, extension: str = ".png") -> bytes:
    image = np.zeros((height, width, 3), dtype=np.uint8)
    success, buffer = cv2.imencode(extension, image)
    assert success
    return buffer.tobytes()


class TestRecordingFrame(unittest.TestCase):
    def setUp(self):
        self.db = SqliteDatabase(":memory:")
        self.db.bind([Recordings])
        self.db.create_tables([Recordings])
        clear_recording_frame_cache()
        self.image = _encode_image()

    def tearDown(self):
        clear_recording_frame_cache()
        self.db.close()

    def _insert(
        self,
        id: str,
        start_time: float,
        end_time: float,
        stream_type: str = "main",
        path: str | None = None,
    ) -> None:
        Recordings.create(
            id=id,
            camera="front_door",
            path=path or f"/media/recordings/{id}.mp4",
            start_time=start_time,
            end_time=end_time,
            duration=end_time - start_time,
            motion=0,
            stream_type=stream_type,
        )

    def test_prefers_main_stream(self):
        self._insert("sub", 1000, 1010, "sub", "/media/recordings/sub.mp4")
        self._insert("main", 1000, 1010, "main", "/media/recordings/main.mp4")

        with patch(
            "myVision.api.media.get_image_from_recording", return_value=self.image
        ) as extract:
            frame = get_recording_frame(object(), "front_door", 1005, "png")

        self.assertIsNotNone(frame)
        self.assertEqual(frame.stream_type, "main")
        self.assertEqual(frame.width, 64)
        self.assertEqual(frame.height, 48)
        self.assertEqual(extract.call_args.args[1], "/media/recordings/main.mp4")

    def test_falls_back_to_sub_stream(self):
        self._insert("sub", 1000, 1010, "sub", "/media/recordings/sub.mp4")

        with patch(
            "myVision.api.media.get_image_from_recording", return_value=self.image
        ) as extract:
            frame = get_recording_frame(object(), "front_door", 1005, "png")

        self.assertIsNotNone(frame)
        self.assertEqual(frame.stream_type, "sub")
        self.assertEqual(extract.call_args.args[1], "/media/recordings/sub.mp4")

    def test_missing_recording_returns_none(self):
        with patch("myVision.api.media.get_image_from_recording") as extract:
            frame = get_recording_frame(object(), "front_door", 1005, "png")

        self.assertIsNone(frame)
        extract.assert_not_called()

    def test_rounds_frame_time_at_segment_boundary(self):
        self._insert("main", 1010, 1020, "main")

        with patch(
            "myVision.api.media.get_image_from_recording", return_value=self.image
        ) as extract:
            frame = get_recording_frame(object(), "front_door", 1009.5, "png")

        self.assertIsNotNone(frame)
        extract.assert_called_once()
        self.assertAlmostEqual(extract.call_args.args[2], 0.0)

    def test_read_image_dimensions_parses_png_and_jpeg(self):
        jpeg = _encode_image(40, 30, ".jpg")

        self.assertEqual(_read_image_dimensions(self.image), (64, 48))
        self.assertEqual(_read_image_dimensions(jpeg), (40, 30))

    def test_read_image_dimensions_handles_unknown_data(self):
        self.assertEqual(_read_image_dimensions(b"not-an-image"), (0, 0))

    def test_reuses_cached_frame(self):
        self._insert("main", 1000, 1010, "main")

        with patch(
            "myVision.api.media.get_image_from_recording", return_value=self.image
        ) as extract:
            first = get_recording_frame(object(), "front_door", 1005, "png")
            second = get_recording_frame(object(), "front_door", 1005, "png")

        self.assertIs(first, second)
        extract.assert_called_once()

    def test_cache_entry_expires(self):
        self._insert("main", 1000, 1010, "main")

        with (
            patch("myVision.api.media.RECORDING_FRAME_CACHE_TTL", 0),
            patch(
                "myVision.api.media.get_image_from_recording", return_value=self.image
            ) as extract,
        ):
            get_recording_frame(object(), "front_door", 1005, "png")
            get_recording_frame(object(), "front_door", 1005, "png")

        self.assertEqual(extract.call_count, 2)

    def test_cache_evicts_when_capacity_exceeded(self):
        self._insert("main", 1000, 1010, "main")

        with (
            patch(
                "myVision.api.media.RECORDING_FRAME_CACHE_MAX_BYTES", len(self.image)
            ),
            patch(
                "myVision.api.media.get_image_from_recording", return_value=self.image
            ) as extract,
        ):
            get_recording_frame(object(), "front_door", 1005, "png")
            get_recording_frame(object(), "front_door", 1006, "png")
            get_recording_frame(object(), "front_door", 1005, "png")

        self.assertEqual(extract.call_count, 3)

    def test_concurrent_reads_return_complete_frames(self):
        recording = SimpleNamespace(
            path="/media/recordings/main.mp4",
            start_time=1000.0,
            stream_type="main",
        )

        with (
            patch(
                "myVision.api.media._find_recording",
                return_value=(recording, 1005.0),
            ),
            patch(
                "myVision.api.media.get_image_from_recording", return_value=self.image
            ),
            ThreadPoolExecutor(max_workers=8) as executor,
        ):
            frames = list(
                executor.map(
                    lambda _: get_recording_frame(object(), "front_door", 1005, "png"),
                    range(16),
                )
            )

        self.assertTrue(all(frame is not None for frame in frames))
        self.assertTrue(all(frame.data == self.image for frame in frames))
        self.assertTrue(
            all((frame.width, frame.height) == (64, 48) for frame in frames)
        )


if __name__ == "__main__":
    unittest.main()
