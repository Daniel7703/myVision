"""Tests for publishing a training artifact into the detection model manager."""

from __future__ import annotations

import io
import json
import os
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from fastapi import UploadFile

from myVision.api import detection_models as dm
from myVision.api.defs.request.detection_models_body import DetectionModelMetadata
from myVision.detection_training import storage as training_storage
from myVision.test.detection_training_helpers import (
    TrainingTestCase,
    build_dataset_version,
    directory_digest,
    ov,
    write_openvino_ir,
)

JOB_ID = "a" * 32
REPORT_ID = "b" * 32


def labelmap(count: int) -> str:
    return "\n".join(f"class_{index}" for index in range(count))


@unittest.skipIf(ov is None, "OpenVINO is not installed")
class PublishTestCase(TrainingTestCase):
    """Base class with a job artifact and an isolated model cache."""

    def setUp(self) -> None:
        super().setUp()
        self.cache_root = os.path.join(self.root, "model-cache")
        os.makedirs(self.cache_root)
        cache_patch = patch.object(dm, "MODEL_CACHE_DIR", self.cache_root)
        cache_patch.start()
        self.addCleanup(cache_patch.stop)

        self.dataset_id, self.version_id = build_dataset_version()
        training_storage.ensure_job_dir(JOB_ID)
        os.makedirs(training_storage.artifact_dir(JOB_ID), exist_ok=True)

    # ---- fixtures -------------------------------------------------------

    @property
    def imported_root(self) -> str:
        return dm.imported_root()

    def write_artifact(
        self,
        *,
        output_shape: tuple[int, ...] = (1, 5, 10),
        labelmap_text: str = "cat\n",
    ) -> dict[str, Any]:
        """Write an OpenVINO artifact into the job and return its record."""
        directory = training_storage.artifact_dir(JOB_ID)
        write_openvino_ir(directory, output_shape=output_shape)

        with open(os.path.join(directory, "labelmap.txt"), "w", encoding="utf-8") as f:
            f.write(labelmap_text)

        return {
            "job_id": JOB_ID,
            "format": "openvino",
            "model_file": "model.xml",
            "bin_file": "model.bin",
            "labelmap_file": "labelmap.txt",
            "digest": training_storage.artifact_digest(JOB_ID, "model.xml"),
        }

    def job(self, artifact: dict[str, Any] | None, **overrides: Any) -> dict[str, Any]:
        record: dict[str, Any] = {
            "job_id": JOB_ID,
            "state": "completed",
            "dataset_id": self.dataset_id,
            "version_id": self.version_id,
            "version_name": "v1",
            "base_model": {"id": "base-model-1", "name": "base.onnx"},
            "params": {
                "epochs": 2,
                "batch_size": 4,
                "input_size": 320,
                "learning_rate": 0.001,
            },
            "artifact": artifact,
        }
        record.update(overrides)

        return record

    def evaluation(self, digest: str, **overrides: Any) -> dict[str, Any]:
        record: dict[str, Any] = {
            "report_id": REPORT_ID,
            "job_id": JOB_ID,
            "artifact_digest": digest,
        }
        record.update(overrides)

        return record

    def config(self, models: list[Any] | None = None, cameras: Any = None) -> Any:
        return SimpleNamespace(models=list(models or []), cameras=cameras or {})

    def request(self, config: Any) -> Any:
        return SimpleNamespace(
            app=SimpleNamespace(frigate_config=config, stats_emitter=None)
        )

    def upload(self, filename: str, contents: bytes) -> UploadFile:
        return UploadFile(file=io.BytesIO(contents), filename=filename)

    def import_base_model(self, license_id: str | None = None) -> dict[str, Any]:
        """Import a real asset that a job can use as its base model."""
        source = os.path.join(self.root, "base-source")
        os.makedirs(source)
        xml_path = write_openvino_ir(source, output_shape=(1, 84, 100), name="base")

        with open(xml_path, "rb") as xml_file:
            xml_bytes = xml_file.read()

        with open(f"{os.path.splitext(xml_path)[0]}.bin", "rb") as bin_file:
            bin_bytes = bin_file.read()

        return dm.import_uploaded_model(
            self.upload("base.xml", xml_bytes),
            self.upload("base.bin", bin_bytes),
            self.upload("labelmap.txt", labelmap(80).encode()),
            DetectionModelMetadata(license=license_id) if license_id else None,
        )

    def publish(
        self, artifact: dict[str, Any] | None, **overrides: Any
    ) -> dict[str, Any]:
        job = self.job(artifact, **overrides.pop("job", {}))
        digest = artifact["digest"] if artifact else "0" * 64

        return dm.publish_training_artifact(
            job,
            overrides.pop("evaluation", self.evaluation(digest)),
            published_by=overrides.pop("published_by", "admin"),
        )

    def entry(self, metadata: dict[str, Any], config: Any = None) -> dict[str, Any]:
        asset_dir = os.path.join(self.imported_root, metadata["model_id"])

        return dm._asset_entry(asset_dir, metadata, config or self.config())

    def asset_names(self) -> list[str]:
        if not os.path.isdir(self.imported_root):
            return []

        return sorted(os.listdir(self.imported_root))

    def assert_nothing_was_published(self) -> None:
        self.assertEqual(self.asset_names(), [])
        self.assertLessEqual(set(os.listdir(self.cache_root)), {"imported"})


