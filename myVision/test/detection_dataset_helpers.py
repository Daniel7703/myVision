"""Shared helpers for the detection dataset tests."""

from __future__ import annotations

import os
import tempfile
import unittest

import cv2
import numpy as np

from myVision.detection_dataset import storage

MAX_FILE_BYTES = 8 * 1024 * 1024
QUOTA_BYTES = 64 * 1024 * 1024


def encode_png(width: int = 64, height: int = 48, value: int = 40) -> bytes:
    """Return PNG bytes of a flat BGR image."""
    image = np.full((height, width, 3), value, dtype=np.uint8)
    success, encoded = cv2.imencode(".png", image)
    assert success
    return encoded.tobytes()


def encode_jpeg(width: int = 64, height: int = 48, value: int = 40) -> bytes:
    """Return JPEG bytes of a flat BGR image."""
    image = np.full((height, width, 3), value, dtype=np.uint8)
    success, encoded = cv2.imencode(".jpg", image)
    assert success
    return encoded.tobytes()


def decode(data: bytes) -> np.ndarray:
    """Decode encoded image bytes into a BGR array."""
    image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert image is not None
    return image


class DatasetStorageTestCase(unittest.TestCase):
    """Point the controlled dataset storage at a temporary directory."""

    def setUp(self) -> None:
        super().setUp()
        self._temp_dir = tempfile.TemporaryDirectory(prefix="frigate-dataset-test-")
        self.addCleanup(self._temp_dir.cleanup)
        self.temp_root = os.path.realpath(self._temp_dir.name)
        self.storage_root = os.path.join(self.temp_root, "storage")
        previous = os.environ.get(storage.DATASET_DIR_ENV_VAR)
        os.environ[storage.DATASET_DIR_ENV_VAR] = self.storage_root
        self.addCleanup(self._restore_env, previous)
        storage.ensure_layout()

    @staticmethod
    def _restore_env(previous: str | None) -> None:
        if previous is None:
            os.environ.pop(storage.DATASET_DIR_ENV_VAR, None)
        else:
            os.environ[storage.DATASET_DIR_ENV_VAR] = previous

    def files_outside_storage(self) -> dict[str, int]:
        """Return every file below the temporary root but outside the storage."""
        found: dict[str, int] = {}
        prefix = self.storage_root + os.sep

        for current, _directories, files in os.walk(self.temp_root):
            for name in files:
                path = os.path.join(current, name)

                if path.startswith(prefix):
                    continue

                found[os.path.relpath(path, self.temp_root)] = os.path.getsize(path)

        return found

    def files_inside_storage(self) -> list[str]:
        """Return every file below the controlled storage, relative to its root."""
        found: list[str] = []

        for current, _directories, files in os.walk(self.storage_root):
            for name in files:
                path = os.path.join(current, name)
                found.append(os.path.relpath(path, self.storage_root))

        return sorted(found)
