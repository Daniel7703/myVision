"""Tests for migrating detectors and model into the models list."""

import errno
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ruamel.yaml import YAML

from myVision.util.config import (
    CURRENT_CONFIG_VERSION,
    migrate_frigate_config,
    migrate_models,
    rename_hailo_detector,
)
from myVision.util.local_video_loop import LOCAL_VIDEO_LOOP_MIGRATION_REPETITIONS


class TestMigrateModels(unittest.TestCase):
    def test_single_cpu_detector(self):
        migrated = migrate_models({"detectors": {"cpu": {"type": "cpu"}}})

        self.assertEqual(migrated["models"], [{"scene": "default", "devices": ["cpu"]}])
        self.assertNotIn("detectors", migrated)

    def test_model_settings_are_carried_over(self):
        migrated = migrate_models(
            {
                "detectors": {"coral": {"type": "edgetpu", "device": "pci:0"}},
                "model": {"path": "plus://abc", "width": 320},
            }
        )

        self.assertEqual(
            migrated["models"],
            [
                {
                    "scene": "default",
                    "path": "plus://abc",
                    "width": 320,
                    "devices": ["edgetpu:pci:0"],
                }
            ],
        )
        self.assertNotIn("model", migrated)

    def test_multiple_corals_become_multiple_devices(self):
        migrated = migrate_models(
            {
                "detectors": {
                    "coral1": {"type": "edgetpu", "device": "pci:0"},
                    "coral2": {"type": "edgetpu", "device": "pci:1"},
                }
            }
        )

        self.assertEqual(
            migrated["models"][0]["devices"], ["edgetpu:pci:0", "edgetpu:pci:1"]
        )

    def test_several_detectors_on_one_device_stay_separate(self):
        # a repeated device is now what running two inference processes on one
        # piece of hardware looks like
        migrated = migrate_models(
            {
                "detectors": {
                    "ov_0": {"type": "openvino", "device": "GPU"},
                    "ov_1": {"type": "openvino", "device": "GPU"},
                }
            }
        )

        self.assertEqual(
            migrated["models"][0]["devices"], ["openvino:GPU", "openvino:GPU"]
        )

    def test_repeated_exclusive_devices_are_collapsed(self):
        # two detectors both grabbing the first TPU was never really two TPUs
        migrated = migrate_models(
            {
                "detectors": {
                    "coral_0": {"type": "edgetpu", "device": "usb"},
                    "coral_1": {"type": "edgetpu", "device": "usb"},
                }
            }
        )

        self.assertEqual(migrated["models"][0]["devices"], ["edgetpu:usb"])

    def test_detectors_that_named_the_device_field_differently(self):
        migrated = migrate_models(
            {
                "detectors": {
                    "rk": {"type": "rknn", "num_cores": 2},
                }
            }
        )

        self.assertEqual(migrated["models"][0]["devices"], ["rknn:2"])

    def test_empty_edgetpu_device_is_kept(self):
        # an empty device selects a native Coral, which is not the same as
        # letting the delegate pick
        migrated = migrate_models(
            {"detectors": {"coral": {"type": "edgetpu", "device": ""}}}
        )

        self.assertEqual(migrated["models"][0]["devices"], ["edgetpu:"])

    def test_model_path_overrides_the_model(self):
        migrated = migrate_models(
            {
                "detectors": {
                    "coral": {"type": "edgetpu", "model_path": "/custom.tflite"}
                },
                "model": {"path": "/ignored.tflite", "width": 320},
            }
        )

        self.assertEqual(migrated["models"][0]["path"], "/custom.tflite")

    def test_no_detectors_falls_back_to_cpu(self):
        migrated = migrate_models({"model": {"width": 320}})

        self.assertEqual(migrated["models"][0]["devices"], ["cpu"])

    def test_dropped_remote_detector_options_are_logged(self):
        with self.assertLogs("myVision.util.config", level=logging.ERROR) as logs:
            migrated = migrate_models(
                {
                    "detectors": {
                        "remote": {
                            "type": "zmq",
                            "endpoint": "tcp://host:5555",
                            "request_timeout_ms": 200,
                        }
                    }
                }
            )

        self.assertEqual(
            migrated["models"][0]["devices"],
            ["zmq:tcp://host:5555"],
        )
        self.assertTrue(any("request_timeout_ms" in message for message in logs.output))

    def test_mixed_detector_types_are_logged(self):
        with self.assertLogs("myVision.util.config", level=logging.ERROR) as logs:
            migrate_models(
                {
                    "detectors": {
                        "ov": {"type": "openvino", "device": "GPU"},
                        "coral": {"type": "edgetpu", "device": "pci:0"},
                    }
                }
            )

        self.assertTrue(any("more than one type" in message for message in logs.output))

    def test_other_keys_are_untouched(self):
        migrated = migrate_models(
            {"mqtt": {"host": "mqtt"}, "detectors": {"cpu": {"type": "cpu"}}}
        )

        self.assertEqual(migrated["mqtt"], {"host": "mqtt"})


