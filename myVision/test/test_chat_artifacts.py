"""Tests for chat artifact storage, registration and video export artifacts."""

import asyncio
import json
import os
import tempfile
import unittest
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from peewee import SqliteDatabase

from myVision.api.chat import (
    _execute_create_config_patch,
    _execute_create_export,
    _execute_create_report,
    chat_completion,
)
from myVision.api.chat_harness import (
    TERMINAL_COMPLETED,
    _drain_artifacts,
    _finish,
)
from myVision.api.chat_harness import (
    _RunState as RunState,
)
from myVision.api.defs.request.chat_body import ChatCompletionRequest
from myVision.api.defs.request.chat_body import (
    ChatMessage as WireMessage,
)
from myVision.api.mcp_server import clear_artifacts, enqueue_artifact
from myVision.chat_artifacts.quota import ArtifactQuotaError
from myVision.chat_artifacts.registry import (
    ArtifactCreationError,
    register_event_video_artifact,
    register_video_artifact,
    store_artifact,
)
from myVision.chat_artifacts.status import resolve_artifact_status
from myVision.chat_artifacts.store import (
    ArtifactStorageError,
    artifact_path,
    delete_artifact_file,
    read_artifact,
    write_artifact,
)
from myVision.config.chat import ChatArtifactsConfig
from myVision.genai.artifacts import (
    artifact_chunk,
    artifact_payload,
    artifact_payload_from_result,
    bind_artifacts_to_message,
)
from myVision.models import (
    ChatArtifact,
    ChatConversation,
    ChatMessage,
    ChatPendingApproval,
    ChatTraceBlock,
    Event,
    Export,
    Recordings,
)
from myVision.test.test_chat_conversations import ChatDatabaseTestCase
from myVision.test.test_chat_trace_blocks import FakeStreamChatClient


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _config(**overrides):
    return SimpleNamespace(
        chat=SimpleNamespace(artifacts=ChatArtifactsConfig(**overrides))
    )


def _camera_config():
    return SimpleNamespace(
        record=SimpleNamespace(export=SimpleNamespace(chapters=None)),
    )


def _request(conversation_id=None, role="admin"):
    camera = _camera_config()
    app = SimpleNamespace(
        frigate_config=SimpleNamespace(
            cameras={"driveway": camera, "garage": camera},
            proxy=SimpleNamespace(separator=","),
            chat=SimpleNamespace(artifacts=ChatArtifactsConfig()),
        ),
        genai_manager=SimpleNamespace(
            chat_client=SimpleNamespace(supports_vision=True),
        ),
    )
    return SimpleNamespace(
        app=app,
        headers={"remote-role": role},
        state=SimpleNamespace(conversation_id=conversation_id),
    )


class ArtifactDatabaseTestCase(unittest.TestCase):
    models = [ChatArtifact, Event, Export, Recordings]

    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.db = SqliteDatabase(self.tmp.name)
        for model in self.models:
            model.bind(self.db, bind_refs=False, bind_backrefs=False)
        self.db.connect()
        self.db.create_tables(self.models)

        self.root_tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.root_tmp.name)
        self.root_patch = patch(
            "myVision.chat_artifacts.store.ARTIFACT_ROOT", self.root
        )
        self.root_patch.start()

    def tearDown(self):
        self.root_patch.stop()
        self.root_tmp.cleanup()
        self.db.close()
        os.unlink(self.tmp.name)

    def stored_artifact(self, conversation_id="conv", kind="markdown", **overrides):
        values = dict(
            id=uuid.uuid4().hex,
            conversation_id=conversation_id,
            kind=kind,
            name="report.md",
            media_type="text/markdown",
            storage_path="",
            size_bytes=0,
            status="ready",
            cameras=["driveway"],
            created_at=datetime.now(UTC).replace(tzinfo=None),
        )
        values.update(overrides)
        return ChatArtifact.create(**values)

    def make_event(self, event_id="evt", *, has_clip=True, camera="driveway"):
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
            has_clip=has_clip,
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

    def make_recording(self, recording_id="rec_1", camera="driveway"):
        return Recordings.create(
            id=recording_id,
            camera=camera,
            path=f"/recordings/{recording_id}.mp4",
            start_time=1_700_000_000,
            end_time=1_700_001_000,
            duration=1000,
        )

    def make_export(self, export_id="exp_1", in_progress=False):
        video_path = self.root / f"{export_id}.mp4"
        if not in_progress:
            video_path.write_bytes(b"video")
        return Export.create(
            id=export_id,
            camera="driveway",
            name="Export",
            date=datetime.fromtimestamp(1_700_000_000),
            video_path=str(video_path),
            thumb_path=f"/exports/{export_id}.jpg",
            in_progress=in_progress,
        )