class TestPublishValidation(PublishTestCase):
    def test_a_valid_artifact_enters_the_model_directory(self):
        artifact = self.write_artifact()

        metadata = self.publish(artifact)

        self.assertEqual(metadata["source"], "trained")
        self.assertEqual(metadata["format"], "openvino")
        self.assertEqual(metadata["class_count"], 1)
        self.assertEqual(metadata["labelmap_class_count"], 1)
        self.assertEqual(metadata["license"], "unspecified")

        training = metadata["training"]
        self.assertEqual(training["job_id"], JOB_ID)
        self.assertEqual(training["dataset_id"], self.dataset_id)
        self.assertEqual(training["version_id"], self.version_id)
        self.assertEqual(training["version_name"], "v1")
        self.assertEqual(training["params"]["epochs"], 2)
        self.assertEqual(training["artifact_digest"], artifact["digest"])
        self.assertEqual(training["evaluation_report_id"], REPORT_ID)
        self.assertEqual(training["published_by"], "admin")
        self.assertTrue(training["published_at"])

        asset_dir = os.path.join(self.imported_root, metadata["model_id"])
        self.assertEqual(
            sorted(os.listdir(asset_dir)),
            ["labelmap.txt", "metadata.json", "model.bin", "model.xml"],
        )

    def test_an_incompatible_output_head_is_rejected_without_leaving_files(self):
        artifact = self.write_artifact(output_shape=(1, 300, 6))

        with self.assertRaisesRegex(dm.DetectionModelError, "end-to-end detection"):
            self.publish(artifact)

        self.assert_nothing_was_published()

    def test_a_labelmap_class_count_mismatch_is_rejected_without_leaving_files(self):
        artifact = self.write_artifact(output_shape=(1, 84, 100), labelmap_text="cat\n")

        with self.assertRaises(dm.DetectionModelError) as raised:
            self.publish(artifact)

        self.assertIn("expected 80 classes", str(raised.exception))
        self.assertIn("got 1", str(raised.exception))
        self.assert_nothing_was_published()

    def test_a_rejected_artifact_leaves_an_existing_model_untouched(self):
        first = self.publish(self.write_artifact())
        asset_dir = os.path.join(self.imported_root, first["model_id"])
        before = directory_digest(asset_dir)

        with self.assertRaises(dm.DetectionModelError):
            self.publish(self.write_artifact(output_shape=(1, 300, 6)))

        self.assertEqual(self.asset_names(), [first["model_id"]])
        self.assertEqual(directory_digest(asset_dir), before)

    def test_an_incomplete_artifact_is_rejected(self):
        artifact = self.write_artifact()
        os.remove(training_storage.artifact_file(JOB_ID, "model.bin"))

        with self.assertRaisesRegex(dm.DetectionModelError, "no longer complete"):
            self.publish(artifact)

        self.assert_nothing_was_published()

    def test_an_artifact_that_changed_after_the_export_is_rejected(self):
        artifact = self.write_artifact()

        with open(
            training_storage.artifact_file(JOB_ID, "model.xml"), "a", encoding="utf-8"
        ) as handle:
            handle.write("<!-- changed -->")

        with self.assertRaisesRegex(dm.DetectionModelError, "changed after"):
            self.publish(artifact)

        self.assert_nothing_was_published()

    def test_a_job_without_an_exported_artifact_is_rejected(self):
        with self.assertRaises(dm.DetectionModelConflict):
            self.publish(None)

        self.assert_nothing_was_published()

    def test_a_job_that_did_not_finish_is_rejected(self):
        artifact = self.write_artifact()

        with self.assertRaises(dm.DetectionModelConflict):
            self.publish(artifact, job={"state": "running"})

        self.assert_nothing_was_published()

    def test_a_report_of_another_artifact_is_rejected(self):
        artifact = self.write_artifact()

        with self.assertRaisesRegex(dm.DetectionModelConflict, "does not match"):
            self.publish(
                artifact, evaluation=self.evaluation("c" * 64, report_id=REPORT_ID)
            )

        self.assert_nothing_was_published()

    def test_a_report_of_another_job_is_rejected(self):
        artifact = self.write_artifact()

        with self.assertRaisesRegex(dm.DetectionModelConflict, "does not match"):
            self.publish(
                artifact,
                evaluation=self.evaluation(artifact["digest"], job_id="d" * 32),
            )

        self.assert_nothing_was_published()

    def test_a_job_cannot_be_published_twice(self):
        artifact = self.write_artifact()
        first = self.publish(artifact)
        asset_dir = os.path.join(self.imported_root, first["model_id"])
        before = directory_digest(asset_dir)

        with self.assertRaises(dm.DetectionModelConflict):
            self.publish(artifact)

        self.assertEqual(self.asset_names(), [first["model_id"]])
        self.assertEqual(directory_digest(asset_dir), before)


