"""Tests for the detector stuck notice raised by the Frigate watchdog."""

import unittest
from unittest.mock import MagicMock, patch

from myVision.watchdog import FrigateWatchdog


class TestDetectorStuckNotice(unittest.TestCase):
    def _stuck_detector(self) -> MagicMock:
        detector = MagicMock()
        detector.state = "running"
        detector.detection_start.value = 1.0
        detector.detect_process.is_alive.return_value = True
        return detector

    def test_stuck_restart_raises_notice(self):
        detector = self._stuck_detector()
        watchdog = FrigateWatchdog({"ov": detector}, MagicMock())

        with (
            patch("myVision.watchdog.time") as mock_time,
            patch("myVision.watchdog.raise_notice") as raise_notice,
        ):
            mock_time.monotonic.return_value = 100.0
            watchdog._check_detectors()

        detector.start_or_restart.assert_called_once()
        raise_notice.assert_called_once_with(
            "detector_stuck", scope="ov", params={"detector": "ov"}
        )

    def test_healthy_detector_raises_nothing(self):
        detector = self._stuck_detector()
        detector.detection_start.value = 0.0
        watchdog = FrigateWatchdog({"ov": detector}, MagicMock())

        with patch("myVision.watchdog.raise_notice") as raise_notice:
            watchdog._check_detectors()

        raise_notice.assert_not_called()

    def test_non_running_detector_is_skipped(self):
        for state in ("stopped", "starting", "stopping", "error"):
            detector = MagicMock()
            detector.state = state
            detector.detection_start.value = 1.0
            detector.detect_process.is_alive.return_value = False
            watchdog = FrigateWatchdog({"ov": detector}, MagicMock())

            with (
                patch("myVision.watchdog.raise_notice") as raise_notice,
                patch("myVision.watchdog.restart_frigate") as restart_frigate,
            ):
                watchdog._check_detectors()

            detector.start_or_restart.assert_not_called()
            raise_notice.assert_not_called()
            restart_frigate.assert_not_called()