class TestArtifactStore(ArtifactDatabaseTestCase):
    def test_write_and_read_roundtrip(self):
        path, size = write_artifact("conv", "art", "md", b"hello")
        self.assertEqual(size, 5)
        self.assertEqual(Path(path).read_bytes(), b"hello")
        self.assertEqual(oct(Path(path).stat().st_mode & 0o777), "0o644")
        self.assertEqual(read_artifact(path), b"hello")

    def test_replaces_existing_file_atomically(self):
        path, _ = write_artifact("conv", "art", "md", b"old")
        write_artifact("conv", "art", "md", b"new")
        self.assertEqual(Path(path).read_bytes(), b"new")

    def test_failed_replace_leaves_no_file(self):
        with patch(
            "myVision.chat_artifacts.store.os.replace", side_effect=OSError("boom")
        ):
            with self.assertRaises(ArtifactStorageError):
                write_artifact("conv", "art", "md", b"data")
        target = artifact_path("conv", "art", "md")
        self.assertFalse(target.exists())
        self.assertEqual(list(target.parent.iterdir()), [])

    def test_rejects_traversal_identifiers(self):
        for conversation in ("", ".", "..", "a/b", "/etc", ".hidden"):
            with self.assertRaises(ArtifactStorageError):
                artifact_path(conversation, "art", "md")
        for artifact in ("", "..", "a/b", "../escape"):
            with self.assertRaises(ArtifactStorageError):
                artifact_path("conv", artifact, "md")
        with self.assertRaises(ArtifactStorageError):
            artifact_path("conv", "art", "../md")

    def test_rejects_paths_outside_root(self):
        with self.assertRaises(ArtifactStorageError):
            read_artifact("/etc/passwd")
        with self.assertRaises(ArtifactStorageError):
            read_artifact("relative/path")
        with self.assertRaises(ArtifactStorageError):
            delete_artifact_file("/etc/passwd")

    def test_delete_is_idempotent(self):
        path, _ = write_artifact("conv", "art", "md", b"data")
        self.assertTrue(delete_artifact_file(path))
        self.assertTrue(delete_artifact_file(path))


