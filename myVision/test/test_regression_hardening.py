"""Grouped regression coverage for recent backend and local dev fixes."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from myVision.api import local_video
from myVision.config import FrigateConfig
from myVision.test.regression_helpers import (
    REPO_ROOT,
    deterministic_env,
    minimal_frigate_config,
    write_media_file,
)


class TestDetectAndLocalVideoRegression(unittest.TestCase):
    def test_detect_fps_defaults_to_five_when_omitted(self) -> None:
        config = FrigateConfig(
            **minimal_frigate_config(),
        )

        self.assertEqual(config.cameras["front_door"].detect.fps, 5)

    def test_generated_local_video_config_keeps_audio_restream_and_fps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            media_root = Path(tmp).resolve()
            source = write_media_file(media_root)
            metadata = {
                "video": {
                    "codec": "h264",
                    "width": 1280,
                    "height": 720,
                    "fps": 25.0,
                    "duration": 10.0,
                }
            }
            playlist = media_root / ".local_video_loop" / "local_demo" / "loop.ffconcat"
            with patch.object(local_video, "MEDIA_ROOT", media_root):
                validated, source_type = local_video.validate_local_video_source(
                    str(source)
                )
                self.assertEqual(validated, source)
                camera_config = local_video.build_camera_config(
                    "local_demo", playlist, metadata
                )

        self.assertEqual(source_type, "file")
        self.assertEqual(
            camera_config["go2rtc"]["streams"]["local_demo"],
            f"ffmpeg:{playlist}#video=copy#audio=copy",
        )
        inputs = camera_config["cameras"]["local_demo"]["ffmpeg"]["inputs"]
        self.assertEqual(inputs[1]["roles"], ["audio"])
        self.assertEqual(inputs[1]["input_args"], "preset-rtsp-restream")
        self.assertTrue(inputs[1]["path"].startswith("rtsp://127.0.0.1:8554/"))

        config = FrigateConfig(
            **minimal_frigate_config(**camera_config),
        )
        camera = config.cameras["local_demo"]
        self.assertEqual(camera.detect.fps, 5)
        self.assertEqual(
            config.go2rtc.model_dump()["streams"]["local_demo"],
            f"ffmpeg:{playlist}#video=copy#audio=copy",
        )

    def test_local_video_rejects_unsafe_generated_source(self) -> None:
        with self.assertRaises(local_video.LocalVideoError) as context:
            local_video.build_local_video_go2rtc_source(
                Path("/config/.local_video loop/local_demo/loop.ffconcat")
            )

        self.assertEqual(context.exception.code, "unsafe_go2rtc_source")


class TestDevHarnessRegression(unittest.TestCase):
    def test_devrun_shell_scripts_parse(self) -> None:
        scripts = (
            "prepare-audio-model.sh",
            "test-prepare-audio-model.sh",
            "up.sh",
            "inner.sh",
        )
        for script in scripts:
            with self.subTest(script=script):
                result = subprocess.run(
                    ["bash", "-n", str(REPO_ROOT / ".devrun" / script)],
                    capture_output=True,
                    text=True,
                    env=deterministic_env(),
                    timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_audio_model_preparation_checks_run_offline(self) -> None:
        result = subprocess.run(
            ["bash", str(REPO_ROOT / ".devrun" / "test-prepare-audio-model.sh")],
            capture_output=True,
            text=True,
            env=deterministic_env(),
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("All audio model preparation checks passed.", result.stdout)


if __name__ == "__main__":
    unittest.main()
