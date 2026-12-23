"""Tests for dataset management: labels, sequences, versions, statistics, split."""

from __future__ import annotations

import os
import unittest

from myVision.detection_dataset import storage, store
from myVision.detection_dataset.models import (
    SOURCE_UPLOAD,
    ImageSource,
)
from myVision.detection_dataset.storage import (
    DatasetConflict,
    DatasetNotFound,
    DatasetStorageError,
)
from myVision.test.detection_dataset_helpers import (
    MAX_FILE_BYTES,
    QUOTA_BYTES,
    DatasetStorageTestCase,
    encode_png,
)


class ManagementTestCase(DatasetStorageTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.dataset = store.create_dataset("D1", max_bytes=MAX_FILE_BYTES)
        self.cat = store.add_label(
            self.dataset.dataset_id, "cat", max_bytes=MAX_FILE_BYTES
        )
        self.dog = store.add_label(
            self.dataset.dataset_id, "dog", max_bytes=MAX_FILE_BYTES
        )

    def add_image(self, value: int = 40):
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

    def annotate(self, image, label_id, box):
        return store.add_annotation(
            self.dataset.dataset_id,
            image.image_id,
            label_id=label_id,
            box=box,
            max_bytes=MAX_FILE_BYTES,
        )


class TestDatasetAndLabels(ManagementTestCase):
    def test_create_dataset_and_labels(self) -> None:
        datasets = store.list_datasets()

        self.assertEqual(len(datasets), 1)
        self.assertEqual(datasets[0].name, "D1")
        self.assertEqual([label.name for label in datasets[0].labels], ["cat", "dog"])

    def test_duplicate_label_is_rejected(self) -> None:
        with self.assertRaises(DatasetConflict):
            store.add_label(self.dataset.dataset_id, "cat", max_bytes=MAX_FILE_BYTES)

    def test_new_label_can_be_used_for_annotation(self) -> None:
        image = self.add_image()
        bird = store.add_label(
            self.dataset.dataset_id, "bird", max_bytes=MAX_FILE_BYTES
        )

        annotation = self.annotate(
            image, bird.label_id, {"x1": 1, "y1": 1, "x2": 10, "y2": 10}
        )

        self.assertEqual(annotation.label_id, bird.label_id)

    def test_rename_updates_every_referencing_annotation(self) -> None:
        first = self.add_image()
        second = self.add_image(value=60)
        self.annotate(first, self.cat.label_id, {"x1": 1, "y1": 1, "x2": 10, "y2": 10})
        self.annotate(first, self.cat.label_id, {"x1": 20, "y1": 1, "x2": 30, "y2": 10})
        self.annotate(second, self.cat.label_id, {"x1": 1, "y1": 1, "x2": 10, "y2": 10})

        dataset = store.rename_label(
            self.dataset.dataset_id,
            self.cat.label_id,
            "kitten",
            max_bytes=MAX_FILE_BYTES,
        )

        references = [
            annotation
            for image in dataset.images
            for annotation in image.annotations
            if annotation.label_id == self.cat.label_id
        ]
        names = {label.label_id: label.name for label in dataset.labels}

        self.assertEqual(len(references), 3)
        self.assertEqual(names[self.cat.label_id], "kitten")
        self.assertEqual(dataset.annotation_count(), 3)

    def test_delete_referenced_label_is_rejected(self) -> None:
        image = self.add_image()
        self.annotate(image, self.cat.label_id, {"x1": 1, "y1": 1, "x2": 10, "y2": 10})

        with self.assertRaises(DatasetConflict) as raised:
            store.delete_label(
                self.dataset.dataset_id, self.cat.label_id, max_bytes=MAX_FILE_BYTES
            )

        self.assertIn("still used by 1 annotations", str(raised.exception))

        dataset = store.load_dataset(self.dataset.dataset_id)
        self.assertEqual(len(dataset.labels), 2)
        self.assertEqual(dataset.annotation_count(), 1)

    def test_delete_label_with_migration_moves_annotations(self) -> None:
        image = self.add_image()
        self.annotate(image, self.cat.label_id, {"x1": 1, "y1": 1, "x2": 10, "y2": 10})

        dataset = store.delete_label(
            self.dataset.dataset_id,
            self.cat.label_id,
            migrate_to=self.dog.label_id,
            max_bytes=MAX_FILE_BYTES,
        )

        self.assertEqual([label.name for label in dataset.labels], ["dog"])
        self.assertEqual(dataset.images[0].annotations[0].label_id, self.dog.label_id)

    def test_delete_unused_label(self) -> None:
        dataset = store.delete_label(
            self.dataset.dataset_id, self.dog.label_id, max_bytes=MAX_FILE_BYTES
        )

        self.assertEqual([label.name for label in dataset.labels], ["cat"])

    def test_delete_unknown_label_is_not_found(self) -> None:
        with self.assertRaises(DatasetNotFound):
            store.delete_label(
                self.dataset.dataset_id,
                "0" * 32,
                max_bytes=MAX_FILE_BYTES,
            )

    def test_delete_dataset_removes_copies_but_not_source_media(self) -> None:
        source_dir = os.path.join(self.temp_root, "media")
        os.makedirs(source_dir, exist_ok=True)
        source_file = os.path.join(source_dir, "recording.jpg")
        with open(source_file, "wb") as handle:
            handle.write(b"original media")

        image = self.add_image()
        self.annotate(image, self.cat.label_id, {"x1": 1, "y1": 1, "x2": 10, "y2": 10})
        blob = store.image_blob_path(image)
        self.assertTrue(os.path.isfile(blob))

        store.delete_dataset(self.dataset.dataset_id)

        self.assertFalse(os.path.exists(blob))
        self.assertFalse(
            os.path.exists(
                os.path.join(storage.datasets_root(), self.dataset.dataset_id)
            )
        )
        with open(source_file, "rb") as handle:
            self.assertEqual(handle.read(), b"original media")

    def test_delete_dataset_keeps_blobs_used_by_another_dataset(self) -> None:
        image = self.add_image()
        other = store.create_dataset("D2", max_bytes=MAX_FILE_BYTES)
        store.add_image(
            other.dataset_id,
            data=encode_png(),
            extension=".png",
            width=64,
            height=48,
            source=ImageSource(type=SOURCE_UPLOAD),
            max_bytes=MAX_FILE_BYTES,
            quota_bytes=QUOTA_BYTES,
        )

        store.delete_dataset(self.dataset.dataset_id)

        self.assertTrue(os.path.isfile(store.image_blob_path(image)))

    def test_update_dataset_name_and_description(self) -> None:
        dataset = store.update_dataset(
            self.dataset.dataset_id,
            name="Renamed",
            description="notes",
            max_bytes=MAX_FILE_BYTES,
        )

        self.assertEqual(dataset.name, "Renamed")
        self.assertEqual(dataset.description, "notes")

    def test_empty_name_is_rejected(self) -> None:
        with self.assertRaises(DatasetStorageError):
            store.update_dataset(
                self.dataset.dataset_id, name="   ", max_bytes=MAX_FILE_BYTES
            )


class TestSequences(ManagementTestCase):
    def test_sequence_records_source_and_order(self) -> None:
        first = self.add_image(value=10)
        second = self.add_image(value=20)
        third = self.add_image(value=30)

        sequence = store.create_sequence(
            self.dataset.dataset_id,
            name="arrival",
            image_ids=[third.image_id, first.image_id, second.image_id],
            camera="front_door",
            source_event_id="event-1",
            start_time=100.0,
            end_time=200.0,
            max_bytes=MAX_FILE_BYTES,
        )

        self.assertEqual(
            sequence.image_ids, [third.image_id, first.image_id, second.image_id]
        )
        self.assertEqual(sequence.camera, "front_door")
        self.assertEqual(sequence.source_event_id, "event-1")
        self.assertEqual((sequence.start_time, sequence.end_time), (100.0, 200.0))

        dataset = store.load_dataset(self.dataset.dataset_id)
        by_id = {image.image_id: image for image in dataset.images}

        self.assertEqual(by_id[first.image_id].sequence_id, sequence.sequence_id)
        self.assertEqual(by_id[third.image_id].sequence_id, sequence.sequence_id)

    def test_sequence_order_is_repeatable(self) -> None:
        images = [self.add_image(value=value) for value in (10, 20, 30)]
        order = [image.image_id for image in images]
        sequence = store.create_sequence(
            self.dataset.dataset_id,
            name="arrival",
            image_ids=order,
            max_bytes=MAX_FILE_BYTES,
        )

        for _ in range(3):
            dataset = store.load_dataset(self.dataset.dataset_id)
            stored = dataset.sequence_by_id(sequence.sequence_id)
            assert stored is not None
            self.assertEqual(stored.image_ids, order)

    def test_sequence_rejects_unknown_and_duplicate_members(self) -> None:
        image = self.add_image()

        with self.assertRaises(DatasetNotFound):
            store.create_sequence(
                self.dataset.dataset_id,
                name="bad",
                image_ids=["0" * 32],
                max_bytes=MAX_FILE_BYTES,
            )

        with self.assertRaises(DatasetStorageError):
            store.create_sequence(
                self.dataset.dataset_id,
                name="bad",
                image_ids=[image.image_id, image.image_id],
                max_bytes=MAX_FILE_BYTES,
            )

    def test_sequence_rejects_inverted_time_range(self) -> None:
        image = self.add_image()

        with self.assertRaises(DatasetStorageError):
            store.create_sequence(
                self.dataset.dataset_id,
                name="bad",
                image_ids=[image.image_id],
                start_time=200.0,
                end_time=100.0,
                max_bytes=MAX_FILE_BYTES,
            )

    def test_delete_sequence_keeps_source_media(self) -> None:
        source_dir = os.path.join(self.temp_root, "media")
        os.makedirs(source_dir, exist_ok=True)
        source_file = os.path.join(source_dir, "snapshot.jpg")
        with open(source_file, "wb") as handle:
            handle.write(b"original snapshot")

        first = self.add_image(value=10)
        second = self.add_image(value=20)
        self.annotate(first, self.cat.label_id, {"x1": 1, "y1": 1, "x2": 10, "y2": 10})
        sequence = store.create_sequence(
            self.dataset.dataset_id,
            name="arrival",
            image_ids=[first.image_id, second.image_id],
            max_bytes=MAX_FILE_BYTES,
        )

        dataset = store.delete_sequence(
            self.dataset.dataset_id, sequence.sequence_id, max_bytes=MAX_FILE_BYTES
        )

        self.assertEqual(dataset.images, [])
        self.assertEqual(dataset.sequences, [])
        self.assertEqual(dataset.annotation_count(), 0)

        with open(source_file, "rb") as handle:
            self.assertEqual(handle.read(), b"original snapshot")


class TestVersions(ManagementTestCase):
    def _prepare(self):
        first = self.add_image(value=10)
        second = self.add_image(value=20)
        self.annotate(first, self.cat.label_id, {"x1": 1, "y1": 1, "x2": 10, "y2": 10})
        self.annotate(second, self.dog.label_id, {"x1": 2, "y1": 2, "x2": 20, "y2": 20})
        sequence = store.create_sequence(
            self.dataset.dataset_id,
            name="arrival",
            image_ids=[first.image_id, second.image_id],
            source_event_id="event-1",
            max_bytes=MAX_FILE_BYTES,
        )
        return first, second, sequence

    def test_version_freezes_images_annotations_labels_and_time(self) -> None:
        first, second, _sequence = self._prepare()

        version = store.create_version(
            self.dataset.dataset_id, "v1", max_bytes=MAX_FILE_BYTES
        )

        self.assertEqual(version.image_count, 2)
        self.assertEqual(version.annotation_count, 2)
        self.assertEqual(
            [label.name for label in version.dataset.labels], ["cat", "dog"]
        )
        self.assertEqual(
            [image.image_id for image in version.dataset.images],
            [first.image_id, second.image_id],
        )
        self.assertTrue(version.created_at)

    def test_later_edits_do_not_change_an_existing_version(self) -> None:
        first, second, _sequence = self._prepare()
        version = store.create_version(
            self.dataset.dataset_id, "v1", max_bytes=MAX_FILE_BYTES
        )
        before = store.load_version(self.dataset.dataset_id, version.version_id)

        third = self.add_image(value=30)
        self.annotate(third, self.cat.label_id, {"x1": 3, "y1": 3, "x2": 9, "y2": 9})
        store.update_annotation(
            self.dataset.dataset_id,
            first.image_id,
            before.dataset.images[0].annotations[0].annotation_id,
            box={"x1": 5, "y1": 5, "x2": 15, "y2": 15},
            max_bytes=MAX_FILE_BYTES,
        )
        store.delete_image(
            self.dataset.dataset_id, second.image_id, max_bytes=MAX_FILE_BYTES
        )
        store.rename_label(
            self.dataset.dataset_id,
            self.cat.label_id,
            "kitten",
            max_bytes=MAX_FILE_BYTES,
        )

        after = store.load_version(self.dataset.dataset_id, version.version_id)

        self.assertEqual(after.to_dict(), before.to_dict())
        self.assertEqual(after.image_count, 2)
        self.assertEqual(after.annotation_count, 2)

    def test_version_detail_is_repeatable(self) -> None:
        self._prepare()
        version = store.create_version(
            self.dataset.dataset_id, "v1", max_bytes=MAX_FILE_BYTES
        )

        first_read = store.version_stats(
            store.load_version(self.dataset.dataset_id, version.version_id)
        )
        second_read = store.version_stats(
            store.load_version(self.dataset.dataset_id, version.version_id)
        )

        self.assertEqual(first_read, second_read)

    def test_version_records_sequence_membership(self) -> None:
        _first, _second, sequence = self._prepare()
        version = store.create_version(
            self.dataset.dataset_id, "v1", max_bytes=MAX_FILE_BYTES
        )

        entries = store.version_image_entries(version)
        members = [
            entry["image_id"] for entry in entries if entry["sequence_id"] is not None
        ]

        self.assertEqual(sorted(members), sorted(sequence.image_ids))

    def test_missing_source_information_is_unknown(self) -> None:
        image = store.add_image(
            self.dataset.dataset_id,
            data=encode_png(),
            extension=".png",
            width=64,
            height=48,
            source=ImageSource(),
            max_bytes=MAX_FILE_BYTES,
            quota_bytes=QUOTA_BYTES,
        )
        version = store.create_version(
            self.dataset.dataset_id, "v1", max_bytes=MAX_FILE_BYTES
        )

        entries = store.version_image_entries(version)
        entry = next(item for item in entries if item["image_id"] == image.image_id)

        self.assertEqual(entry["source"]["type"], "unknown")
        self.assertIsNone(entry["source"]["camera"])
        self.assertEqual(entry["annotation_method"], "unknown")

    def test_versions_are_listed_and_can_be_deleted(self) -> None:
        self._prepare()
        version = store.create_version(
            self.dataset.dataset_id, "v1", max_bytes=MAX_FILE_BYTES
        )

        versions = store.list_versions(self.dataset.dataset_id)
        self.assertEqual([entry.version_id for entry in versions], [version.version_id])

        store.delete_version(self.dataset.dataset_id, version.version_id)

        self.assertEqual(store.list_versions(self.dataset.dataset_id), [])
        self.assertEqual(len(store.load_dataset(self.dataset.dataset_id).images), 2)

    def test_unknown_version_is_not_found(self) -> None:
        with self.assertRaises(DatasetNotFound):
            store.load_version(self.dataset.dataset_id, "0" * 32)


class TestStatisticsAndSplit(ManagementTestCase):
    def test_stats_cover_counts_labels_and_size_distribution(self) -> None:
        first = self.add_image()
        second = self.add_image(value=60)
        self.annotate(first, self.cat.label_id, {"x1": 0, "y1": 0, "x2": 8, "y2": 8})
        self.annotate(first, self.cat.label_id, {"x1": 0, "y1": 0, "x2": 40, "y2": 40})
        self.annotate(second, self.dog.label_id, {"x1": 0, "y1": 0, "x2": 20, "y2": 20})

        stats = store.compute_stats(store.load_dataset(self.dataset.dataset_id))

        self.assertEqual(stats["image_count"], 2)
        self.assertEqual(stats["annotated_image_count"], 2)
        self.assertEqual(stats["annotation_count"], 3)
        self.assertEqual(
            sorted(entry["name"] for entry in stats["labels"]), ["cat", "dog"]
        )
        counts = {entry["name"]: entry["annotation_count"] for entry in stats["labels"]}
        self.assertEqual(counts, {"cat": 2, "dog": 1})
        self.assertEqual(
            sorted(stats["size_distribution"]), ["large", "medium", "small"]
        )
        self.assertEqual(sum(stats["size_distribution"].values()), 3)

    def test_label_without_annotations_is_reported_as_zero(self) -> None:
        image = self.add_image()
        self.annotate(image, self.cat.label_id, {"x1": 1, "y1": 1, "x2": 10, "y2": 10})

        stats = store.compute_stats(store.load_dataset(self.dataset.dataset_id))
        counts = {entry["name"]: entry["annotation_count"] for entry in stats["labels"]}

        self.assertEqual(counts["dog"], 0)

    def test_stats_follow_the_editable_state_and_keep_old_versions(self) -> None:
        image = self.add_image()
        self.annotate(image, self.cat.label_id, {"x1": 1, "y1": 1, "x2": 10, "y2": 10})
        version = store.create_version(
            self.dataset.dataset_id, "v1", max_bytes=MAX_FILE_BYTES
        )
        version_before = store.version_stats(
            store.load_version(self.dataset.dataset_id, version.version_id)
        )

        self.annotate(
            image, self.dog.label_id, {"x1": 12, "y1": 12, "x2": 30, "y2": 30}
        )
        current = store.compute_stats(store.load_dataset(self.dataset.dataset_id))
        version_after = store.version_stats(
            store.load_version(self.dataset.dataset_id, version.version_id)
        )

        self.assertEqual(current["annotation_count"], 2)
        self.assertEqual(version_after, version_before)
        self.assertEqual(version_after["annotation_count"], 1)

    def test_split_is_deterministic_for_a_version(self) -> None:
        images = [self.add_image(value=value) for value in (10, 20, 30, 40)]
        version = store.create_version(
            self.dataset.dataset_id, "v1", max_bytes=MAX_FILE_BYTES
        )
        image_ids = [image.image_id for image in images]

        first = store.assign_split(version.version_id, image_ids, 0.75)
        second = store.assign_split(version.version_id, image_ids, 0.75)

        self.assertEqual(first, second)
        self.assertEqual(sorted(first["train"] + first["val"]), sorted(image_ids))
        self.assertEqual(first["ratio"], 0.75)

    def test_split_covers_every_image_exactly_once(self) -> None:
        images = [self.add_image(value=value) for value in range(10, 20)]

        assignment = store.assign_split(
            "key", [image.image_id for image in images], 0.8
        )

        self.assertEqual(len(assignment["train"]) + len(assignment["val"]), 10)
        self.assertEqual(
            len(set(assignment["train"]) & set(assignment["val"])),
            0,
        )

    def test_split_ratio_is_validated(self) -> None:
        for ratio in (0.0, 1.0, -1, 2, "half", None):
            with self.subTest(ratio=ratio):
                with self.assertRaises(DatasetStorageError):
                    store.validate_split_ratio(ratio)

        self.assertEqual(store.validate_split_ratio(0.5), 0.5)


if __name__ == "__main__":
    unittest.main()
