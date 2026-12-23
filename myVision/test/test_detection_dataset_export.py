"""Tests for dataset version export in COCO, YOLO and VOC format."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import zipfile
from xml.etree import ElementTree

from myVision.detection_dataset import export, storage, store
from myVision.detection_dataset.models import (
    SOURCE_UPLOAD,
    ImageSource,
)
from myVision.detection_dataset.storage import (
    DatasetQuotaExceeded,
    DatasetStorageError,
)
from myVision.detection_evaluation.dataset import load_coco_dataset, load_yolo_dataset
from myVision.test.detection_dataset_helpers import (
    MAX_FILE_BYTES,
    QUOTA_BYTES,
    DatasetStorageTestCase,
    encode_png,
)

EXPORT_MAX_BYTES = 32 * 1024 * 1024

CREDENTIAL_MARKERS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "bearer ",
    "private_key",
)

TEXT_SUFFIXES = (".json", ".txt", ".xml")


class ExportTestCase(DatasetStorageTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.dataset = store.create_dataset("D1", max_bytes=MAX_FILE_BYTES)
        self.cat = store.add_label(
            self.dataset.dataset_id, "cat", max_bytes=MAX_FILE_BYTES
        )
        self.dog = store.add_label(
            self.dataset.dataset_id, "dog", max_bytes=MAX_FILE_BYTES
        )
        self.first = self._add_image(value=10)
        self.second = self._add_image(value=20)
        store.add_annotation(
            self.dataset.dataset_id,
            self.first.image_id,
            label_id=self.cat.label_id,
            box={"x1": 10, "y1": 12, "x2": 40, "y2": 30},
            max_bytes=MAX_FILE_BYTES,
        )
        store.add_annotation(
            self.dataset.dataset_id,
            self.second.image_id,
            label_id=self.dog.label_id,
            box={"x1": 0, "y1": 0, "x2": 32, "y2": 24},
            max_bytes=MAX_FILE_BYTES,
        )
        self.version = store.create_version(
            self.dataset.dataset_id, "v1", max_bytes=MAX_FILE_BYTES
        )

    def _add_image(self, value: int = 40):
        return store.add_image(
            self.dataset.dataset_id,
            data=encode_png(value=value),
            extension=".png",
            width=64,
            height=48,
            source=ImageSource(type=SOURCE_UPLOAD),
            max_bytes=MAX_FILE_BYTES,
            quota_bytes=QUOTA_BYTES,
        )

    def _export(self, export_format: str, **kwargs):
        return export.export_version(
            self.version,
            export_format=export_format,
            max_bytes=kwargs.pop("max_bytes", EXPORT_MAX_BYTES),
            **kwargs,
        )

    def _extract(self, result) -> str:
        directory = tempfile.TemporaryDirectory(prefix="frigate-export-test-")
        self.addCleanup(directory.cleanup)
        target = os.path.realpath(directory.name)

        with zipfile.ZipFile(export.export_archive_path(result.export_id)) as archive:
            archive.extractall(target)

        return target

    def _text_entries(self, path: str) -> dict[str, str]:
        entries: dict[str, str] = {}

        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                if name.endswith(TEXT_SUFFIXES):
                    entries[name] = archive.read(name).decode("utf-8")

        return entries


class TestExportFormats(ExportTestCase):
    def test_coco_export_contains_images_annotations_and_categories(self) -> None:
        result = self._export("coco")
        path = export.export_archive_path(result.export_id)

        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            payload = json.loads(archive.read(export.COCO_FILE))

        self.assertIn(export.COCO_FILE, names)
        self.assertIn(f"images/{self.first.image_id}.png", names)
        self.assertIn(f"images/{self.second.image_id}.png", names)
        self.assertEqual(
            [entry["name"] for entry in payload["categories"]], ["cat", "dog"]
        )
        self.assertEqual([entry["id"] for entry in payload["categories"]], [1, 2])
        self.assertEqual(len(payload["images"]), 2)
        self.assertEqual(payload["annotations"][0]["bbox"], [10.0, 12.0, 30.0, 18.0])
        self.assertEqual(payload["annotations"][0]["area"], 540.0)
        self.assertEqual(payload["annotations"][0]["category_id"], 1)
        self.assertEqual(payload["annotations"][1]["category_id"], 2)
        self.assertEqual(result.image_count, 2)
        self.assertEqual(result.annotation_count, 2)
        self.assertEqual(result.classes, ("cat", "dog"))

    def test_coco_export_loads_with_the_evaluation_loader(self) -> None:
        result = self._export("coco")
        root = self._extract(result)

        dataset = load_coco_dataset(os.path.join(root, export.COCO_FILE), root)

        self.assertEqual(dataset.classes, ("cat", "dog"))
        self.assertEqual(len(dataset.images), 2)
        self.assertEqual(len(dataset.ground_truths), 2)
        boxes = sorted(
            (
                truth.label,
                truth.box.x1,
                truth.box.y1,
                truth.box.x2,
                truth.box.y2,
            )
            for truth in dataset.ground_truths
        )
        self.assertEqual(
            boxes,
            [("cat", 10.0, 12.0, 40.0, 30.0), ("dog", 0.0, 0.0, 32.0, 24.0)],
        )

    def test_yolo_export_contains_normalized_labels_and_class_names(self) -> None:
        result = self._export("yolo")
        path = export.export_archive_path(result.export_id)

        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            classes = archive.read(export.CLASSES_FILE).decode("utf-8")
            first = archive.read(f"labels/{self.first.image_id}.txt").decode("utf-8")

        self.assertIn(export.CLASSES_FILE, names)
        self.assertIn(f"labels/{self.first.image_id}.txt", names)
        self.assertEqual(classes, "cat\ndog\n")

        fields = first.split()
        self.assertEqual(len(fields), 5)
        self.assertEqual(fields[0], "0")
        self.assertAlmostEqual(float(fields[1]), 25 / 64, places=6)
        self.assertAlmostEqual(float(fields[2]), 21 / 48, places=6)
        self.assertAlmostEqual(float(fields[3]), 30 / 64, places=6)
        self.assertAlmostEqual(float(fields[4]), 18 / 48, places=6)

    def test_yolo_export_loads_with_the_evaluation_loader(self) -> None:
        result = self._export("yolo")
        root = self._extract(result)

        dataset = load_yolo_dataset(
            os.path.join(root, export.IMAGES_DIR),
            os.path.join(root, export.LABELS_DIR),
            os.path.join(root, export.CLASSES_FILE),
        )

        self.assertEqual(dataset.classes, ("cat", "dog"))
        self.assertEqual(len(dataset.images), 2)
        self.assertEqual(len(dataset.ground_truths), 2)

    def test_voc_export_contains_pixel_boxes_and_relative_image_paths(self) -> None:
        result = self._export("voc")
        path = export.export_archive_path(result.export_id)
        entry_name = f"annotations/{self.first.image_id}.xml"

        with zipfile.ZipFile(path) as archive:
            self.assertIn(entry_name, archive.namelist())
            root = ElementTree.fromstring(archive.read(entry_name))

        self.assertEqual(root.findtext("filename"), f"{self.first.image_id}.png")
        self.assertEqual(root.findtext("path"), f"images/{self.first.image_id}.png")
        self.assertEqual(root.findtext("size/width"), "64")
        self.assertEqual(root.findtext("size/height"), "48")

        objects = root.findall("object")
        self.assertEqual(len(objects), 1)
        self.assertEqual(objects[0].findtext("name"), "cat")
        self.assertEqual(objects[0].findtext("bndbox/xmin"), "10")
        self.assertEqual(objects[0].findtext("bndbox/ymin"), "12")
        self.assertEqual(objects[0].findtext("bndbox/xmax"), "40")
        self.assertEqual(objects[0].findtext("bndbox/ymax"), "30")

    def test_export_images_are_copies_of_the_stored_blobs(self) -> None:
        result = self._export("coco")

        with zipfile.ZipFile(export.export_archive_path(result.export_id)) as archive:
            exported = archive.read(f"images/{self.first.image_id}.png")

        with open(store.image_blob_path(self.first), "rb") as handle:
            stored = handle.read()

        self.assertEqual(exported, stored)

    def test_export_does_not_modify_the_dataset_or_the_version(self) -> None:
        version_before = store.load_version(
            self.dataset.dataset_id, self.version.version_id
        ).to_dict()
        stats_before = store.version_stats(
            store.load_version(self.dataset.dataset_id, self.version.version_id)
        )
        dataset_before = store.load_dataset(self.dataset.dataset_id).to_dict()
        blob_before = storage.sha256_file(store.image_blob_path(self.first))

        for export_format in export.EXPORT_FORMATS:
            with self.subTest(export_format=export_format):
                self._export(export_format)

        self.assertEqual(
            store.load_version(
                self.dataset.dataset_id, self.version.version_id
            ).to_dict(),
            version_before,
        )
        self.assertEqual(
            store.version_stats(
                store.load_version(self.dataset.dataset_id, self.version.version_id)
            ),
            stats_before,
        )
        self.assertEqual(
            store.load_dataset(self.dataset.dataset_id).to_dict(), dataset_before
        )
        self.assertEqual(
            storage.sha256_file(store.image_blob_path(self.first)), blob_before
        )

    def test_export_with_split_lists_uses_relative_paths(self) -> None:
        result = self._export("yolo", split_ratio=0.5)
        path = export.export_archive_path(result.export_id)

        with zipfile.ZipFile(path) as archive:
            train = archive.read(f"{export.SPLITS_DIR}/train.txt").decode("utf-8")
            val = archive.read(f"{export.SPLITS_DIR}/val.txt").decode("utf-8")

        entries = [line for line in (train + val).splitlines() if line]
        self.assertEqual(len(entries), 2)
        self.assertEqual(
            sorted(entries),
            sorted(
                [
                    f"images/{self.first.image_id}.png",
                    f"images/{self.second.image_id}.png",
                ]
            ),
        )
        self.assertEqual(result.split_ratio, 0.5)

    def test_export_digest_is_stable_for_the_same_version(self) -> None:
        first = self._export("coco")
        second = self._export("coco")

        self.assertNotEqual(first.export_id, second.export_id)
        self.assertEqual(first.sha256, second.sha256)
        self.assertEqual(first.size, second.size)

    def test_export_record_is_listed_loaded_and_deleted(self) -> None:
        result = self._export("voc")

        listed = export.list_exports(self.dataset.dataset_id)
        self.assertEqual([entry.export_id for entry in listed], [result.export_id])
        self.assertEqual(export.load_export(result.export_id).sha256, result.sha256)
        self.assertTrue(os.path.isfile(export.export_archive_path(result.export_id)))

        export.delete_export(result.export_id)

        self.assertEqual(export.list_exports(), [])
        self.assertEqual([name for name in os.listdir(storage.exports_root())], [])

    def test_unknown_format_is_rejected(self) -> None:
        with self.assertRaises(DatasetStorageError) as raised:
            self._export("pascal")

        self.assertIn("Unsupported export format", str(raised.exception))
        self.assertEqual(os.listdir(storage.exports_root()), [])


class TestExportBoundaries(ExportTestCase):
    def test_archive_uses_only_relative_paths(self) -> None:
        for export_format in export.EXPORT_FORMATS:
            with self.subTest(export_format=export_format):
                result = self._export(export_format)

                with zipfile.ZipFile(
                    export.export_archive_path(result.export_id)
                ) as archive:
                    names = archive.namelist()

                self.assertTrue(names)

                for name in names:
                    self.assertFalse(name.startswith("/"), name)
                    self.assertFalse(name.startswith("\\"), name)
                    self.assertNotIn("..", name.split("/"))
                    self.assertNotIn("\\", name)
                    self.assertFalse(name[1:3] == ":/", name)
                    self.assertFalse(os.path.isabs(name))

    def test_archive_contains_no_host_paths_or_credentials(self) -> None:
        result = self._export("coco")
        path = export.export_archive_path(result.export_id)
        forbidden_paths = (
            self.temp_root,
            self.storage_root,
            storage.dataset_root(),
            "/config",
            "/home/",
        )

        entries = self._text_entries(path)
        self.assertTrue(entries)

        for name, content in entries.items():
            for marker in forbidden_paths:
                self.assertNotIn(marker, content, f"{name} leaks {marker}")

            lowered = content.lower()
            for marker in CREDENTIAL_MARKERS:
                self.assertNotIn(marker, lowered, f"{name} leaks {marker}")

        record_path = os.path.join(storage.exports_root(), f"{result.export_id}.json")
        with open(record_path, encoding="utf-8") as handle:
            record = handle.read()

        for marker in forbidden_paths:
            self.assertNotIn(marker, record)

        lowered_record = record.lower()
        for marker in CREDENTIAL_MARKERS:
            self.assertNotIn(marker, lowered_record)

    def test_export_writes_only_inside_the_controlled_directory(self) -> None:
        before = self.files_outside_storage()

        for export_format in export.EXPORT_FORMATS:
            self._export(export_format)

        self.assertEqual(self.files_outside_storage(), before)

    def test_oversized_export_is_rejected_with_a_readable_error(self) -> None:
        entries = export.build_export_entries(self.version, export_format="coco")
        payload = sum(len(content) for _name, content in entries)

        with self.assertRaises(DatasetQuotaExceeded) as raised:
            self._export("coco", max_bytes=payload - 1)

        message = str(raised.exception)
        self.assertIn("export limit", message)
        self.assertIn(str(payload - 1), message)
        self.assertEqual(os.listdir(storage.exports_root()), [])

    def test_export_at_the_size_limit_is_accepted(self) -> None:
        entries = export.build_export_entries(self.version, export_format="coco")
        payload = sum(len(content) for _name, content in entries)

        result = self._export("coco", max_bytes=payload)

        self.assertLessEqual(result.size, payload)

    def test_export_ids_must_be_plain_identifiers(self) -> None:
        for export_id in ("../evil", "/etc/passwd", "not-an-id", ""):
            with self.subTest(export_id=export_id):
                with self.assertRaises(DatasetStorageError):
                    export.load_export(export_id)

                with self.assertRaises(DatasetStorageError):
                    export.export_archive_path(export_id)

    def test_exports_of_other_datasets_are_filtered(self) -> None:
        result = self._export("coco")
        other = store.create_dataset("D2", max_bytes=MAX_FILE_BYTES)

        self.assertEqual(export.list_exports(other.dataset_id), [])
        self.assertEqual(
            [entry.export_id for entry in export.list_exports(self.dataset.dataset_id)],
            [result.export_id],
        )


if __name__ == "__main__":
    unittest.main()
