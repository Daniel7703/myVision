"""Tests for config file backups before a validated config write."""

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import ruamel.yaml

from myVision.api.config_write import apply_config_set
from myVision.api.defs.request.app_body import AppConfigSetBody
from myVision.config import FrigateConfig

MINIMAL_CONFIG = {
    "mqtt": {"host": "mqtt"},
    "models": [{"devices": ["cpu"], "labelmap_path": "labelmap.txt"}],
    "cameras": {
        "back": {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 720, "width": 1280, "fps": 5},
        }
    },
}


class TestConfigWriteBackup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".yml", delete=False)
        yaml = ruamel.yaml.YAML()
        yaml.dump(MINIMAL_CONFIG, tmp)
        tmp.close()
        self.config_path = tmp.name
        self.config_text = Path(self.config_path).read_text()
        self.find_patch = patch(
            "myVision.api.app.find_config_file", return_value=self.config_path
        )
        self.find_patch.start()
        self.addCleanup(self.find_patch.stop)
        self.request = SimpleNamespace(
            url="http://localhost/config/set",
            app=SimpleNamespace(
                frigate_config=FrigateConfig(**MINIMAL_CONFIG),
                dispatcher=None,
            ),
        )

    def tearDown(self):
        for path in self._backups():
            os.unlink(path)
        os.unlink(self.config_path)

    def _backups(self):
        directory = os.path.dirname(self.config_path) or "."
        prefix = os.path.basename(self.config_path) + ".bak."
        return [
            os.path.join(directory, name)
            for name in os.listdir(directory)
            if name.startswith(prefix)
        ]

    def _apply(self, *, backup=True, backup_out=None):
        body = AppConfigSetBody(
            config_data={"cameras": {"back": {"motion": {"threshold": 40}}}},
            requires_restart=1,
        )
        return apply_config_set(
            self.request,
            body,
            backup=backup,
            backup_out=backup_out,
        )

    def test_backup_is_written_before_the_update(self):
        backup_out = []
        response = self._apply(backup_out=backup_out)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(backup_out), 1)
        self.assertTrue(Path(backup_out[0]).exists())
        self.assertEqual(Path(backup_out[0]).read_text(), self.config_text)
        self.assertRegex(
            Path(backup_out[0]).name,
            r"\.bak\.\d{8}-\d{6}-\d{6}$",
        )

    def test_keeps_only_the_newest_five_backups(self):
        stale = [
            f"{self.config_path}.bak.2020010{index}-000000-00000{index}"
            for index in range(1, 6)
        ]
        oldest = stale[0]
        for path in stale:
            Path(path).write_text("old")

        response = self._apply()

        self.assertEqual(response.status_code, 200)
        remaining = sorted(self._backups())
        self.assertEqual(len(remaining), 5)
        self.assertNotIn(oldest, remaining)
        self.assertEqual(Path(remaining[-1]).read_text(), self.config_text)

    def test_failed_copy_writes_nothing(self):
        with patch(
            "myVision.api.config_write.shutil.copy2",
            side_effect=OSError("disk full"),
        ):
            response = self._apply()

        self.assertEqual(response.status_code, 500)
        self.assertEqual(Path(self.config_path).read_text(), self.config_text)
        self.assertEqual(self._backups(), [])

    def test_no_backup_by_default(self):
        response = self._apply(backup=False)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._backups(), [])


if __name__ == "__main__":
    unittest.main()