class TestMigrateRenamedDetectors(unittest.TestCase):
    def test_a_hailo_detector_is_renamed(self):
        migrated = migrate_models(
            {"detectors": {"hailo": {"type": "hailo8l", "device": "PCIe"}}}
        )

        self.assertEqual(migrated["models"][0]["devices"], ["hailo:PCIe"])

    def test_a_hailo_detector_without_a_device(self):
        migrated = migrate_models({"detectors": {"hailo": {"type": "hailo8l"}}})

        self.assertEqual(migrated["models"][0]["devices"], ["hailo"])

    def test_two_hailo_detectors_stay_separate(self):
        # the shareable lookup has to resolve through the renamed key
        migrated = migrate_models(
            {
                "detectors": {
                    "hailo1": {"type": "hailo8l", "device": "PCIe"},
                    "hailo2": {"type": "hailo8l", "device": "PCIe"},
                }
            }
        )

        self.assertEqual(migrated["models"][0]["devices"], ["hailo:PCIe", "hailo:PCIe"])


class TestRenameHailoDetector(unittest.TestCase):
    def test_a_renamed_detector_is_updated(self):
        migrated = rename_hailo_detector(
            {"models": [{"devices": ["hailo8l:PCIe", "hailo8l"]}]}
        )

        self.assertEqual(migrated["models"][0]["devices"], ["hailo:PCIe", "hailo"])

    def test_other_detectors_are_untouched(self):
        migrated = rename_hailo_detector(
            {"models": [{"devices": ["openvino:GPU", "cpu"]}]}
        )

        self.assertEqual(migrated["models"][0]["devices"], ["openvino:GPU", "cpu"])

    def test_renaming_is_idempotent(self):
        once = rename_hailo_detector({"models": [{"devices": ["hailo8l:PCIe"]}]})
        twice = rename_hailo_detector(once)

        self.assertEqual(twice["models"][0]["devices"], ["hailo:PCIe"])

    def test_a_config_without_models_is_left_alone(self):
        self.assertEqual(
            rename_hailo_detector({"mqtt": {"enabled": False}}),
            {"mqtt": {"enabled": False}},
        )