class TestArtifactRegistry(ArtifactDatabaseTestCase):
    def test_store_artifact_writes_row_and_file(self):
        artifact = store_artifact(
            "conv",
            "markdown",
            "note.md",
            "text/markdown",
            "md",
            b"# Note",
            config=_config(),
            cameras=["driveway"],
            preview={"format": "markdown", "text": "# Note"},
        )
        self.assertEqual(artifact.kind, "markdown")
        self.assertEqual(artifact.size_bytes, 6)
        self.assertEqual(Path(artifact.storage_path).read_bytes(), b"# Note")
        self.assertEqual(artifact.preview["format"], "markdown")
        self.assertIsNotNone(artifact.expires_at)

    def test_ttl_zero_never_expires(self):
        artifact = store_artifact(
            "conv",
            "json",
            "data.json",
            "application/json",
            "json",
            b"{}",
            config=_config(ttl_days=0),
        )
        self.assertIsNone(artifact.expires_at)

    def test_rejects_unknown_kind(self):
        with self.assertRaises(ArtifactCreationError):
            store_artifact(
                "conv",
                "exe",
                "bad.exe",
                "application/octet-stream",
                "exe",
                b"x",
                config=_config(),
            )

    def test_rejects_disabled_artifacts(self):
        with self.assertRaises(ArtifactCreationError):
            store_artifact(
                "conv",
                "markdown",
                "note.md",
                "text/markdown",
                "md",
                b"x",
                config=_config(enabled=False),
            )

    def test_quota_limits_count(self):
        store_artifact(
            "conv",
            "markdown",
            "one.md",
            "text/markdown",
            "md",
            b"1",
            config=_config(max_per_conversation=1),
        )
        with self.assertRaises(ArtifactQuotaError):
            store_artifact(
                "conv",
                "markdown",
                "two.md",
                "text/markdown",
                "md",
                b"2",
                config=_config(max_per_conversation=1),
            )
        self.assertEqual(ChatArtifact.select().count(), 1)

    def test_register_video_artifact_is_queued(self):
        artifact = register_video_artifact(
            "conv",
            "driveway.mp4",
            "exp_1",
            config=_config(),
            cameras=["driveway"],
        )
        self.assertEqual(artifact.kind, "video")
        self.assertEqual(artifact.status, "queued")
        self.assertEqual(artifact.storage_path, "")
        self.assertEqual(artifact.preview, {"export_id": "exp_1"})
        self.assertEqual(artifact.cameras, ["driveway"])

    def test_register_event_video_artifact_is_ready(self):
        artifact = register_event_video_artifact(
            "conv",
            "driveway-evt.mp4",
            "evt",
            "driveway",
            config=_config(),
        )
        self.assertEqual(artifact.kind, "video")
        self.assertEqual(artifact.status, "ready")
        self.assertEqual(artifact.storage_path, "")
        self.assertEqual(artifact.size_bytes, 0)
        self.assertEqual(artifact.cameras, ["driveway"])
        self.assertEqual(
            artifact.preview,
            {"source": "event_clip", "event_id": "evt", "camera": "driveway"},
        )

    def test_event_clip_reference_ignores_byte_quota(self):
        self.stored_artifact("conv", size_bytes=2 * 1024 * 1024)
        artifact = register_event_video_artifact(
            "conv",
            "driveway-evt.mp4",
            "evt",
            "driveway",
            config=_config(max_per_conversation=2, max_total_mb=1),
        )
        self.assertEqual(artifact.size_bytes, 0)
        self.assertEqual(ChatArtifact.select().count(), 2)

    def test_event_clip_reference_respects_count_quota(self):
        self.stored_artifact("conv")
        with self.assertRaises(ArtifactQuotaError) as context:
            register_event_video_artifact(
                "conv",
                "driveway-evt.mp4",
                "evt",
                "driveway",
                config=_config(max_per_conversation=1),
            )
        self.assertIn("count", str(context.exception).lower())
        self.assertEqual(ChatArtifact.select().count(), 1)


