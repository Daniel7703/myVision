"""HTTP tests for applying camera tuning patches."""

import asyncio
import datetime
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml
from fastapi import Request

from myVision.api.auth import get_allowed_cameras_for_filter
from myVision.api.chat import (
    _execute_apply_camera_trial,
    _execute_create_config_patch,
    _execute_end_camera_trial,
)
from myVision.chat_artifacts.registry import store_artifact
from myVision.config import FrigateConfig
from myVision.genai.camera_tuning import build_config_patch, get_trial_registry
from myVision.models import ChatArtifact, ChatConversation
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

OWNER = {"remote-user": "alice", "remote-role": "viewer"}
ADMIN = {"remote-user": "root", "remote-role": "admin"}


class TestCameraTuningPatchesHttp(BaseTestHttp):
    def setUp(self):
        super().setUp(models=[ChatConversation, ChatArtifact])
        self.minimal_config["models"] = [
            {"devices": ["cpu"], "labelmap_path": "labelmap.txt"}
        ]
        self.app = super().create_app()
        self.client = AuthTestClient(self.app)

        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        root = Path(self.temp_dir.name) / "artifacts"
        root.mkdir()
        patch_root = patch("myVision.chat_artifacts.store.ARTIFACT_ROOT", root)
        patch_root.start()
        self.addCleanup(patch_root.stop)
        self.root = root

        self.config_path = Path(self.temp_dir.name) / "config.yml"
        self.original_config = yaml.safe_dump(self.minimal_config, sort_keys=False)
        self.config_path.write_text(self.original_config)
        patch_config = patch(
            "myVision.api.app.find_config_file", return_value=str(self.config_path)
        )
        patch_config.start()
        self.addCleanup(patch_config.stop)

    def _conversation(self, conversation_id: str, user: str = "alice"):
        now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
        return ChatConversation.create(
            id=conversation_id,
            user=user,
            title=None,
            frozen_at=now,
            created_at=now,
            updated_at=now,
        )

    def _patch_artifact(
        self,
        changes: dict,
        conversation_id: str = "conv1",
        camera: str = "front_door",
        cameras: list[str] | None = None,
    ) -> ChatArtifact:
        patch_data = build_config_patch(
            camera,
            self.app.frigate_config.cameras[camera],
            changes,
            rationale="Reduce missed detections",
        )
        return store_artifact(
            conversation_id,
            "yaml",
            patch_data["name"],
            "application/yaml",
            "yaml",
            patch_data["data"],
            config=self.app.frigate_config,
            cameras=cameras if cameras is not None else [camera],
            preview=patch_data["preview"],
        )

    def _apply(self, artifact_id: str, headers=None):
        return self.client.post(
            f"/camera_tuning/patches/{artifact_id}/apply",
            headers=headers or ADMIN,
        )

    def test_route_is_registered(self):
        paths = self.app.openapi()["paths"]

        self.assertIn("/camera_tuning/patches/{artifact_id}/apply", paths)

    def test_requires_admin(self):
        self._conversation("conv1")
        artifact = self._patch_artifact({"motion.threshold": 40})

        response = self._apply(artifact.id, headers=OWNER)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            self.app.frigate_config.cameras["front_door"].motion.threshold, 30
        )

    def test_missing_artifact_returns_404(self):
        response = self._apply("missing")

        self.assertEqual(response.status_code, 404)

    def test_camera_scope_is_checked(self):
        self._conversation("conv1")
        artifact = self._patch_artifact({"motion.threshold": 40})

        async def no_cameras(request: Request):
            return []

        self.app.dependency_overrides[get_allowed_cameras_for_filter] = no_cameras

        response = self._apply(artifact.id)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            self.app.frigate_config.cameras["front_door"].motion.threshold, 30
        )

    def test_non_patch_yaml_artifact_is_rejected(self):
        self._conversation("conv1")
        artifact = store_artifact(
            "conv1",
            "yaml",
            "config.yaml",
            "application/yaml",
            "yaml",
            b"camera: front_door\n",
            config=self.app.frigate_config,
            cameras=["front_door"],
            preview={"format": "yaml"},
        )

        response = self._apply(artifact.id)

        self.assertEqual(response.status_code, 404)

    def test_applies_patch_and_updates_artifact(self):
        self._conversation("conv1")
        artifact = self._patch_artifact({"motion.threshold": 40})

        response = self._apply(artifact.id)

        self.assertEqual(response.status_code, 200)
        content = response.json()
        self.assertTrue(content["success"])
        self.assertEqual(content["status"], "applied")
        self.assertFalse(content["requires_restart"])
        self.assertEqual(content["restart_fields"], [])
        self.assertTrue(Path(content["backup_path"]).is_file())
        self.assertEqual(Path(content["backup_path"]).read_text(), self.original_config)

        written = yaml.safe_load(self.config_path.read_text())
        self.assertEqual(written["cameras"]["front_door"]["motion"]["threshold"], 40)
        self.assertEqual(
            self.app.frigate_config.cameras["front_door"].motion.threshold, 40
        )

        stored = ChatArtifact.get(ChatArtifact.id == artifact.id)
        self.assertEqual(stored.preview["status"], "applied")
        self.assertEqual(stored.preview["backup_path"], content["backup_path"])
        self.assertIn("applied_at", stored.preview)

    def test_reapplying_a_patch_conflicts(self):
        self._conversation("conv1")
        artifact = self._patch_artifact({"motion.threshold": 40})
        self.assertEqual(self._apply(artifact.id).status_code, 200)
        self.config_path.write_text(self.original_config)

        response = self._apply(artifact.id)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.json()["message"], "This patch has already been applied."
        )

    def test_drift_returns_conflict_without_writing(self):
        self._conversation("conv1")
        artifact = self._patch_artifact({"motion.threshold": 40})
        self.app.frigate_config.cameras["front_door"].motion.threshold = 35

        response = self._apply(artifact.id)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["drift"][0]["path"], "motion.threshold")
        self.assertEqual(response.json()["drift"][0]["current"], 35)
        self.assertEqual(self.config_path.read_text(), self.original_config)
        stored = ChatArtifact.get(ChatArtifact.id == artifact.id)
        self.assertEqual(stored.preview["status"], "pending")

    def test_validation_failure_keeps_config_and_backup(self):
        self._conversation("conv1")
        artifact = self._patch_artifact({"motion.threshold": 40})
        real_parse = FrigateConfig.parse
        invalid_config = self.original_config.replace(
            "    detect:",
            "    motion:\n      threshold: notanint\n    detect:",
            1,
        )

        with patch(
            "myVision.api.config_write.FrigateConfig.parse",
            side_effect=lambda _raw: real_parse(invalid_config),
        ):
            response = self._apply(artifact.id)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.config_path.read_text(), self.original_config)
        backups = list(Path(self.temp_dir.name).glob(f"{self.config_path.name}.bak.*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), self.original_config)
        self.assertEqual(
            self.app.frigate_config.cameras["front_door"].motion.threshold, 30
        )
        stored = ChatArtifact.get(ChatArtifact.id == artifact.id)
        self.assertEqual(stored.preview["status"], "pending")

    def test_trial_discard_patch_then_apply_chain(self):
        self._conversation("conv1")
        get_trial_registry().clear()
        self.addCleanup(get_trial_registry().clear)
        request = SimpleNamespace(
            app=self.app,
            state=SimpleNamespace(run_id="run-chain", conversation_id="conv1"),
            headers={"remote-role": "admin"},
        )

        trial = asyncio.run(
            _execute_apply_camera_trial(
                request,
                {
                    "camera": "front_door",
                    "changes": {"motion.threshold": 40},
                },
                ["front_door"],
            )
        )
        self.assertNotIn("error", trial)
        self.assertEqual(trial["baseline"]["motion.threshold"], 30)
        self.assertEqual(
            self.app.frigate_config.cameras["front_door"].motion.threshold, 40
        )

        ended = asyncio.run(
            _execute_end_camera_trial(
                request,
                {"trial_id": trial["trial_id"], "decision": "discard"},
                ["front_door"],
            )
        )
        self.assertTrue(ended["success"])
        self.assertEqual(
            self.app.frigate_config.cameras["front_door"].motion.threshold, 30
        )

        patch = asyncio.run(
            _execute_create_config_patch(
                request,
                {
                    "camera": "front_door",
                    "changes": {"motion.threshold": 40},
                    "rationale": "Keep the tested value",
                    "observations": {"skipped_pct": 12.5},
                },
                ["front_door"],
            )
        )
        self.assertNotIn("error", patch)
        self.assertFalse(patch["requires_restart"])
        stored = ChatArtifact.get(ChatArtifact.id == patch["artifact_id"])
        self.assertEqual(
            stored.preview["changes"][0]["before"],
            30,
        )
        self.assertEqual(stored.preview["changes"][0]["after"], 40)

        response = self._apply(patch["artifact_id"])

        self.assertEqual(response.status_code, 200)
        self.assertTrue(Path(response.json()["backup_path"]).is_file())
        written = yaml.safe_load(self.config_path.read_text())
        self.assertEqual(written["cameras"]["front_door"]["motion"]["threshold"], 40)
        stored = ChatArtifact.get(ChatArtifact.id == patch["artifact_id"])
        self.assertEqual(stored.preview["status"], "applied")

    def test_detect_dimensions_require_restart(self):
        self._conversation("conv1")
        artifact = self._patch_artifact({"detect.width": 1280, "detect.height": 720})

        response = self._apply(artifact.id)

        self.assertEqual(response.status_code, 200)
        content = response.json()
        self.assertTrue(content["requires_restart"])
        self.assertEqual(
            set(content["restart_fields"]), {"detect.width", "detect.height"}
        )
        written = yaml.safe_load(self.config_path.read_text())
        self.assertEqual(written["cameras"]["front_door"]["detect"]["width"], 1280)


if __name__ == "__main__":
    unittest.main()
