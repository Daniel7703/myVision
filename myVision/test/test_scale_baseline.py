"""Tests for the reproducible single-node scale baseline collector."""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "collect_scale_baseline.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("collect_scale_baseline", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


baseline = _load_script()


class TestScaleBaseline(unittest.TestCase):
    def _scenario(self):
        return baseline.BaselineScenario(
            preset="test",
            cameras=4,
            events=24,
            vector_events=8,
            clients=3,
            writers=2,
            seed=7,
        )

    def test_collect_baseline_reports_required_measurements(self):
        scenario = self._scenario()
        report = baseline.collect_baseline(scenario)

        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["scenario"], baseline.asdict(scenario))
        self.assertEqual(
            report["input_fingerprint"], baseline.scenario_fingerprint(scenario)
        )

        processes = report["architecture"]["processes"]
        self.assertEqual(processes["camera_python_processes"], 8)
        self.assertEqual(processes["camera_ffmpeg_processes"], 8)
        self.assertEqual(processes["modeled_total_processes"], 26)

        shm = report["architecture"]["shm"]
        expected_slot_bytes = round(1280 * 720 * 1.5 + 270480)
        self.assertEqual(shm["bytes_per_frame_slot"], expected_slot_bytes)
        self.assertEqual(
            shm["configured_total_gib"],
            round(expected_slot_bytes * 50 * 4 / (1024**3), 3),
        )

        benchmarks = report["benchmarks"]
        self.assertEqual(benchmarks["event_processing"]["events"], 24)
        self.assertEqual(benchmarks["event_processing"]["processing"]["count"], 24)
        self.assertGreater(benchmarks["event_processing"]["total_ms"], 0)

        sqlite = benchmarks["sqlite_write_wait"]
        self.assertEqual(sqlite["events"], 24)
        self.assertEqual(sqlite["completed"], 24)
        self.assertEqual(sqlite["busy_errors"], 0)
        self.assertEqual(sqlite["legacy_timeout_seconds_at_camera_count"], 60)

        vectors = benchmarks["vector_rebuild"]
        self.assertEqual(vectors["vectors_inserted"], 16)
        self.assertEqual(vectors["dimensions"], 768)
        self.assertIn(vectors["backend"], {"sqlite-vec", "sqlite-blob-fallback"})
        self.assertGreaterEqual(vectors["total_ms"], 0)

        broadcast = benchmarks["full_broadcast"]
        self.assertEqual(broadcast["queued_clients"], 3)
        self.assertEqual(broadcast["dropped_clients"], 0)
        self.assertGreater(broadcast["payload_bytes"], 0)
        self.assertEqual(
            broadcast["total_bytes_if_all_sent_once"],
            broadcast["payload_bytes"] * 3,
        )

    def test_collect_baseline_is_deterministic_for_static_fields(self):
        scenario = self._scenario()
        first = baseline.collect_baseline(scenario)
        second = baseline.collect_baseline(scenario)

        self.assertEqual(first["input_fingerprint"], second["input_fingerprint"])
        self.assertEqual(first["scenario"], second["scenario"])
        self.assertEqual(first["architecture"], second["architecture"])
        self.assertEqual(
            first["benchmarks"]["full_broadcast"]["payload_bytes"],
            second["benchmarks"]["full_broadcast"]["payload_bytes"],
        )

    def test_cli_writes_json_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "nested" / "baseline.json"
            exit_code = baseline.main(
                [
                    "--preset",
                    "test",
                    "--cameras",
                    "2",
                    "--events",
                    "12",
                    "--vector-events",
                    "4",
                    "--clients",
                    "2",
                    "--writers",
                    "1",
                    "--output",
                    str(output),
                ]
            )

            self.assertEqual(exit_code, 0)
            report = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(report["scenario"]["cameras"], 2)
            self.assertEqual(report["scenario"]["events"], 12)
            self.assertEqual(
                report["benchmarks"]["vector_rebuild"]["vectors_inserted"], 8
            )

    def test_invalid_scenario_rejected(self):
        scenario = baseline.BaselineScenario(cameras=0)
        with self.assertRaises(ValueError):
            baseline.collect_baseline(scenario)


if __name__ == "__main__":
    unittest.main()
