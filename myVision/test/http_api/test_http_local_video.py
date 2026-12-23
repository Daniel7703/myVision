"""HTTP tests for the local video listing API."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from myVision.api.local_video import LocalVideoError
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from myVision.util import local_video_directory
from myVision.util.local_video_loop import write_source_metadata


class TestHttpLocalVideo(BaseTestHttp):
    def setUp(self):
        super().setUp([])
        # The default detector model reads /labelmap.txt, which only exists in
        # the container image; these tests never touch detection.
        labels = patch(
            "myVision.detectors.detector_config.load_labels",
            return_value={0: "person"},
        )
        labels.start()
        self.addCleanup(labels.stop)
        self.app = self.create_app()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.media_root = Path(self.temp_dir.name)
        self.addCleanup(self.temp_dir.cleanup)
        self.patcher = patch(
            "myVision.api.local_video.MEDIA_ROOT",
            self.media_root,
        )
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        (self.media_root / "demo.mp4").write_bytes(b"video")
        (self.media_root / "notes.txt").write_text("not a video")

    def test_route_is_registered(self):
        paths = self.app.openapi()["paths"]

        self.assertIn("/local_videos", paths)
        self.assertIn("get", paths["/local_videos"])

    def test_requires_authentication(self):
        with TestClient(self.app) as client:
            response = client.get("/local_videos")

        self.assertEqual(response.status_code, 401)

    def test_requires_admin_role(self):
        with AuthTestClient(self.app) as client:
            response = client.get(
                "/local_videos",
                headers={
                    "remote-user": "viewer",
                    "remote-role": "viewer",
                },
            )

        self.assertEqual(response.status_code, 403)
        self.assertNotIn(str(self.media_root), response.text)

    def test_lists_videos_for_admin(self):
        with AuthTestClient(self.app) as client:
            response = client.get("/local_videos")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["media_root"], str(self.media_root.resolve()))
        self.assertEqual([video["name"] for video in payload["videos"]], ["demo.mp4"])

    def test_lists_directories_for_admin(self):
        (self.media_root / "clips2").mkdir()
        (self.media_root / "clips2" / "a.mp4").write_bytes(b"video")
        (self.media_root / "clips2" / "b.mp4").write_bytes(b"video")
        (self.media_root / "clips10").mkdir()
        (self.media_root / "clips10" / "c.mp4").write_bytes(b"video")

        with AuthTestClient(self.app) as client:
            response = client.get("/local_videos")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(
            [directory["name"] for directory in payload["directories"]],
            ["clips2", "clips10"],
        )
        self.assertEqual(
            [directory["video_count"] for directory in payload["directories"]],
            [2, 1],
        )
        self.assertEqual(
            [directory["path"] for directory in payload["directories"]],
            [
                str(self.media_root / "clips2"),
                str(self.media_root / "clips10"),
            ],
        )
        self.assertEqual([video["name"] for video in payload["videos"]], ["demo.mp4"])

    def test_excludes_empty_and_unsupported_directories(self):
        (self.media_root / "empty").mkdir()
        (self.media_root / "unsupported").mkdir()
        (self.media_root / "unsupported" / "notes.txt").write_text("not a video")

        with AuthTestClient(self.app) as client:
            response = client.get("/local_videos")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["directories"], [])

    def test_excludes_hidden_and_symlink_directories(self):
        (self.media_root / ".hidden").mkdir()
        (self.media_root / ".hidden" / "hidden.mp4").write_bytes(b"video")
        valid = self.media_root / "clips"
        valid.mkdir()
        (valid / "a.mp4").write_bytes(b"video")
        (valid / "nested").mkdir()
        (valid / "nested" / "b.mp4").write_bytes(b"video")
        (self.media_root / "linked").symlink_to(valid)

        with AuthTestClient(self.app) as client:
            response = client.get("/local_videos")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(
            [directory["name"] for directory in payload["directories"]],
            ["clips"],
        )
        self.assertEqual(payload["directories"][0]["video_count"], 1)

    def test_probe_returns_video_metadata(self):
        probe = SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {
                    "streams": [
                        {
                            "codec_type": "video",
                            "codec_name": "h264",
                            "width": 1920,
                            "height": 1080,
                            "avg_frame_rate": "25/1",
                        },
                        {
                            "codec_type": "audio",
                            "codec_name": "aac",
                            "sample_rate": "48000",
                            "channels": 2,
                            "channel_layout": "stereo",
                        },
                    ],
                    "format": {"format_name": "mp4", "duration": "8", "size": "64"},
                }
            ),
            stderr=b"",
        )

        with patch("myVision.api.local_video.ffprobe_stream", return_value=probe):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/local_videos/probe",
                    json={"path": str((self.media_root / "demo.mp4").resolve())},
                )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["source_type"], "file")
        self.assertEqual(payload["video"]["width"], 1920)
        self.assertEqual(payload["video"]["height"], 1080)
        self.assertEqual(payload["video"]["fps"], 25.0)
        self.assertEqual(payload["container"]["duration"], 8.0)
        self.assertTrue(payload["audio"]["has_audio"])
        self.assertEqual(payload["audio"]["codec"], "aac")
        self.assertEqual(payload["audio"]["sample_rate"], 48000)
        self.assertEqual(payload["audio"]["channels"], 2)
        self.assertEqual(payload["audio"]["channel_layout"], "stereo")

    def test_probe_returns_explicit_no_audio_state(self):
        probe = SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {
                    "streams": [
                        {
                            "codec_type": "video",
                            "codec_name": "h264",
                            "width": 1280,
                            "height": 720,
                            "avg_frame_rate": "10/1",
                        }
                    ],
                    "format": {"format_name": "mp4", "duration": "4", "size": "32"},
                }
            ),
            stderr=b"",
        )

        with patch("myVision.api.local_video.ffprobe_stream", return_value=probe):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/local_videos/probe",
                    json={"path": str((self.media_root / "demo.mp4").resolve())},
                )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload["audio"]["has_audio"])
        self.assertIsNone(payload["audio"]["codec"])
        self.assertIsNone(payload["audio"]["sample_rate"])
        self.assertIsNone(payload["audio"]["channel_layout"])
        self.assertIsNone(payload["audio"]["channels"])

    def test_probe_returns_directory_metadata(self):
        directory = self.media_root / "clips"
        directory.mkdir()
        for name in ("clip2.mp4", "clip10.mp4", "clip1.mp4"):
            (directory / name).write_bytes(b"video")

        dimensions = {
            "clip1.mp4": (640, 480, "10"),
            "clip2.mp4": (1280, 720, "20"),
            "clip10.mp4": (320, 240, "30"),
        }

        def fake_probe(ffmpeg, path, detailed=True):
            width, height, duration = dimensions[Path(path).name]
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps(
                    {
                        "streams": [
                            {
                                "codec_type": "video",
                                "codec_name": "h264",
                                "width": width,
                                "height": height,
                                "avg_frame_rate": "10/1",
                                "pix_fmt": "yuv420p",
                            }
                        ],
                        "format": {
                            "format_name": "mov,mp4",
                            "duration": duration,
                            "size": "1024",
                        },
                    }
                ),
                stderr=b"",
            )

        with patch("myVision.api.local_video.ffprobe_stream", side_effect=fake_probe):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/local_videos/probe",
                    json={"path": str(directory.resolve())},
                )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["source_type"], "directory")
        self.assertEqual(payload["directory"]["video_count"], 3)
        self.assertEqual(
            [entry["name"] for entry in payload["files"]],
            ["clip1.mp4", "clip2.mp4", "clip10.mp4"],
        )
        self.assertEqual(payload["video"]["width"], 640)
        self.assertEqual(payload["total_duration"], 60.0)

    def test_probe_directory_reports_failing_file(self):
        directory = self.media_root / "clips"
        directory.mkdir()
        for name in ("clip1.mp4", "clip10.mp4"):
            (directory / name).write_bytes(b"video")

        def fake_probe(ffmpeg, path, detailed=True):
            if Path(path).name == "clip10.mp4":
                return SimpleNamespace(returncode=1, stdout=b"", stderr=b"bad")

            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps(
                    {
                        "streams": [
                            {
                                "codec_type": "video",
                                "codec_name": "h264",
                                "width": 640,
                                "height": 480,
                                "avg_frame_rate": "10/1",
                                "pix_fmt": "yuv420p",
                            }
                        ],
                        "format": {"duration": "10", "size": "1024"},
                    }
                ),
                stderr=b"",
            )

        with patch("myVision.api.local_video.ffprobe_stream", side_effect=fake_probe):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/local_videos/probe",
                    json={"path": str(directory.resolve())},
                )

        self.assertEqual(response.status_code, 400)
        payload = response.json()
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error"], "probe_failed")
        self.assertIn("clip10.mp4", payload["message"])

    def test_probe_rejects_outside_path_without_leaking_it(self):
        outside_path = "/etc/passwd"

        with AuthTestClient(self.app) as client:
            response = client.post(
                "/local_videos/probe",
                json={"path": outside_path},
            )

        self.assertEqual(response.status_code, 400)
        payload = response.json()
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error"], "outside_media_root")
        self.assertNotIn(outside_path, payload["message"])
        self.assertNotIn(str(self.media_root), payload["message"])

    def test_probe_rejects_missing_file(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/local_videos/probe",
                json={"path": str(self.media_root / "missing.mp4")},
            )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"], "not_found")

    def test_probe_requires_authentication(self):
        with TestClient(self.app) as client:
            response = client.post(
                "/local_videos/probe",
                json={"path": str(self.media_root / "demo.mp4")},
            )

        self.assertEqual(response.status_code, 401)

    def test_probe_requires_admin(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/local_videos/probe",
                json={"path": str(self.media_root / "demo.mp4")},
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )

        self.assertEqual(response.status_code, 403)

    def test_create_requires_authentication(self):
        with TestClient(self.app) as client:
            response = client.post(
                "/local_videos/cameras",
                json={
                    "name": "local_demo",
                    "path": str(self.media_root / "demo.mp4"),
                },
            )

        self.assertEqual(response.status_code, 401)

    def test_create_requires_admin(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/local_videos/cameras",
                json={
                    "name": "local_demo",
                    "path": str(self.media_root / "demo.mp4"),
                },
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )

        self.assertEqual(response.status_code, 403)

    def test_create_succeeds_for_admin(self):
        metadata = {"video": {"width": 1280, "height": 720, "fps": 5.0}}
        playlist = (
            self.media_root / ".local_video_loop" / "local_demo" / "loop.ffconcat"
        )

        with (
            patch(
                "myVision.api.local_video.validate_local_video_source",
                return_value=((self.media_root / "demo.mp4").resolve(), "file"),
            ),
            patch(
                "myVision.api.local_video.probe_local_video",
                return_value=metadata,
            ),
            patch(
                "myVision.api.local_video.prepare_local_video_loop",
                return_value=playlist,
            ) as prepare_loop,
            patch(
                "myVision.api.local_video.apply_config_set",
                return_value=JSONResponse(status_code=200, content={"success": True}),
            ) as apply_config,
            patch("myVision.api.local_video.cleanup_local_video_loop") as cleanup_loop,
            patch("myVision.api.camera.go2rtc_add_stream") as go2rtc_add_stream,
        ):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/local_videos/cameras",
                    json={
                        "name": "local_demo",
                        "path": str(self.media_root / "demo.mp4"),
                    },
                )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["source_type"], "file")
        self.assertNotIn("file_count", payload)
        self.assertNotIn("preview_ready", payload)
        self.assertNotIn("warning", payload)
        self.assertTrue(payload["restart_required"])
        self.assertFalse(payload["go2rtc_stream_reused"])
        self.assertEqual(payload["loop_gap_seconds"], 5)
        self.assertEqual(payload["playlist"], str(playlist))
        prepare_loop.assert_called_once()
        cleanup_loop.assert_not_called()
        go2rtc_add_stream.assert_not_called()
        apply_config.assert_called_once()
        config_data = apply_config.call_args.args[1].config_data
        self.assertEqual(set(config_data), {"cameras", "go2rtc"})
        self.assertEqual(
            config_data["go2rtc"]["streams"]["local_demo"],
            f"ffmpeg:{playlist}#video=copy#audio=copy",
        )
        camera = config_data["cameras"]["local_demo"]
        self.assertEqual(camera["ffmpeg"]["inputs"][0]["path"], str(playlist))
        self.assertEqual(
            camera["ffmpeg"]["inputs"][0]["input_args"],
            "-f concat -safe 0 -re",
        )
        self.assertEqual(
            camera["ffmpeg"]["inputs"][1],
            {
                "path": "rtsp://127.0.0.1:8554/local_demo",
                "input_args": "preset-rtsp-restream",
                "roles": ["audio"],
            },
        )

    def test_create_directory_camera_succeeds_for_admin(self):
        directory = self.media_root / "clips"
        directory.mkdir()
        (directory / "clip1.mp4").write_bytes(b"video")
        metadata = {
            "source_type": "directory",
            "directory": {
                "name": "clips",
                "path": str(directory),
                "video_count": 2,
            },
            "files": [
                {"name": "clip1.mp4", "path": str(directory / "clip1.mp4")},
                {"name": "clip10.mp4", "path": str(directory / "clip10.mp4")},
            ],
            "video": {
                "codec": "h264",
                "width": 640,
                "height": 480,
                "fps": 10.0,
                "duration": 1.0,
            },
            "total_duration": 2.0,
        }
        manifest = {
            "files": [
                {"name": "clip1.mp4", "intermediate": "media/a.mkv", "duration": 1.0},
                {"name": "clip10.mp4", "intermediate": "media/b.mkv", "duration": 1.0},
            ]
        }
        target = local_video_directory.TranscodeTarget(640, 480, 10.0)
        playlist = (
            self.media_root / ".local_video_loop" / "local_demo" / "loop.ffconcat"
        )

        with (
            patch(
                "myVision.api.local_video.validate_local_video_source",
                return_value=(directory.resolve(), "directory"),
            ),
            patch(
                "myVision.api.local_video.local_video_directory.scan_directory_videos",
                return_value=[
                    directory / "clip1.mp4",
                    directory / "clip10.mp4",
                ],
            ),
            patch(
                "myVision.api.local_video.probe_local_video_directory",
                return_value=metadata,
            ),
            patch(
                "myVision.api.local_video.prepare_local_video_directory_loop",
                return_value=(playlist, manifest, target),
            ) as prepare_directory,
            patch(
                "myVision.api.local_video.apply_config_set",
                return_value=JSONResponse(status_code=200, content={"success": True}),
            ) as apply_config,
            patch("myVision.api.local_video.cleanup_local_video_loop") as cleanup_loop,
            patch("myVision.api.camera.go2rtc_add_stream") as go2rtc_add_stream,
        ):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/local_videos/cameras",
                    json={
                        "name": "local_demo",
                        "path": str(directory),
                    },
                )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["source_type"], "directory")
        self.assertEqual(payload["file_count"], 2)
        self.assertEqual(payload["path"], str(directory.resolve()))
        self.assertEqual(payload["playlist"], str(playlist))
        prepare_directory.assert_called_once()
        cleanup_loop.assert_not_called()
        go2rtc_add_stream.assert_not_called()
        config_data = apply_config.call_args.args[1].config_data
        self.assertEqual(
            config_data["go2rtc"]["streams"]["local_demo"],
            f"ffmpeg:{playlist}#video=copy#audio=copy",
        )
        camera = config_data["cameras"]["local_demo"]
        self.assertEqual(camera["detect"], {"width": 640, "height": 480, "fps": 5})
        self.assertEqual(camera["ffmpeg"]["inputs"][0]["path"], str(playlist))
        self.assertEqual(camera["ffmpeg"]["inputs"][1]["roles"], ["audio"])

    def test_create_directory_reports_transcode_failure(self):
        directory = self.media_root / "clips"
        directory.mkdir()
        (directory / "clip1.mp4").write_bytes(b"video")

        with (
            patch(
                "myVision.api.local_video.validate_local_video_source",
                return_value=(directory.resolve(), "directory"),
            ),
            patch(
                "myVision.api.local_video.local_video_directory.scan_directory_videos",
                return_value=[directory / "clip1.mp4"],
            ),
            patch(
                "myVision.api.local_video.probe_local_video_directory",
                return_value={
                    "source_type": "directory",
                    "video": {"width": 640, "height": 480, "fps": 10.0},
                    "files": [
                        {"name": "clip1.mp4", "path": str(directory / "clip1.mp4")}
                    ],
                    "total_duration": 1.0,
                },
            ),
            patch(
                "myVision.api.local_video.prepare_local_video_directory_loop",
                side_effect=local_video_directory.LocalVideoDirectoryError(
                    "transcode_failed",
                    "clip1.mp4 could not be transcoded.",
                ),
            ),
            patch("myVision.api.local_video.apply_config_set") as apply_config,
        ):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/local_videos/cameras",
                    json={
                        "name": "local_demo",
                        "path": str(directory),
                    },
                )

        self.assertEqual(response.status_code, 400)
        payload = response.json()
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error"], "transcode_failed")
        self.assertIn("clip1.mp4", payload["message"])
        apply_config.assert_not_called()

    def test_create_cleans_generated_artifacts_when_config_rejected(self):
        metadata = {"video": {"width": 1280, "height": 720, "fps": 5.0}}
        playlist = (
            self.media_root / ".local_video_loop" / "local_demo" / "loop.ffconcat"
        )

        with (
            patch(
                "myVision.api.local_video.validate_local_video_source",
                return_value=((self.media_root / "demo.mp4").resolve(), "file"),
            ),
            patch(
                "myVision.api.local_video.probe_local_video",
                return_value=metadata,
            ),
            patch(
                "myVision.api.local_video.prepare_local_video_loop",
                return_value=playlist,
            ),
            patch(
                "myVision.api.local_video.apply_config_set",
                return_value=JSONResponse(
                    status_code=400,
                    content={"success": False, "error": "config_write_failed"},
                ),
            ),
            patch("myVision.api.local_video.cleanup_local_video_loop") as cleanup_loop,
        ):
            with AuthTestClient(self.app) as client:
                response = client.post(
                    "/local_videos/cameras",
                    json={
                        "name": "local_demo",
                        "path": str(self.media_root / "demo.mp4"),
                    },
                )

        self.assertEqual(response.status_code, 400)
        cleanup_loop.assert_called_once_with("local_demo")


class TestUpdateLocalVideoSource(BaseTestHttp):
    def setUp(self):
        super().setUp([])
        labels = patch(
            "myVision.detectors.detector_config.load_labels",
            return_value={0: "person"},
        )
        labels.start()
        self.addCleanup(labels.stop)
        self.app = self.create_app()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.media_root = Path(self.temp_dir.name)
        self.media_patch = patch("myVision.api.local_video.MEDIA_ROOT", self.media_root)
        self.media_patch.start()
        self.addCleanup(self.media_patch.stop)

        self.loop_dir = self.media_root / ".local_video_loop" / "front_door"
        self.loop_dir.mkdir(parents=True)
        self.playlist = self.loop_dir / "loop.ffconcat"
        self.playlist.write_text("ffconcat version 1.0\n")
        write_source_metadata(self.loop_dir, self.media_root / "old.mp4", "file")
        self.app.frigate_config.cameras["front_door"].ffmpeg.inputs[0].path = str(
            self.playlist
        )
        managed = patch(
            "myVision.api.local_video.local_video_loop.managed_loop_camera",
            side_effect=lambda path: (
                "front_door"
                if Path(path).parent.resolve() == self.loop_dir.resolve()
                else None
            ),
        )
        managed.start()
        self.addCleanup(managed.stop)

    def _put(self, path: Path | str, headers: dict | None = None):
        with AuthTestClient(self.app) as client:
            return client.put(
                "/local_videos/cameras/front_door/source",
                json={"path": str(path)},
                headers=headers,
            )

    def _prepare_file(self, metadata=None, *, error=None):
        def prepare(_ffmpeg, _camera, _path, _metadata):
            if error is not None:
                raise error
            self.loop_dir.mkdir(parents=True, exist_ok=True)
            (self.loop_dir / "loop.ffconcat").write_text("ffconcat version 1.0\n")
            return self.loop_dir / "loop.ffconcat"

        return patch(
            "myVision.api.local_video.probe_local_video",
            return_value=metadata
            or {"video": {"width": 1280, "height": 720, "fps": 5.0}},
        ), patch(
            "myVision.api.local_video.prepare_local_video_loop",
            side_effect=prepare,
        )

    def test_replaces_a_file_source(self):
        new_file = self.media_root / "new.mp4"
        new_file.write_bytes(b"new")
        probe, prepare = self._prepare_file()
        apply_response = JSONResponse(status_code=200, content={"success": True})

        with (
            probe,
            prepare as prepare_mock,
            patch(
                "myVision.api.local_video.apply_config_set",
                return_value=apply_response,
            ) as apply_config,
        ):
            response = self._put(new_file)

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["applied"])
        self.assertEqual(payload["source_type"], "file")
        self.assertTrue(payload["restart_required"])
        prepare_mock.assert_called_once()
        config_body = apply_config.call_args.args[1]
        self.assertEqual(config_body.requires_restart, 1)
        self.assertEqual(config_body.update_topic, "config/cameras/front_door/detect")
        detect = config_body.config_data["cameras"]["front_door"]["detect"]
        self.assertEqual(
            (detect["width"], detect["height"], detect["fps"]), (1280, 720, 5)
        )
        self.assertEqual(
            config_body.config_data["go2rtc"]["streams"]["front_door"],
            f"ffmpeg:{self.playlist}#video=copy#audio=copy",
        )
        inputs = config_body.config_data["cameras"]["front_door"]["ffmpeg"]["inputs"]
        self.assertCountEqual(inputs[0]["roles"], ["detect", "record"])
        self.assertEqual(inputs[0]["input_args"], "-f concat -safe 0 -re")
        self.assertEqual(
            inputs[1],
            {
                "path": "rtsp://127.0.0.1:8554/front_door",
                "input_args": "preset-rtsp-restream",
                "roles": ["audio"],
            },
        )
        self.assertFalse(payload["go2rtc_stream_reused"])
        self.assertEqual(new_file.read_bytes(), b"new")

    def test_replaces_source_without_overwriting_user_go2rtc_stream(self):
        custom_source = "rtsp://10.0.0.5:554/custom"
        self.app.frigate_config.go2rtc.streams = {"front_door": custom_source}
        new_file = self.media_root / "new.mp4"
        new_file.write_bytes(b"new")
        probe, prepare = self._prepare_file()

        with (
            probe,
            prepare,
            patch(
                "myVision.api.local_video.apply_config_set",
                return_value=JSONResponse(status_code=200, content={"success": True}),
            ) as apply_config,
        ):
            response = self._put(new_file)

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["go2rtc_stream_reused"])
        config_data = apply_config.call_args.args[1].config_data
        self.assertNotIn("go2rtc", config_data)
        camera_data = config_data["cameras"]["front_door"]
        self.assertEqual(camera_data["ffmpeg"]["inputs"][1]["roles"], ["audio"])

    def test_replaces_a_directory_source(self):
        directory = self.media_root / "new_clips"
        directory.mkdir()
        (directory / "a.mp4").write_bytes(b"a")
        write_source_metadata(self.loop_dir, self.media_root / "old_clips", "directory")

        def prepare(_ffmpeg, _camera, _path, _metadata):
            self.loop_dir.mkdir(parents=True, exist_ok=True)
            (self.loop_dir / "loop.ffconcat").write_text("ffconcat version 1.0\n")
            return (
                self.loop_dir / "loop.ffconcat",
                {},
                SimpleNamespace(width=1280, height=720, fps=8.0),
            )

        with (
            patch(
                "myVision.api.local_video.probe_local_video_directory",
                return_value={"video": {"width": 1920, "height": 1080, "fps": 30.0}},
            ),
            patch(
                "myVision.api.local_video.prepare_local_video_directory_loop",
                side_effect=prepare,
            ),
            patch(
                "myVision.api.local_video.apply_config_set",
                return_value=JSONResponse(status_code=200, content={"success": True}),
            ) as apply_config,
        ):
            response = self._put(directory)

        self.assertEqual(response.status_code, 200)
        detect = apply_config.call_args.args[1].config_data["cameras"]["front_door"][
            "detect"
        ]
        self.assertEqual(
            (detect["width"], detect["height"], detect["fps"]), (1280, 720, 5)
        )

    def test_rejects_a_source_type_change(self):
        directory = self.media_root / "new_clips"
        directory.mkdir()
        (directory / "a.mp4").write_bytes(b"a")

        with patch("myVision.api.local_video.apply_config_set") as apply_config:
            response = self._put(directory)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"], "source_type_mismatch")
        apply_config.assert_not_called()

    def test_rejects_an_invalid_source(self):
        with patch("myVision.api.local_video.apply_config_set") as apply_config:
            response = self._put("relative.mp4")

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["success"])
        apply_config.assert_not_called()

    def test_rolls_back_when_generation_fails(self):
        new_file = self.media_root / "new.mp4"
        new_file.write_bytes(b"new")
        probe, prepare = self._prepare_file(
            error=LocalVideoError("generation_failed", "Could not generate.")
        )

        with (
            probe,
            prepare,
            patch("myVision.api.local_video.apply_config_set") as apply_config,
        ):
            response = self._put(new_file)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "generation_failed")
        apply_config.assert_not_called()
        self.assertTrue((self.loop_dir / "source.json").exists())
        self.assertTrue(self.playlist.exists())

    def test_rolls_back_when_the_config_is_rejected(self):
        new_file = self.media_root / "new.mp4"
        new_file.write_bytes(b"new")
        probe, prepare = self._prepare_file()

        with (
            probe,
            prepare,
            patch(
                "myVision.api.local_video.apply_config_set",
                return_value=JSONResponse(
                    status_code=400,
                    content={"success": False, "error": "invalid_config"},
                ),
            ),
        ):
            response = self._put(new_file)

        self.assertEqual(response.status_code, 400)
        self.assertTrue((self.loop_dir / "source.json").exists())
        self.assertTrue(self.playlist.exists())

    def test_requires_admin(self):
        new_file = self.media_root / "new.mp4"
        new_file.write_bytes(b"new")

        response = self._put(
            new_file,
            headers={"remote-user": "viewer", "remote-role": "viewer"},
        )

        self.assertEqual(response.status_code, 403)

    def test_rejects_unknown_camera(self):
        with AuthTestClient(self.app) as client:
            response = client.put(
                "/local_videos/cameras/missing/source",
                json={"path": str(self.media_root / "new.mp4")},
            )

        self.assertEqual(response.status_code, 404)

    def test_rejects_a_camera_without_a_local_video_input(self):
        self.app.frigate_config.cameras["front_door"].ffmpeg.inputs[
            0
        ].path = "rtsp://10.0.0.1/live"
        new_file = self.media_root / "new.mp4"
        new_file.write_bytes(b"new")

        response = self._put(new_file)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "not_local_video")


if __name__ == "__main__":
    unittest.main()