class TestPublishedCatalog(PublishTestCase):
    def test_a_trained_asset_shows_its_origin_and_training_information(self):
        artifact = self.write_artifact()
        metadata = self.publish(artifact)

        entries = dm.list_imported_models(self.config())

        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["model_id"], metadata["model_id"])
        self.assertEqual(entry["origin"], "trained")
        self.assertEqual(entry["source"], "trained")
        self.assertTrue(entry["exists"])
        self.assertFalse(entry["configured"])

        training = entry["training"]
        self.assertEqual(training["job_id"], JOB_ID)
        self.assertEqual(training["base_model"], "base.onnx")
        self.assertEqual(training["dataset_id"], self.dataset_id)
        self.assertEqual(training["dataset_version"], "v1")
        self.assertEqual(training["version_id"], self.version_id)
        self.assertEqual(training["artifact_digest"], artifact["digest"])
        self.assertEqual(training["evaluation_report_id"], REPORT_ID)
        self.assertEqual(training["published_by"], "admin")
        self.assertTrue(training["published_at"])

    def test_an_imported_model_keeps_its_origin_without_training_fields(self):
        imported = self.import_base_model()

        entries = dm.list_imported_models(self.config())

        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["model_id"], imported["model_id"])
        self.assertEqual(entry["origin"], "imported")
        self.assertNotIn("training", entry)

    def test_unreadable_training_information_is_shown_as_unknown(self):
        metadata = self.publish(self.write_artifact())
        metadata_path = os.path.join(
            self.imported_root, metadata["model_id"], dm.METADATA_FILE
        )

        with open(metadata_path, encoding="utf-8") as handle:
            document = json.load(handle)

        document["training"] = "unreadable"

        with open(metadata_path, "w", encoding="utf-8") as handle:
            json.dump(document, handle)

        entry = dm.list_imported_models(self.config())[0]

        self.assertEqual(entry["origin"], "trained")
        self.assertEqual(entry["training"]["job_id"], None)
        self.assertEqual(entry["training"]["base_model"], None)
        self.assertEqual(entry["training"]["dataset_version"], None)
        self.assertEqual(entry["license"], "unspecified")

    def test_the_license_of_the_base_model_is_kept(self):
        base = self.import_base_model(license_id="MIT")
        artifact = self.write_artifact()

        metadata = self.publish(
            artifact,
            job={"base_model": {"id": base["model_id"], "name": "base.xml"}},
        )

        self.assertEqual(metadata["license"], "MIT")
        self.assertEqual(dm.list_imported_models(self.config())[0]["license"], "MIT")

    def test_an_undeclared_base_model_license_is_shown_as_undeclared(self):
        base = self.import_base_model()
        artifact = self.write_artifact()

        metadata = self.publish(
            artifact,
            job={"base_model": {"id": base["model_id"], "name": "base.xml"}},
        )

        self.assertEqual(metadata["license"], "unspecified")
        entry = dm.list_imported_models(self.config())[0]
        self.assertEqual(entry["license"], "unspecified")
        self.assertEqual(entry["origin"], "trained")