class TestArtifactStatus(ArtifactDatabaseTestCase):
    def test_video_becomes_ready_when_export_exists(self):
        self.make_export("exp_1")
        artifact = self.stored_artifact(
            kind="video", preview={"export_id": "exp_1"}, status="queued"
        )
        self.assertEqual(resolve_artifact_status(artifact, _config()), "ready")
        artifact = ChatArtifact.get(ChatArtifact.id == artifact.id)
        self.assertEqual(artifact.status, "ready")
        self.assertEqual(artifact.size_bytes, len(b"video"))

    def test_video_stays_queued_while_export_is_running(self):
        self.make_export("exp_1", in_progress=True)
        artifact = self.stored_artifact(
            kind="video", preview={"export_id": "exp_1"}, status="queued"
        )
        self.assertEqual(resolve_artifact_status(artifact, _config()), "queued")

    def test_video_fails_when_completed_export_file_is_missing(self):
        export = self.make_export("exp_1")
        Path(export.video_path).unlink()
        artifact = self.stored_artifact(
            kind="video", preview={"export_id": "exp_1"}, status="queued"
        )
        self.assertEqual(resolve_artifact_status(artifact, _config()), "failed")

    def test_video_stays_queued_before_timeout(self):
        artifact = self.stored_artifact(
            kind="video", preview={"export_id": "exp_missing"}, status="queued"
        )
        self.assertEqual(resolve_artifact_status(artifact, _config()), "queued")

    def test_video_fails_after_timeout(self):
        artifact = self.stored_artifact(
            kind="video",
            preview={"export_id": "exp_missing"},
            status="queued",
            created_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=2),
        )
        self.assertEqual(
            resolve_artifact_status(
                artifact, _config(video_pending_timeout_minutes=60)
            ),
            "failed",
        )

    def test_ready_file_missing_becomes_failed(self):
        artifact = self.stored_artifact(
            kind="markdown",
            storage_path=str(self.root / "conv" / "missing.md"),
        )
        self.assertEqual(resolve_artifact_status(artifact, _config()), "failed")

    def test_event_clip_video_is_ready_with_recordings(self):
        self.make_event("evt")
        self.make_recording()
        artifact = self.stored_artifact(
            kind="video",
            status="ready",
            preview={
                "source": "event_clip",
                "event_id": "evt",
                "camera": "driveway",
            },
        )
        self.assertEqual(resolve_artifact_status(artifact, _config()), "ready")

    def test_event_clip_video_fails_without_recordings(self):
        self.make_event("evt")
        artifact = self.stored_artifact(
            kind="video",
            status="ready",
            preview={
                "source": "event_clip",
                "event_id": "evt",
                "camera": "driveway",
            },
        )
        self.assertEqual(resolve_artifact_status(artifact, _config()), "failed")

    def test_event_clip_video_fails_when_event_is_missing(self):
        artifact = self.stored_artifact(
            kind="video",
            status="ready",
            preview={
                "source": "event_clip",
                "event_id": "missing",
                "camera": "driveway",
            },
        )
        self.assertEqual(resolve_artifact_status(artifact, _config()), "failed")

    def test_event_clip_video_fails_without_clip(self):
        self.make_event("evt", has_clip=False)
        self.make_recording()
        artifact = self.stored_artifact(
            kind="video",
            status="ready",
            preview={
                "source": "event_clip",
                "event_id": "evt",
                "camera": "driveway",
            },
        )
        self.assertEqual(resolve_artifact_status(artifact, _config()), "failed")


class TestCreateReportTool(ArtifactDatabaseTestCase):
    def _arguments(self, **overrides):
        arguments = {
            "format": "markdown",
            "title": "Camera Summary",
            "sections": [
                {"type": "heading", "text": "Overview", "level": 1},
                {"type": "paragraph", "text": "Two cars were seen."},
            ],
        }
        arguments.update(overrides)
        return arguments

    def test_creates_artifact_and_file(self):
        result = _run(
            _execute_create_report(_request("conv"), self._arguments(), ["driveway"])
        )
        self.assertNotIn("error", result)
        self.assertEqual(result["kind"], "markdown")
        self.assertEqual(result["status"], "ready")
        artifact = ChatArtifact.get(ChatArtifact.id == result["artifact_id"])
        self.assertEqual(artifact.conversation_id, "conv")
        self.assertEqual(artifact.cameras, ["driveway"])
        self.assertTrue(Path(artifact.storage_path).exists())
        self.assertIn("Two cars", Path(artifact.storage_path).read_text())

    def test_requires_conversation(self):
        result = _run(
            _execute_create_report(_request(None), self._arguments(), ["driveway"])
        )
        self.assertIn("conversation", result["error"])
        self.assertEqual(ChatArtifact.select().count(), 0)

    def test_invalid_sections_do_not_create_artifact(self):
        result = _run(
            _execute_create_report(
                _request("conv"),
                self._arguments(sections=[{"type": "unknown"}]),
                ["driveway"],
            )
        )
        self.assertIn("error", result)
        self.assertEqual(ChatArtifact.select().count(), 0)

    def test_quota_error_is_returned(self):
        store_artifact(
            "conv",
            "markdown",
            "one.md",
            "text/markdown",
            "md",
            b"1",
            config=_config(max_per_conversation=1),
        )
        request = _request("conv")
        request.app.frigate_config.chat.artifacts = ChatArtifactsConfig(
            max_per_conversation=1
        )
        result = _run(_execute_create_report(request, self._arguments(), ["driveway"]))
        self.assertIn("Artifact count limit reached", result["error"])