class TestMigrateConfigFile(unittest.TestCase):
    """The full file migration, which is gated on shape as well as version."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.config_file = os.path.join(self.temp_dir.name, "config.yml")
        patcher = patch("myVision.util.config.CONFIG_DIR", self.temp_dir.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _migrate(self, config: str) -> dict:
        with open(self.config_file, "w") as f:
            f.write(config)

        migrate_frigate_config(self.config_file)

        with open(self.config_file) as f:
            return YAML().load(f)

    def test_a_failed_write_leaves_the_original_config(self):
        original = "mqtt:\n  enabled: false\ncameras: {}\n"
        with open(self.config_file, "w") as f:
            f.write(original)

        with (
            patch.object(YAML, "dump", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            migrate_frigate_config(self.config_file)

        with open(self.config_file) as f:
            self.assertEqual(f.read(), original)

    def test_a_file_bind_mount_is_written_in_place(self):
        with patch(
            "myVision.util.config.os.replace",
            side_effect=OSError(errno.EBUSY, "Device or resource busy"),
        ):
            migrated = self._migrate("mqtt:\n  enabled: false\ncameras: {}\n")

        self.assertEqual(migrated["version"], CURRENT_CONFIG_VERSION)
        self.assertFalse(os.path.exists(f"{self.config_file}.tmp"))

    def test_a_symlinked_config_migrates_its_target(self):
        target = os.path.join(self.temp_dir.name, "myVision.yml")
        with open(target, "w") as f:
            f.write("mqtt:\n  enabled: false\ncameras: {}\n")
        os.symlink(target, self.config_file)

        migrate_frigate_config(self.config_file)

        self.assertTrue(os.path.islink(self.config_file))
        with open(target) as f:
            self.assertEqual(YAML().load(f)["version"], CURRENT_CONFIG_VERSION)

    def test_migrates_a_config_already_stamped_with_the_current_version(self):
        # 0.19 is unreleased, so a dev config can be current and still use
        # the pre-models keys
        migrated = self._migrate(
            "mqtt:\n"
            "  enabled: false\n"
            "detectors:\n"
            "  ov:\n"
            "    type: openvino\n"
            "    device: GPU\n"
            "cameras: {}\n"
            f"version: {CURRENT_CONFIG_VERSION}\n"
        )

        self.assertEqual(migrated["models"][0]["devices"], ["openvino:GPU"])
        self.assertNotIn("detectors", migrated)

    def test_top_level_changes_survive_later_steps(self):
        # 0.16 adds detect and 0.17 splits genai, both at the top level
        migrated = self._migrate(
            "mqtt:\n"
            "  enabled: false\n"
            "genai:\n"
            "  provider: ollama\n"
            "  model: llava\n"
            "  prompt: describe it\n"
            "cameras: {}\n"
            "version: 0.15-1\n"
        )

        self.assertEqual(migrated["version"], CURRENT_CONFIG_VERSION)
        self.assertTrue(migrated["detect"]["enabled"])
        self.assertEqual(migrated["objects"]["genai"], {"prompt": "describe it"})
        self.assertEqual(
            migrated["genai"]["default"],
            {
                "provider": "ollama",
                "model": "llava",
                "roles": ["descriptions", "chat"],
            },
        )

    def test_a_migrated_config_is_left_alone(self):
        migrated = self._migrate(
            "mqtt:\n"
            "  enabled: false\n"
            "models:\n"
            "  - scene: default\n"
            "    devices:\n"
            "      - openvino:GPU\n"
            "cameras: {}\n"
            f"version: {CURRENT_CONFIG_VERSION}\n"
        )

        self.assertEqual(
            migrated["models"], [{"scene": "default", "devices": ["openvino:GPU"]}]
        )
        self.assertFalse(
            os.path.exists(os.path.join(self.temp_dir.name, "backup_config.yaml"))
        )

    def test_a_legacy_hailo_detector_lands_on_the_hailo_key(self):
        # the detectors key is folded into models after the version chain has
        # run, so the rename has to happen there too
        migrated = self._migrate(
            "mqtt:\n"
            "  enabled: false\n"
            "detectors:\n"
            "  hailo:\n"
            "    type: hailo8l\n"
            "    device: PCIe\n"
            "cameras: {}\n"
            "version: 0.18-0\n"
        )

        self.assertEqual(migrated["models"][0]["devices"], ["hailo:PCIe"])
        self.assertNotIn("detectors", migrated)

    def test_a_hailo8l_device_is_renamed_at_the_current_version(self):
        migrated = self._migrate(
            "mqtt:\n"
            "  enabled: false\n"
            "models:\n"
            "  - scene: default\n"
            "    devices:\n"
            "      - hailo8l:PCIe\n"
            "cameras: {}\n"
            f"version: {CURRENT_CONFIG_VERSION}\n"
        )

        self.assertEqual(migrated["models"][0]["devices"], ["hailo:PCIe"])

    def _playlist_path(self, camera: str = "local_demo") -> Path:
        return Path(self.temp_dir.name) / ".local_video_loop" / camera / "loop.ffconcat"

    def _write_standard_playlist(self, camera: str = "local_demo") -> Path:
        playlist = self._playlist_path(camera)
        playlist.parent.mkdir(parents=True, exist_ok=True)
        playlist.write_text(
            "ffconcat version 1.0\n"
            "file '/media/frigate/source.mp4'\n"
            "file '/config/.local_video_loop/local_demo/gap.mkv'\n",
            encoding="utf-8",
        )
        return playlist

    def _local_video_config(
        self,
        path: str,
        input_args: str = "-f concat -safe 0 -stream_loop -1 -re",
        camera: str = "local_demo",
    ) -> str:
        return (
            "mqtt:\n"
            "  enabled: false\n"
            "cameras:\n"
            f"  {camera}:\n"
            "    ffmpeg:\n"
            "      inputs:\n"
            f"        - path: {path}\n"
            f'          input_args: "{input_args}"\n'
            f"version: {CURRENT_CONFIG_VERSION}\n"
        )

    def test_local_video_loop_args_are_removed_and_playlist_expanded(self):
        playlist = self._write_standard_playlist()
        migrated = self._migrate(self._local_video_config(str(playlist)))
        camera = migrated["cameras"]["local_demo"]
        input_config = camera["ffmpeg"]["inputs"][0]

        self.assertEqual(input_config["input_args"], "-f concat -safe 0 -re")
        file_lines = [
            line
            for line in playlist.read_text(encoding="utf-8").splitlines()
            if line.startswith("file ")
        ]
        self.assertEqual(len(file_lines), LOCAL_VIDEO_LOOP_MIGRATION_REPETITIONS * 2)
        self.assertEqual(file_lines[0], "file '/media/frigate/source.mp4'")
        self.assertEqual(
            file_lines[1],
            "file '/config/.local_video_loop/local_demo/gap.mkv'",
        )
        self.assertTrue(
            os.path.exists(os.path.join(self.temp_dir.name, "backup_config.yaml"))
        )

    def test_local_video_loop_migration_is_idempotent(self):
        playlist = self._write_standard_playlist()
        self._migrate(self._local_video_config(str(playlist)))
        expanded = playlist.read_text(encoding="utf-8")

        migrate_frigate_config(self.config_file)

        self.assertEqual(playlist.read_text(encoding="utf-8"), expanded)
        with open(self.config_file) as f:
            migrated = YAML().load(f)
        self.assertEqual(
            migrated["cameras"]["local_demo"]["ffmpeg"]["inputs"][0]["input_args"],
            "-f concat -safe 0 -re",
        )

    def test_non_local_video_input_is_unchanged(self):
        migrated = self._migrate(
            self._local_video_config(
                "/media/frigate/custom.mp4",
                input_args="-f concat -safe 0 -stream_loop -1 -re",
            )
        )

        self.assertEqual(
            migrated["cameras"]["local_demo"]["ffmpeg"]["inputs"][0]["input_args"],
            "-f concat -safe 0 -stream_loop -1 -re",
        )

    def test_missing_local_video_playlist_only_removes_stream_loop(self):
        playlist = self._playlist_path()
        config = self._local_video_config(str(playlist))

        with self.assertLogs("myVision.util.config", level="WARNING") as logs:
            migrated = self._migrate(config)

        self.assertEqual(
            migrated["cameras"]["local_demo"]["ffmpeg"]["inputs"][0]["input_args"],
            "-f concat -safe 0 -re",
        )
        self.assertFalse(playlist.exists())
        self.assertTrue(any("Could not expand" in message for message in logs.output))

    def test_nonstandard_local_video_playlist_only_removes_stream_loop(self):
        playlist = self._playlist_path()
        playlist.parent.mkdir(parents=True, exist_ok=True)
        original = (
            "ffconcat version 1.0\n"
            "file '/media/frigate/source.mp4'\n"
            "file '/config/.local_video_loop/local_demo/gap.mkv'\n"
            "file '/media/frigate/extra.mp4'\n"
        )
        playlist.write_text(original, encoding="utf-8")
        config = self._local_video_config(str(playlist))

        with self.assertLogs("myVision.util.config", level="WARNING") as logs:
            migrated = self._migrate(config)

        self.assertEqual(
            migrated["cameras"]["local_demo"]["ffmpeg"]["inputs"][0]["input_args"],
            "-f concat -safe 0 -re",
        )
        self.assertEqual(playlist.read_text(encoding="utf-8"), original)
        self.assertTrue(any("Could not expand" in message for message in logs.output))


if __name__ == "__main__":
    unittest.main(verbosity=2)
