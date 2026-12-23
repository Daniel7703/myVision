"""HTTP tests for chat artifact listing, content and deletion."""

import datetime
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import Request
from fastapi.responses import StreamingResponse

from myVision.api.auth import get_allowed_cameras_for_filter
from myVision.chat_artifacts.registry import store_artifact
from myVision.models import ChatArtifact, ChatConversation, Event, Export, Recordings
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

OWNER = {"remote-user": "alice", "remote-role": "viewer"}
OTHER = {"remote-user": "bob", "remote-role": "viewer"}
ADMIN = {"remote-user": "root", "remote-role": "admin"}
ANONYMOUS = {"remote-user": "anonymous", "remote-role": "viewer"}


class TestChatArtifactsHttp(BaseTestHttp):
    def setUp(self):
        super().setUp(
            models=[ChatConversation, ChatArtifact, Event, Export, Recordings]
        )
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

        export_dir = Path(self.temp_dir.name) / "exports"
        export_dir.mkdir()
        patch_export = patch("myVision.api.chat_artifacts.EXPORT_DIR", str(export_dir))
        patch_export.start()
        self.addCleanup(patch_export.stop)
        self.export_dir = export_dir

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

    def _artifact(
        self,
        conversation_id: str,
        kind: str = "markdown",
        name: str = "report.md",
        media_type: str = "text/markdown",
        extension: str = "md",
        data: bytes = b"# Report\n",
        cameras: list[str] | None = None,
        preview: dict | None = None,
    ) -> ChatArtifact:
        return store_artifact(
            conversation_id,
            kind,
            name,
            media_type,
            extension,
            data,
            config=self.app.frigate_config,
            cameras=cameras if cameras is not None else ["front_door"],
            preview=preview if preview is not None else {"format": kind},
        )

    def _video(
        self,
        conversation_id: str,
        export_id: str,
        *,
        artifact_id: str = "video1",
        created_at: datetime.datetime | None = None,
    ) -> ChatArtifact:
        now = created_at or datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
        return ChatArtifact.create(
            id=artifact_id,
            conversation_id=conversation_id,
            message_id=None,
            kind="video",
            name="clip.mp4",
            media_type="video/mp4",
            storage_path="",
            size_bytes=0,
            status="queued",
            cameras=["front_door"],
            preview={"export_id": export_id},
            created_at=now,
            expires_at=None,
        )

    def _event(self, event_id: str = "evt", camera: str = "front_door"):
        return Event.create(
            id=event_id,
            label="car",
            sub_label=None,
            camera=camera,
            start_time=1_700_000_100,
            end_time=1_700_000_110,
            top_score=0.9,
            score=0.9,
            false_positive=False,
            zones=[],
            thumbnail="",
            has_clip=True,
            has_snapshot=False,
            region=[0, 0, 1, 1],
            box=[0, 0, 1, 1],
            area=1,
            ratio=1.0,
            plus_id="",
            model_hash="",
            detector_type="",
            model_type="",
            data={},
        )

    def _recording(self, camera: str = "front_door"):
        return Recordings.create(
            id=f"rec_{camera}",
            camera=camera,
            path=f"/recordings/rec_{camera}.mp4",
            start_time=1_700_000_000,
            end_time=1_700_001_000,
            duration=1000,
        )

    def _event_video(
        self,
        conversation_id: str,
        event_id: str = "evt",
        *,
        artifact_id: str = "event-video",
    ) -> ChatArtifact:
        now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
        return ChatArtifact.create(
            id=artifact_id,
            conversation_id=conversation_id,
            message_id=None,
            kind="video",
            name="front_door-evt.mp4",
            media_type="video/mp4",
            storage_path="",
            size_bytes=0,
            status="ready",
            cameras=["front_door"],
            preview={
                "source": "event_clip",
                "event_id": event_id,
                "camera": "front_door",
            },
            created_at=now,
            expires_at=None,
        )

    def test_routes_are_registered(self):
        paths = self.app.openapi()["paths"]

        self.assertIn("/chat/artifacts", paths)
        self.assertIn("/chat/artifacts/{artifact_id}/content", paths)
        self.assertIn("/chat/artifacts/{artifact_id}", paths)

    def test_unauthenticated_requests_are_rejected(self):
        self._conversation("conv1")

        response = self.client.get(
            "/chat/artifacts",
            params={"conversation_id": "conv1"},
            headers=ANONYMOUS,
        )
        self.assertEqual(response.status_code, 401)

        response = self.client.get(
            "/chat/artifacts/missing/content",
            headers=ANONYMOUS,
        )
        self.assertEqual(response.status_code, 401)

        response = self.client.delete(
            "/chat/artifacts/missing",
            headers=ANONYMOUS,
        )
        self.assertEqual(response.status_code, 401)

    def test_list_returns_only_the_conversation_in_creation_order(self):
        self._conversation("conv1")
        self._conversation("conv2", user="bob")
        first = self._artifact("conv1", name="first.md", data=b"first")
        second = self._artifact("conv1", name="second.md", data=b"second")
        self._artifact("conv2", name="other.md", data=b"other")
        old = datetime.datetime.now(datetime.UTC).replace(tzinfo=None) - (
            datetime.timedelta(hours=1)
        )
        ChatArtifact.update(created_at=old).where(ChatArtifact.id == first.id).execute()
        ChatArtifact.update(message_id="message1").where(
            ChatArtifact.id == second.id
        ).execute()

        response = self.client.get(
            "/chat/artifacts",
            params={"conversation_id": "conv1"},
            headers=OWNER,
        )

        self.assertEqual(response.status_code, 200)
        artifacts = response.json()["artifacts"]
        self.assertEqual([item["id"] for item in artifacts], [first.id, second.id])
        self.assertEqual(artifacts[1]["message_id"], "message1")
        self.assertEqual(artifacts[0]["preview"]["format"], "markdown")
        self.assertNotIn("storage_path", artifacts[0])
        self.assertEqual(artifacts[0]["status"], "ready")

    def test_list_rejects_other_users_and_admins_bypass_ownership(self):
        self._conversation("conv1")
        self._artifact("conv1")

        denied = self.client.get(
            "/chat/artifacts",
            params={"conversation_id": "conv1"},
            headers=OTHER,
        )
        self.assertEqual(denied.status_code, 404)

        allowed = self.client.get(
            "/chat/artifacts",
            params={"conversation_id": "conv1"},
            headers=ADMIN,
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(len(allowed.json()["artifacts"]), 1)

    def test_camera_scope_is_checked_for_list_and_content(self):
        self._conversation("conv1")
        artifact = self._artifact("conv1")

        async def no_cameras(request: Request):
            return []

        self.app.dependency_overrides[get_allowed_cameras_for_filter] = no_cameras

        listed = self.client.get(
            "/chat/artifacts",
            params={"conversation_id": "conv1"},
            headers=OWNER,
        )
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json()["artifacts"], [])

        content = self.client.get(
            f"/chat/artifacts/{artifact.id}/content",
            headers=OWNER,
        )
        self.assertEqual(content.status_code, 404)

    def test_content_inline_download_and_range(self):
        self._conversation("conv1")
        artifact = self._artifact("conv1", data=b"# Report\nbody\n")

        response = self.client.get(
            f"/chat/artifacts/{artifact.id}/content",
            headers=OWNER,
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("text/markdown"))
        self.assertIn("inline", response.headers["content-disposition"])
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(response.content, b"# Report\nbody\n")

        download = self.client.get(
            f"/chat/artifacts/{artifact.id}/content",
            params={"download": "1"},
            headers=OWNER,
        )
        self.assertEqual(download.status_code, 200)
        self.assertIn("attachment", download.headers["content-disposition"])
        self.assertIn("report.md", download.headers["content-disposition"])

        partial = self.client.get(
            f"/chat/artifacts/{artifact.id}/content",
            headers={**OWNER, "range": "bytes=0-3"},
        )
        self.assertEqual(partial.status_code, 206)
        self.assertEqual(partial.content, b"# Re")
        self.assertEqual(partial.headers["content-range"], "bytes 0-3/14")
        self.assertEqual(partial.headers["accept-ranges"], "bytes")

    def test_pdf_supports_range(self):
        self._conversation("conv1")
        artifact = self._artifact(
            "conv1",
            kind="pdf",
            name="report.pdf",
            media_type="application/pdf",
            extension="pdf",
            data=b"%PDF-1.4\nbody\n",
        )

        response = self.client.get(
            f"/chat/artifacts/{artifact.id}/content",
            headers={**OWNER, "range": "bytes=0-7"},
        )
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.content, b"%PDF-1.4")
        self.assertTrue(response.headers["content-type"].startswith("application/pdf"))

    def test_video_queued_and_failed_return_conflict(self):
        self._conversation("conv1")
        queued = self._video("conv1", "missing-export")

        response = self.client.get(
            f"/chat/artifacts/{queued.id}/content",
            headers=OWNER,
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["status"], "queued")

        failed = self._video(
            "conv1",
            "old-export",
            artifact_id="video2",
            created_at=datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
            - datetime.timedelta(minutes=120),
        )
        response = self.client.get(
            f"/chat/artifacts/{failed.id}/content",
            headers=OWNER,
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["status"], "failed")

    def test_video_ready_streams_the_export(self):
        self._conversation("conv1")
        video_path = self.export_dir / "clip.mp4"
        video_path.write_bytes(b"0123456789")
        now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
        Export.create(
            id="export1",
            camera="front_door",
            name="clip",
            date=now,
            video_path=str(video_path),
            thumb_path=str(self.export_dir / "clip.webp"),
            in_progress=0,
        )
        artifact = self._video("conv1", "export1")

        response = self.client.get(
            f"/chat/artifacts/{artifact.id}/content",
            headers=OWNER,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "video/mp4")
        self.assertEqual(response.content, b"0123456789")

        partial = self.client.get(
            f"/chat/artifacts/{artifact.id}/content",
            headers={**OWNER, "range": "bytes=2-4"},
        )
        self.assertEqual(partial.status_code, 206)
        self.assertEqual(partial.content, b"234")

    def test_event_clip_video_streams_inline_and_as_attachment(self):
        self._conversation("conv1")
        self._event()
        self._recording()
        artifact = self._event_video("conv1")

        response = StreamingResponse(iter([b"clip"]), media_type="video/mp4")
        with patch(
            "myVision.api.chat_artifacts.stream_event_clip",
            new=AsyncMock(return_value=response),
        ) as stream:
            inline = self.client.get(
                f"/chat/artifacts/{artifact.id}/content",
                headers=OWNER,
            )

        self.assertEqual(inline.status_code, 200)
        self.assertEqual(inline.headers["content-type"], "video/mp4")
        self.assertIn("inline", inline.headers["content-disposition"])
        self.assertIn("front_door-evt.mp4", inline.headers["content-disposition"])
        self.assertEqual(inline.content, b"clip")
        self.assertEqual(stream.await_args.args[1].id, "evt")

        response = StreamingResponse(iter([b"clip"]), media_type="video/mp4")
        with patch(
            "myVision.api.chat_artifacts.stream_event_clip",
            new=AsyncMock(return_value=response),
        ):
            download = self.client.get(
                f"/chat/artifacts/{artifact.id}/content",
                params={"download": 1},
                headers=OWNER,
            )

        self.assertEqual(download.status_code, 200)
        self.assertIn("attachment", download.headers["content-disposition"])

    def test_event_clip_video_missing_event_returns_404(self):
        self._conversation("conv1")
        artifact = self._event_video("conv1", event_id="missing")

        response = self.client.get(
            f"/chat/artifacts/{artifact.id}/content",
            headers=OWNER,
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["status"], "failed")

    def test_event_clip_video_respects_camera_scope(self):
        self._conversation("conv1")
        self._event(camera="garage")
        self._recording(camera="garage")
        artifact = self._event_video("conv1")

        response = self.client.get(
            f"/chat/artifacts/{artifact.id}/content",
            headers=OWNER,
        )

        self.assertEqual(response.status_code, 404)

    def test_video_path_outside_export_dir_is_rejected(self):
        self._conversation("conv1")
        outside = Path(self.temp_dir.name) / "outside.mp4"
        outside.write_bytes(b"nope")
        now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
        Export.create(
            id="export1",
            camera="front_door",
            name="clip",
            date=now,
            video_path=str(outside),
            thumb_path=str(self.export_dir / "clip.webp"),
            in_progress=0,
        )
        artifact = self._video("conv1", "export1")

        response = self.client.get(
            f"/chat/artifacts/{artifact.id}/content",
            headers=OWNER,
        )
        self.assertEqual(response.status_code, 404)

    def test_delete_removes_row_and_file_and_is_idempotent(self):
        self._conversation("conv1")
        artifact = self._artifact("conv1")
        path = Path(artifact.storage_path)
        self.assertTrue(path.exists())

        response = self.client.delete(
            f"/chat/artifacts/{artifact.id}",
            headers=OWNER,
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(path.exists())
        self.assertIsNone(ChatArtifact.get_or_none(ChatArtifact.id == artifact.id))

        again = self.client.delete(
            f"/chat/artifacts/{artifact.id}",
            headers=OWNER,
        )
        self.assertEqual(again.status_code, 200)
        self.assertTrue(again.json()["success"])

    def test_delete_rejects_other_users_and_keeps_the_artifact(self):
        self._conversation("conv1")
        artifact = self._artifact("conv1")

        response = self.client.delete(
            f"/chat/artifacts/{artifact.id}",
            headers=OTHER,
        )
        self.assertEqual(response.status_code, 404)
        self.assertIsNotNone(ChatArtifact.get_or_none(ChatArtifact.id == artifact.id))

    def test_delete_succeeds_when_the_file_is_already_missing(self):
        self._conversation("conv1")
        artifact = self._artifact("conv1")
        Path(artifact.storage_path).unlink()

        response = self.client.delete(
            f"/chat/artifacts/{artifact.id}",
            headers=OWNER,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(ChatArtifact.get_or_none(ChatArtifact.id == artifact.id))

    def test_expired_artifacts_are_purged_on_read(self):
        self._conversation("conv1")
        artifact = self._artifact("conv1")
        expired = datetime.datetime.now(datetime.UTC).replace(tzinfo=None) - (
            datetime.timedelta(days=1)
        )
        ChatArtifact.update(expires_at=expired).where(
            ChatArtifact.id == artifact.id
        ).execute()

        response = self.client.get(
            f"/chat/artifacts/{artifact.id}/content",
            headers=OWNER,
        )
        self.assertEqual(response.status_code, 404)
        self.assertIsNone(ChatArtifact.get_or_none(ChatArtifact.id == artifact.id))

        second = self._artifact("conv1", name="second.md", data=b"second")
        ChatArtifact.update(expires_at=expired).where(
            ChatArtifact.id == second.id
        ).execute()

        listed = self.client.get(
            "/chat/artifacts",
            params={"conversation_id": "conv1"},
            headers=OWNER,
        )
        self.assertEqual(listed.json()["artifacts"], [])
        self.assertIsNone(ChatArtifact.get_or_none(ChatArtifact.id == second.id))


if __name__ == "__main__":
    unittest.main()
