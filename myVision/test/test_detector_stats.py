"""Tests for per-detector stats."""

import unittest
from unittest.mock import MagicMock, patch

from myVision.stats.util import get_detector_stats


def _detector(detector_type: str, state: str = "running") -> MagicMock:
    detector = MagicMock()
    detector.state = state
    detector.detector_config.type = detector_type
    detector.avg_inference_speed.value = 0.01
    detector.detection_start.value = 0.0
    detector.detect_process.pid = 1
    return detector


class TestDetectorRuntimeState(unittest.TestCase):
    def test_running_detector_reports_process_and_speed(self):
        stats = get_detector_stats({"detectors": {"ov": _detector("openvino")}})

        self.assertEqual(stats["ov"]["state"], "running")
        self.assertEqual(stats["ov"]["pid"], 1)
        self.assertEqual(stats["ov"]["inference_speed"], 10.0)

    def test_stopped_detector_clears_process_and_speed(self):
        detector = _detector("openvino", state="stopped")
        detector.avg_inference_speed.value = 0.05
        detector.detection_start.value = 100.0

        stats = get_detector_stats({"detectors": {"ov": detector}})

        self.assertEqual(stats["ov"]["state"], "stopped")
        self.assertIsNone(stats["ov"]["pid"])
        self.assertEqual(stats["ov"]["inference_speed"], 0.0)
        self.assertEqual(stats["ov"]["detection_start"], 0.0)


class TestDetectorTemperatures(unittest.TestCase):
    def test_repeated_device_shares_its_unit_temperature(self):
        stats_tracking = {
            "detectors": {
                "hailo:PCIe": _detector("hailo8l"),
                "hailo:PCIe#2": _detector("hailo8l"),
                "hailo:PCIe:1": _detector("hailo8l"),
            }
        }

        with patch(
            "myVision.stats.util.get_hardware_temperatures", return_value=[50.0, 60.0]
        ):
            stats = get_detector_stats(stats_tracking)

        self.assertEqual(stats["hailo:PCIe"]["temperature"], 50.0)
        self.assertEqual(stats["hailo:PCIe#2"]["temperature"], 50.0)
        self.assertEqual(stats["hailo:PCIe:1"]["temperature"], 60.0)

    def test_axelera_temperature_reads_the_board_controller(self):
        from myVision.stats.hardware import get_hardware_temperatures

        with patch("myVision.stats.hardware.get_axelera_board_temp", return_value=45.4):
            self.assertEqual(get_hardware_temperatures("axelera"), [45.4])

        with patch("myVision.stats.hardware.get_axelera_board_temp", return_value=None):
            self.assertEqual(get_hardware_temperatures("axelera"), [None])


class TestAxeleraBoardTempCooldown(unittest.TestCase):
    """A failed board read backs off instead of delaying every stats update."""

    def test_failed_read_starts_a_cooldown(self):
        import subprocess as sp

        import myVision.util.services as services

        with (
            patch.object(services, "_axelera_board_temp_cache", None),
            patch.object(services, "_axelera_board_temp_error_until", 0.0),
            patch("myVision.util.runtime_deps.find_tool", return_value="/bin/true"),
            patch.object(
                services.sp,
                "run",
                side_effect=sp.TimeoutExpired(cmd="axcmd", timeout=5),
            ) as run_mock,
        ):
            self.assertIsNone(services.get_axelera_board_temp())
            # the cooldown prevents the second update from paying the
            # blocking read cost again while the board is unresponsive
            self.assertIsNone(services.get_axelera_board_temp())

        self.assertEqual(run_mock.call_count, 1)


if __name__ == "__main__":
    unittest.main()