class TestCreateConfigPatchTool(ArtifactDatabaseTestCase):
    @staticmethod
    def _camera():
        return SimpleNamespace(
            motion=SimpleNamespace(
                threshold=30,
                contour_area=10,
                improve_contrast=True,
            ),
            detect=SimpleNamespace(fps=5, width=1280, height=720),
            objects=SimpleNamespace(filters={}),
            review=SimpleNamespace(
                alerts=SimpleNamespace(cutoff_time=40),
                detections=SimpleNamespace(cutoff_time=30),
            ),
            record=SimpleNamespace(enabled=True),
        )

    def _request(self, conversation_id="conv", role="admin"):
        camera = self._camera()
        config = SimpleNamespace(
            cameras={"driveway": camera, "garage": camera},
            proxy=SimpleNamespace(separator=","),
            chat=SimpleNamespace(artifacts=ChatArtifactsConfig()),
        )
        return SimpleNamespace(
            app=SimpleNamespace(frigate_config=config),
            headers={"remote-role": role},
            state=SimpleNamespace(conversation_id=conversation_id, run_id="run"),
        )

    def _arguments(self, **overrides):
        arguments = {
            "camera": "driveway",
            "changes": {"motion.threshold": 40},
            "rationale": "Reduce missed motion",
        }
        arguments.update(overrides)
        return arguments

    def test_creates_pending_yaml_artifact(self):
        result = _run(
            _execute_create_config_patch(
                self._request(), self._arguments(), ["driveway"]
            )
        )

        self.assertNotIn("error", result)
        self.assertEqual(result["kind"], "yaml")
        self.assertEqual(result["status"], "ready")
        self.assertFalse(result["requires_restart"])
        artifact = ChatArtifact.get(ChatArtifact.id == result["artifact_id"])
        self.assertEqual(artifact.conversation_id, "conv")
        self.assertEqual(artifact.cameras, ["driveway"])
        self.assertEqual(artifact.preview["category"], "config_patch")
        self.assertEqual(artifact.preview["camera"], "driveway")
        self.assertEqual(artifact.preview["status"], "pending")
        self.assertEqual(
            artifact.preview["changes"],
            [
                {
                    "path": "motion.threshold",
                    "before": 30,
                    "after": 40,
                    "reason": "Reduce missed motion",
                }
            ],
        )
        self.assertTrue(Path(artifact.storage_path).exists())
        self.assertIn("motion.threshold", Path(artifact.storage_path).read_text())

    def test_detect_dimensions_require_restart(self):
        result = _run(
            _execute_create_config_patch(
                self._request(),
                self._arguments(changes={"detect.width": 640, "detect.height": 480}),
                ["driveway"],
            )
        )

        self.assertTrue(result["requires_restart"])
        self.assertEqual(result["restart_fields"], ["detect.width", "detect.height"])
        artifact = ChatArtifact.get(ChatArtifact.id == result["artifact_id"])
        self.assertTrue(artifact.preview["requires_restart"])

    def test_requires_conversation(self):
        result = _run(
            _execute_create_config_patch(
                self._request(None), self._arguments(), ["driveway"]
            )
        )

        self.assertIn("conversation", result["error"])
        self.assertEqual(ChatArtifact.select().count(), 0)

    def test_requires_admin(self):
        result = _run(
            _execute_create_config_patch(
                self._request(role="viewer"), self._arguments(), ["driveway"]
            )
        )

        self.assertIn("Admin", result["error"])
        self.assertEqual(ChatArtifact.select().count(), 0)

    def test_rejects_non_whitelisted_field(self):
        result = _run(
            _execute_create_config_patch(
                self._request(),
                self._arguments(changes={"record.enabled": False}),
                ["driveway"],
            )
        )

        self.assertIn("not", result["error"])
        self.assertEqual(ChatArtifact.select().count(), 0)

    def test_rejects_camera_outside_allowed_set(self):
        result = _run(
            _execute_create_config_patch(
                self._request(), self._arguments(camera="garage"), ["driveway"]
            )
        )

        self.assertIn("not available", result["error"])
        self.assertEqual(ChatArtifact.select().count(), 0)


