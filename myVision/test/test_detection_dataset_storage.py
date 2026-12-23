"""Tests for the controlled dataset storage, path safety and quotas."""

from __future__ import annotations

import os
import unittest

from myVision.detection_dataset import storage, store
from myVision.detection_dataset.models import ImageSource
from myVision.detection_dataset.storage import (
    DatasetQuotaExceeded,
    DatasetStorageError,
)
from myVision.test.detection_dataset_helpers import (
    MAX_FILE_BYTES,
    QUOTA_BYTES,
    DatasetStorageTestCase,
    encode_png,
)


class TestSafePaths(DatasetStorageTestCase):
    def test_rejects_path_traversal_component(self) -> None:
        for component in ("..", "../evil", "nested/../..", "..\\evil"):
            with self.subTest(component=component):
                with self.assertRaises(DatasetStorageError):
                    storage.safe_child(storage.datasets_root(), component)

    def test_rejects_absolute_path_component(self) -> None:
        for component in ("/etc/passwd", "/tmp/evil", "C:\\evil"):
            with self.subTest(component=component):
                with self.assertRaises(DatasetStorageError):
                    storage.safe_child(storage.datasets_root(), component)

    def test_rejects_separator_and_relative_components(self) -> None:
        for component in (".", "a/b", "a\\b", ""):
            with self.subTest(component=component):
                with self.assertRaises(DatasetStorageError):
                    storage.safe_child(storage.datasets_root(), component)

    def test_rejects_none_component(self) -> None:
        with self.assertRaises(DatasetStorageError):
            storage.safe_child(storage.datasets_root(), None)

    def test_accepts_plain_component(self) -> None:
        path = storage.safe_child(storage.datasets_root(), "abc123")

        self.assertEqual(path, os.path.join(storage.datasets_root(), "abc123"))

    def test_rejects_symlink_child(self) -> None:
        outside = os.path.join(self.temp_root, "outside")
        os.makedirs(outside, exist_ok=True)
        link = os.path.join(storage.datasets_root(), "linked")
        os.symlink(outside, link)

        with self.assertRaises(DatasetStorageError) as raised:
            storage.require_real_child(storage.datasets_root(), link)

        self.assertIn("Symbolic links", str(raised.exception))

    def test_rejects_path_that_escapes_after_resolution(self) -> None:
        outside = os.path.join(self.temp_root, "outside")
        os.makedirs(outside, exist_ok=True)
        link = os.path.join(storage.datasets_root(), "linked")
        os.symlink(outside, link)
        escaped = os.path.join(link, "file.txt")

        with self.assertRaises(DatasetStorageError):
            storage.require_real_child(storage.datasets_root(), escaped)


class TestControlledWrites(DatasetStorageTestCase):
    def test_write_stays_inside_the_controlled_directory(self) -> None:
        before = self.files_outside_storage()
        target = storage.safe_child(storage.datasets_root(), "abc123", "dataset.json")

        stored = storage.write_bytes_atomically(target, b"{}", max_bytes=MAX_FILE_BYTES)

        self.assertTrue(stored.path.startswith(storage.datasets_root() + os.sep))
        self.assertEqual(stored.size, 2)
        self.assertEqual(self.files_outside_storage(), before)

    def test_oversized_write_leaves_no_partial_file(self) -> None:
        target = storage.safe_child(storage.datasets_root(), "abc123", "dataset.json")

        with self.assertRaises(DatasetQuotaExceeded):
            storage.write_bytes_atomically(target, b"x" * 32, max_bytes=16)

        self.assertFalse(os.path.exists(target))
        self.assertEqual(self.files_inside_storage(), [])

    def test_quota_error_reports_usage_and_limit(self) -> None:
        with self.assertRaises(DatasetQuotaExceeded) as raised:
            storage.check_quota(900, 200, 1000, "dataset storage")

        message = str(raised.exception)
        self.assertIn("1100", message)
        self.assertIn("1000", message)
        self.assertIn("900", message)

    def test_dataset_storage_rejects_traversal_ids(self) -> None:
        for dataset_id in ("../evil", "/etc", "not-an-id", ""):
            with self.subTest(dataset_id=dataset_id):
                with self.assertRaises(DatasetStorageError):
                    store.load_dataset(dataset_id)

    def test_dataset_creation_writes_only_inside_storage(self) -> None:
        before = self.files_outside_storage()

        dataset = store.create_dataset("D1", max_bytes=MAX_FILE_BYTES)

        self.assertEqual(self.files_outside_storage(), before)
        self.assertTrue(
            os.path.isfile(
                os.path.join(
                    storage.datasets_root(), dataset.dataset_id, storage.DATASET_FILE
                )
            )
        )

    def test_image_quota_rejects_without_writing(self) -> None:
        dataset = store.create_dataset("D1", max_bytes=MAX_FILE_BYTES)
        data = encode_png()

        with self.assertRaises(DatasetQuotaExceeded) as raised:
            store.add_image(
                dataset.dataset_id,
                data=data,
                extension=".png",
                width=64,
                height=48,
                source=ImageSource(type="upload"),
                max_bytes=MAX_FILE_BYTES,
                quota_bytes=len(data) - 1,
            )

        self.assertIn("dataset storage", str(raised.exception))
        self.assertEqual(store.load_dataset(dataset.dataset_id).images, [])
        self.assertEqual(
            self.files_inside_storage(), [f"datasets/{dataset.dataset_id}/dataset.json"]
        )

    def test_image_digest_must_be_a_digest(self) -> None:
        dataset = store.create_dataset("D1", max_bytes=MAX_FILE_BYTES)
        image = store.add_image(
            dataset.dataset_id,
            data=encode_png(),
            extension=".png",
            width=64,
            height=48,
            source=ImageSource(type="upload"),
            max_bytes=MAX_FILE_BYTES,
            quota_bytes=QUOTA_BYTES,
        )

        tampered = type(image)(
            image_id=image.image_id,
            sha256="../../etc/passwd",
            extension=".png",
            width=image.width,
            height=image.height,
        )

        with self.assertRaises(DatasetStorageError):
            store.image_blob_path(tampered)


if __name__ == "__main__":
    unittest.main()