class TestPublishedDeletion(PublishTestCase):
    def published(self) -> tuple[dict[str, Any], str, dict[str, Any]]:
        metadata = self.publish(self.write_artifact())
        asset_dir = os.path.join(self.imported_root, metadata["model_id"])

        return metadata, asset_dir, self.entry(metadata)

    def test_an_unreferenced_trained_asset_can_be_deleted(self):
        metadata, asset_dir, _entry = self.published()

        response = dm.delete_model(self.request(self.config()), metadata["model_id"])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.asset_names(), [])
        self.assertFalse(os.path.exists(asset_dir))
        self.assertEqual(dm.list_imported_models(self.config()), [])

    def test_a_trained_asset_used_by_a_scene_cannot_be_deleted(self):
        metadata, asset_dir, entry = self.published()
        model = SimpleNamespace(
            scene="trained", path=entry["path"], labelmap_path=None, plus_id=None
        )
        camera = SimpleNamespace(
            detect=SimpleNamespace(scene="trained"), plus_id=None, path=None
        )
        config = self.config([model], {"front_door": camera})

        response = dm.delete_model(self.request(config), metadata["model_id"])

        self.assertEqual(response.status_code, 409)
        body = json.loads(response.body)
        self.assertEqual(body["configured_scenes"], ["trained"])
        self.assertEqual(body["referenced_by"], ["front_door"])
        self.assertTrue(os.path.isdir(asset_dir))

    def test_a_trained_asset_used_as_the_default_model_cannot_be_deleted(self):
        metadata, asset_dir, entry = self.published()
        model = SimpleNamespace(
            scene="default", path=entry["path"], labelmap_path=None, plus_id=None
        )
        camera = SimpleNamespace(detect=SimpleNamespace(scene="default"))
        config = self.config([model], {"front_door": camera})

        response = dm.delete_model(self.request(config), metadata["model_id"])

        self.assertEqual(response.status_code, 409)
        self.assertEqual(json.loads(response.body)["configured_scenes"], ["default"])
        self.assertTrue(os.path.isdir(asset_dir))

    def test_deleting_a_trained_asset_keeps_the_job_dataset_and_other_models(self):
        artifact = self.write_artifact()
        metadata = self.publish(artifact)
        asset_dir = os.path.join(self.imported_root, metadata["model_id"])
        other = self.import_base_model()
        other_dir = os.path.join(self.imported_root, other["model_id"])
        training_storage.write_job(JOB_ID, self.job(artifact))

        job_before = directory_digest(training_storage.job_dir(JOB_ID))
        dataset_before = directory_digest(self.dataset_root)
        other_before = directory_digest(other_dir)

        response = dm.delete_model(self.request(self.config()), metadata["model_id"])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.asset_names(), [other["model_id"]])
        self.assertFalse(os.path.exists(asset_dir))
        self.assertEqual(directory_digest(training_storage.job_dir(JOB_ID)), job_before)
        self.assertEqual(directory_digest(self.dataset_root), dataset_before)
        self.assertEqual(directory_digest(other_dir), other_before)
        self.assertEqual(training_storage.read_job(JOB_ID)["job_id"], JOB_ID)

    def test_deleting_an_unknown_or_outside_path_is_rejected(self):
        metadata, asset_dir, _entry = self.published()
        outside = os.path.join(self.root, "outside.txt")

        with open(outside, "w", encoding="utf-8") as handle:
            handle.write("keep me")

        for model_id in ("../../etc", "default", "yolo26n", "f" * 32):
            with self.subTest(model_id=model_id):
                response = dm.delete_model(self.request(self.config()), model_id)
                self.assertIn(response.status_code, (400, 404))

        self.assertTrue(os.path.isdir(asset_dir))
        self.assertTrue(os.path.isfile(outside))
        self.assertEqual(self.asset_names(), [metadata["model_id"]])

    def test_deleting_a_system_model_is_rejected(self):
        metadata, asset_dir, _entry = self.published()
        plus_id = "e" * 32
        system_model = SimpleNamespace(
            scene="default", path=f"plus://{plus_id}", plus_id=plus_id
        )
        config = self.config([system_model], {})

        response = dm.delete_model(self.request(config), plus_id)

        self.assertEqual(response.status_code, 409)
        self.assertTrue(os.path.isdir(asset_dir))


if __name__ == "__main__":
    unittest.main()