class TestCreateExportArtifact(ArtifactDatabaseTestCase):
    def setUp(self):
        super().setUp()
        Recordings.create(
            id="rec_1",
            camera="driveway",
            path="/recordings/rec_1.mp4",
            start_time=1_700_000_000,
            end_time=1_700_001_000,
            duration=1000,
        )

    @staticmethod
    def _iso(timestamp: int) -> str:
        return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%dT%H:%M:%S")

    def _arguments(self, **overrides):
        arguments = {
            "camera": "driveway",
            "start_time": self._iso(1_700_000_100),
            "end_time": self._iso(1_700_000_200),
        }
        arguments.update(overrides)
        return arguments

    def test_export_registers_queued_video_artifact(self):
        with patch("myVision.api.chat.start_export_job") as start:
            result = _run(
                _execute_create_export(
                    _request("conv"), self._arguments(name="Delivery"), ["driveway"]
                )
            )
        self.assertTrue(result["success"])
        self.assertEqual(result["artifact_status"], "queued")
        artifact = ChatArtifact.get(ChatArtifact.id == result["artifact_id"])
        self.assertEqual(artifact.kind, "video")
        self.assertEqual(artifact.name, "Delivery.mp4")
        self.assertEqual(artifact.preview, {"export_id": result["export_id"]})
        self.assertEqual(artifact.cameras, ["driveway"])
        self.assertEqual(start.call_args.args[1].id, result["export_id"])
        self.assertIn("file card", result["message"])

    def test_export_without_conversation_skips_artifact(self):
        with patch("myVision.api.chat.start_export_job"):
            result = _run(
                _execute_create_export(_request(None), self._arguments(), ["driveway"])
            )
        self.assertTrue(result["success"])
        self.assertIsNone(result["artifact_id"])
        self.assertEqual(ChatArtifact.select().count(), 0)
        self.assertIn("Export page", result["message"])


class TestArtifactChunks(ArtifactDatabaseTestCase):
    def test_payload_and_chunk_shape(self):
        artifact = self.stored_artifact()
        payload = artifact_payload(artifact)

        self.assertEqual(
            payload,
            {
                "id": artifact.id,
                "name": "report.md",
                "kind": "markdown",
                "status": "ready",
            },
        )
        self.assertEqual(
            artifact_chunk(artifact), {"type": "artifact", "artifact": payload}
        )

    def test_payload_includes_bound_message(self):
        artifact = self.stored_artifact(message_id="message1")

        self.assertEqual(artifact_payload(artifact)["message_id"], "message1")

    def test_payload_from_report_result(self):
        payload = artifact_payload_from_result(
            {
                "artifact_id": "artifact1",
                "name": "report.pdf",
                "kind": "pdf",
                "status": "ready",
            }
        )

        self.assertEqual(
            payload,
            {
                "id": "artifact1",
                "name": "report.pdf",
                "kind": "pdf",
                "status": "ready",
            },
        )

    def test_payload_from_export_result(self):
        payload = artifact_payload_from_result(
            {
                "success": True,
                "export_id": "export1",
                "artifact_id": "artifact1",
                "artifact_name": "driveway.mp4",
                "artifact_kind": "video",
                "artifact_status": "queued",
                "message_id": "message1",
            }
        )

        self.assertEqual(
            payload,
            {
                "id": "artifact1",
                "name": "driveway.mp4",
                "kind": "video",
                "status": "queued",
                "message_id": "message1",
            },
        )

    def test_payload_from_result_requires_an_artifact(self):
        self.assertIsNone(artifact_payload_from_result(None))
        self.assertIsNone(artifact_payload_from_result({"success": True}))
        self.assertIsNone(
            artifact_payload_from_result(
                {"artifact_id": "artifact1", "name": "report.md"}
            )
        )

    def test_payload_from_tool_message(self):
        payload = artifact_payload_from_result(
            {
                "role": "tool",
                "tool_call_id": "call_1",
                "content": json.dumps(
                    {
                        "artifact_id": "artifact1",
                        "artifact_name": "driveway.mp4",
                        "artifact_kind": "video",
                        "artifact_status": "queued",
                    }
                ),
            }
        )

        self.assertEqual(
            payload,
            {
                "id": "artifact1",
                "name": "driveway.mp4",
                "kind": "video",
                "status": "queued",
            },
        )

    def test_payload_from_tool_message_ignores_bad_content(self):
        self.assertIsNone(
            artifact_payload_from_result(
                {"role": "tool", "tool_call_id": "call_1", "content": "not json"}
            )
        )
        self.assertIsNone(
            artifact_payload_from_result(
                {"role": "tool", "tool_call_id": "call_1", "content": None}
            )
        )
        self.assertIsNone(
            artifact_payload_from_result(
                {"role": "tool", "tool_call_id": "call_1", "content": "[1, 2]"}
            )
        )

    def test_bind_only_updates_unbound_artifacts(self):
        unbound = self.stored_artifact()
        bound = self.stored_artifact(message_id="existing")

        updated = bind_artifacts_to_message(
            [unbound.id, bound.id, "missing"], "message1"
        )

        self.assertEqual(updated, 1)
        self.assertEqual(
            ChatArtifact.get(ChatArtifact.id == unbound.id).message_id, "message1"
        )
        self.assertEqual(
            ChatArtifact.get(ChatArtifact.id == bound.id).message_id, "existing"
        )

    def test_bind_without_message_or_ids_is_a_noop(self):
        artifact = self.stored_artifact()

        self.assertEqual(bind_artifacts_to_message([artifact.id], None), 0)
        self.assertEqual(bind_artifacts_to_message([], "message1"), 0)
        self.assertIsNone(ChatArtifact.get(ChatArtifact.id == artifact.id).message_id)


