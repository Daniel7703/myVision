import os
import sys
import tempfile
import unittest

import cv2
import numpy as np

from myVision.util.image import (
    create_thumbnail,
    get_snapshot_bytes,
    read_image,
    write_image,
)


class TestSnapshotBytes(unittest.TestCase):
    def snapshot_shape(self, height: int, crop: bool = False) -> tuple[int, int]:
        jpg, _ = get_snapshot_bytes(
            np.zeros((90, 160, 3), np.uint8),
            0.0,
            "jpg",
            crop=crop,
            height=height,
            label="person",
            box=(70, 35, 90, 55),
            score=None,
            area=None,
            attributes=None,
            color=(255, 255, 255),
        )
        image = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
        return image.shape[:2]

    def test_height_capped_at_frame_height(self):
        self.assertEqual(self.snapshot_shape(45), (45, 80))
        self.assertEqual(self.snapshot_shape(5000), (90, 160))

    def test_crop_can_scale_up_to_frame_height(self):
        self.assertEqual(self.snapshot_shape(5000, crop=True)[0], 90)


class TestCreateThumbnail(unittest.TestCase):
    def _i420_frame(self) -> np.ndarray:
        rng = np.random.default_rng(0)
        bgr = rng.integers(0, 256, (120, 160, 3), dtype=np.uint8)
        return cv2.cvtColor(bgr, cv2.COLOR_BGR2YUV_I420)

    def test_uses_requested_height_and_quality(self):
        yuv_frame = self._i420_frame()

        high = create_thumbnail(yuv_frame, (0, 0, 160, 120), height=256, quality=95)
        low = create_thumbnail(yuv_frame, (0, 0, 160, 120), height=256, quality=10)

        self.assertIsNotNone(high)
        self.assertIsNotNone(low)
        self.assertLess(len(low), len(high))

        image = cv2.imdecode(np.frombuffer(high, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(image.shape[0], 256)


if __name__ == "__main__":
    unittest.main()


class TestImageFiles(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.image = np.full((20, 30, 3), 128, np.uint8)

    def tearDown(self) -> None:
        self.dir.cleanup()

    def test_round_trip(self):
        path = os.path.join(self.dir.name, "frame.png")

        self.assertTrue(write_image(path, self.image))
        np.testing.assert_array_equal(read_image(path), self.image)

    def test_encodes_by_extension_with_params(self):
        path = os.path.join(self.dir.name, "frame.webp")

        self.assertTrue(write_image(path, self.image, [cv2.IMWRITE_WEBP_QUALITY, 60]))
        with open(path, "rb") as f:
            self.assertEqual(f.read(12)[8:], b"WEBP")

    def test_failures_return_falsy(self):
        missing_dir = os.path.join(self.dir.name, "missing", "frame.png")
        empty = os.path.join(self.dir.name, "empty.png")
        open(empty, "wb").close()

        self.assertFalse(write_image(missing_dir, self.image))
        self.assertIsNone(read_image(missing_dir))
        self.assertIsNone(read_image(empty))

    def test_path_is_not_retained(self):
        path = os.path.join(self.dir.name, "frame.webp")
        before = sys.getrefcount(path)

        for _ in range(3):
            write_image(path, self.image)
            read_image(path)

        self.assertEqual(sys.getrefcount(path), before)
