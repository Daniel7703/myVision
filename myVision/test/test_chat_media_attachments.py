"""Tests for chat media attachment validation and frame extraction."""

import os
import shutil
import subprocess
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from myVision.chat_attachments import media
from myVision.chat_attachments.media import (
    DEFAULT_VIDEO_FRAMES_PER_MINUTE,
    IMAGE_MAX_BYTES,
    MAX_VIDEO_FRAMES,
    MediaProcessingError,
    extract_video_frames,
    extract_video_thumbnail,
    plan_frame_sampling,
    prepare_image_analysis,
    probe_video,
    validate_image_bytes,
    validate_image_file,
    validate_video_file,
)
from myVision.chat_attachments.store import (
    attachment_path,
    write_attachment_file,
)

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


def image_bytes(
    image_format: str = "PNG",
    size: tuple[int, int] = (100, 80),
    color: tuple[int, int, int] = (255, 0, 0),
) -> bytes:
    output = BytesIO()
    Image.new("RGB", size, color).save(output, format=image_format)
    return output.getvalue()


class ChatMediaTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.root_tmp.cleanup)
        self.root = Path(self.root_tmp.name)
        patch("myVision.chat_attachments.store.ATTACHMENT_ROOT", self.root).start()
        self.addCleanup(patch.stopall)

    def write_source(
        self, attachment_id: str, filename: str, data: bytes
    ) -> str:
        storage_path, _ = write_attachment_file(attachment_id, filename, data)
        return storage_path


class TestImageValidation(ChatMediaTestCase):
    def test_accepts_supported_raster_formats(self) -> None:
        for image_format, media_type, extension in (
            ("JPEG", "image/jpeg", "jpg"),
            ("PNG", "image/png", "png"),
            ("WEBP", "image/webp", "webp"),
            ("GIF", "image/gif", "gif"),
        ):
            with self.subTest(image_format=image_format):
                info = validate_image_bytes(image_bytes(image_format))
                self.assertEqual(info.media_type, media_type)
                self.assertEqual(info.extension, extension)
                self.assertEqual((info.width, info.height), (100, 80))

    def test_rejects_empty_oversized_and_disguised_files(self) -> None:
        cases = [
            b"",
            b"#!/bin/sh\necho hi",
            b"<svg xmlns='http://www.w3.org/2000/svg'></svg>",
            image_bytes()[:80],
        ]
        for data in cases:
            with self.subTest(size=len(data)):
                with self.assertRaises(MediaProcessingError):
                    validate_image_bytes(data, filename="looks-like.png")

        with patch.object(media, "IMAGE_MAX_BYTES", 32):
            with self.assertRaises(MediaProcessingError):
                validate_image_bytes(image_bytes("PNG", (10, 10)))

        self.assertGreater(IMAGE_MAX_BYTES, 32)

    def test_rejects_unsafe_filename_extension(self) -> None:
        with self.assertRaises(MediaProcessingError):
            validate_image_bytes(image_bytes(), filename="payload.svg")

    def test_validate_image_file_checks_size_before_decoding(self) -> None:
        temp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        temp.write(image_bytes())
        temp.close()
        self.addCleanup(os.unlink, temp.name)
        info = validate_image_file(temp.name)
        self.assertEqual(info.media_type, "image/png")

        with patch.object(media, "IMAGE_MAX_BYTES", 8):
            with self.assertRaises(MediaProcessingError):
                validate_image_file(temp.name)

    def test_prepare_image_analysis_resizes_and_converts_to_jpeg(self) -> None:
        source = self.write_source(
            "att-image", "source.png", image_bytes("PNG", (2000, 1000))
        )

        analysis_path = prepare_image_analysis(source, "att-image")

        self.assertTrue(Path(analysis_path).is_file())
        self.assertEqual(Path(analysis_path).name, "analysis.jpg")
        with Image.open(analysis_path) as image:
            self.assertEqual(image.format, "JPEG")
            self.assertEqual(max(image.size), media.ANALYSIS_IMAGE_MAX_EDGE)
            self.assertEqual(image.size, (1536, 768))