class TestChatStreamArtifacts(ChatDatabaseTestCase):
    """The inline loop announces tool artifacts and binds them to the answer."""

    def setUp(self) -> None:
        super().setUp()
        self.migrate()
        self.db.bind(
            [
                ChatConversation,
                ChatMessage,
                ChatTraceBlock,
                ChatPendingApproval,
                ChatArtifact,
            ]
        )
        now = datetime(2024, 1, 1, 12, 0, 0)
        ChatConversation.create(
            id="conversation-1",
            user="alice",
            title=None,
            frozen_at=now,
            created_at=now,
            updated_at=now,
        )
        ChatArtifact.create(
            id="artifact1",
            conversation_id="conversation-1",
            message_id=None,
            kind="markdown",
            name="report.md",
            media_type="text/markdown",
            storage_path="",
            size_bytes=0,
            status="ready",
            cameras=["front_door"],
            preview={"format": "markdown"},
            created_at=now,
            expires_at=None,
        )

    def _stream(self) -> list[dict]:
        client = FakeStreamChatClient(
            [
                [
                    (
                        "message",
                        {
                            "content": None,
                            "finish_reason": "tool_calls",
                            "tool_calls": [
                                {"name": "get_recap", "arguments": {}},
                                {"name": "get_recap", "arguments": {}},
                            ],
                        },
                    )
                ],
                [
                    ("content_delta", "Here is the report."),
                    (
                        "message",
                        {"content": "Here is the report.", "finish_reason": "stop"},
                    ),
                ],
            ]
        )
        result = {
            "artifact_id": "artifact1",
            "name": "report.md",
            "kind": "markdown",
            "status": "ready",
        }

        async def is_disconnected() -> bool:
            return False

        request = SimpleNamespace(
            app=SimpleNamespace(
                genai_manager=SimpleNamespace(
                    chat_client=client,
                    chat_model_override=lambda model: None,
                ),
                frigate_config=SimpleNamespace(
                    cameras={},
                    semantic_search=SimpleNamespace(enabled=False, model="other"),
                    classification=SimpleNamespace(custom={}),
                ),
            ),
            headers={"remote-user": "alice"},
            is_disconnected=is_disconnected,
        )

        async def run() -> list[dict]:
            response = await chat_completion(
                request,
                ChatCompletionRequest(
                    conversation_id="conversation-1",
                    message=WireMessage(role="user", content="report please"),
                    stream=True,
                ),
                ["front_door"],
            )
            return [
                json.loads(raw.decode("utf-8")) async for raw in response.body_iterator
            ]

        with patch(
            "myVision.api.chat._execute_tool_internal",
            AsyncMock(return_value=result),
        ):
            return asyncio.run(run())

    def test_stream_announces_each_artifact_once_after_its_tools(self):
        chunks = self._stream()
        types = [chunk["type"] for chunk in chunks]

        artifact_chunks = [chunk for chunk in chunks if chunk["type"] == "artifact"]
        self.assertEqual(len(artifact_chunks), 1)
        self.assertEqual(
            artifact_chunks[0]["artifact"],
            {
                "id": "artifact1",
                "name": "report.md",
                "kind": "markdown",
                "status": "ready",
            },
        )

        artifact_index = types.index("artifact")
        self.assertLess(types.index("trace_end"), artifact_index)
        self.assertLess(artifact_index, types.index("messages"))

    def test_artifact_is_bound_to_the_final_assistant_message(self):
        self._stream()
        artifact = ChatArtifact.get(ChatArtifact.id == "artifact1")
        answer = (
            ChatMessage.select()
            .where(
                (ChatMessage.conversation_id == "conversation-1")
                & (ChatMessage.role == "assistant")
            )
            .order_by(ChatMessage.seq.desc())
            .first()
        )

        self.assertIsNotNone(artifact.message_id)
        self.assertEqual(artifact.message_id, answer.id)


class TestHarnessArtifacts(ChatDatabaseTestCase):
    """The harness queue drains into chunks once and binds them to the answer."""

    RUN_ID = "harness-run-1"

    def setUp(self) -> None:
        super().setUp()
        self.migrate()
        self.db.bind(
            [
                ChatConversation,
                ChatMessage,
                ChatTraceBlock,
                ChatPendingApproval,
                ChatArtifact,
            ]
        )
        now = datetime(2024, 1, 1, 12, 0, 0)
        ChatConversation.create(
            id="conversation-1",
            user="alice",
            title=None,
            frozen_at=now,
            created_at=now,
            updated_at=now,
        )
        ChatArtifact.create(
            id="artifact1",
            conversation_id="conversation-1",
            message_id=None,
            kind="markdown",
            name="report.md",
            media_type="text/markdown",
            storage_path="",
            size_bytes=0,
            status="ready",
            cameras=["front_door"],
            preview={"format": "markdown"},
            created_at=now,
            expires_at=None,
        )
        clear_artifacts(self.RUN_ID)
        self.addCleanup(clear_artifacts, self.RUN_ID)

    def _state(self) -> RunState:
        return RunState(run_id=self.RUN_ID, conversation_id="conversation-1")

    @staticmethod
    def _payload() -> dict:
        return {
            "id": "artifact1",
            "name": "report.md",
            "kind": "markdown",
            "status": "ready",
        }

    def test_drain_announces_each_artifact_once(self):
        state = self._state()
        enqueue_artifact(self.RUN_ID, self._payload())
        enqueue_artifact(self.RUN_ID, self._payload())

        chunks = _drain_artifacts(state)

        self.assertEqual(
            chunks,
            [{"type": "artifact", "artifact": self._payload()}],
        )
        self.assertEqual(state.artifact_ids, ["artifact1"])
        self.assertEqual(_drain_artifacts(state), [])

    def test_finish_binds_artifacts_and_orders_the_chunks(self):
        state = self._state()
        state.status = TERMINAL_COMPLETED
        state.answer = "Here is the report."
        enqueue_artifact(self.RUN_ID, self._payload())

        chunks = asyncio.run(_finish(state, [{"role": "system", "content": "x"}]))

        types = [chunk["type"] for chunk in chunks]
        self.assertIn("artifact", types)
        self.assertLess(types.index("artifact"), types.index("messages"))
        self.assertLess(types.index("messages"), types.index("done"))

        artifact = ChatArtifact.get(ChatArtifact.id == "artifact1")
        answer = (
            ChatMessage.select()
            .where(
                (ChatMessage.conversation_id == "conversation-1")
                & (ChatMessage.role == "assistant")
            )
            .order_by(ChatMessage.seq.desc())
            .first()
        )
        self.assertEqual(artifact.message_id, answer.id)


if __name__ == "__main__":
    unittest.main(verbosity=2)