class TestVideoProbe(ChatMediaTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not FFMPEG or not FFPROBE:
            raise unittest.SkipTest("ffmpeg and ffprobe are required")

    def make_video(self, path: Path, duration: int = 2) -> None:
        completed = subprocess.run(
            [
                FFMPEG,
                "-y",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"testsrc=size=64x48:rate=5:duration={duration}",
                "-c:v",
                "mpeg4",
                "-pix_fmt",
                "yuv420p",
                str(path),
            ],
            capture_output=True,
            timeout=30,
            check=False,
        )
        if completed.returncode != 0:
            raise unittest.SkipTest(
                f"ffmpeg could not build a test video: {completed.stderr!r}"
            )

    def test_probes_valid_video(self) -> None:
        path = self.root / "sample.mp4"
        self.make_video(path)
        info = validate_video_file(path, ffprobe_path=FFPROBE)
        self.assertEqual(info.media_type, "video/mp4")
        self.assertEqual(info.extension, "mp4")
        self.assertEqual((info.width, info.height), (64, 48))
        self.assertAlmostEqual(info.duration, 2.0, delta=0.2)

    def test_rejects_fake_and_oversized_video(self) -> None:
        fake = self.root / "fake.mp4"
        fake.write_text("not a video")
        with self.assertRaises(MediaProcessingError):
            validate_video_file(fake, ffprobe_path=FFPROBE)

        sparse = self.root / "huge.mp4"
        with open(sparse, "wb") as handle:
            handle.truncate(media.VIDEO_MAX_BYTES + 1)
        with self.assertRaises(MediaProcessingError):
            validate_video_file(sparse, ffprobe_path=FFPROBE)

    def test_rejects_video_longer_than_ten_minutes(self) -> None:
        payload = {
            "streams": [
                {"codec_type": "video", "width": 640, "height": 480, "duration": "601"}
            ],
            "format": {"duration": "601", "format_name": "mov,mp4,m4a,3gp,3g2,mj2"},
        }
        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=b'{"streams": [], "format": {}}'
        )
        completed.stdout = __import__("json").dumps(payload).encode()
        path = self.root / "long.mp4"
        path.write_bytes(b"placeholder")
        with patch.object(media.subprocess, "run", return_value=completed):
            with self.assertRaises(MediaProcessingError):
                probe_video(path, ffprobe_path=FFPROBE)

    def test_extract_thumbnail_and_frames_with_cache(self) -> None:
        temp = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False)
        temp.close()
        self.addCleanup(os.unlink, temp.name)
        self.make_video(Path(temp.name))
        source = self.write_source(
            "att-video", "source.mp4", Path(temp.name).read_bytes()
        )

        thumb = extract_video_thumbnail(source, "att-video", ffmpeg_path=FFMPEG)
        self.assertTrue(Path(thumb).is_file())
        with Image.open(thumb) as image:
            self.assertEqual(image.format, "JPEG")
            self.assertLessEqual(max(image.size), media.VIDEO_THUMBNAIL_MAX_EDGE)

        first = extract_video_frames(
            "att-video", source, 2.0, frame_count=3, ffmpeg_path=FFMPEG
        )
        self.assertFalse(first.cached)
        self.assertEqual(first.planned.frame_count, 3)
        self.assertEqual(len(first.frames), 3)
        for frame in first.frames:
            self.assertTrue(Path(frame.storage_path).is_file())

        second = extract_video_frames(
            "att-video", source, 2.0, frame_count=3, ffmpeg_path=FFMPEG
        )
        self.assertTrue(second.cached)
        self.assertEqual(
            [frame.storage_path for frame in second.frames],
            [frame.storage_path for frame in first.frames],
        )


class TestFramePlan(ChatMediaTestCase):
    def test_default_is_eight_frames_per_minute(self) -> None:
        plan = plan_frame_sampling(600.0)
        self.assertEqual(plan.frame_count, 80)
        self.assertEqual(DEFAULT_VIDEO_FRAMES_PER_MINUTE, 8)
        self.assertEqual(len(plan.timestamps), 80)
        self.assertGreater(plan.timestamps[0], 0)
        self.assertLess(plan.timestamps[-1], 600)

    def test_default_short_video_has_at_least_one_frame(self) -> None:
        plan = plan_frame_sampling(2.0)
        self.assertEqual(plan.frame_count, 1)
        self.assertAlmostEqual(plan.timestamps[0], 1.0)

    def test_frame_count_and_interval_plans(self) -> None:
        plan = plan_frame_sampling(600.0, frame_count=20)
        self.assertEqual(plan.frame_count, 20)

        interval_plan = plan_frame_sampling(
            60.0,
            interval_seconds=1.0,
            start_seconds=10.0,
            end_seconds=30.0,
        )
        self.assertEqual(interval_plan.frame_count, 20)
        self.assertTrue(
            all(10.0 <= timestamp <= 30.0 for timestamp in interval_plan.timestamps)
        )

    def test_rejects_invalid_sampling_parameters(self) -> None:
        invalid_calls = [
            {"frame_count": 10, "interval_seconds": 2.0},
            {"frame_count": 0},
            {"frame_count": 121},
            {"frame_count": True},
            {"interval_seconds": 0},
            {"interval_seconds": 0.01},
            {"start_seconds": 5.0, "end_seconds": 5.0},
            {"start_seconds": -1.0},
            {"end_seconds": 20.0},
        ]
        for kwargs in invalid_calls:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(MediaProcessingError):
                    plan_frame_sampling(10.0, **kwargs)

        with self.assertRaises(MediaProcessingError):
            plan_frame_sampling(10.0, interval_seconds=0.05)

    def test_frame_extraction_rejects_missing_source(self) -> None:
        with self.assertRaises(MediaProcessingError):
            extract_video_frames(
                "att-missing",
                str(self.root / "missing" / "source.mp4"),
                2.0,
                frame_count=1,
            )


if __name__ == "__main__":
    unittest.main()
